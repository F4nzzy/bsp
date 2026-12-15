"""Test the whole pipeline on a MISP feed, with the models running on a RunPod GPU pod.

Same prompt, same feed reading, same profile check and same results format as web.py and classify.py,
but the classifying runs on the pod's GPU: no Claude tokens, and a big feed takes minutes, not hours.
Set the pod's address and the models under [runpod] in config.cfg, then:

    python testing.py https://www.circl.lu/doc/misp/feed-osint/        every event in the feed
    python testing.py https://www.circl.lu/doc/misp/feed-osint/ 200    only the newest 200 events
    python testing.py                                                   the events folder (events_folder in config.cfg)

Results are saved after every batch to the file named under [runpod] (test_results.json). Stop with Ctrl+C
whenever you like: running it again carries on, because events every model already answered are not sent again.
"""
import json, logging, sys, time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from pathlib import Path

import pipeline
from pipeline import CONFIG, SetupError

CONFIG["general"]["models"] = CONFIG["runpod"]["models"]  # before classify, vote and mcp_server read the model list

import classify, mcp_server, profiles  # noqa: E402
from vote import VOTERS  # noqa: E402

logging.getLogger("httpx").setLevel(logging.WARNING)  # no log line for every request to the pod
HERE = Path(__file__).parent
mcp_server.RESULTS = HERE / CONFIG["runpod"]["results"]
mcp_server.WORKERS = CONFIG["runpod"].getint("workers", 32)
BATCH = mcp_server.WORKERS * 2  # events per batch; results are saved after each batch


def from_feed(url, ids, skipped):  # -> (event id, event), downloading ahead while the pod classifies
    def download(uuid):
        try:
            return uuid, pipeline.feed_event(url, uuid)
        except Exception:  # not reachable, not JSON or not a MISP event
            skipped.append(uuid)
            return uuid, None

    ex = ThreadPoolExecutor(16)
    try:
        yield from ((u, e) for u, e in ex.map(download, ids) if e)
    finally:  # on Ctrl+C, do not wait for the downloads still queued
        ex.shutdown(wait=False, cancel_futures=True)


def from_folder(paths, skipped):  # -> (file name, event)
    for path in paths:
        try:
            yield path.stem, pipeline.slim(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, KeyError, TypeError):
            skipped.append(path.name)


def summary(rows, failed, skipped, profile, start):
    threats = [(n, r) for n, r in rows if r["reasons"]]
    print(f"\n{len(threats)} of {len(rows)} events are a threat to {profile.get('name', 'the company')}:")
    for n, r in threats:
        print(f"  {r['date']:10}  {r['title'][:70]:70}  {'; '.join(r['reasons'])}")
    print("\nSectors found:")
    for sector, n in Counter(r["vote"] for _, r in rows).most_common():
        print(f"  {n:6}  {sector}")
    if len(VOTERS) > 1:
        print(f"\n{sum('check by hand' in r['agreement'] for _, r in rows)} events need checking by hand (models disagree)")
    if failed:
        print(f"\n{len(failed)} events failed (no model answered), for example: {failed[0][1]['errors']}")
    if skipped:
        print(f"\n{len(skipped)} events could not be read or downloaded: {', '.join(skipped[:10])}{' ...' if len(skipped) > 10 else ''}")
    print(f"\nTook {(time.time() - start) / 60:.1f} minutes. Results saved in {mcp_server.RESULTS}")


def main():
    url = sys.argv[1] if len(sys.argv) > 1 else ""
    newest = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    if "runpod" in VOTERS:
        try:
            print("Model on the pod:", classify.pod()[1])
        except SetupError as e:
            raise SystemExit(e)
    profile = profiles.get()  # the first saved company profile (profiles.db)
    if not profile:
        raise SystemExit("No company profile saved yet. Save one on the webpage (python web.py) first")

    skipped, rows, failed = [], [], []
    if url:
        print(f"Reading the feed's list of events ({url.rstrip('/')}/manifest.json)")
        ids = pipeline.feed_ids(url, newest)
        total, events = len(ids), from_feed(url, ids, skipped)
    else:
        paths = sorted((HERE / CONFIG["general"]["events_folder"]).glob("*.json"))
        total, events = len(paths), from_folder(paths, skipped)
    print(f"Checking {total} events with {', '.join(VOTERS)} against the profile of {profile.get('name')}\n")

    start = time.time()
    try:
        while batch := list(islice(events, BATCH)):
            results = mcp_server.check_events([e for _, e in batch], profile)["events"]
            for (name, _), r in zip(batch, results):
                if r["vote"] is None:
                    failed.append((name, r))
                    print(f"{'FAILED':24} {r['title'][:70]:70} {r['errors']}")
                else:
                    rows.append((name, r))
                    threat = f"THREAT: {'; '.join(r['reasons'])}" if r["reasons"] else ""
                    print(f"{r['vote'][:24]:24} {r['title'][:70]:70} {threat}")
            if all(r["vote"] is None for r in results):
                print(f"\nStopped: every event in the last batch failed, so the pod is probably down. Example error: {results[0]['errors']}")
                break
            done, minutes = len(rows) + len(failed) + len(skipped), (time.time() - start) / 60
            print(f"--- {done} of {total} events done, {done / minutes:.0f} per minute, about {(total - done) / (done / minutes):.0f} minutes left\n")
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to carry on.")
    summary(rows, failed, skipped, profile, start)


if __name__ == "__main__":
    main()
