"""Auto-trigger engine.

Daily: for every company in data/universe.json, pull the last 14 days of news headlines
(Google News RSS), keep headlines that hint at an equity-capital need or supply, and ask
Claude (with web search to read the release) whether any is a real ECM trigger.
Writes data/prospects_auto.json; the site shows these as AUTO prospects (or as new
signals on an existing prospect) until a human verifies them.
"""
import json, os, re, sys, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = os.environ.get("ANTHROPIC_API_KEY")
MODEL = os.environ.get("ECM_TRIGGER_MODEL", "claude-sonnet-5-5")
DAYS = int(os.environ.get("TRIGGER_DAYS", "14"))
MAX_COMPANIES = int(os.environ.get("TRIGGER_MAX", "50"))
HINT = re.compile(r"acqui|merger|takeover|bridge|credit facilit|financing|offering|bought deal|private placement|"
                  r"\bIPO\b|initial public|spin|carve|strategic review|strategic alternatives|sale process|stake|"
                  r"secondary|lock-up|capex|capital (plan|budget|program)|guidance|leverage|debt|notes|"
                  r"results|quarter|dividend cut|expansion|project sanction|FID", re.I)
TYPES = ["Acquisition funding", "Sponsor sell-down", "Sponsor overhang", "Strategic holder sell-down", "Post-IPO supply",
         "Leverage above target", "Capex funding need", "Strategic review", "Spin-off / carve-out", "IPO filed",
         "IPO readiness", "Management statement", "Recently raised"]
PRODUCTS = ["IPO", "Primary follow-on", "Secondary", "Equity (acquisition funding)", "ATM program", "Convertible"]


def fetch(url, data=None, headers=None, timeout=40):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0 ecm-radar/1.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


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
Use web search (max 2) only to read the key release and confirm facts and amounts. Never invent numbers.

Headlines:
{headlines}

Output ONLY JSON Lines, one object per distinct trigger (or nothing if none):
{{"trigger_type": one of {types}, "headline": "the headline it rests on", "date": "YYYY-MM-DD",
 "trigger": "2 sentences, factual, with amounts you confirmed", "product": one of {products},
 "size_cad_m": [low, high] or null, "timing": "short", "angle": "1 sentence banker pitch angle",
 "source": "URL of the release or article you read", "confidence": "high|medium|low"}}"""


def judge(co, items):
    body = json.dumps({"model": MODEL, "max_tokens": 2500,
                       "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 2}],
                       "messages": [{"role": "user", "content": PROMPT.format(
                           name=co["name"], tsx=co.get("tsx") or "private", sector=co.get("sector", ""),
                           headlines="\n".join(f"- {i['date']} | {i['title']} ({i['publisher']})" for i in items[:15]),
                           types=json.dumps(TYPES), products=json.dumps(PRODUCTS))}]}).encode()
    raw = fetch("https://api.anthropic.com/v1/messages", data=body, timeout=300, headers={
        "x-api-key": KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    resp = json.loads(raw)
    text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    out = []
    for line in text.splitlines():
        line = line.strip().rstrip(",")
        if line.startswith("{"):
            try:
                o = json.loads(line)
                if o.get("trigger_type") in TYPES:
                    out.append(o)
            except Exception:
                pass
    return out, resp.get("usage", {})


def main():
    if not KEY:
        sys.exit("ANTHROPIC_API_KEY required")
    uni = json.load(open(os.path.join(ROOT, "data", "universe.json")))["companies"][:MAX_COMPANIES]
    path = os.path.join(ROOT, "data", "prospects_auto.json")
    db = json.load(open(path)) if os.path.exists(path) else {"prospects": [], "seen": {}}
    only = set(filter(None, os.environ.get("ONLY", "").split(",")))
    log, usage = [], {"input_tokens": 0, "output_tokens": 0, "calls": 0}
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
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
        db["seen"][co["name"]] = list(seen | {i["title"] for i in items})[-200:]
        if not fresh:
            continue
        try:
            trig, u = judge(co, fresh)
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
            else:
                db["prospects"].append({"name": co["name"], "tsx": co.get("tsx"), "sector": co.get("sector", ""),
                    "owner": "", "status": "Auto", "trigger_type": t["trigger_type"], "trigger": t.get("trigger", ""),
                    "product": t.get("product", "Primary follow-on"), "size_cad_m": t.get("size_cad_m"),
                    "timing": t.get("timing", ""), "angle": t.get("angle", ""), "confidence": t.get("confidence", ""),
                    "sources": [t["source"]] if t.get("source") else [], "evidence": [ev], "relationships": [],
                    "auto": True, "verified": False, "first_seen": today, "last_seen": today})
                log.append(f"NEW {co['name']}: {t['trigger_type']} ({t.get('confidence')})")
        time.sleep(1)
    db["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    db["last_run"] = {"log": log[-60:], "usage": usage}
    json.dump(db, open(path, "w"), indent=1, ensure_ascii=False)
    print("\n".join(log)); print(usage)


if __name__ == "__main__":
    main()
