"""Prediction log: a dated, append-only record of every call the radar makes.

Each prospect card (trigger engine, earnings reader, curated list) becomes one log entry the
first day it appears. Entries are never edited after the fact except to resolve them:
  hit        -> an equity deal by that issuer launched AFTER the flag date (lead = days between)
  concurrent -> the deal came out the same day as the flag (not an early call)
  late       -> a deal by that issuer was already announced in the 45 days before the flag, so the
                card described a deal in market, not a prediction (kept for honesty, not scored).
                Holder-driven calls (sponsor / strategic sell-downs, post-IPO supply) are exempt: the
                last sale is the reason for the call, and only the NEXT sale counts as a hit.
  expired    -> 365 days passed with no deal
  open       -> still waiting
The file is committed to the public repo on every run, so git history is the timestamp proof:
anyone can check that a call was logged before the deal launched.

Not logged: triggers that are already public deals ("IPO filed", "Recently raised").
No API calls; runs in seconds.
"""
import json, os, re, subprocess, sys
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(DATA, "predictions.json")
REPO = "https://github.com/omerakpinar0127/ecm-radar-CA"
SKIP = {"IPO filed", "Recently raised"}
WINDOW_DAYS = 365
LATE_DAYS = 45
HOLDER = re.compile(r"sell-down|overhang|post-ipo supply|secondary|block", re.I)
FOLLOW_UP = re.compile(r"\bclos(e|es|ed|ing)\b|completes?|completion|over-allotment|why .* (rose|fell)|stock:", re.I)
SUFFIX = re.compile(r",?\s+(corporation|corp\.?|inc\.?|ltd\.?|limited|holdings|plc|group|trust|reit)$", re.I)


def norm(name):
    n = re.sub(r"\s*\(.*?\)", "", str(name or "")).strip()
    for _ in range(2):
        n = SUFFIX.sub("", n).strip()
    return re.sub(r"[^a-z0-9]+", " ", n.lower()).strip()


def ticker(t):
    t = str(t or "").upper()
    t = re.sub(r"^(TSXV|TSX|NYSE|NASDAQ|CSE)\s*:\s*", "", t)
    return t.split(",")[0].split("/")[0].strip()


def load(name, default=None):
    try:
        return json.load(open(os.path.join(DATA, name)))
    except Exception:
        return default


def prospects_from(db, origin):
    out = []
    for p in (db or {}).get("prospects", []):
        if p.get("rejected") or p.get("trigger_type") in SKIP:
            continue
        out.append({"company": p.get("name"), "ticker": p.get("tsx"), "trigger_type": p.get("trigger_type"),
                    "product": p.get("product"), "call": (p.get("trigger") or "")[:280],
                    "timing": p.get("timing"), "source": (p.get("sources") or [None])[0], "origin": origin})
    return out


def key(e):
    return norm(e["company"]) + "|" + (e.get("trigger_type") or "")


def current_calls():
    calls = prospects_from(load("prospects_auto.json"), "auto") + prospects_from(load("prospects.json"), "curated")
    seen, uniq = set(), []
    for c in calls:
        k = key(c)
        if k not in seen:
            seen.add(k)
            uniq.append(c)
    return uniq


def git_first_seen():
    """Earliest commit (date, sha) in which each call appeared, from the public history."""
    first = {}
    for f in ("data/prospects_auto.json", "data/prospects.json"):
        try:
            log = subprocess.run(["git", "log", "--reverse", "--format=%H %cI", "--", f], cwd=ROOT,
                                 capture_output=True, text=True, check=True).stdout.split("\n")
        except Exception:
            continue
        for line in filter(None, log):
            sha, iso = line.split(" ", 1)
            try:
                db = json.loads(subprocess.run(["git", "show", f"{sha}:{f}"], cwd=ROOT,
                                               capture_output=True, text=True, check=True).stdout)
            except Exception:
                continue
            d = datetime.fromisoformat(iso).astimezone(timezone.utc).date().isoformat()
            for c in prospects_from(db, ""):
                k = key(c)
                if k not in first or d < first[k][0]:
                    first[k] = (d, sha)
    return first


def deals():
    out = []
    for d in (load("deals.json", {}) or {}).get("deals", []):
        out.append({"date": d.get("date"), "issuer": d.get("issuer"), "ticker": d.get("ticker"),
                    "type": d.get("type"), "size_cad_m": d.get("size_cad_m"), "source": d.get("source"), "tape": "verified",
                    "title": d.get("notes") or ""})
    for d in (load("auto.json", {}) or {}).get("items", []):
        if d.get("issuer") and d.get("type") not in (None, "", "Other") and not FOLLOW_UP.search(d.get("title") or ""):
            out.append({"date": d.get("date"), "issuer": d.get("issuer"), "ticker": d.get("ticker"),
                        "type": d.get("type"), "size_cad_m": d.get("size_cad_m"), "source": d.get("link"), "tape": "newswire",
                        "title": d.get("title") or ""})
    return [d for d in out if d["date"]]


def same_issuer(entry, deal):
    a, b = norm(entry["company"]), norm(deal["issuer"])
    if a and b and (a == b or (len(a) > 4 and (a in b or b in a))):
        return True
    ta, tb = ticker(entry.get("ticker")), ticker(deal.get("ticker"))
    return bool(ta and tb and ta == tb)


def main():
    today = date.today().isoformat()
    log = load("predictions.json") or {"note": "", "entries": []}
    entries = log["entries"]
    by_key = {e["key"]: e for e in entries}
    seed = git_first_seen() if not entries else {}

    added = 0
    for c in current_calls():
        k = key(c)
        if k in by_key:
            by_key[k]["last_seen"] = today
            continue
        flagged, sha = seed.get(k, (today, None))
        e = {"id": len(entries) + 1, "key": k, **c, "flagged_on": flagged, "logged_commit": sha,
             "last_seen": today, "status": "open", "outcome": None, "lead_days": None,
             "expires": (date.fromisoformat(flagged) + timedelta(days=WINDOW_DAYS)).isoformat()}
        entries.append(e)
        by_key[k] = e
        added += 1

    D = deals()
    resolved = 0
    for e in entries:
        if e["status"] != "open":
            continue
        mine = [d for d in D if same_issuer(e, d)]
        cutoff = (date.fromisoformat(e["flagged_on"]) - timedelta(days=LATE_DAYS)).isoformat()
        before = sorted((d for d in mine if cutoff <= d["date"] < e["flagged_on"]), key=lambda d: d["date"])
        later = sorted((d for d in mine if d["date"] >= e["flagged_on"]),
                       key=lambda d: (d["date"], d["tape"] != "verified"))
        holder = bool(HOLDER.search(e.get("trigger_type") or ""))
        if before and not holder:
            d = before[0]
            e["status"] = "late"
            e["lead_days"] = (date.fromisoformat(d["date"]) - date.fromisoformat(e["flagged_on"])).days
            e["outcome"] = {k: d[k] for k in ("date", "issuer", "type", "size_cad_m", "source", "tape")}
            e["resolved_on"] = today
            resolved += 1
        elif later:
            d = later[0]
            lead = (date.fromisoformat(d["date"]) - date.fromisoformat(e["flagged_on"])).days
            e["status"] = "hit" if lead > 0 else "concurrent"
            e["lead_days"] = lead
            e["outcome"] = {k: d[k] for k in ("date", "issuer", "type", "size_cad_m", "source", "tape")}
            e["resolved_on"] = today
            resolved += 1
        elif today > e["expires"]:
            e["status"] = "expired"
            e["resolved_on"] = today
            resolved += 1

    hits = [e for e in entries if e["status"] == "hit"]
    leads = sorted(e["lead_days"] for e in hits)
    done = [e for e in entries if e["status"] in ("hit", "concurrent", "expired")]  # "late" is not scored
    log.update({
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "repo": REPO,
        "note": "Append-only. Each call is logged the first day the radar shows it; git history of this file is the timestamp proof. "
                "Entries seeded on the first run carry the commit where the call first appeared in the public repo. "
                "A hit needs an equity deal launch by the same issuer after the flag date (closing notices don't count); "
                "a card written while a deal was already in market is marked late and not scored; 365 days with no deal = expired.",
        "stats": {"logged": len(entries), "open": sum(e["status"] == "open" for e in entries), "hits": len(hits),
                  "concurrent": sum(e["status"] == "concurrent" for e in entries),
                  "expired": sum(e["status"] == "expired" for e in entries),
                  "late": sum(e["status"] == "late" for e in entries),
                  "median_lead_days": leads[len(leads) // 2] if leads else None,
                  "hit_rate_resolved": round(len(hits) / len(done), 3) if done else None},
        "entries": entries})
    json.dump(log, open(OUT, "w"), indent=1, ensure_ascii=False)
    print(f"logged +{added}, resolved {resolved}, total {len(entries)}, hits {len(hits)}")


if __name__ == "__main__":
    sys.exit(main())
