# Threat event sector classifier

Takes MISP threat-intelligence events (JSON), lets several AI models classify each event into one GICS sector, votes, and says
which events are a threat to a company, using a saved company profile.

## How it fits together

```
 webpage (web.py)          Claude Code (.mcp.json)        demo.py / testing.py
        |                          |                              |
        +------------- MCP (Model Context Protocol) -------------+
        |                                                        |
 MCP server "sector-classifier" (mcp_server.py)     MCP server "profile-agent" (profile_agent.py)
   classify_event, classify_file                      search_french_company  (French register: SIREN, sector, size)
   check_events  (threat check, optional AI step) --> search_company_web     (Wikidata + Wikipedia, any country)
   list/get/save/delete_profile                       complete_profile       (fills a profile from both)
        |                                             summarize_profile      (short summary, for small models)
        |                                             is_related             (is this event related to the company?)
        v                                                        |
 classifier models (classify.py): claude, qwen, laya,           v
   chatgpt, runpod -> majority vote (vote.py)           chat model under [agents] (Qwen by default)
        |
 results.json (saved votes)        profiles.db (company profiles, SQLite: profiles.py)
```

- **Agents**: the classifier models each judge an event's sector; the vote decides. The profile agent completes and
  summarizes company profiles and judges whether an event is related to a company.
- **MCP**: every agent is reached through MCP tools, so the webpage, Claude Code and scripts all use the same interface.
  `python demo.py` starts both servers and calls every tool once (free: laya, saved votes, and Qwen for the agents).

## 1. Install (do this first)

You need **Python 3.11+**. Then, in this folder, run:

```
pip install -r requirements.txt
```

This installs every Python package the pipeline uses (laya, the MCP library, and the Claude and ChatGPT API libraries).

## 2. Set up the models you want

Choose the models in `config.cfg` (`models = ...`). Each model needs its own setup:

| Model | Cost | What you need |
|---|---|---|
| `qwen` | free | Install **Ollama** from https://ollama.com, then run `ollama pull qwen2.5:7b` (about 5 GB). Ollama must be running while you classify. |
| `laya`, `laya_choice` | free | Nothing more. On the first run laya downloads its model from Hugging Face, so you need internet once. |
| `claude` | paid | **Either** Claude Code installed and logged in with a paid Claude plan, **or** an Anthropic API key. |
| `chatgpt` | paid | An OpenAI API key. |

A completely free setup: `models = qwen, laya`

`laya_choice` is still supported but not in the defaults: in our test it answered Information Technology for most events (4/30 correct).

**API keys:** put them in `config.cfg` (`api_key =` under `[claude]` or `[chatgpt]`), or in the environment variables `ANTHROPIC_API_KEY` / `OPENAI_API_KEY`. Do not commit `config.cfg` with a key in it.

If a model is not set up, it shows as `FAILED` with a message saying what to install, and the vote uses the other models.

## 3. Run

**Webpage:** `python web.py`, then open http://localhost:8000. On the page you can:

- **Company profiles** (saved in `profiles.db`): pick one, make a new one, Save or Delete. **Look up company** fills the empty
  fields from the French company register (SIREN, sector, size, city) and Wikidata/Wikipedia (any country: country, sector,
  website, description). Software is never guessed: type it in if you know it. **Summarize** writes the short summary the
  AI check uses. Nothing is saved until you click Save.
- **Classify an event**: upload or paste one MISP event JSON.
- **Check events against the profile**: upload event files and/or give a MISP feed URL (e.g.
  https://www.circl.lu/doc/misp/feed-osint/). Threats are shown in red with the reason (same sector, or the event mentions
  the company, its country, locations or software). Tick **also ask the AI** to let the profile agent's chat model judge
  each event as well (slower; needs that model running, e.g. Ollama for Qwen).

**A whole folder of events:** put the JSON files in `events/` (or change `events_folder` in `config.cfg`), then:

```
python classify.py    # every model classifies every event -> results.json (already classified events are skipped)
python vote.py        # majority vote -> results.json
python table.py       # compare with manual_labels.csv -> table.html
```

**Testing on a whole feed with a RunPod GPU:** classifying a big OSINT feed on your own machine takes hours and uses Claude tokens. `testing.py` runs the same pipeline (same prompt, feed reading, profile check and results format) with the model on a RunPod pod running vLLM instead:

1. Start the pod and wait until its Logs show vLLM is ready. Expose vLLM's port as an HTTP port.
2. Put its address under `[runpod]` in `config.cfg`: `url = https://<POD_ID>-<PORT>.proxy.runpod.net/v1`
3. Run:

```
python testing.py https://www.circl.lu/doc/misp/feed-osint/        # every event in the feed
python testing.py https://www.circl.lu/doc/misp/feed-osint/ 200    # only the newest 200
python testing.py                                                   # the events folder
```

It prints each event's sector and whether it is a threat to the first company profile saved in `profiles.db`, then a summary. Results go to `test_results.json`, not `results.json`, so a test never overwrites the real votes. Ctrl+C stops it; running it again carries on where it stopped. The pod costs money while it runs, so stop it in RunPod when you are done.

**From Claude Code (MCP):** open Claude Code in this folder: `.mcp.json` registers both MCP servers, so you can ask it to
classify an event file, look up a company or check events against a profile.

**Any OpenAI-compatible server** (a RunPod pod with vLLM, LM Studio, Ollama's `/v1`) can be used through the `runpod` model:
set its address and model under `[runpod]`.

## Settings

All settings are in `config.cfg`: which models vote (the first one breaks ties), model names, the Ollama address, laya's
threshold, the events folder, the agents' chat model (`[agents]`) and the RunPod / OpenAI-compatible server (`[runpod]`).
