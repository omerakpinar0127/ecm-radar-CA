# v1.4
"""ECM Radar scraper.

Pulls Canadian equity-deal and IPO-signal headlines from Google News RSS
searches (which index the newswires: Newswire.ca, GlobeNewswire, Newsfile,
Business Wire) and saves new items to data/auto.json.

If ANTHROPIC_API_KEY is set, each new headline is classified by Claude into
structured fields (issuer, deal type, size, banks). Without a key it falls back
to keyword rules. Every item is labelled "auto-detected" until verified by hand.
"""
import json, os, re, sys, time, urllib.parse, urllib.request
import budget
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "auto.json")
MAX_ITEMS = 300
MODEL = os.environ.get("ECM_MODEL", "claude-haiku-5-5")

QUERIES = {
    "deal": [
        '"bought deal" common shares',
        '"bought deal" upsize',
        '"marketed offering" TSX',
        '"over-allotment option" TSX closing',
        '"secondary offering" TSX',
    ],
    "ipo": [
        '"initial public offering" "Toronto Stock Exchange"',
        '"preliminary prospectus" IPO TSX',
        'Canada IPO considering listing Toronto',
        'Canadian company "go public" IPO plans',
    ],
}

BANKS = ["RBC", "TD Securities", "BMO", "CIBC", "Scotiabank", "National Bank",
         "Canaccord", "Raymond James", "Stifel", "Desjardins", "Cormark", "Eight Capital",
         "Haywood", "Beacon", "ATB", "Peters & Co", "Goldman Sachs", "J.P. Morgan",
         "Morgan Stanley", "Jefferies", "Citigroup", "BofA", "Barclays", "Wells Fargo"]


def fetch(url, data=None, headers=None, timeout=30):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "ecm-radar/1.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def google_news(query, days=3):
    q = urllib.parse.quote(f"{query} when:{days}d")
    url = f"https://news.google.com/rss/search?q={q}&hl=en-CA&gl=CA&ceid=CA:en"
    root = ET.fromstring(fetch(url))
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        pub = it.find("source")
        if pub is not None and pub.text and title.endswith(" - " + pub.text):
            title = title[: -len(" - " + pub.text)].strip()
        link = (it.findtext("link") or "").strip()
        src = it.find("source")
        try:
            dt = parsedate_to_datetime(it.findtext("pubDate")).astimezone(timezone.utc)
        except Exception:
            dt = datetime.now(timezone.utc)
        yield {"title": title, "link": link, "publisher": src.text if src is not None else "",
               "date": dt.strftime("%Y-%m-%d")}


NOISE = re.compile(r"stock price, news, quote|interactive stock chart|issuer bid|stock options|dividend|"
                   r"wall street|sell-off|stocks to watch|weekly losses", re.I)


DIRECT_FEEDS = ["https://www.newswire.ca/rss/financial-services-latest-news/financial-services-latest-news-list.rss",
                "https://www.newswire.ca/rss/news-releases-list.rss"]
DEAL_WORDS = re.compile(r"bought deal|initial public offering|\bIPO\b|prospectus|secondary offering|marketed offering|"
                        r"over-allotment|underwrit|at-the-market|convertible debenture|preferred shares|flow-through", re.I)


def direct_feed(url):
    root = ET.fromstring(fetch(url))
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        desc = re.sub(r"<[^>]+>", " ", it.findtext("description") or "")
        if not DEAL_WORDS.search(title + " " + desc):
            continue
        try:
            dt = parsedate_to_datetime(it.findtext("pubDate")).astimezone(timezone.utc)
        except Exception:
            dt = datetime.now(timezone.utc)
        yield {"title": title, "link": (it.findtext("link") or "").strip(), "publisher": "Newswire.ca",
               "date": dt.strftime("%Y-%m-%d"), "kind": "ipo" if re.search(r"initial public|\bIPO\b", title, re.I) else "deal"}


def rules(item, kind):
    t = item["title"]
    low = t.lower()
    m = re.search(r"(?:C?\$|CDN\$|US\$)\s?([\d,.]+)\s?(million|billion|M|B)\b", t, re.I)
    size = None
    if m:
        v = float(m.group(1).replace(",", ""))
        size = v * 1000 if m.group(2).lower().startswith("b") else v
    if "bought deal" in low:
        dtype = "Bought deal"
    elif "initial public offering" in low or re.search(r"\bipo\b", low):
        dtype = "IPO" if any(w in low for w in ["closes", "prices", "completes", "files", "prospectus"]) else "IPO signal"
    elif "secondary" in low:
        dtype = "Secondary"
    else:
        dtype = "Equity offering" if kind == "deal" else "IPO signal"
    issuer = re.split(r"\s+(?:announces|closes|completes|files|prices|launches|upsizes|to|enters|reports|eyes|weighs|plans|considers)\b", t, 1, flags=re.I)[0]
    issuer = issuer.split(" - ")[0].strip()
    return {"issuer": issuer[:80], "type": dtype, "size_cad_m": size,
            "banks": [b for b in BANKS if b.lower() in low], "upsized": "upsize" in low,
            "relevant": True, "summary": ""}


def classify_llm(items, key):
    prompt = (
        "You label Canadian equity capital markets headlines. For each numbered headline return a JSON "
        "array of objects with keys: i (number), relevant (true only if it is a Canadian-listed or "
        "Canadian-headquartered company's equity offering, IPO, IPO filing, or a credible report/statement "
        "about a future IPO; false for funds/ETFs, debt-only, or non-Canadian companies), issuer, type "
        "(one of: IPO, IPO filing, IPO signal, Bought deal, Marketed offering, Secondary, Private placement, "
        "Other), size_cad_m (number or null), upsized (bool), banks (list of underwriters named, else []), "
        "summary (max 20 words, factual, only what the headline says, no double quotes inside). "
        "Output one JSON object per line (JSON Lines), nothing else.\n\n"
        + "\n".join(f"{n}. {it['title']} ({it['publisher']}, {it['date']})" for n, it in enumerate(items))
    )
    body = json.dumps({"model": MODEL, "max_tokens": 4000,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    raw = fetch("https://api.anthropic.com/v1/messages", data=body, timeout=120, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    resp = json.loads(raw)
    budget.record("scrape", MODEL, resp)
    text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    out = {}
    for line in text.splitlines():
        line = line.strip().rstrip(",")
        if not line.startswith("{"):
            continue
        try:
            o = json.loads(line)
            out[int(o["i"])] = o
        except Exception:
            continue
    if not out:
        raise ValueError(f"no parsable lines: {text[:300]}")
    return out


def main():
    existing = {"items": []}
    if os.path.exists(OUT):
        with open(OUT) as f:
            existing = json.load(f)
    seen = {i["title"].lower() for i in existing["items"]}

    new = []
    for kind, qs in QUERIES.items():
        for q in qs:
            try:
                for it in google_news(q):
                    key = it["title"].lower()
                    if key in seen or NOISE.search(it["title"]):
                        continue
                    seen.add(key)
                    it["kind"] = kind
                    new.append(it)
            except Exception as e:
                print(f"feed failed: {q}: {e}", file=sys.stderr)
            time.sleep(1)
    for url in DIRECT_FEEDS:
        try:
            for it in direct_feed(url):
                key = it["title"].lower()
                if key not in seen and not NOISE.search(it["title"]):
                    seen.add(key)
                    new.append(it)
        except Exception as e:
            print(f"direct feed failed: {url}: {e}", file=sys.stderr)
    print(f"{len(new)} new headlines")

    log = {"run": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "new": len(new), "errors": []}
    labels = {}
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if api_key and new:
        for start in range(0, len(new), 20):
            chunk = new[start:start + 20]
            try:
                got = classify_llm(chunk, api_key)
                labels.update({start + k: v for k, v in got.items()})
            except Exception as e:
                detail = getattr(e, "read", lambda: b"")()[:300]
                msg = f"LLM classify failed: {e} {detail!r}"
                print(msg, file=sys.stderr)
                log["errors"].append(msg)
    log["llm"] = bool(api_key)
    log["llm_labelled"] = len(labels)

    kept = []
    for n, it in enumerate(new):
        lab = labels.get(n) or rules(it, it["kind"])
        if not lab.get("relevant", True):
            continue
        kept.append({
            "date": it["date"], "title": it["title"], "link": it["link"], "publisher": it["publisher"],
            "issuer": lab.get("issuer") or "", "type": lab.get("type") or "",
            "size_cad_m": lab.get("size_cad_m"), "upsized": bool(lab.get("upsized")),
            "banks": lab.get("banks") or [], "summary": lab.get("summary") or "",
            "kind": it["kind"], "method": "llm" if n in labels else "rules", "verified": False,
        })

    items = sorted(kept + existing["items"], key=lambda x: x["date"], reverse=True)[:MAX_ITEMS]
    with open(OUT, "w") as f:
        json.dump({"updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "items": items},
                  f, indent=1, ensure_ascii=False)
    log["kept"] = len(kept)
    with open(os.path.join(ROOT, "data", "run_log.json"), "w") as f:
        json.dump(log, f, indent=1)
    print(f"kept {len(kept)}; total {len(items)}")


if __name__ == "__main__":
    main()
