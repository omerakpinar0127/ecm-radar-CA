"""Shared API budget guard.

Every script logs the cost of each Anthropic call to data/spend/<job>.json (one file per
job, so parallel workflows never conflict). Before a run, non-urgent jobs ask ok(job):
they skip when month-to-date spend is ahead of the monthly pace. Urgent jobs (the hourly
deal feed) keep running until the hard cap. The Console monthly limit is the final stop.

Prices are estimates (USD per million tokens); the Console Usage page is the truth.
"""
import glob, json, os
from datetime import datetime, timezone
import calendar as _cal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = os.path.join(ROOT, "data", "spend")
BUDGET = float(os.environ.get("ECM_BUDGET_USD", "18"))
HARD = float(os.environ.get("ECM_HARD_CAP_USD", "19.5"))
PRICES = {"haiku": (1.0, 5.0), "sonnet": (3.0, 15.0), "opus": (5.0, 25.0)}
SEARCH = 0.01  # per web search
URGENT = {"scrape", "syndicate"}


def _month():
    return datetime.now(timezone.utc).strftime("%Y-%m")


def cost(model, usage):
    pin, pout = next((v for k, v in PRICES.items() if k in (model or "")), PRICES["sonnet"])
    u = usage or {}
    tok_in = u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0) + 0.1 * u.get("cache_read_input_tokens", 0)
    searches = (u.get("server_tool_use") or {}).get("web_search_requests", 0)
    return tok_in / 1e6 * pin + u.get("output_tokens", 0) / 1e6 * pout + searches * SEARCH


def record(job, model, resp):
    """Call after every API response. Never raises."""
    try:
        os.makedirs(DIR, exist_ok=True)
        path = os.path.join(DIR, f"{job}.json")
        db = json.load(open(path)) if os.path.exists(path) else {}
        m = db.setdefault(_month(), {"usd": 0.0, "calls": 0, "in": 0, "out": 0, "searches": 0})
        u = resp.get("usage", {}) or {}
        m["usd"] = round(m["usd"] + cost(model, u), 4)
        m["calls"] += 1
        m["in"] += u.get("input_tokens", 0)
        m["out"] += u.get("output_tokens", 0)
        m["searches"] += (u.get("server_tool_use") or {}).get("web_search_requests", 0)
        json.dump(db, open(path, "w"), indent=1)
    except Exception as e:
        print("budget.record failed:", e)


def month_to_date():
    tot = 0.0
    for f in glob.glob(os.path.join(DIR, "*.json")):
        try:
            tot += json.load(open(f)).get(_month(), {}).get("usd", 0)
        except Exception:
            pass
    return tot


def ok(job):
    """True if this job may run now."""
    spent = month_to_date()
    if spent >= HARD:
        print(f"[budget] {job} skipped: month spend ${spent:.2f} >= hard cap ${HARD}")
        return False
    if job in URGENT:
        return True
    now = datetime.now(timezone.utc)
    pace = BUDGET * now.day / _cal.monthrange(now.year, now.month)[1] + 4  # $4 head-room early in the month
    if spent > min(pace, BUDGET):
        print(f"[budget] {job} skipped: ${spent:.2f} spent vs pace ${min(pace, BUDGET):.2f}")
        return False
    return True


def remaining():
    return max(0.0, BUDGET - month_to_date())
