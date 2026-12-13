"""Auto-trigger engine.

Daily: for every company in data/universe.json, pull the last 14 days of news headlines
(Google News RSS), keep headlines that hint at an equity-capital need or supply, and ask
Claude (with web search to read the release) whether any is a real ECM trigger.
Writes data/prospects_auto.json; the site shows these as AUTO prospects (or as new
signals on an existing prospect) until a human verifies them.
"""
import json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
import budget
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = os.environ.get("ANTHROPIC_API_KEY")
MODEL = os.environ.get("ECM_TRIGGER_MODEL", "claude-haiku-5-5")
DAYS = int(os.environ.get("TRIGGER_DAYS", "14"))
MAX_COMPANIES = int(os.environ.get("TRIGGER_MAX", "400"))
MAX_CALLS = int(os.environ.get("TRIGGER_CALLS", "22"))  # AI calls per run; strongest headlines first
STRONG = re.compile(r"acqui|merger|takeover|bridge|offering|bought deal|private placement|\bIPO\b|initial public|spin|carve|"
                    r"strategic review|strategic alternatives|sale process|stake|secondary|lock-up|project sanction|FID|dividend cut", re.I)
DEAL_TYPES = {"IPO", "Bought deal", "Follow-on", "Marketed offering", "Secondary", "Block trade", "Private placement", "ATM", "Convertible"}
HINT = re.compile(r"acqui|merger|takeover|bridge|credit facilit|financing|offering|bought deal|private placement|"
                  r"\bIPO\b|initial public|spin|carve|strategic review|strategic alternatives|sale process|stake|"
                  r"secondary|lock-up|capex|capital (plan|budget|program)|guidance|leverage|debt|notes|"
                  r"results|quarter|dividend cut|expansion|project sanction|FID", re.I)
TYPES = ["Acquisition funding", "Sponsor sell-down", "Sponsor overhang", "Strategic holder sell-down", "Post-IPO supply",
         "Leverage above target", "Capex funding need", "Strategic review", "Spin-off / carve-out", "IPO filed",
         "IPO readiness", "Management statement", "Recently raised"]
PRODUCTS = ["IPO", "Primary follow-on", "Secondary", "Equity (acquisition funding)", "ATM program", "Convertible"]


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
    q = urllib.parse.quote(f'"{name}" when:{DAYS}d')
    root = ET.fromstring(fetch(f"https://news.google.com/rss/search?q={q}&hl=en-CA&gl=CA&ceid=CA:en"))
    out = []
    for it in root.iter("item"):
        t = (it.findtext("title") or "").strip()
        src = it.find("source")
        pub = src.text if src is not None else ""
        if pub and t.endswith(" - " + pub):
            t = t[: -len(" - " + pub)]
        try:
            d = parsedate_to_datetime(it.findtext("pubDate")).astimezone(timezone.utc).strftime("%Y-%m-%d")
        except Exception:
            d = ""
        out.append({"title": t, "publisher": pub, "date": d, "link": (it.findtext("link") or "").strip()})
    return out


PROMPT = """You are an ECM origination analyst at a Canadian bank. Company: {name} ({tsx}), sector {sector}.
Below are recent news headlines about it. Decide whether any is a concrete ECM TRIGGER: an event that makes an
equity-type financing (IPO, follow-on, bought deal, secondary/block sale by a holder, ATM, convertible) more likely
in the next 12 months. Examples: an announced acquisition with cash consideration or a bridge loan; a sponsor or
strategic holder with a large stake selling or able to sell; leverage above the company's stated target; a large
capex / project sanction; a strategic review, spin-off or carve-out; IPO filing or IPO talk.
NOT triggers: routine results with nothing financing-related, dividends, buybacks, analyst ratings, price moves,
debt refinancing at normal leverage, an equity deal that already closed (call that "Recently raised").
Use web search (max 1) only to read the key release and confirm facts and amounts. Never invent numbers.
Stage rule: if an offering has ALREADY been launched, filed (preliminary prospectus / S-1) or announced with underwriters named,
banks are picked, so that offering is NOT a trigger, and the money it raises is NOT a separate "Capex funding need".
Instead output only the next opportunity it creates: "Post-IPO supply" or "Sponsor sell-down" timed to the lock-up end, or nothing.
Write plain text only: no markdown, no links inside text fields.

Headlines:
{headlines}

Output ONLY JSON Lines, one object per distinct trigger (or nothing if none):
{{"trigger_type": one of {types}, "headline": "the headline it rests on", "date": "YYYY-MM-DD",
 "trigger": "2 sentences, factual, with amounts you confirmed", "product": one of {products},
 "size_cad_m": [low, high] or null, "timing": "short", "angle": "1 sentence banker pitch angle",
 "source": "URL of the release or article you read", "confidence": "high|medium|low",
 "key_date": null or {{"date": "YYYY-MM-DD", "kind": one of ["M&A closing","Shareholder vote","Lock-up expiry","ATM expiry","Shelf expiry","Debt maturity"],
   "text": "max 15 words", "est": true if the source gives only a month/quarter (use mid-month) }}}}
Only give key_date for a date that comes BEFORE banks are picked (a closing, vote, lock-up end, program expiry or maturity) and that the source states. Never an offering launch or pricing date."""


MDLINK = re.compile(r"\s*\(?\[([^\]]+)\]\([^)]*\)\)?")


def clean(t):
    return MDLINK.sub(r" (\1)", t).strip() if isinstance(t, str) else t


def judge(co, items):
    body = json.dumps({"model": MODEL, "max_tokens": 2500,
                       "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 1}],
                       "messages": [{"role": "user", "content": PROMPT.format(
                           name=co["name"], tsx=co.get("tsx") or "private", sector=co.get("sector", ""),
                           headlines="\n".join(f"- {i['date']} | {i['title']} ({i['publisher']})" for i in items[:15]),
                           types=json.dumps(TYPES), products=json.dumps(PRODUCTS))}]}).encode()
    raw = fetch("https://api.anthropic.com/v1/messages", data=body, timeout=300, headers={
        "x-api-key": KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    resp = json.loads(raw)
    budget.record("triggers", MODEL, resp)
    text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    out = []
    for line in text.splitlines():
        line = line.strip().rstrip(",")
        if line.startswith("{"):
            try:
                o = json.loads(line)
                if o.get("trigger_type") in TYPES:
                    out.append({k: clean(v) for k, v in o.items()})
            except Exception:
                pass
    return out, resp.get("usage", {})


def grow(uni_doc):
    """Auto-grow: add issuers of C$50M+ equity deals seen on the Newswire that are not yet in the universe."""
    try:
        feed = json.load(open(os.path.join(ROOT, "data", "auto.json")))["items"]
    except Exception:
        return []
    have = {c["name"].lower() for c in uni_doc["companies"]}
    added = []
    for it in feed:
        n = (it.get("issuer") or "").strip()
        size = it.get("size_cad_m") or 0
        if n and n.lower() not in have and it.get("type") in DEAL_TYPES and isinstance(size, (int, float)) and size >= 50:
            uni_doc["companies"].append({"name": n, "tsx": None, "us_ticker": None, "sector": "", "tier": "auto",
                                         "auto_added": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                                         "why": f"{it.get('type')} C${size:.0f}M on {it.get('date')}"})
            have.add(n.lower()); added.append(n)
    return added


def main():
    if not KEY:
        sys.exit("ANTHROPIC_API_KEY required")
    if not budget.ok("triggers"):
        return
    upath = os.path.join(ROOT, "data", "universe.json")
    uni_doc = json.load(open(upath))
    grown = grow(uni_doc)
    if grown:
        json.dump(uni_doc, open(upath, "w"), indent=1, ensure_ascii=False)
    uni = uni_doc["companies"][:MAX_COMPANIES]
    path = os.path.join(ROOT, "data", "prospects_auto.json")
    db = json.load(open(path)) if os.path.exists(path) else {"prospects": [], "seen": {}}
    only = set(filter(None, os.environ.get("ONLY", "").split(",")))
    log, usage = [f"auto-grow added: {g}" for g in grown], {"input_tokens": 0, "output_tokens": 0, "calls": 0}
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    queue = []
    for co in uni:
        if only and co["name"] not in only:
            continue
        try:
            items = news(co["name"])
        except Exception as e:
            log.append(f"{co['name']}: news failed {e}")
            continue
        seen = set(db["seen"].get(co["name"], []))
        fresh = [i for i in items if i["title"] not in seen and HINT.search(i["title"])]
        if fresh:
            strong = sum(1 for i in fresh if STRONG.search(i["title"]))
            queue.append((strong, len(fresh), co, fresh, items))
        else:
            db["seen"][co["name"]] = list(seen | {i["title"] for i in items})[-200:]
        time.sleep(1.5)
    # strongest first; weak-only companies wait for a later run (their headlines stay unseen until judged)
    queue.sort(key=lambda q: (-q[0], -q[1]))
    for strong, nfresh, co, fresh, items in queue[:MAX_CALLS]:
        if not budget.ok("triggers"):
            log.append("budget pace reached; stopping"); break
        seen = set(db["seen"].get(co["name"], []))
        db["seen"][co["name"]] = list(seen | {i["title"] for i in items})[-200:]
        try:
            trig, u = judge(co, sorted(fresh, key=lambda i: not STRONG.search(i["title"])))
            usage["calls"] += 1
            usage["input_tokens"] += u.get("input_tokens", 0)
            usage["output_tokens"] += u.get("output_tokens", 0)
        except Exception as e:
            log.append(f"{co['name']}: judge failed {e} {getattr(e, 'read', lambda: b'')()[:200]!r}")
            continue
        for t in trig:
            existing = next((p for p in db["prospects"] if p["name"] == co["name"] and p["trigger_type"] == t["trigger_type"]), None)
            ev = {"date": t.get("date"), "text": t.get("headline"), "link": t.get("source")}
            if existing:
                if ev["text"] not in [e["text"] for e in existing["evidence"]]:
                    existing["evidence"].append(ev)
                    existing["last_seen"] = today
                    existing.update({k: t[k] for k in ("trigger", "product", "size_cad_m", "timing", "angle", "confidence") if t.get(k) is not None})
                if t.get("key_date"):
                    existing.setdefault("key_dates", [])
                    if t["key_date"] not in existing["key_dates"]:
                        existing["key_dates"].append(t["key_date"])
            else:
                db["prospects"].append({"name": co["name"], "tsx": co.get("tsx"), "sector": co.get("sector", ""),
                    "owner": "", "status": "Auto", "trigger_type": t["trigger_type"], "trigger": t.get("trigger", ""),
                    "product": t.get("product", "Primary follow-on"), "size_cad_m": t.get("size_cad_m"),
                    "timing": t.get("timing", ""), "angle": t.get("angle", ""), "confidence": t.get("confidence", ""),
                    "sources": [t["source"]] if t.get("source") else [], "evidence": [ev], "relationships": [],
                    "auto": True, "verified": False, "first_seen": today, "last_seen": today,
                    "key_dates": [t["key_date"]] if t.get("key_date") else []})
                log.append(f"NEW {co['name']}: {t['trigger_type']} ({t.get('confidence')})")
        time.sleep(1)
    log.append(f"queue {len(queue)} companies with fresh headlines; judged {usage['calls']}; deferred {max(0, len(queue) - MAX_CALLS)}")
    db["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    db["last_run"] = {"log": log[-80:], "usage": usage}
    json.dump(db, open(path, "w"), indent=1, ensure_ascii=False)
    print("\n".join(log)); print(usage)


if __name__ == "__main__":
    main()
