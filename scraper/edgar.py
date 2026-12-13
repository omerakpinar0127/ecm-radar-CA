"""Relationship graph builder (EDGAR).

For each SEC-registered Canadian issuer in data/universe.json, run EDGAR full-text
search for financing documents (bought deals, underwriting agreements, ATM programs,
credit facilities) filed since 2023, pull the relevant passages, and have Claude
extract every bank and its role. Output: data/relationships.json.

Requires SEC_CONTACT ("Name email") per SEC fair-access policy, and ANTHROPIC_API_KEY.
"""
import html, json, os, re, sys, time, urllib.parse, urllib.request
import budget
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = os.environ.get("SEC_CONTACT")
KEY = os.environ.get("ANTHROPIC_API_KEY")
MODEL = os.environ.get("ECM_MODEL", "claude-haiku-5-5")
START = "2023-01-01"
QUERIES = ['"bought deal"', '"joint bookrunners"', '"underwriting agreement"', '"at-the-market"',
           '"administrative agent"', '"lead arrangers"', '"syndicate of underwriters"', '"equity distribution agreement"',
           '"prospectus supplement"', '"joint book-running managers"']
FORMS = "6-K,F-10,F-10/A,SUPPL,40-F,F-3,424B5,8-K,10-K"
MAX_DOCS = 30
BANK_HINT = re.compile(r"underwrit|bookrunner|agent|arranger|lender|dealer|advis|syndicate", re.I)

_last = [0.0]


def get(url, binary=False):
    wait = 0.15 - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    return data if binary else data.decode("utf-8", "replace")


def text_of(doc_html):
    t = re.sub(r"(?is)<(script|style).*?</\1>", " ", doc_html)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", html.unescape(t))


def passages(text, limit=3500):
    out, used = [], 0
    for m in re.finditer(r"[^.]{0,400}(?:underwrit|bookrunner|administrative agent|arranger|lenders|agents?\b|at-the-market)[^.]{0,500}\.", text, re.I):
        p = m.group(0).strip()
        if p in out:
            continue
        out.append(p)
        used += len(p)
        if used > limit:
            break
    return " ... ".join(out)


def llm(prompt):
    body = json.dumps({"model": MODEL, "max_tokens": 4000, "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        resp = json.loads(r.read())
    budget.record("edgar", MODEL, resp)
    return "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")


PROMPT = """You extract bank relationships for {name} from excerpts of its SEC filings.
Each excerpt starts with [n | filing date | form | url]. For every distinct financing event involving {name}
(equity offering, IPO, secondary sale, block, ATM program, convertible, preferred shares, debt/notes offering,
credit facility, M&A advisory), output ONE JSON object per line (JSON Lines), nothing else:
{{"n": excerpt number, "date": "YYYY-MM-DD" (filing date if the event date is unclear), "event": one of
["IPO","Equity offering","Secondary","ATM program","Convertible","Preferred","Debt offering","Credit facility","M&A advisory","Other"],
"size": "amount as written or null", "banks": [{{"bank": "short name e.g. RBC, TD, BMO, CIBC, Scotiabank, National Bank, Desjardins, J.P. Morgan, Goldman Sachs, Morgan Stanley, BofA, Citi, Wells Fargo, Barclays, Jefferies, Canaccord, Raymond James, Stifel",
"role": one of ["Lead-left bookrunner","Joint bookrunner","Co-manager","Underwriter","Sales agent","Administrative agent","Lead arranger","Lender","Financial advisor"]}}]}}
Only include banks explicitly named in the excerpt. Skip events where no bank is named. No double quotes inside values.

{excerpts}"""


def main():
    if not UA or not KEY:
        sys.exit("SEC_CONTACT and ANTHROPIC_API_KEY are required")
    if not budget.ok("edgar"):
        return
    uni = json.load(open(os.path.join(ROOT, "data", "universe.json")))["companies"]
    tick = {v["ticker"].upper(): str(v["cik_str"]).zfill(10) for v in json.loads(get("https://www.sec.gov/files/company_tickers.json")).values()}
    out_path = os.path.join(ROOT, "data", "relationships.json")
    out = json.load(open(out_path)) if os.path.exists(out_path) else {"companies": {}}
    only = set(filter(None, os.environ.get("ONLY", "").split(",")))
    log = []
    for co in uni:
        if not co.get("us_ticker") or (only and co["name"] not in only):
            continue
        cik = tick.get(co["us_ticker"].upper().replace(".", "-")) or tick.get(co["us_ticker"].upper())
        if not cik:
            log.append(f"{co['name']}: no CIK for {co['us_ticker']}")
            continue
        hits = {}
        for q in QUERIES:
            url = ("https://efts.sec.gov/LATEST/search-index?" + urllib.parse.urlencode(
                {"q": q, "ciks": cik, "dateRange": "custom", "startdt": START, "enddt": date.today().isoformat()},
                quote_via=urllib.parse.quote))
            try:
                res = json.loads(get(url))
            except Exception as e:
                log.append(f"{co['name']}: search failed {q}: {e}")
                continue
            tot = res.get("hits", {}).get("total", {})
            if not res.get("hits", {}).get("hits"):
                log.append(f"{co['name']}: 0 hits for {q}; total={tot}; url={url}; resp={json.dumps(res)[:200]}")
            for h in res.get("hits", {}).get("hits", []):
                if h.get("_source", {}).get("form", "") not in FORMS.split(","):
                    continue
                src = h.get("_source", {})
                hits[h["_id"]] = (src.get("file_date", ""), src.get("root_forms", [src.get("form", "")])[0] if src.get("root_forms") else src.get("form", ""), h["_id"])
        docs = sorted(hits.values(), reverse=True)[:MAX_DOCS]
        excerpts = []
        for n, (fdate, form, _id) in enumerate(docs):
            adsh, fname = _id.split(":", 1)
            url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{adsh.replace('-', '')}/{fname}"
            try:
                p = passages(text_of(get(url)))
            except Exception as e:
                log.append(f"{co['name']}: fetch failed {url}: {e}")
                continue
            if p and BANK_HINT.search(p):
                excerpts.append((n, fdate, form, url, p))
        events = []
        if excerpts:
            body = "\n\n".join(f"[{n} | {d} | {f} | {u}]\n{p}" for n, d, f, u, p in excerpts)
            try:
                txt = llm(PROMPT.format(name=co["name"], excerpts=body[:60000]))
            except Exception as e:
                log.append(f"{co['name']}: LLM failed: {e}")
                txt = ""
            urls = {n: u for n, d, f, u, p in excerpts}
            for line in txt.splitlines():
                line = line.strip().rstrip(",")
                if not line.startswith("{"):
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                if ev.get("banks") and (ev.get("date") or "9999") >= START:
                    ev["source"] = urls.get(ev.get("n"), "")
                    ev.pop("n", None)
                    events.append(ev)
        prev = out["companies"].get(co["name"], {}).get("events", [])
        k = lambda e: (e.get("date"), e.get("event"), tuple(sorted(b.get("bank", "") for b in e.get("banks", []))))
        seen_k = {k(e) for e in events}
        events += [e for e in prev if (e.get("date") or "9999") >= START and k(e) not in seen_k]
        out["companies"][co["name"]] = {"tsx": co["tsx"], "us_ticker": co["us_ticker"], "cik": cik,
                                        "docs_scanned": len(docs), "events": events,
                                        "built": date.today().isoformat(), "method": "edgar+llm"}
        print(f"{co['name']}: {len(docs)} docs, {len(excerpts)} with bank text, {len(events)} events")
    out["updated"] = date.today().isoformat()
    with open(out_path, "w") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    with open(os.path.join(ROOT, "data", "edgar_log.json"), "w") as f:
        json.dump({"run": date.today().isoformat(), "log": log}, f, indent=1)


if __name__ == "__main__":
    main()
