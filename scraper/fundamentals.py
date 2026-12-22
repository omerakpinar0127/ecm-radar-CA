"""Stages 1-3 of the earnings reader: better input, verified facts, math in code.

Stage 1 (input)  : filing HTML -> text that keeps tables as rows and splits sentences without
                   breaking on decimal points; pulls whole financing sections of the MD&A.
Stage 2 (verify) : every number Claude extracts must come with a verbatim quote; the quote must
                   appear in the source text and contain the number, or the fact is dropped.
Stage 3 (math)   : leverage, coverage, liquidity runway and the funding gap are computed here,
                   in code, from verified facts only. Claude never does arithmetic.
"""
import html, re

# ---------------------------------------------------------------- stage 1: input
SECTIONS = re.compile(
    r"(liquidity and capital resources|capital resources|capital structure|financial position|"
    r"capital (expenditures|program|plan)|contractual obligations|credit facilities|debt (and|&) financing|"
    r"financing activities|outlook|sources and uses|leverage|credit ratings?)", re.I)
KW = re.compile(r"net debt|debt[- ]to[- ]|leverage|EBITDA|capital expenditure|capital program|capital plan|capex|"
                r"liquidity|maturit|credit facilit|undrawn|unutilized|financing plan|fund(ed|ing) (through|with|by)|"
                r"equity|at-the-market|\bATM\b|dividend reinvestment|DRIP|asset sale|divest|bridge|hybrid|rating|"
                r"covenant|interest expense|cash flow from operat|funds from operations|FFO", re.I)
# a sentence ends at . ! ? followed by space + capital/quote/bullet, never at a decimal point (3.2x, $32.2)
SENT = re.compile(r"(?<!\d)(?<![A-Z][a-z])(?<!\b[A-Z])[.!?](?=\s+[A-Z\"“(•–-])")


def html_to_text(raw):
    t = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else raw
    t = re.sub(r"(?is)<(script|style).*?</\1>", " ", t)
    t = re.sub(r"(?i)</t[dh]\s*>", " | ", t)          # cells -> pipes
    t = re.sub(r"(?i)</tr\s*>", " ¶ ", t)            # rows -> row breaks
    t = re.sub(r"(?i)<br\s*/?>|</p\s*>|</div\s*>|</h\d\s*>|</li\s*>", " ¶ ", t)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    t = html.unescape(t).replace("\xa0", " ")
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    t = re.sub(r"(\s*\|\s*)+", " | ", t)
    t = re.sub(r"(\s*¶\s*)+", " ¶ ", t)
    return t.strip()


def sentences(text):
    out, start = [], 0
    for m in SENT.finditer(text):
        out.append(text[start:m.end()].strip())
        start = m.end()
    out.append(text[start:].strip())
    return [s for s in out if s]


def sections(text, per=6000, limit=26000):
    """Whole chunks that start at a financing heading (MD&A sections are where the numbers live)."""
    out, used, last_end = [], 0, -1
    for m in SECTIONS.finditer(text):
        if m.start() < last_end:
            continue
        chunk = text[m.start(): m.start() + per]
        out.append(chunk)
        used += len(chunk)
        last_end = m.start() + per
        if used >= limit:
            break
    return out


def excerpt(text, limit=40000):
    """Section chunks first, then keyword sentences and table rows the sections missed."""
    parts = sections(text, limit=int(limit * 0.65))
    used = sum(map(len, parts))
    joined = " ".join(parts)
    rows = [r.strip() for r in text.split(" ¶ ")]
    for unit in rows + sentences(text):
        if used >= limit:
            break
        if len(unit) < 25 or len(unit) > 1200 or not KW.search(unit) or unit in joined:
            continue
        parts.append(unit)
        used += len(unit)
    return " … ".join(parts)[:limit]


# ---------------------------------------------------------------- stage 2: verify
METRICS = {  # metric -> what it is (sent to Claude; amounts are in the filing's own unit/currency)
    "total_debt": "total debt (long-term + current portion, excl. leases unless the company includes them)",
    "cash": "cash and cash equivalents",
    "net_debt_reported": "net debt as the company reports it",
    "ebitda_ttm": "EBITDA or adjusted EBITDA for the trailing 12 months (or the latest fiscal year)",
    "leverage_reported": "net debt / EBITDA ratio as the company reports it (x)",
    "leverage_target_low": "low end of the company's stated leverage target (x)",
    "leverage_target_high": "high end (or single value) of the stated leverage target (x)",
    "covenant_max_leverage": "maximum leverage allowed by credit facility covenants (x)",
    "interest_expense_ttm": "interest / finance expense, trailing 12 months or latest year",
    "cfo_ttm": "cash flow from operating activities, trailing 12 months or latest year",
    "ffo_ttm": "funds from operations, trailing 12 months or latest year",
    "dividends_ttm": "cash dividends / distributions paid to common holders, trailing 12 months or latest year",
    "capex_next12": "capital expenditure guidance for the next 12 months or the coming fiscal year (not a multi-year plan total)",
    "capex_ttm": "total capital expenditures (growth + maintenance, excluding acquisitions), trailing 12 months or latest year",
    "undrawn_facilities": "undrawn / available committed credit facilities",
    "maturities_24m": "debt maturing within roughly the next 24 months",
}
UNIT = {"thousands": 1e-3, "thousand": 1e-3, "millions": 1.0, "million": 1.0, "billions": 1e3, "billion": 1e3, "x": None}
_num = re.compile(r"\d[\d,]*\.?\d*")


def _norm(s):
    s = html.unescape(str(s or "")).replace("\xa0", " ").replace("¶", " ").replace("|", " ")
    s = s.replace("’", "'").replace("“", '"').replace("”", '"').replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


def _digits_variants(v):
    """Ways a value can be written in a filing: 1234.5 -> 1,234.5 / 1234.5 / 1,235 / 1.2 (billions)…"""
    out = set()
    try:
        f = float(v)
    except Exception:
        return out
    for d in (0, 1, 2):
        s = f"{f:.{d}f}"
        out.add(s)
        out.add(f"{f:,.{d}f}")
    if abs(f) >= 1000:
        for d in (1, 2):
            out.add(f"{f / 1000:.{d}f}")
    if abs(f) < 1:
        for d in (0, 1):
            out.add(f"{f * 1000:,.{d}f}")
    return {s.rstrip("0").rstrip(".") if "." in s else s for s in out} | out


def verify(facts, source_text):
    """Keep a fact only if its quote is in the source and the quote contains the number."""
    src = _norm(source_text)
    kept, dropped = [], []
    for f in facts or []:
        q = _norm(f.get("quote"))
        why = None
        if f.get("metric") not in METRICS:
            why = "unknown metric"
        elif len(q) < 12:
            why = "quote too short"
        elif q not in src:
            # tolerate ellipses Claude inserts: every 30+ char piece must be present
            pieces = [p.strip() for p in re.split(r"\.\.\.|…", q) if len(p.strip()) >= 20]
            if not pieces or not all(p in src for p in pieces):
                why = "quote not in source"
        if not why:
            nums = {n.rstrip("0").rstrip(".") if "." in n else n for n in _num.findall(q)}
            nums |= {n.replace(",", "") for n in nums}
            if not (_digits_variants(f.get("value")) & nums):
                why = "number not in quote"
        if why:
            dropped.append({**f, "dropped": why})
        else:
            kept.append({**f, "verified": True})
    return kept, dropped


# ---------------------------------------------------------------- stage 3: math
def _amt(f):
    """Amount in millions of the filing's currency; ratios returned as-is."""
    v = float(f["value"])
    mult = UNIT.get(str(f.get("unit") or "millions").lower(), 1.0)
    return v if mult is None else v * mult


FLOWS = {"ebitda_ttm", "interest_expense_ttm", "cfo_ttm", "ffo_ttm", "dividends_ttm", "capex_ttm"}


def _months(f):
    """Months a flow figure covers: Claude's period_months, else read from the period label."""
    pm = f.get("period_months")
    try:
        pm = int(pm)
    except Exception:
        pm = None
    if pm in (3, 6, 9, 12):
        return pm
    lab = str(f.get("period") or "").lower() + " " + str(f.get("quote") or "").lower()
    if re.search(r"\bttm\b|trailing|twelve months|last 12|fy\s?\d|fiscal|year ended|annual", lab):
        return 12
    for words, n in (("nine months", 9), ("six months", 6), ("three months", 3), ("ytd", None)):
        if words in lab:
            return n
    if re.search(r"\bq[1-4]\b|quarter", lab):
        return 3
    return None


def compute(facts):
    by = {}
    for f in facts:
        k = f["metric"]
        # prefer the 12-month figure when the same flow is quoted for several periods
        if k not in by or (k in FLOWS and _months(f) == 12 and _months(by[k]) != 12):
            by[k] = f
    annualized = []

    def g(k):
        if k not in by:
            return None
        v = _amt(by[k])
        if k in FLOWS:
            n = _months(by[k])
            if n is None:
                return None  # unknown period: unsafe to mix with annual numbers
            if n != 12:
                annualized.append(f"{k} ({n}m x {12 / n:g})")
                v = v * 12 / n
        return v
    cur = {by[k].get("currency") for k in by if str(by[k].get("unit")).lower() != "x" and by[k].get("currency")}
    m = {"currency": cur.pop() if len(cur) == 1 else ("mixed" if cur else None), "basis": {}}

    debt, cash, nd_rep, ebitda = g("total_debt"), g("cash"), g("net_debt_reported"), g("ebitda_ttm")
    net_debt = nd_rep if nd_rep is not None else (debt - cash if debt is not None and cash is not None else None)
    m["net_debt_m"] = round(net_debt, 1) if net_debt is not None else None
    m["basis"]["net_debt"] = "reported" if nd_rep is not None else ("debt - cash" if net_debt is not None else None)

    lev_c = round(net_debt / ebitda, 2) if net_debt is not None and ebitda and ebitda > 0 else None
    lev_r = g("leverage_reported")
    m["leverage_reported_x"] = lev_r
    m["leverage_computed_x"] = lev_c
    lev = lev_r if lev_r is not None else lev_c
    m["leverage_x"] = lev
    m["basis"]["leverage"] = "reported" if lev_r is not None else ("computed" if lev_c is not None else None)
    if lev_r is not None and lev_c is not None and lev_r > 0:
        m["leverage_gap_pct"] = round((lev_c - lev_r) / lev_r * 100)  # big gap = definitions differ; worth a look

    lo, hi = g("leverage_target_low"), g("leverage_target_high")
    if lev is not None and (lo is not None or hi is not None):
        hi = hi if hi is not None else lo
        lo = lo if lo is not None else 0.0
        m["vs_target"] = "above" if lev > hi + 0.05 else ("below" if lev < lo - 0.05 else "within")
        m["over_target_x"] = round(lev - hi, 2) if lev > hi else 0.0
    else:
        m["vs_target"] = "unknown"
    cov = g("covenant_max_leverage")
    if lev is not None and cov:
        m["covenant_headroom_x"] = round(cov - lev, 2)

    intr = g("interest_expense_ttm")
    m["interest_coverage_x"] = round(ebitda / intr, 1) if ebitda and intr and intr > 0 else None
    ffo = g("ffo_ttm")
    m["ffo_to_debt_pct"] = round(ffo / debt * 100, 1) if ffo is not None and debt else None

    und, mat = g("undrawn_facilities"), g("maturities_24m")
    liq = (cash or 0) + (und or 0) if (cash is not None or und is not None) else None
    m["liquidity_m"] = round(liq, 1) if liq is not None else None
    m["liquidity_to_maturities_x"] = round(liq / mat, 2) if liq is not None and mat else None

    cfo = g("cfo_ttm") if "cfo_ttm" in by else ffo
    # funding gap only on guidance or a full 12-month capex figure: annualizing a partial year of capex
    # (lumpy, and often mixed with acquisitions) gives nonsense gaps
    if "capex_next12" in by:
        capex = g("capex_next12")
    elif "capex_ttm" in by and _months(by["capex_ttm"]) == 12:
        capex = g("capex_ttm")
    else:
        capex = None
    if capex is not None and cfo and capex > 4 * cfo:
        m["warning"] = "capex is over 4x operating cash flow: it may include an acquisition; gap not computed"
        capex = None
    divs = g("dividends_ttm") or 0.0
    m["basis"]["capex"] = None if capex is None else ("guidance" if "capex_next12" in by else "trailing 12m")
    if cfo is not None and capex is not None:
        pre = capex + divs - cfo                     # cash short before any new financing
        m["funding_need_12m_m"] = round(pre, 1)
        if mat is not None:
            m["funding_need_incl_maturities_m"] = round(pre + mat / 2, 1)  # ~half the 24m maturities fall in 12m
        if liq is not None:
            m["gap_after_liquidity_m"] = round(pre + (mat / 2 if mat else 0) - liq, 1)
    m["facts_used"] = sorted(by)
    if annualized:
        m["annualized"] = sorted(set(annualized))
    return m


# ---------------------------------------------------------------- benchmarks (no API calls)
# When a company states no leverage target, compare it with (1) a hand-entered target from
# data/targets.json (company's own words in an annual MD&A / investor deck, with a source link),
# else (2) the median of its sector peers' verified leverage. Every card says which one it used.
PEER_MIN = 4          # peers with verified leverage needed before a median is shown
PEER_BAND = 0.3       # within +/-0.3x of the median = "in line"


def peer_group(sector):
    s = (sector or "").lower()
    if not s or s.startswith("financials"):
        return None   # banks / insurers / asset managers: debt/EBITDA is not meaningful
    if any(k in s for k in ("midstream", "gas storage", "propane")):
        return "Midstream"
    if s.startswith("utilities") or s.startswith("infrastructure") or s.startswith("nuclear"):
        return "Utilities & infrastructure"
    if s.startswith("energy"):
        return "Oil & gas, services & royalties"
    if s.startswith("real estate"):
        return "Real estate"
    if s.startswith("mining") or s.startswith("materials"):
        return "Mining & materials"
    return s.split("/")[0].strip().title()   # Industrials, Consumer, Technology, Communications, Healthcare


def _hand_target(m, t):
    kind = t.get("kind", "x")
    lo, hi = t.get("low"), t.get("high")
    if kind == "x":
        v = m.get("leverage_x")
        if v is None or hi is None:
            return False
        lo = lo if lo is not None else 0.0
        m["vs_target"] = "above" if v > hi + 0.05 else ("below" if v < lo - 0.05 else "within")
        m["over_target_x"] = round(v - hi, 2) if v > hi else 0.0
    elif kind == "pct_min":
        v = m.get("ffo_to_debt_pct")
        if v is None or lo is None:
            return False
        # weaker credit = lower FFO/debt; "above" keeps meaning "more levered than target"
        m["vs_target"] = "above" if v < lo - 0.2 else "within"
        m["target_shortfall_pct"] = round(lo - v, 1) if v < lo else 0.0
    elif kind == "abs_max":
        v = m.get("net_debt_m")
        if v is None or hi is None:
            return False
        m["vs_target"] = "above" if v > hi * 1.02 else "within"
        m["over_target_m"] = round(v - hi) if v > hi else 0
    else:
        return False
    m["target_basis"] = "company target (hand-entered)"
    m["target"] = {k: t.get(k) for k in ("kind", "low", "high", "metric", "source", "as_of")}
    return True


def apply_benchmarks(companies, universe, targets):
    """companies: earnings.json 'companies' dict (mutated). Returns {group: (median, n)}."""
    sector = {c["name"]: c.get("sector", "") for c in universe}
    groups = {}
    for name, card in companies.items():
        m = card.get("metrics") or {}
        g = peer_group(sector.get(name))
        if g and m.get("leverage_x") is not None:
            groups.setdefault(g, []).append(m["leverage_x"])
    medians = {}
    for g, vals in groups.items():
        v = sorted(vals)
        if len(v) >= PEER_MIN:
            mid = len(v) // 2
            medians[g] = (round(v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2, 2), len(v))

    for name, card in companies.items():
        m = card.get("metrics")
        if not m:
            continue
        lev = m.get("leverage_x")
        if m.get("target_basis") == "company target (hand-entered)":   # re-run: undo last pass
            m["vs_target"] = "unknown"
            for k in ("over_target_x", "target_shortfall_pct", "over_target_m", "target"):
                m.pop(k, None)
        # 1) target stated in the filing itself (set by compute) wins
        if m.get("vs_target") not in (None, "unknown"):
            m["target_basis"] = "company target (filing)"
        # 2) hand-entered target with a source. kind: "x" (multiple, low/high),
        #    "pct_min" (e.g. FFO/debt >= low %), "abs_max" (net debt <= high, C$ millions)
        elif name in targets and _hand_target(m, targets[name]):
            card["vs_target"] = m["vs_target"]
        else:
            m["target_basis"] = None
        # 3) peer comparison, always shown when available (context even when a target exists)
        g = peer_group(sector.get(name))
        if lev is not None and g in medians:
            med, n = medians[g]
            vs = "above" if lev > med + PEER_BAND else ("below" if lev < med - PEER_BAND else "in line")
            m["peers"] = {"group": g, "median_x": med, "n": n, "vs": vs}
            if not m.get("target_basis"):
                m["target_basis"] = "peers"
        else:
            m.pop("peers", None)
    return medians
