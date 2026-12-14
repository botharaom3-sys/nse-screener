"""Data-quality gate for daily bars. A stock whose history cannot be trusted is REPORTED and left out, never guessed at.

Why each rule exists:
  * jump       a one-day change of more than 25% (close to close, or open against the previous close) is almost never a real price move on the
               NSE. It is a split, bonus, demerger or relisting that the data vendor did not adjust. It fakes a gap, so it distorts ATR, RSI, ADX,
               moving averages and stops for months. The stock is blocked until the jump is older than the look-back window.
  * halt       a calendar gap of 8 days or more between bars (normal holiday clusters are shorter) means a trading halt or missing data.
  * volume     many zero-volume days mean the volume figures are missing or the stock barely trades; relative-volume and liquidity rules cannot be trusted.
  * short      too little history for the indicators to warm up.
The daily-bar loader already drops impossible bars (high below low, prices out of range) and duplicate dates; this module counts what that
loader cannot see.
"""
from typing import Dict, List

JUMP_LOW, JUMP_HIGH = 0.75, 1.33          # allowed close-to-close and open-to-previous-close ratio (NSE price bands are at most 20%)
LOOKBACK = 250                            # bars examined for a jump (covers the 200-day average)
HALT_DAYS = 8                             # calendar days between two bars that cannot be a holiday
HALT_LOOKBACK = 60
ZERO_VOL_LOOKBACK = 60
ZERO_VOL_SHARE = 0.10
MIN_BARS = 120


def check_daily(bars: List[Dict], lookback: int = LOOKBACK) -> Dict:
    """bars: [{d (date), o, h, l, c, v}] oldest first. Returns {'ok': bool, 'reasons': [...], 'kinds': [...], 'jump': {...} | None}."""
    reasons, kinds, jump = [], [], None
    n = len(bars)
    if n < MIN_BARS:
        return {"ok": False, "kinds": ["short"], "reasons": ["only %d daily bars (needs %d)" % (n, MIN_BARS)], "jump": None}
    start = max(1, n - lookback)
    for k in range(start, n):
        prev, cur = bars[k - 1], bars[k]
        r_close = cur["c"] / prev["c"] if prev["c"] else 1.0
        r_open = cur["o"] / prev["c"] if prev["c"] else 1.0
        if not (JUMP_LOW <= r_close <= JUMP_HIGH) or not (JUMP_LOW <= r_open <= JUMP_HIGH):
            jump = {"date": cur["d"].isoformat(), "close_change_pct": round((r_close - 1) * 100, 1), "open_gap_pct": round((r_open - 1) * 100, 1)}
            break
    if jump:
        kinds.append("jump")
        reasons.append("a one-day move of %+.0f%% on %s (probably an unadjusted split, bonus or relisting)" % (jump["close_change_pct"], jump["date"]))
    for k in range(max(1, n - HALT_LOOKBACK), n):
        gap = (bars[k]["d"] - bars[k - 1]["d"]).days
        if gap >= HALT_DAYS:
            kinds.append("halt")
            reasons.append("no bars for %d days before %s (trading halt or missing data)" % (gap, bars[k]["d"].isoformat()))
            break
    tail = bars[-ZERO_VOL_LOOKBACK:]
    zero = sum(1 for b in tail if not b.get("v"))
    if tail and zero / len(tail) > ZERO_VOL_SHARE:
        kinds.append("volume")
        reasons.append("%d of the last %d days have no volume figure" % (zero, len(tail)))
    return {"ok": not reasons, "kinds": kinds, "reasons": reasons, "jump": jump}


def summarize(results: Dict[str, Dict], examples: int = 8) -> Dict:
    """results: {symbol: check_daily(...)} -> counts for the page and the run log."""
    bad = {s: r for s, r in results.items() if not r["ok"]}
    by_kind: Dict[str, int] = {}
    for r in bad.values():
        for k in set(r["kinds"]):
            by_kind[k] = by_kind.get(k, 0) + 1
    return {"checked": len(results), "blocked": len(bad), "by_kind": by_kind,
            "examples": [{"symbol": s, "reason": r["reasons"][0]} for s, r in sorted(bad.items())[:examples]]}
