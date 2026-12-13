"""Lending sweep (quarterly): who lends to whom.

For every universe company, a free Google News search for credit-facility / term-loan /
bridge-loan news in the last ~120 days. Only companies with a hit go to the model, which
reads the release (web search, max 1) and names the lenders and their roles. Output feeds
the Coverage graph as debt relationships, so ADJACENT (bank lends but has no equity role)
becomes meaningful. Public releases often name only the lead arranger / admin agent; we
never guess the rest of the syndicate.
Writes data/relationships_lending.json.
"""
import json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import budget

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = os.environ.get("ANTHROPIC_API_KEY")
MODEL = os.environ.get("ECM_LENDING_MODEL", "claude-haiku-5-5")
DAYS = int(os.environ.get("LENDING_DAYS", "120"))
MAX = int(os.environ.get("LENDING_MAX", "40"))
HIT = re.compile(r"credit facilit|credit agreement|term loan|bridge (loan|facilit)|revolv|syndicated loan|loan facilit|"
                 r"sustainability-linked loan|amend(s|ed)? .*facilit|extends? .*facilit", re.I)


def fetch(url, data=None, headers=None, timeout=40):
    for attempt in range(3):
        req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0 ecm-radar/1.0", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 2:
                raise
            time.sleep(45 * (attempt + 1))  # Google News rate limit: back off and retry


def news(name):
    q = urllib.parse.quote(f'"{name}" ("credit facility" OR "term loan" OR "bridge loan" OR "revolving") when:{DAYS}d')
    root = ET.fromstring(fetch(f"https://news.google.com/rss/search?q={q}&hl=en-CA&gl=CA&ceid=CA:en"))
    out = []
    for it in root.iter("item"):
        t = (it.findtext("title") or "").strip()
        try:
            d = parsedate_to_datetime(it.findtext("pubDate")).astimezone(timezone.utc).strftime("%Y-%m-%d")
        except Exception:
            d = ""
        if HIT.search(t):
            out.append({"title": t, "date": d})
    return out


PROMPT = """Company: {name} ({tsx}). Recent headlines about its bank credit:
{headlines}
Use web search (max 1) to read the company's own release or filing for the most important one.
For each credit facility / term loan / bridge loan where the lenders are NAMED, output ONE JSON object per line
(JSON Lines), nothing else:
{{"issuer": "{name}", "date": "YYYY-MM-DD", "event": one of ["Credit facility","Term loan","Bridge loan","Facility amendment"],
 "size": "as written", "source": "URL", "banks": [{{"bank": "short name (RBC, TD, BMO, CIBC, Scotiabank, National Bank, Desjardins, ATB, J.P. Morgan, BofA, Wells Fargo, ...)",
 "role": "Lead arranger" / "Administrative agent" / "Lender"}}]}}
Output nothing if no lender is named. Never guess bank names."""


def call(prompt):
    body = json.dumps({"model": MODEL, "max_tokens": 2000,
                       "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 1}],
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=240) as r:
        resp = json.loads(r.read())
    budget.record("lending", MODEL, resp)
    text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    out = []
    for line in text.replace("```json", "").replace("```", "").splitlines():
        line = line.strip().rstrip(",")
        if line.startswith("{"):
            try:
                o = json.loads(line)
                if o.get("banks"):
                    out.append(o)
            except Exception:
                pass
    return out


def main():
    if not KEY:
        sys.exit("ANTHROPIC_API_KEY required")
    if not budget.ok("lending"):
        return
    uni = [c for c in json.load(open(os.path.join(ROOT, "data", "universe.json")))["companies"] if c.get("tsx") or c.get("auto_added")]
    path = os.path.join(ROOT, "data", "relationships_lending.json")
    db = json.load(open(path)) if os.path.exists(path) else {"events": [], "seen": {}}
    only = set(filter(None, os.environ.get("ONLY", "").split(",")))
    queue, log = [], []
    for co in uni:
        if only and co["name"] not in only:
            continue
        try:
            hits = [h for h in news(co["name"]) if h["title"] not in set(db["seen"].get(co["name"], []))]
        except Exception as e:
            log.append(f"{co['name']}: news failed {e}"); continue
        if hits:
            queue.append((co, hits))
        time.sleep(1.5)
    for co, hits in queue[:MAX]:
        if not budget.ok("lending"):
            log.append("budget pace reached; stopping"); break
        db["seen"][co["name"]] = (db["seen"].get(co["name"], []) + [h["title"] for h in hits])[-100:]
        try:
            evs = call(PROMPT.format(name=co["name"], tsx=co.get("tsx") or "private",
                                     headlines="\n".join(f"- {h['date']} | {h['title']}" for h in hits[:8])))
            keys = {(e["issuer"], e.get("date"), e.get("event")) for e in db["events"]}
            new = [dict(e, method="lending", verified=False) for e in evs if (e.get("issuer"), e.get("date"), e.get("event")) not in keys]
            db["events"] += new
            log.append(f"{co['name']}: {len(new)} facilities with named lenders")
        except Exception as e:
            log.append(f"{co['name']}: FAIL {e} {getattr(e, 'read', lambda: b'')()[:150]!r}")
        json.dump(db, open(path, "w"), indent=1, ensure_ascii=False)
        time.sleep(1)
    log.append(f"{len(queue)} companies with credit news; read {min(len(queue), MAX)}")
    db["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    db["log"] = log
    json.dump(db, open(path, "w"), indent=1, ensure_ascii=False)
    print("\n".join(log))


if __name__ == "__main__":
    main()
