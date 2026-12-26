"""Strict intraday gate. Rules fixed in advance, to be judged only on NEW trades. Passing is NOT a sign of a sure trade: it is a paper-test rule."""
import json
import os

MIN_RVOL = 2.0          # volume so far today at least twice normal for this time of day
MAX_PER_DAY = 2         # equity and F&O lists together
FRESH_MIN = 20          # older signals have already moved


def why_not(r, now_local):
    """Empty string when the call passes."""
    want = "BULLISH" if r.get("direction") == "BUY" else "BEARISH"
    if r.get("nifty_dir") != want:
        return "Nifty is not " + want
    if (r.get("rvol") or 0) < MIN_RVOL:
        return "volume is not unusually high"
    age = (now_local - __import__("datetime").datetime.fromisoformat(r["signal_time"]).replace(tzinfo=None)).total_seconds() / 60
    return "" if age <= FRESH_MIN else "signal is too old to enter"


def apply(doc, data_dir, now_local):
    """Marks every call r["strict"]. The first decision for a signal is final, so the record cannot be improved afterwards."""
    path = os.path.join(data_dir, "strict.json")
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        state = {}
    except (OSError, ValueError):
        for r in doc.get("recs", []):
            r["strict"], r["strict_why"] = False, "strict record is damaged"
        return doc
    day = state.setdefault(now_local.date().isoformat(), {})
    for r in sorted(doc.get("recs", []), key=lambda x: -(x.get("rvol") or 0)):
        key = "%s|%s|%s|%s" % (r.get("symbol"), r.get("strategy_code"), r.get("direction"), r.get("signal_time"))
        if key not in day:
            why = why_not(r, now_local)
            if not why and sum(1 for v in day.values() if not v) >= MAX_PER_DAY:
                why = "the two calls for today are used"
            day[key] = why
        r["strict"], r["strict_why"] = not day[key], day[key]
    with open(path, "w", encoding="utf-8") as f:
        json.dump({k: state[k] for k in sorted(state)[-10:]}, f)
    return doc
