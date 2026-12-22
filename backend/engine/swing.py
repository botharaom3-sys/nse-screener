"""swing.py: the daily-chart swing screener of nse-day-scanner (NSE cash market, long only, delivery).

For each stock it can say: where to buy (trigger), where the idea is wrong (stop), where to take
profit (target), how long to give it (max hold), how many shares fit your risk limit, what the
charges will eat, and WHY it was picked. The same rules run on history (`backtest`) so you can
see how each setup actually behaved before you trust it.

Pure functions, standard library only. Nothing here places an order.
Not financial advice. A screen is a list of ideas that fit rules, not a prediction.
"""
import bisect
import collections
import csv
import datetime
import html
import math
import os

import scanner as sc

ENGINE_VERSION = "2026-12-22.1"      # the build step checks this, so a stale swing.py on GitHub is reported on the page

WARMUP = 210            # bars needed before any signal: 200-day average plus its 20-day slope
RANGE_ONLY = ("RANGE",)          # setups that only run when the market is sideways (a range, not a trend)
MOMENTUM = ("BREAKOUT", "PULLBACK", "NR7", "POSITIONAL", "COIL", "BREAKOUT_T", "COIL_T")     # setups that need an up-trending market and relative strength
SETUP_LABEL = {
    "BREAKOUT": "Breakout to a new high on heavy volume",
    "PULLBACK": "Pullback to the 20-day average in a leader",
    "NR7": "Narrow-range squeeze in a leader",
    "RSI2": "Sharp dip in an up-trending stock (Connors RSI-2)",
    "COIL": "Coil: tight, quiet consolidation just below a 52-week high in a leader (pre-breakout)",
    "POSITIONAL": "Positional: 6-month high breakout in a leader (hold weeks, trail the 50-day average)",
    "RANGE": "Sideways market: bounce off the support of a proven range (target the middle of the range)",
    "BREAKOUT_T": "Breakout, trailing exit (research variant: same entry as BREAKOUT, no fixed target, 3 x ATR trailing stop)",
    "COIL_T": "Coil, trailing exit (research variant: same entry as COIL, no fixed target, 3 x ATR trailing stop)",
}


# ---------------------------------------------------------------- bars
def daily_bars(series, now_utc):
    """Complete daily bars [{d,o,h,l,c,v}] oldest first. Today's bar is dropped until 15:30 IST.
    A bar with a missing or impossible price is skipped (never guessed)."""
    now = sc.to_ist(now_utc)
    today_done = now.time() >= sc.CLOSE
    cols = [series.get(k) for k in ("o", "h", "l", "c", "v")]
    if any(x is None for x in cols[:4]):
        return []
    out = {}
    for i, ts in enumerate(series["t"]):
        o, h, l, c = (x[i] for x in cols[:4])
        if None in (o, h, l, c) or min(o, h, l, c) <= 0 or h < l or h < max(o, c) - 1e-9 or l > min(o, c) + 1e-9:
            continue
        d = sc.ts_to_ist(ts).date()
        if d > now.date() or (d == now.date() and not today_done):
            continue
        v = cols[4][i] if cols[4] and cols[4][i] is not None else 0
        out[d] = {"d": d, "o": float(o), "h": float(h), "l": float(l), "c": float(c), "v": float(v)}
    return [out[k] for k in sorted(out)]


# ---------------------------------------------------------------- indicators (arrays aligned to bars, None = not enough data)
def sma_arr(a, n):
    out, s = [None] * len(a), 0.0
    for i, x in enumerate(a):
        s += x
        if i >= n:
            s -= a[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema_arr(a, n):
    out = [None] * len(a)
    if len(a) < n:
        return out
    k = 2.0 / (n + 1)
    e = sum(a[:n]) / n
    out[n - 1] = e
    for i in range(n, len(a)):
        e = a[i] * k + e * (1 - k)
        out[i] = e
    return out


def atr_arr(h, l, c, n=14):
    out = [None] * len(c)
    if len(c) < n:
        return out
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    a = sum(tr[:n]) / n
    out[n - 1] = a
    for i in range(n, len(c)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return out


def rsi_arr(c, n=14):
    out = [None] * len(c)
    if len(c) < n + 1:
        return out
    g = [max(0.0, c[i] - c[i - 1]) for i in range(1, len(c))]
    lo = [max(0.0, c[i - 1] - c[i]) for i in range(1, len(c))]
    ag, al = sum(g[:n]) / n, sum(lo[:n]) / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for k in range(n, len(g)):
        ag = (ag * (n - 1) + g[k]) / n
        al = (al * (n - 1) + lo[k]) / n
        out[k + 1] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def adx_arr(h, l, c, n=14):
    """Wilder's ADX: trend strength regardless of direction. Below ~20 the market is ranging, above ~25 it is trending."""
    m = len(c)
    out = [None] * m
    if m < 2 * n + 1:
        return out
    tr, pdm, mdm = [0.0] * m, [0.0] * m, [0.0] * m
    for i in range(1, m):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    atr, p, q = sum(tr[1:n + 1]), sum(pdm[1:n + 1]), sum(mdm[1:n + 1])
    dx = []
    for i in range(n, m):
        if i > n:
            atr, p, q = atr - atr / n + tr[i], p - p / n + pdm[i], q - q / n + mdm[i]
        pdi, mdi = (100.0 * p / atr, 100.0 * q / atr) if atr > 0 else (0.0, 0.0)
        dx.append(100.0 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) > 0 else 0.0)
        if len(dx) == n:
            out[i] = sum(dx) / n
        elif len(dx) > n:
            out[i] = (out[i - 1] * (n - 1) + dx[-1]) / n
    return out


def _roll(a, n, shift, minp, better):
    out, dq = [None] * len(a), collections.deque()
    minp = minp or n
    for hi, x in enumerate(a):
        while dq and better(x, a[dq[-1]]):
            dq.pop()
        dq.append(hi)
        while dq[0] < hi - n + 1:
            dq.popleft()
        if min(hi + 1, n) >= minp and hi + shift < len(a):
            out[hi + shift] = a[dq[0]]
    return out


def roll_max(a, n, shift=0, minp=None):
    """out[i] = max of the n values ending at i - shift (shift=1 means 'the n days BEFORE today')."""
    return _roll(a, n, shift, minp, lambda x, y: x >= y)


def roll_min(a, n, shift=0, minp=None):
    return _roll(a, n, shift, minp, lambda x, y: x <= y)


def indicators(bars):
    o = [b["o"] for b in bars]
    h = [b["h"] for b in bars]
    l = [b["l"] for b in bars]
    c = [b["c"] for b in bars]
    v = [b["v"] for b in bars]
    rng = [h[i] - l[i] for i in range(len(bars))]
    vol_prev = sma_arr(v, 50)
    return {
        "sma5": sma_arr(c, 5), "sma50": sma_arr(c, 50), "sma150": sma_arr(c, 150), "sma200": sma_arr(c, 200),
        "ema20": ema_arr(c, 20), "atr": atr_arr(h, l, c, 14), "rsi14": rsi_arr(c, 14), "rsi2": rsi_arr(c, 2),
        "hh252": roll_max(h, 252, minp=200), "ll252": roll_min(l, 252, minp=200),
        "hh55p": roll_max(h, 55, shift=1), "hh126p": roll_max(h, 126, shift=1, minp=100), "ll5": roll_min(l, 5), "hi10c": roll_max(c, 10),
        "rng7min": roll_min(rng, 7),
        "adx14": adx_arr(h, l, c, 14), "hh40p": roll_max(h, 40, shift=1, minp=35), "ll40p": roll_min(l, 40, shift=1, minp=35),
        "vol50p": [None] + vol_prev[:-1] if vol_prev else [],     # average volume of the 50 days BEFORE each day
        "tv20": sma_arr([c[i] * v[i] for i in range(len(bars))], 20),
    }


# ---------------------------------------------------------------- relative strength (momentum rank among the stocks in the run)
def rs_raw_at(c, i):
    if i < 126 or c[i - 63] <= 0 or c[i - 126] <= 0:
        return None
    return 0.5 * (c[i] / c[i - 63] - 1) + 0.5 * (c[i] / c[i - 126] - 1)


def build_rs(bars_by_sym):
    raw, by_date = {}, {}
    for s, bars in bars_by_sym.items():
        c = [b["c"] for b in bars]
        arr = [None] * len(c)
        for i in range(126, len(c)):
            arr[i] = rs_raw_at(c, i)
            if arr[i] is not None:
                by_date.setdefault(bars[i]["d"], []).append(arr[i])
        raw[s] = arr
    for lst in by_date.values():
        lst.sort()
    return raw, by_date


def rs_pct(raw, by_date, sym, i, d):
    """0-100: the share of peers (stocks in this run, that day) whose 3/6-month momentum is lower."""
    x = (raw.get(sym) or [None] * (i + 1))[i]
    lst = by_date.get(d)
    if x is None or not lst or len(lst) < 20:
        return None
    return 100.0 * bisect.bisect_left(lst, x) / len(lst)


# ---------------------------------------------------------------- shared setup helpers
def _tick_above(x):
    return round(sc.tick(x, up=True) + sc.TICK, 2)


def _levels(trigger, struct_stop, atr, rr, sw):
    """Stop is never closer than min_stop_atr x ATR (noise) and the idea is dropped if it needs more than
    max_stop_atr x ATR (poor reward for the risk). Returns (stop, target, risk) or None."""
    stop = struct_stop
    if trigger - stop < sw["min_stop_atr"] * atr:
        stop = trigger - sw["min_stop_atr"] * atr
    stop = sc.tick(stop)
    risk = round(trigger - stop, 2)
    if stop <= 0 or risk <= 0 or risk > sw["max_stop_atr"] * atr:
        return None
    return stop, sc.tick(trigger + rr * risk, up=True), risk


def _liquid(bars, ind, i, f):
    sw = f["swing"]
    tv = ind["tv20"][i]
    cap = sw.get("max_price") or f["capital"] * sw["max_position_pct"] / 100.0
    return tv is not None and tv >= sw["min_traded_value"] and f["min_price"] <= bars[i]["c"] <= cap


def stage2(bars, ind, i):
    """Minervini-style trend template: 50 > 150 > 200-day averages, price above 150 and 200, the 200-day rising
    for a month, price 30% above its 52-week low and within 25% of its 52-week high."""
    c = bars[i]["c"]
    s50, s150, s200 = ind["sma50"][i], ind["sma150"][i], ind["sma200"][i]
    hh, ll = ind["hh252"][i], ind["ll252"][i]
    if None in (s50, s150, s200, hh, ll) or i < 20 or ind["sma200"][i - 20] is None:
        return False
    return (c > s150 and c > s200 and s50 > s150 > s200 and s200 > ind["sma200"][i - 20]
            and c >= 1.3 * ll and c >= 0.75 * hh)


def _rs_ok(rs, f, force=False):
    need = f["swing"].get("rs_min", 0)
    return need <= 0 or rs is None or rs >= need


def _sig(name, entry_type, trigger, stop, target, risk, valid, max_days, atr, reasons, exit_rule=None, use_target=True):
    return {"setup": name, "entry_type": entry_type, "trigger": trigger, "stop": stop, "target": target,
            "risk": risk, "valid_days": valid, "max_days": max_days, "exit_rule": exit_rule,
            "use_target": use_target, "atr": round(atr, 4), "reasons": reasons}


# ---------------------------------------------------------------- the four setups: (bars, ind, i, f, rs) -> signal dict or None
def setup_breakout(bars, ind, i, f, rs=None):
    b, sw = bars[i], f["swing"]
    if not _liquid(bars, ind, i, f) or not stage2(bars, ind, i) or not _rs_ok(rs, f):
        return None
    level, vavg, atr, hh = ind["hh55p"][i], ind["vol50p"][i], ind["atr"][i], ind["hh252"][i]
    if None in (level, vavg, atr, hh) or vavg <= 0 or atr <= 0:
        return None
    rng = b["h"] - b["l"]
    vr = b["v"] / vavg
    if (b["c"] <= level or vr < 1.5 or (rng > 0 and (b["c"] - b["l"]) / rng < 0.7)
            or b["c"] - level > 1.5 * atr or b["c"] < 0.95 * hh or atr / b["c"] > 0.06):
        return None
    trigger = _tick_above(b["h"])
    lv = _levels(trigger, min(b["l"], level) - 0.25 * atr, atr, 3.0, sw)
    if not lv:
        return None
    stop, target, risk = lv
    return _sig("BREAKOUT", "stop", trigger, stop, target, risk, 2, 15, atr, [
        "Closed %.1f%% above its prior 55-day high (Rs %.2f) on %.1fx the 50-day average volume" % ((b["c"] / level - 1) * 100, level, vr),
        "Closed in the top %.0f%% of the day's range" % (100 - (b["c"] - b["l"]) / rng * 100 if rng else 0),
        "Trend template met: 50 > 150 > 200-day averages, 200-day rising, within %.0f%% of the 52-week high" % ((1 - b["c"] / hh) * 100)])


def setup_pullback(bars, ind, i, f, rs=None):
    b, sw = bars[i], f["swing"]
    if not _liquid(bars, ind, i, f) or not stage2(bars, ind, i) or not _rs_ok(rs, f):
        return None
    ema20, s50, atr, r14, hi10, ll5 = ind["ema20"][i], ind["sma50"][i], ind["atr"][i], ind["rsi14"][i], ind["hi10c"][i], ind["ll5"][i]
    if None in (ema20, s50, atr, r14, hi10, ll5) or i < 1 or atr <= 0:
        return None
    depth = (hi10 - b["c"]) / hi10
    if (b["l"] > ema20 * 1.01 or b["c"] < s50 or depth < 0.03 or not 35 <= r14 <= 60
            or not (b["c"] > b["o"] and b["c"] > bars[i - 1]["c"]) or atr / b["c"] > 0.06):
        return None
    trigger = _tick_above(b["h"])
    lv = _levels(trigger, ll5 - 0.25 * atr, atr, 2.0, sw)
    if not lv:
        return None
    stop, target, risk = lv
    return _sig("PULLBACK", "stop", trigger, stop, target, risk, 3, 10, atr, [
        "Pulled back %.1f%% from its 10-day closing high to the 20-day average (low Rs %.2f vs average Rs %.2f)" % (depth * 100, b["l"], ema20),
        "Still above its 50-day average; RSI(14) is %.0f (not oversold, not stretched)" % r14,
        "Turned up: green candle that closed above yesterday's close",
        "Trend template met: 50 > 150 > 200-day averages, 200-day rising"])


def setup_nr7(bars, ind, i, f, rs=None):
    b, sw = bars[i], f["swing"]
    if not _liquid(bars, ind, i, f) or not _rs_ok(rs, f) or i < 20:
        return None
    s50, s200, hh, atr, r7 = ind["sma50"][i], ind["sma200"][i], ind["hh252"][i], ind["atr"][i], ind["rng7min"][i]
    if None in (s50, s200, hh, atr, r7, ind["sma200"][i - 20]) or atr <= 0:
        return None
    p = bars[i - 1]
    if (not (b["c"] > s50 > s200 and s200 > ind["sma200"][i - 20]) or b["c"] < 0.85 * hh
            or (b["h"] - b["l"]) > r7 + 1e-9 or not (b["h"] <= p["h"] and b["l"] >= p["l"]) or atr / b["c"] > 0.05):
        return None
    trigger = _tick_above(b["h"])
    lv = _levels(trigger, b["l"] - 0.25 * atr, atr, 2.5, sw)
    if not lv:
        return None
    stop, target, risk = lv
    return _sig("NR7", "stop", trigger, stop, target, risk, 3, 8, atr, [
        "Narrowest daily range of the last 7 days and an inside day (volatility squeeze)",
        "Above rising 50 and 200-day averages, within %.0f%% of the 52-week high" % ((1 - b["c"] / hh) * 100)])


def setup_rsi2(bars, ind, i, f, rs=None):
    b, sw = bars[i], f["swing"]
    if not _liquid(bars, ind, i, f):
        return None
    s200, s5, atr, r2 = ind["sma200"][i], ind["sma5"][i], ind["atr"][i], ind["rsi2"][i]
    if None in (s200, s5, atr, r2) or atr <= 0:
        return None
    if not (b["c"] > s200 and b["c"] < s5 and r2 < sw["rsi2_below"]):
        return None
    stop = sc.tick(b["c"] - 2.5 * atr)
    risk = round(b["c"] - stop, 2)
    if stop <= 0 or risk <= 0:
        return None
    target = sc.tick(max(s5, b["c"] + 0.5 * atr), up=True)    # shown as a guide; the rule exit below decides
    return _sig("RSI2", "open", None, stop, target, risk, 1, 6, atr, [
        "RSI(2) is %.1f: a sharp 1-2 day dip (below %.0f)" % (r2, sw["rsi2_below"]),
        "Still above its 200-day average (Rs %.2f), so the dip is inside an up-trend" % s200,
        "Exit rule: sell at a close above the 5-day average (Rs %.2f now), or at the stop, or after the time limit" % s5],
        exit_rule="sma5", use_target=False)


def setup_positional(bars, ind, i, f, rs=None):
    """Positional (weeks to a few months): a leader closes above its prior 6-month high on heavy volume, close to its
    52-week high, with a rising 50-day average and not stretched. Held while it stays above the 50-day average."""
    b, sw = bars[i], f["swing"]
    if i < 30 or not _liquid(bars, ind, i, f) or not stage2(bars, ind, i) or not _rs_ok(rs, f):
        return None
    level, vavg, atr, hh, s50 = ind["hh126p"][i], ind["vol50p"][i], ind["atr"][i], ind["hh252"][i], ind["sma50"][i]
    s50_prev = ind["sma50"][i - 10]
    if None in (level, vavg, atr, hh, s50, s50_prev) or vavg <= 0 or atr <= 0:
        return None
    rng = b["h"] - b["l"]
    vr = b["v"] / vavg
    if (b["c"] <= level or vr < 1.3 or rng <= 0 or (b["c"] - b["l"]) / rng < 0.7 or b["c"] - level > 1.5 * atr
            or b["c"] < 0.97 * hh or atr / b["c"] > 0.05 or s50 <= s50_prev or b["c"] > 1.15 * s50):
        return None
    trigger = _tick_above(b["h"])
    lv = _levels(trigger, min(b["l"], level) - 0.5 * atr, atr, 4.0, sw)
    if not lv:
        return None
    stop, target, risk = lv
    return _sig("POSITIONAL", "stop", trigger, stop, target, risk, 3, 60, atr, [
        "Closed %.1f%% above its prior 6-month high (Rs %.2f) on %.1fx the 50-day average volume" % ((b["c"] / level - 1) * 100, level, vr),
        "Within %.1f%% of its 52-week high, with a rising 50-day average (Rs %.2f) and a closing price not stretched (%.1f%% above it)" % ((1 - b["c"] / hh) * 100, s50, (b["c"] / s50 - 1) * 100),
        "Trend template met: 50 > 150 > 200-day averages, 200-day rising",
        "Positional exit: sell on a close below the 50-day average, at the stop, or after 60 trading days (the target is only a guide)"],
        exit_rule="sma50", use_target=False)


def _touches(bars, i, level, tol, side, span=40, gap=3):
    """How many separate times (at least `gap` bars apart) the last `span` days tested a support (side='lo') or resistance (side='hi')."""
    n, last = 0, -99
    for j in range(max(0, i - span), i):
        hit = bars[j]["l"] <= level * (1 + tol) if side == "lo" else bars[j]["h"] >= level * (1 - tol)
        if hit and j - last >= gap:
            n += 1
            last = j
    return n


def setup_range(bars, ind, i, f, rs=None):
    """Sideways-market playbook: a stock that has traded inside a defined range for 8 weeks (ADX under 22, flat 50-day average,
    at least two tests of both edges) is back near the bottom and turning up. Buy the turn, stop under support, aim for the middle."""
    b, sw = bars[i], f["swing"]
    if not _liquid(bars, ind, i, f) or i < 25:
        return None
    hh, ll, adx, atr, r14, s50 = ind["hh40p"][i], ind["ll40p"][i], ind["adx14"][i], ind["atr"][i], ind["rsi14"][i], ind["sma50"][i]
    s50b, r14p = ind["sma50"][i - 20], ind["rsi14"][i - 1]
    if None in (hh, ll, adx, atr, r14, s50, s50b, r14p) or atr <= 0 or ll <= 0 or hh <= ll:
        return None
    width = (hh - ll) / ll
    if not (0.07 <= width <= 0.25) or adx >= 22 or abs(s50 / s50b - 1) > 0.04 or atr / b["c"] > 0.05:
        return None
    pos = (b["c"] - ll) / (hh - ll)
    if pos > 0.25 or b["c"] < ll * 0.995 or b["l"] < ll - 0.5 * atr:
        return None                                              # not at support, or support has already broken
    if not (b["c"] > b["o"] and b["c"] > bars[i - 1]["c"] and r14 <= 48 and r14 > r14p):
        return None                                              # needs a turn: green candle, closing up, RSI rising from low ground
    if _touches(bars, i, ll, 0.015, "lo") < 2 or _touches(bars, i, hh, 0.015, "hi") < 2:
        return None                                              # an edge that has not been tested twice is not a proven edge
    trigger = _tick_above(b["h"])
    stop = min(b["l"], ll) - 0.5 * atr
    if trigger - stop < sw["min_stop_atr"] * atr:
        stop = trigger - sw["min_stop_atr"] * atr
    stop = sc.tick(stop)
    risk = round(trigger - stop, 2)
    mid = sc.tick((hh + ll) / 2.0, up=True)
    if stop <= 0 or risk <= 0 or risk > sw["max_stop_atr"] * atr or (mid - trigger) < 1.5 * risk:
        return None                                              # the middle of the range must pay at least 1.5 times the risk
    return _sig("RANGE", "stop", trigger, stop, mid, risk, 3, 10, atr, [
        "Traded inside a range of %.1f%% (Rs %.2f to Rs %.2f) for 8 weeks; ADX(14) is %.0f, so no trend is running" % (width * 100, ll, hh, adx),
        "Support tested at least twice and resistance at least twice, and the 50-day average is flat",
        "Back in the bottom quarter of the range (%.0f%% of the way up) with a green candle and RSI(14) turning up from %.0f" % (pos * 100, r14),
        "Target is the middle of the range (Rs %.2f); stop is under support (Rs %.2f). A close below support means the range has failed: leave." % (mid, stop)])


def setup_coil(bars, ind, i, f, rs=None):
    """PRE-BREAKOUT. Every rule must be true: a leader (trend template and relative strength) sitting within 8% of its 52-week high, in a tight 10-day range,
    with volatility shrinking against a month ago, volume drying up, and the close in the upper half of that range. The idea is a buy-stop just above the
    10-day high, so you only enter if the stock actually breaks out; if it never does, nothing happens."""
    b, sw = bars[i], f["swing"]
    if i < 60 or not _liquid(bars, ind, i, f) or not stage2(bars, ind, i) or not _rs_ok(rs, f):
        return None
    atr, atr_prev, hh, vavg, ema20, s50, s50_prev = ind["atr"][i], ind["atr"][i - 20], ind["hh252"][i], ind["vol50p"][i], ind["ema20"][i], ind["sma50"][i], ind["sma50"][i - 10]
    if None in (atr, atr_prev, hh, vavg, ema20, s50, s50_prev) or atr <= 0 or atr_prev <= 0 or vavg <= 0:
        return None
    hi10 = max(x["h"] for x in bars[i - 9:i + 1])
    lo10 = min(x["l"] for x in bars[i - 9:i + 1])
    rng10 = hi10 - lo10
    vol5 = sum(x["v"] for x in bars[i - 4:i + 1]) / 5.0
    if (rng10 <= 0 or b["c"] < 0.92 * hh or rng10 / b["c"] > 0.08 or atr / b["c"] > 0.03 or atr > 0.85 * atr_prev or vol5 > 0.85 * vavg
            or (b["c"] - lo10) / rng10 < 0.5 or b["c"] <= ema20 or s50 <= s50_prev or b["c"] >= hi10 * 1.0001 and b["c"] > ind["hh55p"][i]):
        return None
    trigger = _tick_above(hi10)
    lv = _levels(trigger, lo10 - 0.25 * atr, atr, 3.0, sw)
    if not lv:
        return None
    stop, target, risk = lv
    return _sig("COIL", "stop", trigger, stop, target, risk, 5, 25, atr, [
        "Leader: trend template met, within %.1f%% of its 52-week high (Rs %.2f)" % ((1 - b["c"] / hh) * 100, hh),
        "Tight 10-day range of only %.1f%% (Rs %.2f to Rs %.2f); volatility is %.0f%% of a month ago" % (rng10 / b["c"] * 100, lo10, hi10, atr / atr_prev * 100),
        "Volume is drying up: the last 5 days averaged %.0f%% of the 50-day average" % (vol5 / vavg * 100),
        "Close is in the upper part of the range, above the 20-day average, with the 50-day average rising",
        "Buy only if it breaks above Rs %.2f (the 10-day high); the stop sits under the range at Rs %.2f" % (trigger, stop)])


SETUPS = collections.OrderedDict([("BREAKOUT", setup_breakout), ("PULLBACK", setup_pullback),
                                  ("NR7", setup_nr7), ("RSI2", setup_rsi2), ("POSITIONAL", setup_positional), ("COIL", setup_coil), ("RANGE", setup_range)])


# Research variants: the SAME entries as BREAKOUT and COIL, but no fixed target. The exit is a chandelier trailing stop: 3 x the entry ATR below the
# highest close since entry (only ever raised), or the initial stop, or a time limit. Trend-following profits come from a few large winners, and a
# fixed 3R target cuts those off, so this tests whether letting winners run helps. They run in the BACK-TEST only (never in the live screen or the
# journal), so no duplicate ideas appear and the original setups are untouched; the back-test and its controls then compare the two exits fairly.
TRAIL_ATR = 3.0
TRAIL_MAX_DAYS = 40


def _trailing_variant(base_fn, name):
    def fn(bars, ind, i, f, rs=None):
        sig = base_fn(bars, ind, i, f, rs)
        if not sig:
            return None
        sig = dict(sig, setup=name, exit_rule="chandelier", use_target=False, max_days=TRAIL_MAX_DAYS, trail_atr=TRAIL_ATR)
        sig["reasons"] = list(sig["reasons"]) + ["Exit rule (research variant): trailing stop %.1f x ATR below the highest close since entry, never lowered; or the initial stop; "
                                                  "or after %d trading days. No fixed target: winners run." % (TRAIL_ATR, TRAIL_MAX_DAYS)]
        return sig
    fn.__name__ = "setup_" + name.lower()
    return fn


RESEARCH_SETUPS = collections.OrderedDict([("BREAKOUT_T", _trailing_variant(setup_breakout, "BREAKOUT_T")), ("COIL_T", _trailing_variant(setup_coil, "COIL_T"))])
ALL_SETUPS = collections.OrderedDict(list(SETUPS.items()) + list(RESEARCH_SETUPS.items()))      # what the back-test runs; the live screen uses SETUPS only


# ---------------------------------------------------------------- market regime (Nifty 50)
def regime_series(index_bars):
    """{date: True/False}: True when the index closed above its 200-day average with the 50-day above it."""
    c = [b["c"] for b in index_bars]
    s50, s200 = sma_arr(c, 50), sma_arr(c, 200)
    return {b["d"]: (s200[i] is not None and c[i] > s200[i] and s50[i] > s200[i]) for i, b in enumerate(index_bars)}


def regime_label(index_bars):
    if len(index_bars) < 200:
        return "UNKNOWN", None
    c = [b["c"] for b in index_bars]
    s50, s200 = sma_arr(c, 50)[-1], sma_arr(c, 200)[-1]
    if c[-1] > s200 and s50 > s200:
        return "UP", c[-1]
    if c[-1] < s200:
        return "DOWN", c[-1]
    return "MIXED", c[-1]


def _range_at(c, h, l, i, adx, s50):
    if adx[i] is None or s50[i] is None or i < 20 or s50[i - 20] is None:
        return None
    return {"adx": round(adx[i], 1), "dist50_pct": round((c[i] / s50[i] - 1) * 100, 1), "slope50_pct": round((s50[i] / s50[i - 20] - 1) * 100, 1)}


def range_series(index_bars):
    """{date: True/False}: True when the index is going sideways: ADX(14) under 22, within 4% of a flat 50-day average (moved under 3% in 20 days)."""
    c, h, l = [b["c"] for b in index_bars], [b["h"] for b in index_bars], [b["l"] for b in index_bars]
    adx, s50 = adx_arr(h, l, c, 14), sma_arr(c, 50)
    out = {}
    for i, b in enumerate(index_bars):
        m = _range_at(c, h, l, i, adx, s50)
        out[b["d"]] = bool(m and m["adx"] < 22 and abs(m["dist50_pct"]) <= 4 and abs(m["slope50_pct"]) <= 3)
    return out


def range_label(index_bars):
    """(is_sideways, details) for the latest bar; details has the numbers behind the call."""
    if len(index_bars) < 80:
        return False, {}
    c, h, l = [b["c"] for b in index_bars], [b["h"] for b in index_bars], [b["l"] for b in index_bars]
    adx, s50 = adx_arr(h, l, c, 14), sma_arr(c, 50)
    m = _range_at(c, h, l, len(c) - 1, adx, s50)
    if not m:
        return False, {}
    return bool(m["adx"] < 22 and abs(m["dist50_pct"]) <= 4 and abs(m["slope50_pct"]) <= 3), m


# ---------------------------------------------------------------- one trade, replayed on daily bars (used by backtest AND journal)
def simulate(bars, ind, sig, i, f):
    """Replay a signal made at the close of bars[i]. Conservative on purpose:
      * stop and target in the same bar -> the stop counts;
      * a gap through the stop fills at the open (worse than the stop), a gap past the target fills at the open;
      * a buy-stop that gaps far above its trigger (more than chase_atr x ATR) is skipped, not chased.
    Returns {"status": EXPIRED | PENDING | OPEN | CLOSED, ...}. Days are counted with the entry day as day 1."""
    sw, n = f["swing"], len(bars)
    atr, stop = sig["atr"], sig["stop"]
    k0 = None
    if sig["entry_type"] == "open":
        if i + 1 >= n:
            return {"status": "PENDING"}
        entry = bars[i + 1]["o"]
        if entry > bars[i]["c"] + sw["chase_atr"] * atr or entry <= stop:
            return {"status": "EXPIRED", "why": "opened too far from the signal close"}
        k0 = i + 1
    else:
        last = min(i + sig["valid_days"], n - 1)
        for k in range(i + 1, last + 1):
            if bars[k]["h"] >= sig["trigger"]:
                entry = max(sig["trigger"], bars[k]["o"])
                if entry > sig["trigger"] + sw["chase_atr"] * atr:
                    return {"status": "EXPIRED", "why": "gapped too far above the trigger"}
                k0 = k
                break
        if k0 is None:
            return {"status": "EXPIRED" if i + sig["valid_days"] <= n - 1 else "PENDING"}
    risk = entry - stop
    if risk <= 0:
        return {"status": "EXPIRED", "why": "entry at or below the stop"}
    base = {"entry": round(entry, 2), "entry_index": k0, "entry_date": bars[k0]["d"].isoformat(), "risk": round(risk, 4)}
    hc = None                                      # highest close since entry, up to the PREVIOUS bar (the trailing exit never peeks at today)
    for j in range(k0, n):
        b = bars[j]
        days = j - k0 + 1
        px = why = None
        level = stop
        if sig["exit_rule"] == "chandelier" and j > k0:
            hc = bars[j - 1]["c"] if hc is None else max(hc, bars[j - 1]["c"])
            level = max(stop, sc.tick(hc - sig["trail_atr"] * atr))
        if b["l"] <= level:
            px, why = (min(level, b["o"]) if j > k0 else level), ("stop" if level <= stop else "rule")
        elif sig["use_target"] and sig["target"] and b["h"] >= sig["target"]:
            px, why = (max(sig["target"], b["o"]) if j > k0 else sig["target"]), "target"
        elif sig["exit_rule"] == "sma5" and ind["sma5"][j] is not None and b["c"] > ind["sma5"][j]:
            px, why = b["c"], "rule"
        elif sig["exit_rule"] == "sma50" and ind["sma50"][j] is not None and b["c"] < ind["sma50"][j]:
            px, why = b["c"], "rule"
        elif days >= sig["max_days"]:
            px, why = b["c"], "time"
        if px is not None:
            return dict(base, status="CLOSED", exit=round(px, 2), exit_index=j, exit_date=b["d"].isoformat(),
                        reason=why, days=days, **_r_multiples(entry, px, risk, sw, f))
    return dict(base, status="OPEN", days=n - k0)


def effective_cost_pct(sw, f=None):
    """Round-trip charges as a % of the trade, used by the back-test. The flat depository fee weighs far more on a small position than a fixed
    percentage suggests (about 0.49% on a Rs 6,000 trade, against the 0.25% default), so when the full config is known the charge is worked
    out for the position size this account actually trades, and the larger of the two is used. Slippage is added separately."""
    pct = sw["cost_roundtrip_pct"]
    try:
        notional = f["capital"] * sw["max_position_pct"] / 100.0
        if notional > 0:
            pct = max(pct, delivery_charges(notional, notional, 1, f["delivery_charges"]) / notional * 100.0)
    except (KeyError, TypeError, ZeroDivisionError):
        pass
    return pct


def _r_multiples(entry, px, risk, sw, f=None):
    cost = entry * (effective_cost_pct(sw, f) + 2 * sw["slippage_pct_per_side"]) / 100.0
    return {"R": round((px - entry) / risk, 3), "R_net": round((px - entry - cost) / risk, 3)}


# ---------------------------------------------------------------- backtest and statistics
def _control_trade(bars, ind, sig, eligible, f, rng):
    """A matched control for one real trade: the SAME stock on a random day that is in the same kind of up-trend,
    with the same stop distance (in ATR), the same reward-to-risk, the same time limit and exit rule.
    The only thing missing is the setup's own pattern. If the setup cannot beat this, it has no edge of its own."""
    if not eligible:
        return None
    ref = sig["trigger"] if sig["entry_type"] == "stop" else None
    k = sig["risk"] / sig["atr"]
    rr = ((sig["target"] - ref) / sig["risk"]) if (ref is not None and sig["use_target"]) else None
    for _ in range(6):
        j = eligible[rng.randrange(len(eligible))]
        atr = ind["atr"][j]
        if j >= len(bars) - 1 or not atr:
            continue
        b = bars[j]
        base = _tick_above(b["h"]) if sig["entry_type"] == "stop" else b["c"]
        stop = sc.tick(base - k * atr)
        risk = round(base - stop, 2)
        if stop <= 0 or risk <= 0:
            continue
        target = sc.tick(base + (rr or 1.0) * risk, up=True)
        c = dict(sig, trigger=base if sig["entry_type"] == "stop" else None, stop=stop, target=target, risk=risk, atr=round(atr, 4))
        t = simulate(bars, ind, c, j, f)
        if t["status"] == "CLOSED":
            t["plan_worst"] = sc.tick((base if sig["entry_type"] == "stop" else b["c"]) + f["swing"]["chase_atr"] * atr, up=True)
            return t
    return None


def backtest(bars_by_sym, f, regime=None, only=None, progress=None, controls=None, seed=12345, range_regime=None):
    """Run every setup over every day of every stock's history; one open trade per stock per setup.
    Returns {setup: [trade dicts]}. regime: {date: bool}, applied to the momentum setups only.
    If `controls` is a dict it is filled with {setup: [matched control trades]} (see _control_trade)."""
    import random
    rng = random.Random(seed)
    sw_ = f["swing"]
    raw, by_date = build_rs(bars_by_sym)
    out = {name: [] for name in ALL_SETUPS if not only or name in only}
    if controls is not None:
        controls.update({name: [] for name in out})
    for sn, (sym, bars) in enumerate(bars_by_sym.items()):
        if len(bars) < WARMUP + 20:
            continue
        ind = indicators(bars)
        if controls is not None:
            s2 = [i for i in range(WARMUP, len(bars) - 1) if stage2(bars, ind, i)]
            up = [i for i in range(WARMUP, len(bars) - 1) if ind["sma200"][i] is not None and bars[i]["c"] > ind["sma200"][i]]
        for name in out:
            fn, nxt = ALL_SETUPS[name], WARMUP
            for i in range(WARMUP, len(bars) - 1):
                if i < nxt:
                    continue
                d = bars[i]["d"]
                if regime is not None and name in MOMENTUM and not regime.get(d, True):
                    continue
                if name in RANGE_ONLY and (range_regime is None or not range_regime.get(d, False)):
                    continue                                   # the range playbook is only tested on days the market was sideways
                sig = fn(bars, ind, i, f, rs_pct(raw, by_date, sym, i, d))
                if not sig:
                    continue
                t = simulate(bars, ind, sig, i, f)
                if t["status"] == "CLOSED":
                    lo_ = sig["trigger"] if sig["entry_type"] == "stop" else bars[i]["c"]
                    t.update(symbol=sym, setup=name, signal_date=d.isoformat(), plan_worst=sc.tick(lo_ + sw_["chase_atr"] * sig["atr"], up=True))
                    out[name].append(t)
                    nxt = t["exit_index"] + 1
                    if controls is not None:
                        pool = s2 if name in MOMENTUM else up
                        if name in RANGE_ONLY:
                            pool = [j for j in range(WARMUP, len(bars) - 1) if range_regime and range_regime.get(bars[j]["d"], False)]
                        elif regime is not None and name in MOMENTUM:
                            pool = [j for j in pool if regime.get(bars[j]["d"], True)]
                        c = _control_trade(bars, ind, sig, pool, f, rng)
                        if c:
                            c["symbol"] = sym
                            controls[name].append(c)
                elif t["status"] in ("OPEN", "PENDING"):
                    nxt = len(bars)
                else:
                    nxt = i + 1
        if progress and (sn + 1) % 25 == 0:
            progress("  %d of %d stocks tested" % (sn + 1, len(bars_by_sym)))
    return out


def _mean(x):
    return sum(x) / len(x) if x else None


def _tdiff(a, b):
    """Welch t-statistic for mean(a) - mean(b)."""
    if len(a) < 2 or len(b) < 2:
        return None
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va = sum((x - ma) ** 2 for x in a) / (len(a) - 1)
    vb = sum((x - mb) ** 2 for x in b) / (len(b) - 1)
    se = math.sqrt(va / len(a) + vb / len(b))
    return (ma - mb) / se if se > 0 else None


def account_sim(trades, f, max_open=None):
    """Replay one setup's back-test trades through THIS account instead of treating every trade in isolation. The account has limited cash, can hold only
    `max_open` positions at once, risks at most max_loss_per_trade (sized for the worst fill, exactly like a live plan), and pays the real delivery charges
    on the real share count (so the flat depository fee bites on small trades). A signal that arrives when the account is full, or that cannot be sized to
    even one share inside the loss limit, is skipped and counted. Results are realised only (open positions are carried at cost), with a fixed risk per trade
    and no compounding, so the numbers are not flattered. Ties on the same day are broken alphabetically.
    Returns None when there is nothing to replay."""
    sw, ch = f["swing"], f["delivery_charges"]
    cap0, max_loss, slip = float(f["capital"]), float(f["max_loss_per_trade"]), sw["slippage_pct_per_side"] / 100.0
    max_open = int(max_open or sw.get("max_open_positions", 3))
    evs = sorted((t for t in trades if t.get("plan_worst") and t.get("entry_date") and t.get("exit_date")), key=lambda t: (t["entry_date"], t["symbol"]))
    if not evs:
        return None
    cash, realised, peak, max_dd, max_dd_pct = cap0, cap0, cap0, 0.0, 0.0
    open_, done, skipped_slots, skipped_size, charges, wins = [], [], 0, 0, 0.0, 0

    def close_until(date_str):
        nonlocal cash, realised, peak, max_dd, max_dd_pct, charges, wins
        for p in sorted([p for p in open_ if date_str is None or p["exit_date"] < date_str], key=lambda p: p["exit_date"]):
            open_.remove(p)
            cash += p["qty"] * p["exit_px"] - p["chg"]
            realised += p["net"]
            charges += p["chg"]
            wins += 1 if p["net"] > 0 else 0
            peak = max(peak, realised)
            if peak - realised > max_dd:
                max_dd, max_dd_pct = peak - realised, 100.0 * (peak - realised) / peak

    for t in evs:
        close_until(t["entry_date"])                       # capital is only freed by exits on EARLIER days
        if len(open_) >= max_open:
            skipped_slots += 1
            continue
        stop = t["entry"] - t["risk"]
        z = sc.size_position(t["plan_worst"], stop, cap0, max_loss, sw["max_position_pct"])
        qty = min(z["shares"], int(cash // t["plan_worst"])) if z else 0
        if qty < 1:
            skipped_size += 1
            continue
        entry_px, exit_px = t["entry"] * (1 + slip), t["exit"] * (1 - slip)
        chg = delivery_charges(entry_px, exit_px, qty, ch)
        net = qty * (exit_px - entry_px) - chg
        cash -= qty * entry_px
        open_.append({"qty": qty, "exit_px": exit_px, "exit_date": t["exit_date"], "chg": chg, "net": net})
        done.append(t)
    close_until(None)
    if not done:
        return {"start": cap0, "end": cap0, "return_pct": 0.0, "taken": 0, "skipped_slots": skipped_slots, "skipped_size": skipped_size, "max_open": max_open,
                "max_dd_rs": 0.0, "max_dd_pct": 0.0, "win_rate": None, "charges": 0.0, "years": None, "cagr_pct": None}
    d0, d1 = datetime.date.fromisoformat(done[0]["entry_date"]), datetime.date.fromisoformat(max(t["exit_date"] for t in done))
    years = max((d1 - d0).days / 365.25, 1e-9)
    cagr = (100.0 * ((realised / cap0) ** (1.0 / years) - 1.0)) if realised > 0 and years >= 0.5 else None
    return {"start": round(cap0, 2), "end": round(realised, 2), "return_pct": round(100.0 * (realised / cap0 - 1.0), 1), "cagr_pct": round(cagr, 1) if cagr is not None else None,
            "years": round(years, 1), "max_dd_rs": round(max_dd, 0), "max_dd_pct": round(max_dd_pct, 1), "taken": len(done), "skipped_slots": skipped_slots,
            "skipped_size": skipped_size, "win_rate": round(100.0 * wins / len(done), 1), "charges": round(charges, 0), "max_open": max_open}


MIN_CLUSTERS = 6


def _cluster_mean_se(trades, date_key):
    """Mean R and its cluster-robust standard error, clustering by calendar month. Trades taken in the same month share the same market, so they are
    not independent; treating them as independent (the plain t-test) overstates certainty, most for setups that fire on many stocks at once."""
    n = len(trades)
    m = sum(t["R_net"] for t in trades) / n
    groups = {}
    for t in trades:
        groups[str(t.get(date_key) or "")[:7]] = groups.get(str(t.get(date_key) or "")[:7], 0.0) + (t["R_net"] - m)
    return m, math.sqrt(sum(g * g for g in groups.values())) / n, len(groups)


def _cluster_edge_t(trades, controls):
    """t-statistic for mean(trades) - mean(controls) with month-clustered standard errors on both sides; None when there are too few months to trust."""
    if not trades or not controls or len(controls) < 2:
        return None
    mt, st_, gt = _cluster_mean_se(trades, "signal_date")
    mc, sc_, gc = _cluster_mean_se(controls, "entry_date")
    if gt < MIN_CLUSTERS or gc < MIN_CLUSTERS:
        return None
    se = math.sqrt(st_ ** 2 + sc_ ** 2)
    return (mt - mc) / se if se > 0 else None


def stats(trades, controls=None):
    """Everything in R (multiples of the risk taken), net of the cost assumptions in config.
    With controls: also the edge over matched random-day trades in the same kind of trend."""
    n = len(trades)
    if not n:
        return {"n": 0}
    r = [t["R_net"] for t in trades]
    wins, losses = [x for x in r if x > 0], [x for x in r if x <= 0]
    m = sum(r) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1)) if n > 1 else 0.0
    ordered = sorted(trades, key=lambda t: t["signal_date"])
    half = n // 2
    a, b = [t["R_net"] for t in ordered[:half]], [t["R_net"] for t in ordered[half:]]
    streak = cur = 0
    for t in ordered:
        cur = cur + 1 if t["R_net"] <= 0 else 0
        streak = max(streak, cur)
    cr = [t["R_net"] for t in (controls or [])]
    edge = round(m - sum(cr) / len(cr), 3) if len(cr) >= 2 else None
    et = _tdiff(r, cr)
    ect = _cluster_edge_t(trades, controls or [])
    return {"n": n, "control_n": len(cr), "control_exp_R": round(sum(cr) / len(cr), 3) if cr else None,
            "edge_R": edge, "edge_t": round(et, 2) if et is not None else None, "edge_t_cluster": round(ect, 2) if ect is not None else None,
            "win_pct": round(100.0 * len(wins) / n, 1), "exp_R": round(m, 3),
            "avg_win_R": round(_mean(wins), 2) if wins else 0.0, "avg_loss_R": round(_mean(losses), 2) if losses else 0.0,
            "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
            "t": round(m / (sd / math.sqrt(n)), 2) if sd > 0 else None,
            "exp_first_half": round(_mean(a), 3) if a else None, "exp_second_half": round(_mean(b), 3) if b else None,
            "avg_days": round(sum(t["days"] for t in trades) / n, 1), "worst_losing_streak": streak,
            "by_exit": {k: sum(1 for t in trades if t["reason"] == k) for k in ("target", "stop", "rule", "time")},
            "by_year": _by_year(trades),
            "first_signal": ordered[0]["signal_date"], "last_signal": ordered[-1]["signal_date"]}


def _by_year(trades):
    """Walk-forward view: each calendar year is its own untouched test window. [{year, n, exp_R}] oldest first."""
    ys = {}
    for t in trades:
        ys.setdefault(str(t["signal_date"])[:4], []).append(t["R_net"])
    return [{"year": y, "n": len(v), "exp_R": round(sum(v) / len(v), 3)} for y, v in sorted(ys.items())]


MIN_YEAR_TRADES = 10          # a year with fewer trades than this is too thin to judge
MIN_YEARS_POSITIVE = 0.6      # of the years that can be judged, at least this share must be positive after costs


def stable_across_years(st):
    """True when the result is not carried by one lucky year. Needs at least 3 judgeable years; with fewer it cannot be shown, so it does NOT pass
    (it used to pass by default, which let a thin history through unchecked)."""
    ys = [y for y in (st.get("by_year") or []) if y["n"] >= MIN_YEAR_TRADES]
    if len(ys) < 3:
        return False
    return sum(1 for y in ys if y["exp_R"] > 0) / len(ys) >= MIN_YEARS_POSITIVE


def verdict(st, f):
    """PASSED needs: a real sample; a positive result after costs in BOTH halves of the history; at least 60% of the judgeable calendar
    years positive (walk-forward: no single lucky year); and a result that
    beats matched random-day trades in the same trend (edge t above the bar), so a rising market alone cannot pass it.
    It means 'did not fail these checks on past data', not 'will work'."""
    sw = f["swing"]
    if not st or st.get("n", 0) == 0:
        return "UNTESTED"
    if (st["n"] >= sw["min_trades_to_pass"] and st["exp_R"] > 0 and (st["exp_first_half"] or 0) > 0
            and (st["exp_second_half"] or 0) > 0 and (st.get("edge_R") or 0) > 0 and ((st.get("edge_t_cluster") if st.get("edge_t_cluster") is not None else st.get("edge_t")) or 0) >= sw["min_t_to_pass"]
            and stable_across_years(st)):
        return "PASSED"
    return "TOO FEW TRADES" if st["n"] < sw["min_trades_to_pass"] else "NOT PASSED"


# ---------------------------------------------------------------- charges and planning
def delivery_charges(buy, sell, qty, ch):
    """Rough round-trip cost of a delivery (CNC) trade. The flat depository charge matters on small trades."""
    b, s = buy * qty, sell * qty
    brokerage = sum(min(t * ch["brokerage_pct"] / 100.0, ch["brokerage_cap"]) for t in (b, s))
    stt = (b + s) * ch["stt_pct"] / 100.0
    exch = (b + s) * ch["exchange_pct"] / 100.0
    sebi = (b + s) * ch["sebi_per_crore"] / 1e7
    stamp = b * ch["stamp_buy_pct"] / 100.0
    gst = (brokerage + exch + sebi) * ch["gst_pct"] / 100.0
    return round(brokerage + stt + exch + sebi + stamp + gst + ch["dp_per_sell"], 2)


HOLIDAYS = set()          # ISO dates (YYYY-MM-DD) of NSE holidays; the site build fills this from free/holidays.txt


def add_trading_days(d, n):
    """Weekends and the listed NSE holidays are skipped. A holiday that is not in the list makes the real date one day later."""
    while n > 0:
        d += datetime.timedelta(days=1)
        if d.weekday() < 5 and d.isoformat() not in HOLIDAYS:
            n -= 1
    return d


def plan_pick(sym, sig, bars, ind, i, f, rs, evidence):
    """Turn a signal into a full plan: order, size, charges, dates, reasons, rank score."""
    sw, b = f["swing"], bars[i]
    ref = sig["trigger"] if sig["entry_type"] == "stop" else b["c"]
    risk = round(ref - sig["stop"], 2)
    reward = round(sig["target"] - ref, 2)
    sd = b["d"]
    first = add_trading_days(sd, 1)
    valid_until = add_trading_days(sd, sig["valid_days"])
    # Size for the WORST fill, not the trigger: the order is a stop-limit, so it can fill anywhere up to trigger + chase_atr x ATR.
    # Sizing at the trigger made the real loss at the stop larger than the planned limit whenever the fill was above it.
    worst = sc.tick(ref + sw["chase_atr"] * sig["atr"], up=True)
    z = sc.size_position(worst, sig["stop"], f["capital"], f["max_loss_per_trade"], sw["max_position_pct"])
    shares = z["shares"] if z else 0
    ch = f["delivery_charges"]
    c_t = delivery_charges(ref, sig["target"], shares, ch) if shares else 0.0
    c_s = delivery_charges(ref, sig["stop"], shares, ch) if shares else 0.0
    gross_t = reward * shares
    share = (c_t / gross_t) if gross_t > 0 else None
    status = "OK"
    if shares < 1:
        status = "SKIP: one share already risks more than your Rs %.0f limit, or costs more than your cash limit" % f["max_loss_per_trade"]
    elif share is not None and share > sw["max_charge_share"]:
        status = "SKIP: charges would take %.0f%% of the profit at target" % (share * 100)
    # rank score 0-100: a sort key, NOT a probability
    hh = ind["hh252"][i] or b["c"]
    vavg = ind["vol50p"][i]
    vr = (b["v"] / vavg) if vavg else 1.0
    risk_pct = risk / ref * 100.0
    score = (0.35 * (rs if rs is not None else 50.0)
             + 20.0 * max(0.0, 1 - (1 - b["c"] / hh) / 0.25)
             + 20.0 * min(1.0, vr / 3.0)
             + 15.0 * min(1.0, (reward / risk) / 3.0)
             + 10.0 * max(0.0, min(1.0, 1 - (risk_pct - 3) / 7.0)))
    if sig["entry_type"] == "stop":
        entry_text = "BUY only if it trades above Rs %.2f (buy-stop), by %s" % (sig["trigger"], valid_until.isoformat())
    else:
        entry_text = "BUY at the open on %s, skip if it opens above Rs %.2f" % (first.isoformat(), b["c"] + sw["chase_atr"] * sig["atr"])
    rule = ("Sell on a close above the 5-day average (about Rs %.2f now), or at the stop, or by day %d" % (ind["sma5"][i], sig["max_days"])
            if sig["exit_rule"] == "sma5" else
            "Sell on a close below the 50-day average (about Rs %.2f now), or at the stop Rs %.2f, or after day %d. Target Rs %.2f is only a guide" % (ind["sma50"][i], sig["stop"], sig["max_days"], sig["target"])
            if sig["exit_rule"] == "sma50" else "Target Rs %.2f, stop Rs %.2f, or exit by day %d, whichever comes first" % (sig["target"], sig["stop"], sig["max_days"]))
    return {"symbol": sym, "setup": sig["setup"], "setup_label": SETUP_LABEL[sig["setup"]], "signal_date": sd.isoformat(),
            "close": round(b["c"], 2), "entry_type": sig["entry_type"], "trigger": sig["trigger"], "entry_ref": round(ref, 2),
            "entry_text": entry_text, "stop": sig["stop"], "target": sig["target"], "target_is_guide": not sig["use_target"],
            "risk_per_share": risk, "risk_pct": round(risk_pct, 2), "reward_risk": round(reward / risk, 2),
            "valid_days": sig["valid_days"], "valid_until": valid_until.isoformat(), "max_days": sig["max_days"],
            "review_by": add_trading_days(first, sig["max_days"] - 1).isoformat(), "exit_rule": sig["exit_rule"], "rule_text": rule,
            "atr": sig["atr"], "shares": shares, "cost": z["cost"] if z else 0.0, "max_loss": z["max_loss"] if z else 0.0,
            "worst_entry": worst, "loss_at_trigger": round(risk * shares, 2),
            "charges_if_target": c_t, "charges_if_stop": c_s,
            "net_if_target": round(gross_t - c_t, 2) if shares else 0.0, "net_if_stop": round(-risk * shares - c_s, 2) if shares else 0.0,
            "rs": None if rs is None else round(rs), "vol_ratio": round(vr, 2), "score": round(score, 1),
            "evidence": evidence, "reasons": sig["reasons"], "status": status}


# ---------------------------------------------------------------- liquidity ranking and RS from the cheap first pass
def liquid_rank(data, symbols, f):
    """Stage 1 (closes only). Returns [(traded_value, sym)] most liquid first, after the price/liquidity filters."""
    sw, out = f["swing"], []
    cap = sw.get("max_price") or f["capital"] * sw["max_position_pct"] / 100.0
    for s in symbols:
        ser = data.get(s)
        if not ser:
            continue
        meta = ser.get("meta") or {}
        price = meta.get("regularMarketPrice")
        vol = meta.get("regularMarketVolume")
        if price is None:
            cl = [c for c in ser["c"] if c is not None]
            price = cl[-1] if cl else None
        if price is None or price < f["min_price"] or price > cap:
            continue
        tv = price * vol if vol else 0.0
        if vol is not None and tv < sw["min_traded_value"] / 5.0:     # a loose floor: the 20-day test happens later
            continue
        out.append((tv, s))
    out.sort(reverse=True)
    return out


# ---------------------------------------------------------------- paper journal for swing trades
JCOLS = ["id", "signal_date", "symbol", "setup", "entry_type", "trigger", "stop", "target", "use_target", "exit_rule",
         "valid_days", "max_days", "atr", "shares", "status", "entry_date", "entry", "exit_date", "exit", "exit_reason",
         "days", "gross_pnl", "charges", "net_pnl", "max_loss"]
JNUM = {"trigger", "stop", "target", "atr", "entry", "exit", "gross_pnl", "charges", "net_pnl", "max_loss"}


def jload(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        for k in ("id", "valid_days", "max_days", "shares", "days"):
            r[k] = int(r[k]) if r.get(k, "") != "" else None
        for k in JNUM:
            r[k] = float(r[k]) if r.get(k, "") != "" else None
        r["use_target"] = r.get("use_target") == "True"
    return rows


def jsave(path, rows):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=JCOLS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in JCOLS})


def jadd(rows, pick, f):
    """(row, None) or (None, why). Refuses a second open idea in the same stock and more than max_open_positions."""
    if pick["status"] != "OK":
        return None, pick["status"]
    live = [r for r in rows if r["status"] in ("PENDING", "OPEN")]
    if any(r["symbol"] == pick["symbol"] for r in live):
        return None, "%s already has a live paper idea" % pick["symbol"]
    if len(live) >= f["swing"]["max_open_positions"]:
        return None, "already %d live paper ideas (max_open_positions)" % len(live)
    if any(r["symbol"] == pick["symbol"] and r["signal_date"] == pick["signal_date"] for r in rows):
        return None, "%s from this screen is already logged" % pick["symbol"]
    row = {"id": max([r["id"] for r in rows] or [0]) + 1, "signal_date": pick["signal_date"], "symbol": pick["symbol"],
           "setup": pick["setup"], "entry_type": pick["entry_type"], "trigger": pick["trigger"], "stop": pick["stop"],
           "target": pick["target"], "use_target": not pick["target_is_guide"], "exit_rule": pick["exit_rule"] or "",
           "valid_days": pick["valid_days"], "max_days": pick["max_days"], "atr": pick["atr"], "shares": pick["shares"],
           "status": "PENDING", "max_loss": pick["max_loss"]}
    rows.append(row)
    return row, None


def jsettle(row, bars, f):
    """Replay a logged idea on the daily bars. Returns an update dict (status may stay PENDING / OPEN)."""
    idx = {b["d"].isoformat(): k for k, b in enumerate(bars)}
    i = idx.get(row["signal_date"])
    if i is None:
        return {}, "no bar for the signal date %s" % row["signal_date"]
    ind = indicators(bars)
    sig = {"setup": row["setup"], "entry_type": row["entry_type"], "trigger": row["trigger"], "stop": row["stop"],
           "target": row["target"], "use_target": row["use_target"], "exit_rule": row["exit_rule"] or None,
           "valid_days": row["valid_days"], "max_days": row["max_days"], "atr": row["atr"]}
    t = simulate(bars, ind, sig, i, f)
    if t["status"] == "CLOSED":
        gross = round((t["exit"] - t["entry"]) * row["shares"], 2)
        ch = delivery_charges(t["entry"], t["exit"], row["shares"], f["delivery_charges"])
        return {"status": "CLOSED", "entry_date": t["entry_date"], "entry": t["entry"], "exit_date": t["exit_date"],
                "exit": t["exit"], "exit_reason": t["reason"], "days": t["days"], "gross_pnl": gross, "charges": ch,
                "net_pnl": round(gross - ch, 2)}, None
    if t["status"] == "OPEN":
        return {"status": "OPEN", "entry_date": t["entry_date"], "entry": t["entry"], "days": t["days"]}, None
    if t["status"] == "EXPIRED":
        return {"status": "EXPIRED", "exit_reason": t.get("why", "never triggered")}, None
    return {}, None


def jsummary(rows):
    closed = [r for r in rows if r["status"] == "CLOSED"]
    out = {"ideas": len(rows), "pending": sum(1 for r in rows if r["status"] == "PENDING"),
           "open": sum(1 for r in rows if r["status"] == "OPEN"), "expired": sum(1 for r in rows if r["status"] == "EXPIRED"),
           "closed": len(closed)}
    if closed:
        wins = [r for r in closed if r["net_pnl"] > 0]
        out.update({"wins": len(wins), "win_rate": round(100.0 * len(wins) / len(closed), 1),
                    "gross": round(sum(r["gross_pnl"] for r in closed), 2), "charges": round(sum(r["charges"] for r in closed), 2),
                    "net": round(sum(r["net_pnl"] for r in closed), 2),
                    "avg_days": round(sum(r["days"] for r in closed) / len(closed), 1),
                    "by_setup": {s: round(sum(r["net_pnl"] for r in closed if r["setup"] == s), 2) for s in sorted({r["setup"] for r in closed})}})
    return out


# ---------------------------------------------------------------- HTML report (one file, no internet needed)
def _e(x):
    return html.escape(str(x))


def render_html(doc):
    rows = []
    for k, p in enumerate(doc["picks"], 1):
        ev = p.get("evidence")
        ev_txt = ("%s: %d trades, %+.2fR per trade (edge over control %s), win %.0f%%, edge t %s"
                  % (ev["verdict"], ev["n"], ev["exp_R"], "%+.2fR" % ev["edge_R"] if ev.get("edge_R") is not None else "n/a",
                     ev["win_pct"], ev.get("edge_t") if ev.get("edge_t") is not None else "n/a")
                  if ev and ev.get("n") else "UNTESTED on your data (run: python run.py swing-backtest)")
        cls = "ok" if p["status"] == "OK" else "skip"
        rows.append(
            "<tr class='%s'><td>%d</td><td><b>%s</b><br><small>%s</small></td><td>%s<br><small>%s</small></td>"
            "<td>%s</td><td>Rs %.2f<br><small>%.1f%% below entry</small></td><td>Rs %.2f%s<br><small>R:R 1:%.1f</small></td>"
            "<td>%d days<br><small>review by %s</small></td><td>%s</td><td>%s</td><td>%.0f<br><small>RS %s</small></td></tr>"
            "<tr class='why %s'><td></td><td colspan='8'><small><b>Why:</b> %s<br><b>Plan:</b> %s<br><b>Evidence:</b> %s<br>%s</small></td></tr>"
            % (cls, k, _e(p["symbol"]), _e(p["setup_label"]), _e(p["entry_text"]), _e("signal day " + p["signal_date"] + ", close Rs %.2f" % p["close"]),
               "" if p["entry_type"] == "open" else "stop-buy", p["stop"], p["risk_pct"], p["target"],
               " (guide)" if p["target_is_guide"] else "", p["reward_risk"], p["max_days"], _e(p["review_by"]),
               ("%d sh = Rs %.0f<br><small>risk Rs %.0f</small>" % (p["shares"], p["cost"], p["max_loss"])) if p["shares"] else "<small>cannot size</small>",
               ("if target Rs %+.0f<br>if stop Rs %+.0f<br><small>after ~Rs %.0f charges</small>" % (p["net_if_target"], p["net_if_stop"], p["charges_if_target"])) if p["shares"] else "-",
               p["score"], "-" if p["rs"] is None else p["rs"], cls,
               _e("; ".join(p["reasons"])), _e(p["rule_text"]), _e(ev_txt), "" if p["status"] == "OK" else "<b>" + _e(p["status"]) + "</b>"))
    body = "".join(rows) or "<tr><td colspan='10'>No stock met the rules today. That is a normal result: do not force a trade.</td></tr>"
    return """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Swing screen %(date)s</title><style>
:root{--bg:#fff;--fg:#1a1a1a;--mut:#666;--line:#ddd;--ok:#eefaf0;--skip:#f4f4f4;--warn:#fff4e0}
@media (prefers-color-scheme:dark){:root{--bg:#15171a;--fg:#e8e8e8;--mut:#a0a0a0;--line:#333;--ok:#16261b;--skip:#202225;--warn:#33280f}}
body{font:14px/1.45 system-ui,sans-serif;background:var(--bg);color:var(--fg);margin:16px}
h1{font-size:20px;margin:0 0 4px}.box{border:1px solid var(--line);border-radius:6px;padding:8px 12px;margin:10px 0}
.warn{background:var(--warn)}table{border-collapse:collapse;width:100%%}th,td{border:1px solid var(--line);padding:6px 8px;vertical-align:top;text-align:left}
tr.ok{background:var(--ok)}tr.skip{background:var(--skip);opacity:.8}small{color:var(--mut)}.wrap{overflow-x:auto}
</style></head><body><h1>Swing screen for %(date)s</h1>
<div class="box">Market: <b>%(regime)s</b>%(regnote)s. Universe: %(universe)d stocks, %(ranked)d checked in detail. Data: Yahoo Finance daily bars as of the close of %(date)s.
Orders are for the NEXT sessions: check each price in your broker before acting.</div>
<div class="box warn">Screening ideas that fit stated rules, not advice or a prediction. Stops can fill worse than shown (gaps). Targets are not promises.
Past statistics use today's NSE list (survivorship bias) and free data. Paper trade first. If you share any pick with a client, it is a research recommendation under SEBI's rules: keep the rationale, disclosures and records your registration requires.</div>
<div class="wrap"><table><tr><th>#</th><th>Stock / setup</th><th>Entry</th><th>Type</th><th>Stop</th><th>Target</th><th>Duration</th><th>Size</th><th>Net outcome</th><th>Score</th></tr>%(body)s</table></div>
<p><small>Score (0-100) ranks today's ideas by relative strength, nearness to the 52-week high, volume, reward-to-risk and tightness of risk. It is a sort key, not a probability.
Generated %(gen)s IST.</small></p></body></html>""" % {
        "date": _e(doc["signal_date"]), "regime": _e(doc["regime"]), "regnote": _e(doc.get("regime_note", "")),
        "universe": doc["counts"]["universe"], "ranked": doc["counts"]["detailed"], "body": body, "gen": _e(doc["as_of"])}
