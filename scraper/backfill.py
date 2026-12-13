"""One-time (re-runnable) history backfill for TSX-only issuers.

For each universe company without SEC filings, Claude (web search) lists its equity
financings since Jan 2023 with the named underwriters. Writes data/relationships_backfill.json
in the same shape as relationships_live.json; the site merges both (marked auto / unverified).
"""
import json, os, re, sys, urllib.request
import budget
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = os.environ.get("ANTHROPIC_API_KEY")
MODEL = os.environ.get("ECM_BACKFILL_MODEL", "claude-haiku-5-5")
PROMPT = """List every public equity-type financing by {name} (TSX: {tsx}) announced between 2023-01-01 and today:
IPO, bought deal / marketed offering of common shares or units, secondary offering by a shareholder, at-the-market (ATM) program,
convertible debentures, preferred shares. Use web search (company news releases, Newswire.ca, GlobeNewswire, law-firm deal notes).
For each, give the underwriters exactly as the release names them, in order.
Output ONLY JSON Lines, one object per financing, nothing else:
{{"issuer": "{name}", "date": "YYYY-MM-DD (announcement)", "event": one of ["IPO","Equity offering","Secondary","ATM program","Convertible","Preferred"],
 "size": "as written", "source": "URL", "banks": [{{"bank": "short name (RBC, TD, BMO, CIBC, Scotiabank, National Bank, Desjardins, ATB, Peters & Co., Canaccord, Raymond James, Stifel, J.P. Morgan, ...)",
 "role": "Lead-left bookrunner" for the first-named lead / "Joint bookrunner" for other named leads or bookrunners / "Co-manager" for the rest / "Sales agent" for ATM agents}}]}}
Skip any financing where you cannot find the named banks. Never guess."""


def call(prompt):
    body = json.dumps({"model": MODEL, "max_tokens": 6000,
                       "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}],
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        resp = json.loads(r.read())
    budget.record("backfill", MODEL, resp)
    text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    out = []
    for line in text.replace("```json", "").replace("```", "").splitlines():
        line = line.strip().rstrip(",")
        if line.startswith("{"):
            try:
                o = json.loads(line)
                if o.get("banks") and (o.get("date") or "") >= "2023-01-01":
                    out.append(o)
            except Exception:
                pass
    return out


def main():
    if not KEY:
        sys.exit("ANTHROPIC_API_KEY required")
    if not budget.ok("backfill"):
        return
    uni = json.load(open(os.path.join(ROOT, "data", "universe.json")))["companies"]
    path = os.path.join(ROOT, "data", "relationships_backfill.json")
    db = json.load(open(path)) if os.path.exists(path) else {"events": [], "done": []}
    only = set(filter(None, os.environ.get("ONLY", "").split(",")))
    log, n = [], 0
    cap = int(os.environ.get("BACKFILL_MAX", "20"))  # companies per run; monthly drip keeps cost ~$1
    for co in uni:
        if n >= cap or not budget.ok("backfill"):
            break
        if co.get("us_ticker") or not co.get("tsx") or (only and co["name"] not in only) or (not only and co["name"] in db["done"]):
            continue
        n += 1
        try:
            evs = call(PROMPT.format(name=co["name"], tsx=co["tsx"]))
            keys = {(e["issuer"], e.get("date"), e.get("event")) for e in db["events"]}
            new = [dict(e, method="backfill", verified=False) for e in evs if (e["issuer"], e.get("date"), e.get("event")) not in keys]
            db["events"] += new
            if co["name"] not in db["done"]:
                db["done"].append(co["name"])
            log.append(f"{co['name']}: {len(new)} financings")
        except Exception as e:
            log.append(f"{co['name']}: FAIL {e} {getattr(e, 'read', lambda: b'')()[:150]!r}")
        json.dump(db, open(path, "w"), indent=1, ensure_ascii=False)
    db["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    db["log"] = log
    json.dump(db, open(path, "w"), indent=1, ensure_ascii=False)
    print("\n".join(log))


if __name__ == "__main__":
    main()
