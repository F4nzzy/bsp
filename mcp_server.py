import json, re
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from pathlib import Path

from mcp.server.mcpserver import MCPServer

import pipeline
import profile_agent
import profiles
from classify import run_all
from vote import VOTERS, agreement, vote

server = MCPServer("sector-classifier")
HERE = Path(__file__).parent
SAVING = Lock()
RESULTS = HERE / "results.json"  # testing.py changes these two for its runs on the RunPod pod
WORKERS = 4


@server.tool()
def classify_event(event: dict, models: list[str] = VOTERS) -> dict:
    """Classify one MISP event JSON into one GICS sector with each model, then majority vote."""
    answers = run_all(pipeline.shrink(event), models)
    votes = {m: a["sectors"][0]["sector"] for m, a in answers.items() if not isinstance(a, Exception)}
    errors = {m: str(a) or repr(a) for m, a in answers.items() if isinstance(a, Exception)}
    winner = vote(votes) if votes else None
    return {"title": event["Event"]["info"], "votes": votes, "vote": winner,
            "agreement": agreement(votes, winner) if votes else None, "errors": errors}


@server.tool()
def classify_file(path: str, models: list[str] = VOTERS) -> dict:
    """Same as classify_event, but reads the MISP event JSON from a file path."""
    return classify_event(json.loads(Path(path).read_text(encoding="utf-8")), models)


def saved_or_classify(event, saved):  # reuse classify.py's saved answers if every model already answered this event
    row = saved.get(event["Event"].get("uuid"), {})
    if not all(m in row for m in VOTERS):
        return classify_event(event)
    votes = {m: row[m]["sectors"][0]["sector"] for m in VOTERS}
    winner = vote(votes)
    return {"title": event["Event"]["info"], "votes": votes, "vote": winner, "agreement": agreement(votes, winner), "errors": {}}


def threat_reasons(event, result, profile):  # why this event is a threat to the company ([] = not a threat)
    text = pipeline.shrink(event).lower()
    mentioned = lambda word: word and re.search(rf"\b{re.escape(word.lower())}\b", text)
    reasons = [f"targets the {result['vote']} sector"] if result["vote"] and result["vote"] == profile.get("sector") else []
    reasons += [f"mentions {w}" for w in [profile.get("name"), profile.get("country")] if mentioned(w)]
    reasons += [f"mentions {s.strip()}" for s in profile.get("software", "").split(",") if mentioned(s.strip())]  # optional field
    reasons += [f"mentions {s.strip()}" for s in profile.get("locations", "").split(",")
                if mentioned(s.strip()) and s.strip().lower() != str(profile.get("country", "")).lower()]  # cities / other countries
    return reasons


def save(events, results):
    with SAVING:
        path = RESULTS
        saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        for e, r in zip(events, results):
            old = saved.get(e["Event"].get("uuid"), {})
            if e["Event"].get("uuid") and r["votes"] and not all(m in old for m in VOTERS):  
                saved[e["Event"]["uuid"]] = old | {"title": r["title"], **{m: {"sectors": [{"sector": s}]} for m, s in r["votes"].items()},
                                                   "vote": {"sectors": [{"sector": r["vote"]}], "votes": r["votes"], "agreement": r["agreement"]}}
        path.write_text(json.dumps(saved, indent=2), encoding="utf-8")


@server.tool()
def list_profiles() -> dict:
    """All saved company profiles."""
    return {"profiles": profiles.all_profiles()}


@server.tool()
def get_profile(name: str = "") -> dict:
    """One saved company profile by company name (without a name: the first one)."""
    return profiles.get(name) or {}


@server.tool()
def save_profile(profile: dict) -> dict:
    """Add or update a company profile (fields: name, siren, sector, country, employees, website, software)."""
    return profiles.save(profile)


@server.tool()
def delete_profile(name: str) -> dict:
    """Delete a saved company profile."""
    profiles.delete(name)
    return {"deleted": name}


@server.tool()
def check_events(events: list[dict], profile: dict | None = None, profile_name: str = "", ask_related: bool = False) -> dict:
    """Classify a batch of MISP events and say which ones are a threat to a company profile
    (same sector, or the event mentions the company, its country, locations or software).
    Give the profile itself, or the name of a saved profile (without either: the first saved profile).
    ask_related=true also asks the profile agent's chat model whether each event is related to the company (slower)."""
    profile = profile or profiles.get(profile_name)
    if not profile:
        raise ValueError(f"No saved company profile {profile_name!r}. Save one first (save_profile, or on the webpage)")
    saved = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
    with ThreadPoolExecutor(WORKERS) as ex:  # this many events at the same time
        results = list(ex.map(lambda e: saved_or_classify(e, saved), events))
    save(events, results)
    out = [r | {"date": e["Event"].get("date", ""), "reasons": threat_reasons(e, r, profile)} for e, r in zip(events, results)]
    if ask_related:  # the relevance agent: a chat model reads the event and the profile's short summary
        def related(e):
            try:
                return profile_agent.is_related(e, profile)
            except Exception as error:
                return {"related": False, "error": str(error) or repr(error)}
        with ThreadPoolExecutor(WORKERS) as ex:
            for r, answer in zip(out, ex.map(related, events)):
                r["related"] = answer
                if answer["related"]:
                    r["reasons"].append(f"AI: {answer['reason']}")
    return {"events": out}


if __name__ == "__main__":
    server.run("stdio")
