"""Check an intraday call against what the price actually did. Replays real 5-minute candles under the same conservative rules the journal uses:
the entry fills only if price trades through the trigger after the signal candle closes (a gap through it fills at the open); if a candle touches
both the stop and the target the STOP counts; a gap through the stop fills at the open; anything still open is closed at the flat-by time."""
import datetime
import os
import sys
from typing import Dict, List, Tuple

IST = datetime.timedelta(hours=5, minutes=30)


def evaluate(rows: List[Tuple[datetime.datetime, float, float, float, float]], side: str, trigger: float, stop: float, target: float,
             signal_start: datetime.datetime, flat_by: datetime.time = datetime.time(15, 10)) -> Dict:
    """rows: (candle start in IST, open, high, low, close), oldest first. signal_start: start of the candle that produced the signal (it closes 5 minutes later)."""
    d = 1 if side == "BUY" else -1
    live = [r for r in rows if r[0] >= signal_start + datetime.timedelta(minutes=5)]
    if not live:
        return {"status": "NO_DATA", "note": "no candles after the signal"}
    state, entry, entry_at = "PENDING", None, None
    day_hi, day_lo = max(r[2] for r in live), min(r[3] for r in live)
    for t, o, h, l, c in live:
        flat = t.time() >= flat_by
        if state == "PENDING":
            hit = (h >= trigger) if d == 1 else (l <= trigger)
            if flat and not hit:
                break
            if not hit:
                continue
            entry = max(trigger, o) if d == 1 else min(trigger, o)
            entry_at, state = t, "OPEN"
            if (d == 1 and entry - stop <= 0) or (d == -1 and stop - entry <= 0):
                return {"status": "NO_ENTRY", "note": "the price gapped through the stop before the entry could fill", "entry": entry, "high": day_hi, "low": day_lo}
            if (d == 1 and l <= stop) or (d == -1 and h >= stop):                  # stop wins a same-candle tie
                return _done("STOP", stop, entry, entry_at, t, d, stop, day_hi, day_lo)
            if (d == 1 and h >= target) or (d == -1 and l <= target):
                return _done("TARGET", target, entry, entry_at, t, d, stop, day_hi, day_lo)
            continue
        if (d == 1 and l <= stop) or (d == -1 and h >= stop):
            gap = min(stop, o) if d == 1 else max(stop, o)
            return _done("STOP", gap, entry, entry_at, t, d, stop, day_hi, day_lo)
        if (d == 1 and h >= target) or (d == -1 and l <= target):
            gap = max(target, o) if d == 1 else min(target, o)
            return _done("TARGET", gap, entry, entry_at, t, d, stop, day_hi, day_lo)
        if flat:
            return _done("TIME", c, entry, entry_at, t, d, stop, day_hi, day_lo)
    if state == "PENDING":
        return {"status": "NO_ENTRY", "note": "price never reached the trigger", "trigger": trigger, "closest": (day_hi if d == 1 else day_lo), "high": day_hi, "low": day_lo, "last": live[-1][4]}
    last = live[-1]
    return {"status": "OPEN", "entry": entry, "entry_at": entry_at.strftime("%H:%M"), "last": last[4], "unrealised_R": round(d * (last[4] - entry) / abs(entry - stop), 2), "high": day_hi, "low": day_lo}


def _done(kind, px, entry, entry_at, t, d, stop, hi, lo):
    risk = abs(entry - stop)
    return {"status": kind, "entry": entry, "entry_at": entry_at.strftime("%H:%M"), "exit": px, "exit_at": t.strftime("%H:%M"), "R": round(d * (px - entry) / risk, 2) if risk else None, "high": hi, "low": lo}


def main() -> None:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import upstox_data as upx
    sym, side = os.environ["SYMBOL"].upper(), os.environ.get("SIDE", "BUY").upper()
    trigger, stop, target = float(os.environ["TRIGGER"]), float(os.environ["STOP"]), float(os.environ["TARGET"])
    sig = datetime.datetime.fromisoformat(os.environ["SIGNAL_TIME"])
    tok = upx.token()
    key = upx.load_instruments().get(sym)
    if not key:
        print("msg=%s: no Upstox instrument" % sym)
        return
    ser = upx.fetch_candles_today(key, tok)
    rows = [(datetime.datetime.utcfromtimestamp(t) + IST, o, h, l, c) for t, o, h, l, c in zip(ser["t"], ser["o"], ser["h"], ser["l"], ser["c"])]
    r = evaluate(rows, side, trigger, stop, target, sig)
    day_open, last = rows[0][1], rows[-1][4]
    parts = ["%s %s %s trigger %g stop %g target %g (signal %s)" % (sym, side, "ORB", trigger, stop, target, sig.strftime("%H:%M")), "RESULT %s" % r["status"]]
    parts += ["%s=%s" % (k, v) for k, v in r.items() if k != "status"]
    parts.append("| day: open %g, first candle %s, last candle %s close %g, %d candles" % (day_open, rows[0][0].strftime("%H:%M"), rows[-1][0].strftime("%H:%M"), last, len(rows)))
    print("msg=" + " ".join(parts))


if __name__ == "__main__":
    main()
