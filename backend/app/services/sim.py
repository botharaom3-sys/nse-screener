"""Intraday trade simulation and trade statistics, shared by the back-tester and the paper-trade settler.

Conservative on purpose:
  * a bar that touches both the stop and a target counts as the STOP;
  * a gap through the stop fills at the open (worse than the stop); a gap past a target fills at the open;
  * after Target 1 books part of the position, the stop moves to entry, effective from the NEXT bar;
  * anything still open at the flat-by time exits at that bar's close.
"""
import datetime
import math
from typing import Dict, List, Optional

BAR = datetime.timedelta(minutes=5)


def simulate_trade(bars: List[Dict], i0: int, d: int, entry: float, stop: float, t1: float, t2: float,
                   flat_by: datetime.time, partial: float = 0.5) -> Optional[Dict]:
    """bars: ip.bars_from_series() output. The position is live from the START of bar i0 at price `entry`.
    d = +1 long / -1 short. Returns {'legs': [(fraction, price, reason)], 'exit_index', 'reason'} or None if flat_by has already passed."""
    legs, frac_left, stage, cur_stop = [], 1.0, 0, stop
    last_i = None
    for j in range(i0, len(bars)):
        b = bars[j]
        end = b["start"] + BAR
        if end.date() != bars[i0]["start"].date():
            break
        last_i = j
        is_last = end.time() >= flat_by
        o, h, l, c = b["o"], b["h"], b["l"], b["c"]
        stop_hit = (l <= cur_stop) if d == 1 else (h >= cur_stop)
        if stop_hit:
            px = min(cur_stop, o) if d == 1 else max(cur_stop, o)
            legs.append((frac_left, px, "stop" if stage == 0 else "breakeven"))
            return {"legs": legs, "exit_index": j, "reason": "stop" if stage == 0 else "breakeven"}
        if stage == 0:
            if (h >= t1) if d == 1 else (l <= t1):
                px = max(t1, o) if d == 1 else min(t1, o)
                legs.append((partial, px, "target1"))
                frac_left -= partial
                stage, cur_stop = 1, entry              # takes effect from the next bar
        else:
            if (h >= t2) if d == 1 else (l <= t2):
                px = max(t2, o) if d == 1 else min(t2, o)
                legs.append((frac_left, px, "target2"))
                return {"legs": legs, "exit_index": j, "reason": "target2"}
        if is_last:
            legs.append((frac_left, c, "flat_by"))
            return {"legs": legs, "exit_index": j, "reason": "flat_by"}
    if last_i is None:
        return None
    return {"legs": legs + [(frac_left, bars[last_i]["c"], "data_end")], "exit_index": last_i, "reason": "data_end"}


def trade_pnl(sim: Dict, d: int, entry: float, shares: int, ch: Dict, slip_pct: float, estimate_charges) -> Dict:
    """Rupee result after charges and slippage. Legs are in fractions of the position (whole shares are split, remainder to the last leg)."""
    gross = charges = slip = 0.0
    left = shares
    for n, (frac, px, _) in enumerate(sim["legs"]):
        q = left if n == len(sim["legs"]) - 1 else int(round(shares * frac))
        q = max(0, min(q, left))
        left -= q
        if q <= 0:
            continue
        gross += (px - entry) * q * d
        charges += estimate_charges(entry, px, q, ch) if d == 1 else estimate_charges(px, entry, q, ch)
        slip += (entry + px) * q * slip_pct / 100.0
    return {"gross": round(gross, 2), "charges": round(charges, 2), "slippage": round(slip, 2), "net": round(gross - charges - slip, 2)}


def trade_stats(trades: List[Dict], capital: float, max_points: int = 300) -> Dict:
    """trades: dicts with 'net' (Rs), optional 'R' (net result in multiples of the planned risk) and 'date'. Chronological order assumed by date."""
    ts = sorted(trades, key=lambda t: (t.get("date", ""), t.get("time", "")))
    n = len(ts)
    if not n:
        return {"n": 0}
    nets = [t["net"] for t in ts]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    cum, peak, dd, curve, eq = 0.0, 0.0, 0.0, [], []
    for t in ts:
        cum += t["net"]
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
        eq.append((t.get("date", ""), round(cum, 2)))
    step = max(1, math.ceil(len(eq) / max_points))
    curve = eq[::step] + ([eq[-1]] if (len(eq) - 1) % step else [])
    rs = [t["R"] for t in ts if t.get("R") is not None]
    gw, gl = sum(wins), -sum(losses)
    avg_w, avg_l = (gw / len(wins) if wins else 0.0), (gl / len(losses) if losses else 0.0)
    mean = sum(nets) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in nets) / (n - 1)) if n > 1 else 0.0
    streak = cur = 0
    for x in nets:
        cur = cur + 1 if x <= 0 else 0
        streak = max(streak, cur)
    return {
        "n": n, "wins": len(wins), "win_pct": round(100.0 * len(wins) / n, 1), "net": round(sum(nets), 2),
        "avg_win": round(avg_w, 2), "avg_loss": round(-avg_l, 2), "profit_factor": round(gw / gl, 2) if gl > 0 else None,
        "expectancy": round(mean, 2), "exp_R": round(sum(rs) / len(rs), 3) if rs else None,
        "rr_achieved": round(avg_w / avg_l, 2) if avg_l > 0 else None,
        "max_drawdown": round(dd, 2), "max_drawdown_pct_of_capital": round(100.0 * dd / capital, 2) if capital else None,
        "t_stat": round(mean / (sd / math.sqrt(n)), 2) if sd > 0 else None, "worst_losing_streak": streak,
        "first": ts[0].get("date"), "last": ts[-1].get("date"), "curve": [[a, b] for a, b in curve],
    }
