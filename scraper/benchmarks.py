"""Re-apply targets and peer medians to data/earnings.json. No API calls; runs in a second.
Also called at the end of every earnings-reader run."""
import json, os
import fundamentals as F

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run():
    path = os.path.join(ROOT, "data", "earnings.json")
    out = json.load(open(path))
    uni = json.load(open(os.path.join(ROOT, "data", "universe.json")))["companies"]
    tpath = os.path.join(ROOT, "data", "targets.json")
    targets = (json.load(open(tpath)).get("companies") or {}) if os.path.exists(tpath) else {}
    targets = {k: v for k, v in targets.items() if v.get("source") and (v.get("high") is not None or v.get("low") is not None)}
    med = F.apply_benchmarks(out["companies"], uni, targets)
    out["peer_medians"] = {g: {"median_x": m, "n": n} for g, (m, n) in med.items()}
    json.dump(out, open(path, "w"), indent=1, ensure_ascii=False)
    return med


if __name__ == "__main__":
    print(run())
