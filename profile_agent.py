"""Profile agent (MCP server "profile-agent"): completes company profiles, summarizes them, and judges whether
a threat event is related to a company. Free sources only, no keys:
  - France: the government's company search (recherche-entreprises.api.gouv.fr, the data behind annuaire-entreprises.data.gouv.fr)
  - any country: Wikidata and Wikipedia
The summary and the "related?" answer come from the chat model under [agents] in config.cfg (Qwen by default, free and local).
Run on its own: python profile_agent.py   (web.py starts it by itself)
"""
import re, time

import requests
from mcp.server.mcpserver import MCPServer

import pipeline
import profiles
from classify import SECTORS, ask
from pipeline import SetupError

server = MCPServer("profile-agent")
WEB = {"User-Agent": "bsp-threat-profile-agent/1.0 (student project)"}  # Wikipedia and Wikidata want a User-Agent

# French activity codes (NAF, by division = first 2 digits) -> GICS sector. 84 (public administration) and 97-99 have none.
NAF = {d: s for first, last, s in [
    (1, 3, "Consumer Staples"), (5, 6, "Energy"), (7, 8, "Materials"), (9, 9, "Energy"), (10, 12, "Consumer Staples"),
    (13, 15, "Consumer Discretionary"), (16, 17, "Materials"), (18, 18, "Industrials"), (19, 19, "Energy"), (20, 20, "Materials"),
    (21, 21, "Health Care"), (22, 24, "Materials"), (25, 25, "Industrials"), (26, 26, "Information Technology"),
    (27, 28, "Industrials"), (29, 29, "Consumer Discretionary"), (30, 30, "Industrials"), (31, 32, "Consumer Discretionary"),
    (33, 33, "Industrials"), (35, 37, "Utilities"), (38, 39, "Industrials"), (41, 43, "Industrials"), (45, 45, "Consumer Discretionary"),
    (46, 46, "Industrials"), (47, 47, "Consumer Discretionary"), (49, 53, "Industrials"), (55, 56, "Consumer Discretionary"),
    (58, 61, "Communication Services"), (62, 63, "Information Technology"), (64, 66, "Financials"), (68, 68, "Real Estate"),
    (69, 82, "Industrials"), (85, 85, "Consumer Discretionary"), (86, 88, "Health Care"), (90, 96, "Consumer Discretionary")]
    for d in range(first, last + 1)}
NAF_DETAIL = {"58.2": "Information Technology", "47.1": "Consumer Staples", "47.2": "Consumer Staples",  # software publishing,
              "32.5": "Health Care", "75": "Health Care", "79": "Consumer Discretionary"}  # food shops, medical, vets, travel
STAFF = {"00": "0", "01": "1 to 2", "02": "3 to 5", "03": "6 to 9", "11": "10 to 19", "12": "20 to 49", "21": "50 to 99",
         "22": "100 to 199", "31": "200 to 249", "32": "250 to 499", "41": "500 to 999", "42": "1,000 to 1,999",
         "51": "2,000 to 4,999", "52": "5,000 to 9,999", "53": "10,000 or more"}  # INSEE employee bands
# words that point to a sector, for industries found on Wikidata: the prompt's examples plus a few more
WORDS = {s: [w.strip() for w in ex.split(",")] for s, ex in re.findall(r"^- ([^:]+): (.*)$", pipeline.PROMPT, re.M)}
for s, extra in {"Financials": "bank, banking, finance, financial services, investment, credit", "Health Care": "health, medical, biotechnology",
                 "Information Technology": "computer, technology, electronics, cloud computing", "Utilities": "electric utility, power",
                 "Communication Services": "telecommunication, broadcasting, publishing, video game", "Real Estate": "real estate, property",
                 "Industrials": "engineering, industrial, machinery, transport, rail, defence, shipping", "Energy": "energy, oil and gas",
                 "Materials": "chemical, steel, metal", "Consumer Discretionary": "automotive, apparel, e-commerce, tourism"}.items():
    WORDS[s] += extra.split(", ")


def wikidata(**params):  # Wikidata's API; it allows only a few requests a second, so wait and retry when it says "too many"
    for wait in (0, 3, 10):
        time.sleep(wait)
        r = requests.get("https://www.wikidata.org/w/api.php", params=params | {"format": "json"}, headers=WEB, timeout=30)
        if r.status_code != 429:
            return r.json()
    raise RuntimeError("Wikidata is busy (too many requests). Wait a minute and try again")


def naf_to_gics(code):  # "64.11Z" -> "Financials" ("" if GICS has no sector for it)
    return NAF_DETAIL.get(code[:4]) or NAF_DETAIL.get(code[:2]) or NAF.get(int(code[:2]) if code[:2].isdigit() else -1, "")


def guess_sector(industries, description=""):  # Wikidata industries (+ description) -> the GICS sector whose words match most
    score = lambda s, text, weight: weight * sum(bool(re.search(rf"\b{re.escape(w.lower())}s?\b", text.lower())) for w in WORDS[s])
    best = max(SECTORS, key=lambda s: score(s, " ; ".join(industries), 2) + score(s, description, 1))
    return best if score(best, " ; ".join(industries), 2) + score(best, description, 1) else ""


@server.tool()
def search_french_company(query: str) -> dict:
    """Search the French company register (free government API) by company name or SIREN. Returns up to 5 companies
    with SIREN, activity code (NAF) and its GICS sector, size and address."""
    q = query.replace(" ", "") if query.replace(" ", "").isdigit() else query  # "572 104 891" -> "572104891"
    try:
        found = requests.get("https://recherche-entreprises.api.gouv.fr/search", params={"q": q, "per_page": 5}, timeout=30).json()
    except (requests.RequestException, ValueError) as e:
        raise RuntimeError(f"The French company search is not reachable ({e})")
    return {"companies": [{
        "name": c.get("nom_complet", ""), "siren": c.get("siren", ""), "naf": (c.get("siege") or {}).get("activite_principale") or "",
        "sector": naf_to_gics((c.get("siege") or {}).get("activite_principale") or ""), "employees": STAFF.get(c.get("tranche_effectif_salarie") or "", ""),
        "address": (c.get("siege") or {}).get("adresse", ""), "city": (c.get("siege") or {}).get("libelle_commune") or "",
        "active": c.get("etat_administratif") == "A"} for c in found.get("results", [])]}


@server.tool()
def search_company_web(name: str) -> dict:
    """Look a company up on Wikidata and Wikipedia (any country): country, industry, GICS sector guess, website,
    number of employees and a short description. Empty if nothing is found."""
    wd = wikidata
    try:
        hits = wd(action="wbsearchentities", search=name, language="en", type="item", limit=5)["search"]
        business = re.compile(r"company|bank|business|corporation|enterprise|manufacturer|group|institution|provider|operator|"
                              r"hospital|insurer|airline|retailer|conglomerate|organi[sz]ation|firm|utility", re.I)
        same_name = [h for h in hits if name.lower() in (h.get("label", "").lower(), h.get("match", {}).get("text", "").lower())]  # exact name
        # (in any language: "Banque de France" is the French name of "Bank of France") first, then the rest
        hit = next((h for h in same_name + hits if business.search(h.get("description", ""))), None)
        if not hit:
            return {}
        item = wd(action="wbgetentities", ids=hit["id"], props="claims|sitelinks", sitefilter="enwiki")["entities"][hit["id"]]
        values = lambda p: [c["mainsnak"].get("datavalue", {}).get("value") for c in item["claims"].get(p, [])]
        ids = [v["id"] for v in values("P452")[:5] + values("P17")[:1] if isinstance(v, dict) and "id" in v]  # industries, country
        labels = {i: e.get("labels", {}).get("en", {}).get("value", "") for i, e in
                  (wd(action="wbgetentities", ids="|".join(ids), props="labels", languages="en")["entities"].items() if ids else [])}
        industries = [labels.get(v["id"], "") for v in values("P452")[:5] if isinstance(v, dict) and "id" in v]
        country = next((labels.get(v["id"], "") for v in values("P17")[:1] if isinstance(v, dict) and "id" in v), "")
        employees = next((v["amount"].lstrip("+") for v in values("P1128")[:1] if isinstance(v, dict) and "amount" in v), "")
        article = item.get("sitelinks", {}).get("enwiki", {}).get("title", "")
        summary = requests.get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{article}", headers=WEB, timeout=30).json() if article else {}
    except (requests.RequestException, ValueError, KeyError) as e:
        raise RuntimeError(f"Wikidata / Wikipedia did not answer properly ({e})")
    description = summary.get("extract") or hit.get("description", "")
    return {"name": hit.get("label", name), "country": country, "industries": industries, "sector": guess_sector(industries, description),
            "website": next((v for v in values("P856")[:1] if isinstance(v, str)), ""), "employees": f"{int(employees):,}" if employees.isdigit() else employees,
            "description": description[:600], "source": f"https://www.wikidata.org/wiki/{hit['id']}"}


@server.tool()
def complete_profile(name: str, country: str = "", siren: str = "") -> dict:
    """Fill in a company profile from free sources: the French company register (French companies, or when a SIREN is given)
    and Wikidata/Wikipedia (any country). Returns the fields found, where they came from, and notes. Software is never guessed."""
    found, sources, notes = {}, [], []
    try:
        web = search_company_web(name)
    except RuntimeError as e:
        web = {}
        notes.append(str(e))
    french = siren or country.strip().lower() in ("france", "fr") or (not country and web.get("country") == "France")
    if french or (not country and not web):  # not known to be French: the register is only a guess, said in the notes
        try:
            companies = search_french_company(siren or name)["companies"]
        except RuntimeError as e:
            companies = []
            notes.append(str(e))
        fr = next((c for c in companies if c["active"]), companies[0] if companies else None)
        if fr:
            found |= {"siren": fr["siren"], "sector": fr["sector"], "employees": fr["employees"], "country": "France", "locations": fr["city"].title()}
            sources.append(f"French company register: {fr['name']} (SIREN {fr['siren']}, activity {fr['naf']})")
            if not french:
                notes.append(f"Only found in the French register ({fr['name']}). If the company is not French, this may be "
                             "the wrong company: give its country and look it up again")
            if not fr["sector"]:
                notes.append(f"Activity {fr['naf']} has no GICS sector (e.g. public administration): choose one by hand")
            if len(companies) > 1:
                notes.append("Other matches: " + "; ".join(f"{c['name']} ({c['siren']})" for c in companies[1:4]))
    if web:  # Wikidata fills what the register did not (and adds website and description)
        found = {k: v for k, v in {"country": web["country"], "sector": web["sector"], "employees": web["employees"]}.items() if v} | found
        found |= {k: v for k, v in {"website": web["website"], "description": web["description"]}.items() if v}
        sources.append(f"Wikidata/Wikipedia: {web['name']} ({web['source']}), industries: {', '.join(web['industries']) or 'none listed'}")
    if not found:
        notes.append(f"Nothing found for {name!r}: fill in the profile by hand")
    return {"profile": {"name": name} | found, "sources": sources, "notes": notes}


def template_summary(p):  # a short profile without a model: the fields in one sentence
    parts = [f"{p.get('name', '')}: {p.get('sector') or 'unknown sector'} company in {p.get('country') or 'an unknown country'}",
             f"locations: {p['locations']}" if p.get("locations") else "", f"{p['employees']} employees" if p.get("employees") else "",
             f"website {p['website']}" if p.get("website") else "", f"uses {p['software']}" if p.get("software") else "",
             p.get("description", "")[:200]]
    return "; ".join(x for x in parts if x)


@server.tool()
def summarize_profile(profile: dict | None = None, name: str = "", save: bool = True) -> dict:
    """Write a short summary (at most about 60 words) of a company profile with the agents' chat model, so prompts stay small
    for small models. Give the profile, or the name of a saved one. With save=true the summary is saved in the profile."""
    p = profile or profiles.get(name)
    if not p:
        raise ValueError(f"No saved company profile {name!r}")
    try:
        summary = ask("You summarize a company profile for a cyber threat-intelligence analyst in at most 60 words: what the company "
                      "does, its sector, country and locations, size, website and software. Only use facts from the profile. "
                      'Reply in JSON: {"summary": "..."}', template_summary(p) + "\n" + p.get("description", ""))["summary"]
        note = ""
    except (SetupError, RuntimeError, KeyError, AttributeError, ValueError) as e:  # no model available: the fields in one sentence
        summary, note = template_summary(p), f"No chat model answered ({e}), so this is a summary made from the fields"
    if save and profiles.get(p.get("name", "")):
        profiles.save(profiles.get(p["name"]) | {"summary": summary})
    return {"summary": summary, "note": note}


@server.tool()
def is_related(event: dict, profile: dict | None = None, name: str = "") -> dict:
    """Ask the agents' chat model whether a MISP threat event is related to a company (its profile summary is used,
    to keep the prompt small). Returns related (true/false) and a one-sentence reason."""
    p = profile or profiles.get(name)
    if not p:
        raise ValueError(f"No saved company profile {name!r}")
    answer = ask(f"You decide whether a cyber threat event is relevant to this company:\n{p.get('summary') or template_summary(p)}\n"
                 "It is relevant if the company, its sector, its countries or locations, or its software are targeted, or if a company "
                 'like it could realistically be a victim. Reply in JSON: {"related": true or false, "reason": "one short sentence"}',
                 pipeline.shrink(event))
    related = answer.get("related")
    return {"related": related is True or str(related).lower() in ("true", "yes"), "reason": str(answer.get("reason", ""))}


if __name__ == "__main__":
    server.run("stdio")
