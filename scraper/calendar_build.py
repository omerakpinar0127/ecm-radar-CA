"""Calendar builder (no AI, runs hourly with the feed).

Rule: only dates that come BEFORE a mandate is decided. A finished deal never shows itself;
it creates its next window (lock-up end). Writes data/calendar_auto.json.

Sources
  1. Equity deals (Deals tab, auto-syndicate releases, TSX backfill) -> lock-up expiry.
     Lock-up length from the release if stated (reported), else typical terms (EST):
     IPO 180 days, holder secondary 60, issuer follow-on / bought deal 90.
  2. key_dates the trigger engine wrote on AUTO cards (closings, votes, program expiries).
  3. key_dates the earnings reader found in MD&As (ATM / shelf expiry, big maturities).
"""
import json, os, re
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
D = lambda *p: os.path.join(ROOT, "data", *p)
MIN_SIZE = 50  # C$M; smaller deals rarely have a holder worth a block
KEEP = {"Lock-up expiry", "ATM expiry", "Shelf expiry", "Debt maturity", "M&A closing", "Shareholder vote"}


def load(name, default):
    try:
        return json.load(open(D(name)))
    except Exception:
        return default


def norm(n):
    n = re.sub(r"\s*\(.*?\)", "", n or "")
    return re.sub(r",?\s+(Corporation|Corp\.?|Inc\.?|Ltd\.?|Limited|Holdings)$", "", n, flags=re.I).strip()


def size_of(x):
    if isinstance(x, (int, float)):
        return x
    m = re.search(r"([\d,.]+)\s*(billion|million|B|M)?", str(x or ""), re.I)
    if not m:
        return None
    v = float(m.group(1).replace(",", ""))
    u = (m.group(2) or "").lower()
    return v * 1000 if u in ("billion", "b") else v if u in ("million", "m") else v / 1e6 if v > 1e5 else v


def kind_of(t):
    t = (t or "").lower()
    if "ipo" in t:
        return "IPO", 180
    if "second" in t or "block" in t:
        return "Secondary", 60
    if "atm" in t or "convert" in t or "prefer" in t:
        return None, None
    return "Follow-on", 90


def main():
    today = date.today()
    out, seen = [], set()
    manual = load("calendar.json", {"events": []})["events"]

    def dup_manual(ev):
        try:
            d = date.fromisoformat(ev["date"])
            return any(norm(m["issuer"]).lower() == norm(ev["issuer"]).lower() and m["kind"] == ev["kind"]
                       and abs((date.fromisoformat(m["date"]) - d).days) <= 45 for m in manual)
        except Exception:
            return False

    def add(ev):
        if ev["kind"] not in KEEP:
            return
        try:
            d = date.fromisoformat(ev["date"])
        except Exception:
            return
        if d < today - timedelta(days=30) or d > today + timedelta(days=550):
            return
        if dup_manual(ev):
            return
        key = (norm(ev["issuer"]).lower(), ev["kind"], ev["date"][:7])
        if key in seen:
            return
        seen.add(key)
        out.append(ev)

    # 1. lock-ups from equity deals
    deals = []
    for d in load("deals.json", {"deals": []})["deals"]:
        deals.append({"issuer": d["issuer"], "date": d["date"], "type": d["type"], "size": d.get("size_cad_m"),
                      "lock": d.get("lockup_days"), "close": d.get("closing_date"), "source": d.get("source"), "from": "deal tape"})
    for name, tag in (("relationships_live.json", "newswire release"), ("relationships_backfill.json", "TSX backfill")):
        for e in load(name, {"events": []})["events"]:
            deals.append({"issuer": e.get("issuer"), "date": e.get("date"), "type": e.get("event", ""), "size": size_of(e.get("size")),
                          "lock": e.get("lockup_days"), "close": e.get("closing_date"), "source": e.get("source"), "from": tag,
                          "headline": e.get("headline", "")})
    FILING = re.compile(r"files|filing|amendment|S-1|F-1|preliminary|confidential|plans|considers|weighs", re.I)
    deals = [d for d in deals if d.get("date") and not FILING.search((d.get("headline") or "") + " " + (d.get("source") or ""))]
    # same deal seen twice (deal tape + backfill, often under the seller's name): keep the deal-tape copy
    tape = [d for d in deals if d["from"] == "deal tape"]
    deals = tape + [d for d in deals if d["from"] != "deal tape" and not any(
        abs((date.fromisoformat(d["date"]) - date.fromisoformat(t["date"])).days) <= 5 and kind_of(d["type"])[0] == kind_of(t["type"])[0] for t in tape)]
    # a newer equity deal resets the clock: keep only each issuer's latest one
    latest = {}
    for d in deals:
        if not kind_of(d["type"])[0]:
            continue
        k = norm(d["issuer"]).lower()
        if k not in latest or d["date"] > latest[k]["date"]:
            latest[k] = d
    deals = list(latest.values())
    for d in deals:
        k, default = kind_of(d["type"])
        if not k or not d["date"]:
            continue
        if k != "IPO" and (d["size"] is None or d["size"] < MIN_SIZE):
            continue
        try:
            start = date.fromisoformat(d["close"]) if d.get("close") else date.fromisoformat(d["date"]) + timedelta(days=7)
        except Exception:
            continue
        days = d["lock"] if isinstance(d["lock"], int) and 15 <= d["lock"] <= 400 else default
        who = "selling holder" if k == "Secondary" else "issuer and insiders" if k == "Follow-on" else "pre-IPO holders"
        add({"date": (start + timedelta(days=days)).isoformat(), "issuer": norm(d["issuer"]), "kind": "Lock-up expiry",
             "text": f"{days}-day lock-up on the {who} from the {d['date']} {k.lower()} ({d['from']}) ends; next raise or holder sale possible",
             "est": not d["lock"], "reported": bool(d["lock"]), "source": d.get("source") or "", "auto": True,
             "hot": k != "Follow-on"})  # issuer lock-up after its own raise is context, not a Hot catalyst

    # 2. engine key dates on AUTO cards
    for p in load("prospects_auto.json", {"prospects": []})["prospects"]:
        if p.get("rejected"):
            continue
        for kd in p.get("key_dates") or []:
            add({"date": kd.get("date", ""), "issuer": p["name"], "kind": kd.get("kind", ""), "text": kd.get("text", "") + " (trigger engine)",
                 "est": bool(kd.get("est", True)), "reported": not kd.get("est", True), "source": (p.get("sources") or [""])[0], "auto": True})

    # 3. earnings-reader key dates
    for name, card in load("earnings.json", {"companies": {}})["companies"].items():
        for kd in card.get("key_dates") or []:
            add({"date": kd.get("date", ""), "issuer": name, "kind": kd.get("kind", ""), "text": kd.get("text", "") + f" ({card.get('period', 'filing')})",
                 "est": bool(kd.get("est", False)), "reported": not kd.get("est", False), "source": card.get("source") or "", "auto": True})

    out.sort(key=lambda e: e["date"])
    json.dump({"updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
               "rule": "Pre-mandate dates only. Finished deals appear as their lock-up expiry, never as the deal itself.",
               "events": out}, open(D("calendar_auto.json"), "w"), indent=1, ensure_ascii=False)
    print(len(out), "auto calendar events")


if __name__ == "__main__":
    main()
