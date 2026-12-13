"""Auto-syndicate extraction.

For each new deal headline in data/auto.json (IPO, bought deal, marketed offering,
secondary) that hasn't been processed, ask Claude, with its server-side web search
tool, to find the issuer's press release and extract the underwriting syndicate.
Results are appended to data/relationships_live.json, which the site merges into the
relationship graph (marked auto / unverified).
"""
import json, os, re, sys, urllib.request
import budget
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = os.environ.get("ANTHROPIC_API_KEY")
MODEL = os.environ.get("ECM_SYNDICATE_MODEL", "claude-haiku-5-5")
DEAL_TYPES = {"IPO", "IPO filing", "Bought deal", "Marketed offering", "Secondary"}
MAX_PER_RUN = 8

PROMPT = """Find the official press release for this Canadian equity deal and extract its underwriting syndicate.
Headline: "{title}" ({publisher}, {date})

Search the web (company IR page, Newswire.ca, GlobeNewswire, Newsfile, SEDAR-sourced news) for the release text.
Then output ONLY one JSON object, no prose:
{{"issuer": "company name", "date": "YYYY-MM-DD of announcement", "event": one of ["IPO","Equity offering","Secondary","ATM program","Convertible","Preferred"],
 "size": "gross proceeds as written", "upsized": true/false, "source": "URL of the release you read",
 "closing_date": "YYYY-MM-DD expected or actual closing, or null",
 "lockup_days": number of days the issuer / selling holders are locked up after closing as the release states it, or null,
 "banks": [{{"bank": "short name e.g. RBC, TD, BMO, CIBC, Scotiabank, National Bank, Desjardins, ATB, Peters & Co., Canaccord, Raymond James, Stifel, Beacon, Cormark, Eight Capital, Haywood, Ventum, J.P. Morgan, Goldman Sachs, Morgan Stanley, BofA, Citi, Jefferies",
   "role": one of ["Lead-left bookrunner","Joint bookrunner","Co-manager","Underwriter","Sales agent"]}}]}}
Rules: list banks in the order the release names them. The first-named lead/bookrunner is "Lead-left bookrunner"; other named leads or bookrunners are "Joint bookrunner"; the rest of the syndicate is "Co-manager".
If the release names no banks or you cannot find it, return {{"issuer": "...", "banks": [], "source": null}}. Never guess bank names."""


def call(prompt):
    body = json.dumps({"model": MODEL, "max_tokens": 2000,
                       "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}],
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=240) as r:
        resp = json.loads(r.read())
    budget.record("syndicate", MODEL, resp)
    text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no JSON: " + text[:200])
    return json.loads(m.group(0))


def main():
    if not KEY:
        print("no API key; skipping"); return
    if not budget.ok("syndicate"):
        return
    auto = json.load(open(os.path.join(ROOT, "data", "auto.json")))
    path = os.path.join(ROOT, "data", "relationships_live.json")
    live = json.load(open(path)) if os.path.exists(path) else {"events": [], "processed": []}
    done = set(live["processed"])
    todo = [i for i in auto["items"] if i.get("method") == "llm" and i.get("type") in DEAL_TYPES and i["title"] not in done][:MAX_PER_RUN]
    errors = []
    for it in todo:
        try:
            ev = call(PROMPT.format(title=it["title"], publisher=it.get("publisher", ""), date=it["date"]))
            live["processed"].append(it["title"])
            if ev.get("banks"):
                key = (ev.get("issuer", "").lower(), ev.get("date"), ev.get("event"))
                if not any((e.get("issuer", "").lower(), e.get("date"), e.get("event")) == key for e in live["events"]):
                    ev.update({"headline": it["title"], "method": "auto", "verified": False,
                               "added": datetime.now(timezone.utc).strftime("%Y-%m-%d")})
                    live["events"].append(ev)
                    print("added", ev["issuer"], [b["bank"] for b in ev["banks"]])
        except Exception as e:
            detail = getattr(e, "read", lambda: b"")()[:300]
            errors.append(f"{it['title'][:80]}: {e} {detail!r}")
    live["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    live["errors"] = errors[-20:]
    json.dump(live, open(path, "w"), indent=1, ensure_ascii=False)
    print(f"processed {len(todo)}, errors {len(errors)}")


if __name__ == "__main__":
    main()
