"""Demo of the agents and their MCP tools: starts both MCP servers, the way web.py and Claude Code do, and calls every tool once.

    python demo.py

Costs nothing: the classification demo uses laya only, the threat check reuses the saved votes in results.json,
and the summary / "related?" agents use the chat model under [agents] in config.cfg (Qwen by default: start Ollama first;
without it the summary falls back to one made from the fields and the "related?" step says why it failed).
"""
import asyncio, json, sys
from pathlib import Path

from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).parent
DEMO = {"name": "Demo Bank (deleted at the end)", "sector": "Financials", "country": "France", "software": "SWIFT"}


def show(title, result):
    print(f"\n=== {title}")
    if result.is_error:
        print("  error:", result.content[0].text)
        return None
    data = json.loads(result.content[0].text)
    print("  " + json.dumps(data, ensure_ascii=False)[:600])
    return data


async def main():
    servers = [StdioServerParameters(command=sys.executable, args=[s], cwd=HERE) for s in ("mcp_server.py", "profile_agent.py")]
    async with Client(stdio_client(servers[0])) as classifier, Client(stdio_client(servers[1])) as agent:
        for name, c in [("sector-classifier", classifier), ("profile-agent", agent)]:
            print(f"MCP server {name}: tools", [t.name for t in (await c.list_tools()).tools])
        event = json.loads(next((HERE / "events").glob("*.json")).read_text(encoding="utf-8"))

        show("classify_event (laya only)", await classifier.call_tool("classify_event", {"event": event, "models": ["laya"]}))
        show("search_french_company: the SIREN of Banque de France", await agent.call_tool("search_french_company", {"query": "Banque de France"}))
        show("search_company_web: Siemens (Wikidata/Wikipedia)", await agent.call_tool("search_company_web", {"name": "Siemens"}))
        show("complete_profile: Hopital Foch, France", await agent.call_tool("complete_profile", {"name": "Hopital Foch", "country": "France"}))

        show("save_profile", await classifier.call_tool("save_profile", {"profile": DEMO}))
        show("list_profiles (names)", await classifier.call_tool("list_profiles", {}))
        show("summarize_profile (agents' chat model)", await agent.call_tool("summarize_profile", {"name": DEMO["name"]}))
        show("get_profile (now with its summary)", await classifier.call_tool("get_profile", {"name": DEMO["name"]}))
        show("is_related: this event vs the demo bank", await agent.call_tool("is_related", {"event": event, "name": DEMO["name"]}))
        checked = show("check_events: the saved events vs the demo bank",
                       await classifier.call_tool("check_events", {"events": [json.loads(p.read_text(encoding="utf-8")) for p in
                                                                             sorted((HERE / "events").glob("*.json"))][:10],
                                                                   "profile_name": DEMO["name"]}))
        if checked:
            print(f"  -> {sum(bool(e['reasons']) for e in checked['events'])} of {len(checked['events'])} events are a threat")
        show("delete_profile", await classifier.call_tool("delete_profile", {"name": DEMO["name"]}))


if __name__ == "__main__":
    asyncio.run(main())
