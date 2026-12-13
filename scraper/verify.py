"""Second-check verifier.

Weekly: the stronger model re-reads the primary source behind each new AUTO card (max
VERIFY_MAX per run, newest first) and gives a verdict:
  supported   -> facts match the source; the card can show CONFIRMED
  partly      -> core event is real but a detail (size, timing, product) is off; note says what
  unsupported -> the source does not back the trigger; the card drops to the Watchlist
Writes the verdict into data/prospects_auto.json as p["check"].
"""
import json, os, re, sys, urllib.request
from datetime import datetime, timezone
import budget

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = os.environ.get("ANTHROPIC_API_KEY")
MODEL = os.environ.get("ECM_VERIFY_MODEL", "claude-sonnet-5-5")
MAX = int(os.environ.get("VERIFY_MAX", "8"))

PROMPT = """You are checking another analyst's work before it goes to a Canadian ECM banker. Be strict.
Company: {name} ({tsx}).
Claimed ECM trigger ({trigger_type}, product {product}, size C${size}M, timing {timing}):
"{trigger}"
Evidence headlines: {evidence}
Sources given: {sources}

Use web search (max 2) to find the primary source (company press release, newswire, filing or IR page) and check:
1. Did the underlying event happen as described (date, counterparty, amounts)?
2. Do the numbers in the claim appear in a source? Any number you cannot find counts against the claim.
3. Is it reasonable to call this an equity-financing trigger, or is it routine?
Output ONLY one JSON object, no markdown:
{{"verdict": "supported|partly|unsupported", "trigger_ok": true if this is a real equity-financing trigger, false if routine / already funded / speculative, "note": "max 30 words: what checks out and what does not",
 "source": "URL of the best primary source you found, or null", "fix": {{"size_cad_m": [low, high] or null, "timing": "..." or null}} or null}}"""


def call(prompt):
    body = json.dumps({"model": MODEL, "max_tokens": 1500,
                       "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 2}],
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=240) as r:
        resp = json.loads(r.read())
    budget.record("verify", MODEL, resp)
    text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    m = re.search(r"\{.*\}", text.replace("```json", "").replace("```", ""), re.S)
    if not m:
        raise ValueError("no JSON: " + text[:150])
    return json.loads(m.group(0))


def main():
    if not KEY:
        sys.exit("ANTHROPIC_API_KEY required")
    if not budget.ok("verify"):
        return
    path = os.path.join(ROOT, "data", "prospects_auto.json")
    db = json.load(open(path))
    todo = [p for p in db["prospects"] if p.get("auto") and not p.get("rejected") and not p.get("check")
            and p.get("trigger_type") != "Recently raised"]
    todo.sort(key=lambda p: p.get("last_seen") or p.get("first_seen") or "", reverse=True)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    log = []
    for p in todo[:MAX]:
        if not budget.ok("verify"):
            log.append("budget pace reached; stopping"); break
        size = "-".join(str(x) for x in p["size_cad_m"]) if p.get("size_cad_m") else "?"
        try:
            v = call(PROMPT.format(name=p["name"], tsx=p.get("tsx") or "private", trigger_type=p.get("trigger_type"),
                                   product=p.get("product"), size=size, timing=p.get("timing") or "?", trigger=p.get("trigger", ""),
                                   evidence="; ".join(f"{e.get('date')} {e.get('text')}" for e in (p.get("evidence") or [])[:5]),
                                   sources=", ".join((p.get("sources") or [])[:3]) or "none"))
            if v.get("verdict") not in ("supported", "partly", "unsupported"):
                raise ValueError(f"bad verdict {v.get('verdict')}")
            p["check"] = {"verdict": v["verdict"], "trigger_ok": v.get("trigger_ok"), "note": v.get("note", ""), "source": v.get("source"), "date": today, "model": MODEL}
            fix = v.get("fix") or {}
            if v["verdict"] == "partly":
                for k in ("size_cad_m", "timing"):
                    if fix.get(k):
                        p.setdefault("original", {})[k] = p.get(k)
                        p[k] = fix[k]
            if v.get("source") and v["verdict"] != "unsupported":
                p["sources"] = list(dict.fromkeys((p.get("sources") or []) + [v["source"]]))
            log.append(f"{p['name']} ({p['trigger_type']}): {v['verdict']} - {v.get('note', '')}")
        except Exception as e:
            log.append(f"{p['name']}: FAIL {e} {getattr(e, 'read', lambda: b'')()[:150]!r}")
        json.dump(db, open(path, "w"), indent=1, ensure_ascii=False)
    db["verify_run"] = {"date": today, "log": log, "pending": max(0, len(todo) - MAX)}
    json.dump(db, open(path, "w"), indent=1, ensure_ascii=False)
    print("\n".join(log))


if __name__ == "__main__":
    main()
