"""Earnings reader: a quarterly financing scorecard for every universe company.

SEC filers: newest quarterly/annual filing on EDGAR (6-K with MD&A, 40-F, 10-Q, 10-K); the
script pulls the documents, keeps the passages about leverage, capex, liquidity, maturities
and funding, and Claude turns them into a scorecard.
TSX-only / private: Claude uses web search to find the latest results release / MD&A.
A scorecard that shows a funding gap becomes a trigger (AUTO prospect or NEW SIGNAL).
Writes data/earnings.json and merges triggers into data/prospects_auto.json.

v2 (stages 1-3, see fundamentals.py): tables kept as rows, whole MD&A financing sections,
every extracted number must carry a verbatim quote that is checked against the source, and
leverage / coverage / liquidity / funding gap are computed in code from verified facts only.
"""
import html, json, os, re, sys, time, urllib.request
import budget
import fundamentals as F
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = os.environ.get("SEC_CONTACT")
KEY = os.environ.get("ANTHROPIC_API_KEY")
MODEL = os.environ.get("ECM_EARNINGS_MODEL", "claude-haiku-5-5")
WEB_MAX = int(os.environ.get("EARN_WEB_MAX", "25"))  # web reads per run (TSX-only names)
FORMS = {"6-K", "40-F", "10-Q", "10-K", "20-F"}
VERSION = 2
KW = re.compile(r"net debt|debt[- ]to[- ]|leverage|EBITDA|capital expenditure|capital program|capital plan|capex|"
                r"liquidity|maturit|credit facilit|financing plan|fund(ed|ing) (through|with|by)|equity|at-the-market|"
                r"\bATM\b|dividend reinvestment|DRIP|asset sale|divest|bridge|hybrid|rating", re.I)
_last = [0.0]


def get(url, sec=False, data=None, headers=None, timeout=60):
    if sec:
        w = 0.15 - (time.time() - _last[0])
        if w > 0:
            time.sleep(w)
        _last[0] = time.time()
    browser = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    h = {"User-Agent": UA if sec else browser, "Accept-Encoding": "identity", "Accept-Language": "en-CA,en;q=0.9", **(headers or {})}
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def text_of(b):
    return F.html_to_text(b)


def windows(text, limit=40000):
    return F.excerpt(text, limit)


SCHEMA = """Output ONLY one JSON object:
{"period": "e.g. Q3 2026", "filed": "YYYY-MM-DD", "source": "URL",
 "facts": [up to 16 of {"metric": one of [""" + ", ".join('"%s"' % k for k in F.METRICS) + """],
           "value": number exactly as printed (no unit words), "unit": "thousands|millions|billions|x",
           "currency": "CAD|USD|other or null for ratios", "period": "e.g. TTM Q3 2026, nine months 2026, FY2025, as at 2026-09-30, 2027 guidance",
           "period_months": 3|6|9|12 for flow figures (cash flow, capex, interest, dividends, EBITDA), null for balances and ratios,
           "quote": "the exact words or table row from the text that contain this number, copied character for character, max 40 words"}],
 "net_debt_to_ebitda": "as the company reports it, with its own definition, or null",
 "leverage_target": "the company's stated target or range, or null",
 "vs_target": "above|within|below|unknown",
 "capex_guidance": "current capital plan / guidance as written, or null",
 "capex_change": "change vs prior guidance as written, or null",
 "liquidity": "available liquidity as written, or null",
 "maturities_24m": "debt maturing in next ~24 months as written, or null",
 "funding_language": ["up to 3 short verbatim quotes about how they will fund the plan or about equity/ATM/DRIP/asset sales/financing alternatives"],
 "equity_tools": ["ATM", "DRIP", "Hybrid", ... only those explicitly mentioned as in place or planned],
 "key_dates": [up to 3 of {"date": "YYYY-MM-DD", "kind": "ATM expiry|Shelf expiry|Debt maturity|M&A closing", "text": "max 15 words", "est": true if only month/quarter given}] - only dates stated in the documents; debt maturities only if large (over ~10% of total debt or C$500M+),
 "assessment": "1-2 sentences: is there an equity funding gap or supply event in the next 12 months? Be conservative.",
 "trigger": null or {"trigger_type": one of ["Leverage above target","Capex funding need","Acquisition funding","Strategic review","Spin-off / carve-out","Sponsor overhang"],
   "product": one of ["Primary follow-on","ATM program","Equity (acquisition funding)","Secondary","Convertible"],
   "size_cad_m": [low, high] or null, "timing": "short", "angle": "1 sentence", "confidence": "high|medium|low"}}
Metric meanings: """ + "; ".join(f"{k} = {v}" for k, v in F.METRICS.items()) + """.
facts: only numbers printed in the text; never compute, convert or round; skip a metric you cannot quote. Look for every
metric (balance sheet, cash flow statement, MD&A liquidity and capital sections); prefer trailing-12-month or annual figures
when both are printed; record a quarter or year-to-date figure with its true period_months, never as a 12-month figure.
capex = TOTAL capital expenditures (growth + maintenance) EXCLUDING acquisitions; capex_next12 = guidance for the NEXT fiscal
year when given (e.g. 2027 guidance in a Q3 2026 report), else the current year's. Table rows are
separated by " ¶ " and cells by " | ": quote the row as it appears. Keep every other string under 30 words. Output the JSON object last, after any searching, with no markdown fences.
Only set "trigger" when the documents show a concrete gap (e.g. leverage above target, capex raised with funding not covered by cash flow and debt, explicit equity/ATM/DRIP plans). Never invent numbers; use null."""


def claude(prompt, search=False):
    body = {"model": MODEL, "max_tokens": 6000, "messages": [{"role": "user", "content": prompt}]}
    if search:
        body["tools"] = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 2}]
    raw = get("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(), timeout=300, headers={
        "x-api-key": KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    resp = json.loads(raw)
    budget.record("earnings", MODEL, resp)
    text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    text = text.replace("```json", "").replace("```", "")
    start = text.find('{"period"') if '{"period"' in text else text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError(f"no JSON (stop={resp.get('stop_reason')}): " + text[:150])
    return json.loads(text[start:end + 1])


DOC_RANK = [  # what to read first in a filing package: the MD&A and statements carry the leverage numbers
    (re.compile(r"management.s discussion and analysis", re.I), 3),
    (re.compile(r"consolidated (balance sheets?|statements? of financial position|statements? of cash flows)", re.I), 2),
    (re.compile(r"capital expenditure|net debt|liquidity", re.I), 1),
]
RESULTS = re.compile(r"three (and (six|nine) )?months ended|quarter ended|year ended|six months ended|nine months ended", re.I)


def doc_score(t):
    head = t[:90000]  # inline-XBRL 10-Qs start with tens of thousands of characters of hidden tags
    return max([w for rx, w in DOC_RANK if rx.search(head)] or [0])


def edgar_docs(cik):
    sub = json.loads(get(f"https://data.sec.gov/submissions/CIK{cik}.json", sec=True))
    r = sub["filings"]["recent"]
    fallback = None  # a results press release, used if no MD&A package is filed within a few days of it
    for i, form in enumerate(r["form"]):
        if form not in FORMS:
            continue
        adsh, date = r["accessionNumber"][i], r["filingDate"][i]
        if fallback and (datetime.fromisoformat(fallback[1]) - datetime.fromisoformat(date)).days > 5:
            return fallback  # never fall back to an older quarter's MD&A
        if (datetime.now() - datetime.fromisoformat(date)).days > 200:
            return fallback  # nothing current: better no card than an old one
        base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{adsh.replace('-', '')}/"
        try:
            idx = json.loads(get(base + "index.json", sec=True))
        except Exception:
            continue
        files = [f["name"] for f in idx["directory"]["item"] if f["name"].lower().endswith((".htm", ".html"))
                 and not re.search(r"index|R\d+\.htm", f["name"])]
        docs = []
        for fn in files[:10]:
            try:
                t = text_of(get(base + fn, sec=True, timeout=120))
            except Exception:
                continue
            sc = doc_score(t)
            if sc and RESULTS.search(t):
                docs.append((sc, len(t), base + fn, t))
        if not docs:
            continue  # e.g. a 6-K that is a press release about something else: try the next filing
        docs.sort(key=lambda d: (-d[0], -d[1]))  # MD&A first, then statements, then the release
        pkg = (form, date, docs[0][2], " ".join(d[3] for d in docs))
        if form == "6-K" and docs[0][0] < 2:
            fallback = fallback or pkg  # only a results release: look for the MD&A package filed alongside
            continue
        return pkg
    return fallback


def merge_trigger(name, co, card, today):
    path = os.path.join(ROOT, "data", "prospects_auto.json")
    db = json.load(open(path)) if os.path.exists(path) else {"prospects": [], "seen": {}}
    t = card["trigger"]
    ev = {"date": card.get("filed"), "text": f"{card.get('period','')} results / MD&A: {card.get('assessment','')}", "link": card.get("source")}
    ex = next((p for p in db["prospects"] if p["name"] == name and p["trigger_type"] == t["trigger_type"]), None)
    if ex:
        if ev["text"] not in [e["text"] for e in ex["evidence"]]:
            ex["evidence"].append(ev); ex["last_seen"] = today
    else:
        db["prospects"].append({"name": name, "tsx": co.get("tsx"), "sector": co.get("sector", ""), "owner": "", "status": "Auto",
            "trigger_type": t["trigger_type"], "trigger": card.get("assessment", ""), "product": t.get("product", "Primary follow-on"),
            "size_cad_m": t.get("size_cad_m"), "timing": t.get("timing", ""), "angle": t.get("angle", ""), "confidence": t.get("confidence", "low"),
            "sources": [card["source"]] if card.get("source") else [], "evidence": [ev], "relationships": [], "auto": True,
            "verified": False, "first_seen": today, "last_seen": today, "origin": "earnings"})
    json.dump(db, open(path, "w"), indent=1, ensure_ascii=False)


FETCH_ERR = {}


def find_doc(name, tsx):
    """Cheap search call: URLs of the latest MD&A (preferred) and results release, nothing else."""
    try:
        body = {"model": MODEL, "max_tokens": 800,
                "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 2}],
                "messages": [{"role": "user", "content":
                    f"Find the URLs of the most recent quarterly MD&A (management's discussion and analysis) and the most "
                    f"recent quarterly results news release of {name} (TSX: {tsx}). Prefer the company's own investor-relations "
                    f"site, SEDAR-mirrored PDFs on the company site, or a newswire (globenewswire, newswire.ca, businesswire). "
                    f'Output ONLY JSON: {{"mdna": "URL or null", "release": "URL or null", "period": "e.g. Q3 2026"}}'}]}
        raw = get("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(), timeout=180, headers={
            "x-api-key": KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        resp = json.loads(raw)
        budget.record("earnings", MODEL, resp)
        text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
        m = re.search(r"\{[^{}]*\}", text)
        j = json.loads(m.group(0)) if m else {}
        return [u for u in (j.get("mdna"), j.get("release")) if u and u.startswith("http")]
    except Exception:
        return []


def fetch_text(url):
    try:
        raw = get(url, sec="sec.gov" in url, timeout=60)
    except Exception as e:
        FETCH_ERR[url] = str(e)[:120]
        return None
    if raw[:4] == b"%PDF":
        try:
            import io
            from pypdf import PdfReader
            pages = PdfReader(io.BytesIO(raw)).pages[:60]
            return re.sub(r"\s+", " ", " ".join((p.extract_text() or "") for p in pages))
        except Exception:
            return None  # no PDF library / unreadable PDF: facts stay unverified
    return text_of(raw)


def score(card, source_text):
    """Stages 2-3: verify the quoted facts against the source, then compute metrics in code."""
    facts = card.pop("facts", None) or []
    if source_text:
        kept, dropped = F.verify(facts, source_text)
    else:
        kept, dropped = [], [{**f, "dropped": "source not readable"} for f in facts]
        if card.get("source") in FETCH_ERR:
            card["fetch_error"] = FETCH_ERR[card["source"]]
    card["facts"] = kept
    card["checks"] = {"extracted": len(facts), "verified": len(kept),
                      "dropped": {r: sum(d["dropped"] == r for d in dropped) for r in {d["dropped"] for d in dropped}}}
    m = F.compute(kept)
    card["metrics"] = m
    card["vs_target_llm"] = card.get("vs_target")
    if m.get("vs_target") != "unknown":
        card["vs_target"] = m["vs_target"]
    card["v"] = VERSION
    return card


def main():
    if not KEY:
        sys.exit("ANTHROPIC_API_KEY required")
    if not budget.ok("earnings"):
        return
    uni = json.load(open(os.path.join(ROOT, "data", "universe.json")))["companies"]
    path = os.path.join(ROOT, "data", "earnings.json")
    out = json.load(open(path)) if os.path.exists(path) else {"companies": {}}
    only = set(filter(None, os.environ.get("ONLY", "").split(",")))
    tick = {}
    if UA:
        tick = {v["ticker"].upper(): str(v["cik_str"]).zfill(10) for v in json.loads(get("https://www.sec.gov/files/company_tickers.json", sec=True)).values()}
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    log = []
    web_calls = 0
    for co in uni:
        name = co["name"]
        if only and name not in only:
            continue
        try:
            cik = tick.get((co.get("us_ticker") or "").upper())
            got = edgar_docs(cik) if cik and UA else None
            if got:
                form, date, url, text = got
                prev = out["companies"].get(name, {})
                if prev.get("filed") == date and prev.get("v") == VERSION and not only:
                    continue
                if not budget.ok("earnings"):
                    continue
                card = claude(f"Company: {name}. Excerpts from its {form} filed {date} ({url}):\n\n{windows(text)}\n\n{SCHEMA}")
                card.setdefault("source", url); card.setdefault("filed", date); card["method"] = "edgar"
                score(card, text)
            else:
                if co.get("private") and not co.get("tsx"):
                    continue
                prev = out["companies"].get(name, {})
                if not only and prev.get("v") == VERSION and prev.get("read") and (datetime.now(timezone.utc) - datetime.fromisoformat(prev["read"]).replace(tzinfo=timezone.utc)).days < 40:
                    continue  # results are quarterly; re-read ~every 40 days
                if web_calls >= WEB_MAX or not budget.ok("earnings"):
                    continue
                web_calls += 1
                # 1) Claude only finds the document; 2) we fetch it ourselves; 3) Claude reads OUR text, so
                # every quote can be checked against exactly what it saw. Falls back to search-and-read.
                found = find_doc(name, co.get("tsx"))
                text = None
                for u in found:
                    text = fetch_text(u)
                    if text and len(text) > 3000 and RESULTS.search(text):
                        url = u
                        break
                    text = None
                if text:
                    card = claude(f"Company: {name}. Text of its latest quarterly MD&A / results document ({url}):\n\n{windows(text)}\n\n{SCHEMA}")
                    card.setdefault("source", url); card["method"] = "web-fetched"
                    score(card, text)
                else:
                    card = claude(f"Find the most recent quarterly results release and MD&A of {name} (TSX: {co.get('tsx')}), "
                                  f"ideally on the company's investor-relations site or a newswire. Read the financing sections "
                                  f"(leverage, capital plan, liquidity, maturities, funding). Quote numbers exactly as the page prints them. Then:\n{SCHEMA}", search=True)
                    card["method"] = "web"
                    score(card, fetch_text(card["source"]) if card.get("source") else None)
            card["read"] = today
            out["companies"][name] = card
            t = card.get("trigger") or {}
            if t and (t.get("confidence") == "low" or re.search(r"\bno (clear )?(equity )?(funding )?gap\b", card.get("assessment", ""), re.I)):
                card["watchlist"] = True
                card["trigger"] = None
            if card.get("trigger"):
                merge_trigger(name, co, card, today)
                log.append(f"TRIGGER {name}: {card['trigger'].get('trigger_type')} ({card['trigger'].get('confidence')})")
            else:
                log.append(f"ok {name}: {card.get('period')} {card.get('vs_target')} facts {card['checks']['verified']}/{card['checks']['extracted']}")
        except Exception as e:
            log.append(f"FAIL {name}: {e} {getattr(e, 'read', lambda: b'')()[:200]!r}")
        json.dump(out, open(path, "w"), indent=1, ensure_ascii=False)
    out["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out["log"] = log
    json.dump(out, open(path, "w"), indent=1, ensure_ascii=False)
    import benchmarks
    benchmarks.run()  # hand-entered targets + sector peer medians, no API calls
    print("\n".join(log))


if __name__ == "__main__":
    main()
