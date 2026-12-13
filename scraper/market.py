"""Market window: derived price metrics per universe company (daily).

Source: Yahoo Finance public chart endpoint (unofficial). Only derived numbers are
published (distance from 52-week high, 1- and 3-month moves), not a price feed.
"""
import json, os, time, urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def ysym(tsx):
    return tsx.replace(".UN", "-UN").replace(".B", "-B").replace(".A", "-A") + ".TO"


def chart(sym):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=1y&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) ecm-radar/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        res = json.loads(r.read())["chart"]["result"][0]
    ts = res["timestamp"]
    close = res["indicators"]["quote"][0]["close"]
    pts = [(t, c) for t, c in zip(ts, close) if c is not None]
    return pts, res.get("meta", {}).get("currency")


def main():
    uni = json.load(open(os.path.join(ROOT, "data", "universe.json")))["companies"]
    out, log = {}, []
    for co in uni:
        if not co.get("tsx"):
            continue
        sym = ysym(co["tsx"])[:-3] + ".V" if co.get("venture") else ysym(co["tsx"])
        try:
            pts, cur = chart(sym)
            if len(pts) < 60:
                raise ValueError("too few points")
            last_t, last = pts[-1]
            hi = max(c for _, c in pts)
            lo = min(c for _, c in pts)
            def back(days):
                cutoff = last_t - days * 86400
                past = [c for t, c in pts if t <= cutoff]
                return past[-1] if past else pts[0][1]
            off = (hi - last) / hi * 100
            r1, r3 = (last / back(30) - 1) * 100, (last / back(91) - 1) * 100
            window = "Open" if off <= 10 and r3 >= 0 else "Closed" if off > 25 or r3 < -15 else "Neutral"
            out[co["name"]] = {"symbol": sym, "currency": cur, "as_of": datetime.fromtimestamp(last_t, timezone.utc).strftime("%Y-%m-%d"),
                               "pct_off_52w_high": round(off, 1), "pct_above_52w_low": round((last / lo - 1) * 100, 1),
                               "ret_1m": round(r1, 1), "ret_3m": round(r3, 1), "window": window}
        except Exception as e:
            log.append(f"{co['name']} ({sym}): {e}")
        time.sleep(0.5)
    json.dump({"updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "source": "Yahoo Finance chart data (unofficial); derived metrics only",
               "rule": "Open: within 10% of 52w high and 3m return >= 0. Closed: >25% below high or 3m return < -15%. Else Neutral.",
               "companies": out, "log": log}, open(os.path.join(ROOT, "data", "market.json"), "w"), indent=1)
    print(len(out), "ok;", len(log), "failed"); print("\n".join(log))


if __name__ == "__main__":
    main()
