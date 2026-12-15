""" run:
ollama serve
python web.py
Settings (models, model names, Ollama address, events folder): edit config.cfg
Company profiles are edited on the webpage and saved in the profiles.db database (profiles.py)
Other ways to use the same pipeline:
    python classify.py   (or name the models: python classify.py qwen claude)
    python vote.py
    python table.py
"""

import asyncio, html, json, re, sys, threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import requests
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

import pipeline

HERE = Path(__file__).parent
NEW = "+new"  # the profile picker's "+ new profile"
SECTORS = re.findall(r"^- ([^:]+):", pipeline.PROMPT, re.M)
FIELDS = {"name": "Company name", "siren": "SIREN (French registration number)", "sector": "Sector (GICS)", "country": "Country",
          "locations": "Locations (cities, other countries; comma separated)", "employees": "Number of employees", "website": "Website",
          "software": "Software used (optional, comma separated)", "description": "What the company does",
          "summary": "Short summary (used by the AI relevance check)"}
SERVERS = {"classifier": "mcp_server.py", "profile_agent": "profile_agent.py"}  # the MCP servers web.py starts and talks to
PAGE = """<!doctype html><meta charset="utf-8"><title>Sector classifier</title>{refresh}
<style>body{{font-family:sans-serif;margin:2em;max-width:900px}} textarea{{width:100%;height:12em}}
table{{border-collapse:collapse;margin-top:1em}} td,th{{border:1px solid #ccc;padding:4px 8px;text-align:left}}
.threat{{color:#c00;font-weight:bold}} .check{{color:#d46b00;font-weight:bold}}</style>
<h1>Sector classifier</h1>
{profile}
<h2>Classify an event</h2>
<form method="post" onsubmit="this.querySelector('button').textContent='Classifying...'">
<p><input type="file" accept=".json" onchange="this.files[0].text().then(t => this.form.event.value = t)"></p>
<textarea name="event" placeholder="...or paste a MISP event JSON here">{event}</textarea>
<p><button>Classify</button></p></form>{result}
<h2 id="check">Check events against the profile of {profile_name}</h2>
<form method="post" action="/check" onsubmit="this.querySelector('button').textContent='Starting...'">
<input type="hidden" name="profile" value="{profile_name}">
<p>Event files <input type="file" accept=".json" multiple onchange="Promise.all([...this.files].map(f => f.text().then(text => ({{name: f.name, text}}))))
  .then(files => this.form.files.value = JSON.stringify(files))"><input type="hidden" name="files"></p>
<p>and/or a MISP feed URL <input name="url" size="45" placeholder="https://www.circl.lu/doc/misp/feed-osint/">
only the newest <input name="newest" type="number" min="1" style="width:5em" placeholder="all"> events</p>
<p><label><input type="checkbox" name="ask_related" value="1"> also ask the AI ({agent_model}) whether each event is related to the company (slower)</label></p>
<p><button>Check</button></p></form>{check}"""

loop, clients, ready = asyncio.new_event_loop(), {}, {name: threading.Event() for name in SERVERS}
JOB = {"running": False, "done": 0, "total": 0, "status": "", "rows": [], "skipped": [], "error": "", "profile": "", "ask_related": False}  # the current check


async def connect(name, script):  # start one MCP server and keep the connection open
    try:
        async with Client(stdio_client(StdioServerParameters(command=sys.executable, args=[script], cwd=HERE))) as clients[name]:
            ready[name].set()
            await asyncio.Event().wait()
    except Exception:  # e.g. a mistake in config.cfg: the server prints why, above
        clients[name] = None
        print(f"The MCP server {script} could not start, see the message above. Fix it and restart web.py")
        ready[name].set()

async def connect_all():
    await asyncio.gather(*(connect(n, s) for n, s in SERVERS.items()))

threading.Thread(target=loop.run_until_complete, args=(connect_all(),), daemon=True).start()


def classify(event_text):
    try:
        event = json.loads(event_text)
    except ValueError as e:
        return f"<p>Not valid JSON: {html.escape(str(e))}</p>"
    r, error = call("classify_event", {"event": event})
    if error:
        return f"<p>Error: {html.escape(error)}</p>"
    rows =[*r["votes"].items(), *((m, f"FAILED: {e}") for m, e in r["errors"].items()), ("<b>vote</b>", f"<b>{r['vote'] or 'no model answered'}</b>"),
            *([("<b>agreement</b>", f"<b>{agree(r['agreement'])}</b>")] if r["agreement"] else [])]
    return f"<h2>{html.escape(r['title'])}</h2><table><tr><th>model</th><th>sector</th></tr>" + "".join(
        f"<tr><td>{m}</td><td>{s if m.startswith('<b>') else html.escape(s)}</td></tr>" for m, s in rows) + "</table>"


def agree(text):  # "check by hand" in orange so it stands out
    return f'<span class="check">{html.escape(text)}</span>' if "check by hand" in text else html.escape(text)


def call(tool, args, server="classifier"):  # call a tool on one of the MCP servers -> (result, error message)
    ready[server].wait()
    if clients.get(server) is None:
        return None, f"The MCP server {SERVERS[server]} could not start. See the message in the terminal where web.py runs."
    r = asyncio.run_coroutine_threadsafe(clients[server].call_tool(tool, args), loop).result()
    return (None, r.content[0].text) if r.is_error else (json.loads(r.content[0].text), None)


slim = pipeline.slim


def start_check(files_json, url, newest, profile, ask_related=False):  # uploaded files and/or a feed URL -> a background check
    events = []
    JOB.update(running=True, done=0, total=0, status="Starting", rows=[], skipped=[], error="", profile=profile, ask_related=ask_related)
    for f in json.loads(files_json or "[]"):
        try:
            events.append((f["name"], slim(json.loads(f["text"]))))
        except (ValueError, KeyError, TypeError):
            JOB["skipped"].append(f["name"])
    threading.Thread(target=run_check, args=(events, url.strip(), int(newest or 0)), daemon=True).start()


def run_check(events, url, newest):
    def download(uuid):
        try:
            return uuid, pipeline.feed_event(url, uuid)
        except (requests.RequestException, ValueError, KeyError):
            JOB["skipped"].append(uuid)
            return uuid, None

    def batches():  # 8 events at a time, so the page can show progress
        yield from (events[i:i + 8] for i in range(0, len(events), 8))
        for i in range(0, len(ids), 8):
            JOB["status"] = "Downloading and checking feed events"
            with ThreadPoolExecutor(8) as ex:
                yield [(u, e) for u, e in ex.map(download, ids[i:i + 8]) if e]

    try:
        ids = []
        if url:
            url = url.rstrip("/") + "/"
            JOB["status"] = f"Reading the feed's list of events ({url}manifest.json)"
            ids = pipeline.feed_ids(url, newest)  # newest first
        JOB["total"] = len(events) + len(ids)
        if not JOB["total"]:
            raise RuntimeError("Choose some MISP event files or enter a feed URL.")
        for batch in batches():
            check_batch(batch)
            JOB["done"] = len(JOB["rows"]) + len(JOB["skipped"])
    except Exception as e:
        JOB["error"] = str(e)
    JOB["running"] = False


def check_batch(batch):  # [(name, event)] -> JOB rows; one bad event cannot stop a long run
    if not batch:
        return
    try:
        r, error = call("check_events", {"events": [e for _, e in batch], "profile_name": JOB["profile"], "ask_related": JOB["ask_related"]})
    except Exception as e:
        r, error = None, str(e) or repr(e)
    if not error:
        JOB["rows"] += zip([n for n, _ in batch], r["events"])
        if ai_error := next((e["related"]["error"] for e in r["events"] if e.get("related", {}).get("error")), ""):
            JOB["error"] = f"The AI relevance check did not work for some events: {ai_error}"
    elif len(batch) > 1:  # try the events one by one, so only the bad one is skipped
        for one in batch:
            check_batch([one])
    else:
        JOB["skipped"].append(batch[0][0])
        JOB["error"] = f"Some events could not be checked (last error: {error})"


def check_html():
    if JOB["running"]:
        progress = f"<p><b>Checking... {JOB['done']} of {JOB['total'] or '?'} events done</b> ({html.escape(JOB['status'])}). This page refreshes by itself.</p>"
        progress += f"<p>{html.escape(JOB['error'])}</p>" if JOB["error"] else ""
    else:
        progress = f"<p>Error: {html.escape(JOB['error'])}</p>" if JOB["error"] else ""
    return progress + (threat_table(JOB["rows"], JOB["skipped"]) if JOB["rows"] else "")


def threat_table(named_events, skipped):  # [(file name or event id, result)] -> HTML table, threats first
    rows = sorted(named_events, key=lambda x: not x[1]["reasons"])
    threats = sum(bool(e["reasons"]) for _, e in rows)
    cell = lambda e: f'<span class="threat">THREAT</span>: {html.escape("; ".join(e["reasons"]))}' if e["reasons"] else "no"
    return (f"<p><b>{threats} of {len(rows)} events are a threat to {html.escape(JOB['profile'] or 'the company')}.</b>"
            + (f" Skipped {len(skipped)} (not MISP event JSON, could not be downloaded or could not be checked): "
               f"{html.escape(', '.join(skipped[:10]))}{' ...' if len(skipped) > 10 else ''}" if skipped else "") + "</p>"
            + "<table><tr><th>file / event id</th><th>date</th><th>event</th><th>sector (vote)</th><th>agreement</th><th>threat?</th></tr>"
            + "".join(f"<tr><td>{html.escape(n)}</td><td>{html.escape(e.get('date', ''))}</td><td>{html.escape(e['title'])}</td><td>{html.escape(e['vote'] or 'no model answered')}</td>"
                      f"<td>{agree(e['agreement'] or '')}</td><td>{cell(e)}</td></tr>"
                      for n, e in rows) + "</table>")


def profile_form(p, message=""):  # p = the profile shown ({} = a new one); the saved profiles come from the MCP server
    saved, error = call("list_profiles", {})
    if error:
        return f"<h2>Company profile</h2><p>Error: {html.escape(error)}</p>"
    names = [s["name"] for s in saved["profiles"]]
    picker = ('<form method="get" action="/#profile">Profile <select name="profile" onchange="this.form.submit()">'
              + "".join(f'<option{" selected" * (n == p.get("name"))}>{html.escape(n)}</option>' for n in names)
              + f'<option value="{NEW}"{" selected" * (p.get("name") not in names)}>+ new profile</option></select></form>')

    def field(k):
        if k in ("description", "summary"):
            return f'<textarea name="{k}" style="height:4em">{html.escape(p.get(k) or "")}</textarea>'
        if k == "sector":
            return '<select name="sector">' + "".join(
                f'<option{" selected" * (s == p.get("sector"))}>{s}</option>' for s in SECTORS) + "</select>"
        return f'<input name="{k}" value="{html.escape(p.get(k) or "")}" size="50">'

    return ('<h2 id="profile">Company profile</h2>' + picker + '<form method="post" action="/profile"><table>'
            + "".join(f"<tr><td>{label}</td><td>{field(k)}</td></tr>" for k, label in FIELDS.items())
            + f'</table><p><button name="action" value="save">Save profile</button> '
            + '<button name="action" value="lookup" title="French company register + Wikidata/Wikipedia; fills the empty fields">Look up company</button> '
            + '<button name="action" value="summarize" title="Writes the short summary with the agents\' model">Summarize</button> '
            + (f'<button name="action" value="delete" onclick="return confirm(\'Delete this profile?\')">Delete</button> ' if p else "")
            + f"{message}</p></form>")


def chosen_profile(name):  # the profile to show: by name, a new empty one, or the first saved one
    if name == NEW:
        return {}
    p, error = call("get_profile", {"name": name or ""})
    return p or {}


class Handler(BaseHTTPRequestHandler):
    def page(self, event="", result="", message="", profile_name="", profile=None):
        p = profile if profile is not None else chosen_profile(profile_name)  # profile = an unsaved one (after Look up / Summarize)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        refresh = '<meta http-equiv="refresh" content="5;url=/#check">' if JOB["running"] else ""
        self.wfile.write(PAGE.format(refresh=refresh, profile=profile_form(p, message), event=html.escape(event), result=result,
                                     check=check_html(), profile_name=html.escape(p.get("name", "")),
                                     agent_model=html.escape(pipeline.CONFIG["agents"].get("model", "qwen"))).encode())

    def redirect(self, to):  # after a POST, so refreshing the page does not send it again
        self.send_response(303)
        self.send_header("Location", to)
        self.end_headers()

    def do_GET(self):
        self.page(profile_name=parse_qs(urlparse(self.path).query).get("profile", [""])[0])

    def do_POST(self):
        form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        if self.path == "/profile":  # save or delete a profile in the database (through the MCP server)
            p = {k: form.get(k, [""])[0].strip() for k in FIELDS}
            action = form.get("action", ["save"])[0]
            if action == "delete":
                call("delete_profile", {"name": p["name"]})
                return self.redirect("/#profile")
            if action == "lookup":  # the profile agent fills in the empty fields; nothing is saved until Save
                if not p["name"]:
                    return self.page(message="Type a company name first (and its country if it is not French)", profile=p)
                found, error = call("complete_profile", {"name": p["name"], "country": p["country"], "siren": p["siren"]}, "profile_agent")
                if error:
                    return self.page(message=f"Look up failed: {html.escape(error)}", profile=p)
                p |= {k: v for k, v in found["profile"].items() if v and not p.get(k)}
                lines = [f"Found: {s}" for s in found["sources"]] + found["notes"] + ["Check the fields, then Save profile."]
                return self.page(message="<br>".join(html.escape(x) for x in lines), profile=p)
            if action == "summarize":  # the profile agent writes the short summary; nothing is saved until Save
                answer, error = call("summarize_profile", {"profile": p, "save": False}, "profile_agent")
                if error:
                    return self.page(message=f"Summary failed: {html.escape(error)}", profile=p)
                p["summary"] = answer["summary"]
                return self.page(message=html.escape(answer["note"] or "Summary written. Check it, then Save profile."), profile=p)
            saved, error = call("save_profile", {"profile": p})
            if error:
                return self.page(message=f"Not saved: {html.escape(error)}", profile_name=NEW)
            return self.redirect(f"/?profile={quote(saved['name'])}#profile")
        if self.path == "/check":
            if not JOB["running"]:
                start_check(form.get("files", [""])[0], form.get("url", [""])[0], form.get("newest", ["0"])[0],
                            form.get("profile", [""])[0], form.get("ask_related", [""])[0] == "1")
            return self.redirect("/#check")
        event = form.get("event", [""])[0]
        self.page(event, classify(event))


print("open http://localhost:8000")
HTTPServer(("localhost", 8000), Handler).serve_forever()
