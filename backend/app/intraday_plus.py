"""Multi-signal intraday engine (5-minute bars, 15-minute confirmation), long AND short.

Design: `prepare(bars)` computes indicator arrays once; `evaluate(bars, ind, k, cfg, ctx)` judges the CLOSED bar k.
The live screener calls it for the latest bar; the back-tester calls it for every bar of every past day, so the
rules that were tested are exactly the rules that are shown. Nothing here looks at a bar after k.

Triggers (any one, and all agreeing on direction):  ORB (opening-range break), VWAP break, EMA 9/21 cross, Supertrend flip.
Confirmation checks (6): VWAP side, EMA trend, Supertrend, MACD histogram, RSI band, relative volume. A minimum number must pass.
The 15-minute trend must not oppose. A nearby support/resistance level that leaves less than `min_room_r` of room rejects the idea.
The score is a RANK score (0-100), not a probability.
"""
import datetime
import math
from typing import Dict, List, Optional, Tuple

from . import ta

OPEN_T = datetime.time(9, 15)
CLOSE_T = datetime.time(15, 30)
BAR_MIN = 5
TICK = 0.05

STRATEGY_NAMES = {"ORB": "Opening Range Breakout", "VWAP": "VWAP Break", "EMAX": "EMA 9/21 Cross", "ST": "Supertrend Flip", "GAP": "Gap & Go (early mover)"}

DEFAULT_CFG = {
    "or_minutes": 15, "atr_mult": 1.5, "t1_r": 1.5, "t2_r": 2.5, "min_rr": 1.5,
    "min_confirmations": 5, "min_rel_volume": 1.2, "min_room_r": 1.0, "max_signal_age_bars": 3,
    "max_stop_pct": 3.0, "allow_short": True, "max_day_move_pct": 6.0, "max_vwap_ext_pct": 3.5, "gap_min_pct": 1.5, "gap_max_pct": 6.0, "gap_min_rvol": 3.0, "gap_t1_r": 2.0, "gap_t2_r": 3.0, "early_until": "11:00", "rsi_len": 14, "st_len": 10, "st_mult": 3.0,
    "no_entries_after": "15:00", "flat_by": "15:10",
}


def tick_up(x):
    return round(math.ceil(round(x / TICK, 6)) * TICK, 2)


def tick_down(x):
    return round(math.floor(round(x / TICK, 6)) * TICK, 2)


def hhmm(text: str) -> datetime.time:
    h, m = str(text).split(":")
    return datetime.time(int(h), int(m))


# ---------------------------------------------------------------- bars
def bars_from_series(series: Dict, cutoff: Optional[datetime.datetime] = None) -> List[Dict]:
    """Engine/Upstox series dict (epoch seconds) -> list of complete 5-minute session bars in IST, oldest first."""
    ist = datetime.timedelta(hours=5, minutes=30)
    seen = {}
    if not series or not series.get("t") or not series.get("c"):
        return []
    for i, ts in enumerate(series.get("t", [])):
        c = series["c"][i] if i < len(series["c"]) else None
        if c is None:
            continue
        start = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).replace(tzinfo=None) + ist
        if start.second or start.minute % BAR_MIN or not (OPEN_T <= start.time() < CLOSE_T):
            continue
        if cutoff is not None and start + datetime.timedelta(minutes=BAR_MIN) > cutoff:
            continue
        h = series["h"][i] if series.get("h") else c
        l = series["l"][i] if series.get("l") else c
        o = series["o"][i] if series.get("o") else c
        if h is None or l is None or o is None or min(o, h, l, c) <= 0 or h < l:
            continue
        seen[start] = {"start": start, "o": float(o), "h": float(h), "l": float(l), "c": float(c), "v": float((series.get("v") or [0] * (i + 1))[i] or 0)}
    return [seen[k] for k in sorted(seen)]


def day_slot(day: datetime.date, k: int) -> datetime.datetime:
    return datetime.datetime.combine(day, OPEN_T) + datetime.timedelta(minutes=BAR_MIN * k)


# ---------------------------------------------------------------- indicators
def prepare(bars: List[Dict], cfg: Dict) -> Dict:
    n = len(bars)
    h = [b["h"] for b in bars]
    l = [b["l"] for b in bars]
    c = [b["c"] for b in bars]
    v = [b["v"] for b in bars]
    days = [b["start"].date() for b in bars]
    ind = {"n": n, "days": days}
    ind["ema9"], ind["ema21"] = ta.ema(c, 9), ta.ema(c, 21)
    ind["rsi"] = ta.rsi(c, cfg["rsi_len"])
    ind["macd_hist"] = ta.macd(c)[2]
    ind["atr"] = ta.atr(h, l, c, 14)
    ind["st_line"], ind["st_dir"] = ta.supertrend(h, l, c, cfg["st_len"], cfg["st_mult"])
    ind["vwap"] = ta.session_vwap(h, l, c, v, days)
    # per-day structure: first index of each day, bar-of-day number, running cumulative volume
    first, bod, cumv, day_first = {}, [0] * n, [0.0] * n, [0] * n
    run = 0.0
    for i in range(n):
        d = days[i]
        if d not in first:
            first[d] = i
            run = 0.0
        run += v[i]
        bod[i], cumv[i], day_first[i] = i - first[d], run, first[d]
    ind["first"], ind["bod"], ind["cumv"], ind["day_first"] = first, bod, cumv, day_first
    ind["day_list"] = sorted(first)
    # a day is "contiguous" up to bar i when bar-of-day numbers match their clock slots (no missing bars)
    ok = [True] * n
    for i in range(n):
        slot = ((bars[i]["start"].hour * 60 + bars[i]["start"].minute) - (OPEN_T.hour * 60 + OPEN_T.minute)) // BAR_MIN
        ok[i] = slot == bod[i] and (i == 0 or days[i] != days[i - 1] or ok[i - 1])
    ind["contig"] = ok
    ind["htf"] = _htf_direction(bars, days, cfg)
    return ind


def _htf_direction(bars, days, cfg) -> List[int]:
    """+1 / -1 / 0 from COMPLETED 15-minute candles only (EMA9 vs EMA21 and Supertrend must agree)."""
    n = len(bars)
    groups = []                      # [day, group_no, o,h,l,c, bars_in_group]
    gid_of = [None] * n
    for i, b in enumerate(bars):
        minutes = b["start"].hour * 60 + b["start"].minute - (OPEN_T.hour * 60 + OPEN_T.minute)
        key = (days[i], minutes // 15)
        if not groups or groups[-1][0] != key:
            groups.append([key, b["o"], b["h"], b["l"], b["c"], 1])
        else:
            g = groups[-1]
            g[3], g[2], g[4], g[5] = min(g[3], b["l"]), max(g[2], b["h"]), b["c"], g[5] + 1
        gid_of[i] = len(groups) - 1
    full = [g[5] == 3 for g in groups]
    c15 = [g[4] for g in groups]
    h15 = [g[2] for g in groups]
    l15 = [g[3] for g in groups]
    e9, e21 = ta.ema(c15, 9), ta.ema(c15, 21)
    _, sd = ta.supertrend(h15, l15, c15, cfg["st_len"], cfg["st_mult"])
    state = []
    for j in range(len(groups)):
        if e9[j] is None or e21[j] is None or not sd[j]:
            state.append(0)
        elif e9[j] > e21[j] and sd[j] == 1:
            state.append(1)
        elif e9[j] < e21[j] and sd[j] == -1:
            state.append(-1)
        else:
            state.append(0)
    out = [0] * n
    for i in range(n):
        g = gid_of[i]
        use = g if full[g] else g - 1                 # the group still forming does not count
        out[i] = state[use] if use >= 0 else 0
    return out


# ---------------------------------------------------------------- support / resistance
def _levels(bars, ind, k) -> List[Tuple[float, str]]:
    """Support/resistance candidates known at the close of bar k: prior day H/L, today's range so far, opening range, swing pivots."""
    out = []
    day = ind["days"][k]
    f = ind["first"][day]
    di = ind["day_list"].index(day)
    if di > 0:
        pd = ind["day_list"][di - 1]
        a, b = ind["first"][pd], f - 1
        out += [(max(x["h"] for x in bars[a:b + 1]), "previous-day high"), (min(x["l"] for x in bars[a:b + 1]), "previous-day low")]
    if k > f:
        out += [(max(x["h"] for x in bars[f:k]), "today's high so far"), (min(x["l"] for x in bars[f:k]), "today's low so far")]
    for j in range(max(f + 1, k - 40), k - 1):          # 3-bar fractal pivots, confirmed (a later bar exists on each side)
        if bars[j]["h"] > bars[j - 1]["h"] and bars[j]["h"] > bars[j + 1]["h"]:
            out.append((bars[j]["h"], "swing high"))
        if bars[j]["l"] < bars[j - 1]["l"] and bars[j]["l"] < bars[j + 1]["l"]:
            out.append((bars[j]["l"], "swing low"))
    return out


def or_levels(bars, ind, k, n_range):
    f = ind["first"][ind["days"][k]]
    if k - f + 1 <= n_range:
        return None, None
    seg = bars[f:f + n_range]
    return max(x["h"] for x in seg), min(x["l"] for x in seg)


def rel_volume(ind, k) -> Optional[float]:
    """Volume so far today versus the average volume at the same time on up to 5 earlier days. None if there is no baseline."""
    b = ind["bod"][k]
    di = ind["day_list"].index(ind["days"][k])
    base = []
    for pd in ind["day_list"][max(0, di - 5):di]:
        idx = ind["first"][pd] + b
        if idx < ind["n"] and ind["days"][idx] == pd:
            base.append(ind["cumv"][idx])
    if len(base) < 2:
        return None
    avg = sum(base) / len(base)
    return ind["cumv"][k] / avg if avg > 0 else None


# ---------------------------------------------------------------- the signal
def evaluate(bars: List[Dict], ind: Dict, k: int, cfg: Dict, ctx: Optional[Dict] = None) -> Tuple[Optional[Dict], str]:
    """Judge the closed bar k. Returns (signal or None, reason it was rejected / why nothing fired)."""
    ctx = ctx or {}
    n_range = cfg["or_minutes"] // BAR_MIN
    age = cfg["max_signal_age_bars"]
    day = ind["days"][k]
    f = ind["first"][day]
    if not ind["contig"][k]:
        return None, "a 5-minute bar is missing today"
    if k - f + 1 < n_range + 1:
        return None, "opening range not complete"
    t_end = bars[k]["start"] + datetime.timedelta(minutes=BAR_MIN)
    if t_end.time() > hhmm(cfg["no_entries_after"]) and t_end.date() == day:
        return None, "after the last entry time"
    need = ("ema9", "ema21", "rsi", "macd_hist", "atr")
    if any(ind[x][k] is None for x in need) or not ind["st_dir"][k] or ind["vwap"][k] is None:
        return None, "not enough bars for the indicators yet"
    c = [b["c"] for b in bars]
    atr = ind["atr"][k]
    orh, orl = or_levels(bars, ind, k, n_range)
    window = range(max(f + n_range, k - age + 1), k + 1)

    trig = {1: [], -1: []}
    # ORB: first close beyond the range that happened inside the window and still holds
    for d, hit in ((1, lambda j: c[j] > orh), (-1, lambda j: c[j] < orl)):
        first_break = next((j for j in range(f + n_range, k + 1) if hit(j)), None)
        if first_break is not None and first_break in window and all(hit(j) for j in range(first_break, k + 1)):
            trig[d].append(("ORB", first_break))
    for j in window:
        if j - 1 < f or ind["vwap"][j] is None or ind["vwap"][j - 1] is None:
            continue
        if c[j - 1] <= ind["vwap"][j - 1] and c[j] > ind["vwap"][j] and all(c[x] > ind["vwap"][x] for x in range(j, k + 1)):
            trig[1].append(("VWAP", j))
        if c[j - 1] >= ind["vwap"][j - 1] and c[j] < ind["vwap"][j] and all(c[x] < ind["vwap"][x] for x in range(j, k + 1)):
            trig[-1].append(("VWAP", j))
        e9, e21, p9, p21 = ind["ema9"][j], ind["ema21"][j], ind["ema9"][j - 1], ind["ema21"][j - 1]
        if None not in (e9, e21, p9, p21):
            if p9 <= p21 and e9 > e21 and ind["ema9"][k] > ind["ema21"][k]:
                trig[1].append(("EMAX", j))
            if p9 >= p21 and e9 < e21 and ind["ema9"][k] < ind["ema21"][k]:
                trig[-1].append(("EMAX", j))
        if ind["st_dir"][j - 1] and ind["st_dir"][j] != ind["st_dir"][j - 1] and ind["st_dir"][k] == ind["st_dir"][j]:
            trig[ind["st_dir"][j]].append(("ST", j))
    longs, shorts = trig[1], trig[-1]
    if longs and shorts:
        return None, "conflicting triggers (long and short)"
    if not longs and not shorts:
        return None, "no trigger on the last %d bars" % age
    d = 1 if longs else -1
    if d == -1 and not cfg["allow_short"]:
        return None, "short signals are switched off"
    trigs = trig[d]
    close = c[k]
    # chase protection: a stock that has already run far today is a late entry whatever the 5-minute indicators say
    dm, cap = ctx.get("day_change_pct"), cfg.get("max_day_move_pct")
    if cap and dm is not None and dm * d > cap:
        return None, "already %+.1f%% on the day, past your %.1f%% chase limit: a late entry with poor reward for the risk" % (dm, cap)
    vw, capv = ind["vwap"][k], cfg.get("max_vwap_ext_pct")
    if capv and vw and (close - vw) / vw * 100.0 * d > capv:
        return None, "price is %.1f%% away from VWAP, past your %.1f%% limit: stretched" % ((close - vw) / vw * 100.0 * d, capv)

    # confirmation checks
    rel = rel_volume(ind, k)
    rsi = ind["rsi"][k]
    checks = {
        "VWAP side": (close > ind["vwap"][k]) if d == 1 else (close < ind["vwap"][k]),
        "EMA 9/21 trend": (ind["ema9"][k] > ind["ema21"][k]) if d == 1 else (ind["ema9"][k] < ind["ema21"][k]),
        "Supertrend": ind["st_dir"][k] == d,
        "MACD histogram": (ind["macd_hist"][k] > 0) if d == 1 else (ind["macd_hist"][k] < 0),
        "RSI band": (50 <= rsi <= 78) if d == 1 else (22 <= rsi <= 50),
        "Relative volume": rel is not None and rel >= cfg["min_rel_volume"],
    }
    passed = sum(1 for x in checks.values() if x)
    if passed < cfg["min_confirmations"]:
        failed = ", ".join(name for name, ok in checks.items() if not ok)
        return None, "only %d of 6 confirmations (failed: %s)" % (passed, failed)
    htf = ind["htf"][k]
    if htf == -d:
        return None, "the 15-minute trend opposes the trade"

    # levels: ATR stop, targets, room to the next opposing support/resistance
    if atr <= 0:
        return None, "zero ATR"
    entry = round(close, 2)
    risk = cfg["atr_mult"] * atr
    stop = tick_down(entry - risk) if d == 1 else tick_up(entry + risk)
    risk = abs(entry - stop)
    if risk <= 0 or stop <= 0:
        return None, "stop could not be placed"
    if risk / entry * 100 > cfg["max_stop_pct"]:
        return None, "stop is %.1f%% of price, wider than the %.1f%% limit" % (risk / entry * 100, cfg["max_stop_pct"])
    r1 = max(cfg["t1_r"], cfg["min_rr"])
    r2 = max(cfg["t2_r"], r1 + 0.5)
    t1 = tick_up(entry + r1 * risk) if d == 1 else tick_down(entry - r1 * risk)
    t2 = tick_up(entry + r2 * risk) if d == 1 else tick_down(entry - r2 * risk)
    lv = _levels(bars, ind, k)
    if orh is not None:
        lv += [(orh, "opening-range high"), (orl, "opening-range low")]
    opp = [(p, nm) for p, nm in lv if (p > entry + 1e-9 if d == 1 else p < entry - 1e-9)]
    sup = [(p, nm) for p, nm in lv if (p < entry - 1e-9 if d == 1 else p > entry + 1e-9)]
    near = (min(opp, key=lambda x: x[0] - entry) if d == 1 else min(opp, key=lambda x: entry - x[0])) if opp else None
    room = abs(near[0] - entry) / risk if near else None
    if room is not None and room < cfg["min_room_r"]:
        return None, "%s Rs %.2f is only %.1fR away" % (near[1], near[0], room)
    nsup = (max(sup, key=lambda x: x[0]) if d == 1 else min(sup, key=lambda x: x[0])) if sup else None

    # rank score components (each 0..1)
    bar = bars[k]
    rng = bar["h"] - bar["l"]
    loc = ((bar["c"] - bar["l"]) / rng if d == 1 else (bar["h"] - bar["c"]) / rng) if rng > 0 else 0.5
    first_trig = min(j for _, j in trigs)
    fresh = 1 - (k - first_trig) / max(1, age)
    level = orh if d == 1 else orl
    beyond = (abs(close - level) / atr) if level is not None else 0.0
    trend = min(1.0, abs(ind["ema9"][k] - ind["ema21"][k]) / (0.8 * atr)) * 0.6 + (0.4 if ind["st_dir"][k] == d else 0.0)
    vol_s = min(1.0, (rel or 0.0) / 3.0)
    mom = min(1.0, abs(ind["macd_hist"][k]) / (0.15 * atr)) * 0.5 + (_rsi_pref(rsi, d)) * 0.5
    brk = 0.4 * loc + 0.3 * min(1.0, beyond / 0.5) + 0.3 * max(0.0, fresh)
    rs_diff = None
    if ctx.get("day_change_pct") is not None and ctx.get("nifty_change_pct") is not None:
        rs_diff = (ctx["day_change_pct"] - ctx["nifty_change_pct"]) * d
    rs = 0.5 if rs_diff is None else (max(-1.0, min(1.0, rs_diff / 2.0)) + 1) / 2
    rr_s = 1.0 if room is None else min(1.0, room / 3.0)
    htf_s = 1.0 if htf == d else 0.4
    parts = {"Trend strength": (trend, 20), "Volume confirmation": (vol_s, 15), "Momentum": (mom, 15), "Breakout quality": (brk, 15),
             "Relative strength": (rs, 10), "Risk-reward / room": (rr_s, 10), "15-min confirmation": (htf_s, 15)}
    score = sum(v * w for v, w in parts.values())
    names = [nm for nm, _ in sorted({(x, j) for x, j in trigs}, key=lambda z: -z[1])]
    primary = ["ORB", "VWAP", "EMAX", "ST"]
    primary = next(p for p in primary if p in names)
    why = []
    why.append({"ORB": "Closed %s the %d-minute opening range (Rs %.2f), %.2f ATR beyond it" % ("above" if d == 1 else "below", cfg["or_minutes"], level or 0, beyond),
                "VWAP": "Closed %s VWAP Rs %.2f on a fresh cross" % ("above" if d == 1 else "below", ind["vwap"][k]),
                "EMAX": "EMA 9 crossed %s EMA 21 and holds" % ("above" if d == 1 else "below"),
                "ST": "Supertrend flipped to %s" % ("up" if d == 1 else "down")}[primary])
    extra = [STRATEGY_NAMES[x] for x in primary_order(names) if x != primary]
    if extra:
        why.append("Also triggered: " + ", ".join(extra))
    why.append("%d of 6 confirmations: %s" % (passed, "; ".join(nm for nm, ok in checks.items() if ok)))
    why.append("RSI %.0f, relative volume %s, 15-minute trend %s" % (rsi, "n/a" if rel is None else "%.1fx" % rel, "up" if htf == 1 else "down" if htf == -1 else "neutral"))
    why.append("Stop %.1f x ATR (ATR Rs %.2f); %s" % (cfg["atr_mult"], atr, ("nearest %s Rs %.2f is %.1fR away" % (near[1], near[0], room)) if near else "no resistance/support in the way on today's chart" ))
    if nsup:
        why.append("Nearest %s Rs %.2f" % (nsup[1], nsup[0]))
    return {
        "direction": "BUY" if d == 1 else "SELL", "d": d, "bar_index": k, "bar_start": bars[k]["start"], "signal_time": t_end,
        "entry": entry, "stop": stop, "target1": t1, "target2": t2, "risk_per_share": round(risk, 2),
        "rr1": round(r1, 2), "rr2": round(r2, 2), "atr": round(atr, 2),
        "strategy": STRATEGY_NAMES[primary], "strategy_code": primary, "strategies": [STRATEGY_NAMES[x] for x in primary_order(names)],
        "timeframe": "5-minute (15-minute confirmation)", "score": round(score, 1),
        "score_parts": {nm: round(v * w, 1) for nm, (v, w) in parts.items()}, "score_max": {nm: w for nm, (_, w) in parts.items()},
        "checks": {nm: bool(ok) for nm, ok in checks.items()}, "rsi": round(rsi, 1), "rel_volume": None if rel is None else round(rel, 2),
        "vwap": round(ind["vwap"][k], 2), "htf": htf, "room_r": None if room is None else round(room, 2),
        "or_high": orh, "or_low": orl, "reasons": why,
    }, ""


def evaluate_gap(bars: List[Dict], ind: Dict, k: int, cfg: Dict, ctx: Optional[Dict] = None) -> Tuple[Optional[Dict], str]:
    """EARLY MOVER ('gap and go'). Every rule below must be true, otherwise there is no idea:
    a real gap (not too small, not exhausted), unusual volume for this time of day, the gap is holding, price is on the right side of VWAP
    and in the strong part of the day's range, a fresh close beyond the opening range, and the stock is not yet past the chase limit.
    Only before cfg['early_until']. Works from the 4th candle, so it does not need the long-warm-up indicators."""
    ctx = ctx or {}
    n_range = cfg["or_minutes"] // BAR_MIN
    age = cfg["max_signal_age_bars"]
    day = ind["days"][k]
    f = ind["first"][day]
    if not ind["contig"][k]:
        return None, "a 5-minute bar is missing today"
    if k - f + 1 < n_range + 1:
        return None, "opening range not complete"
    t_end = bars[k]["start"] + datetime.timedelta(minutes=BAR_MIN)
    if t_end.time() > hhmm(cfg["early_until"]) and t_end.date() == day:
        return None, "after the early-mover window (%s)" % cfg["early_until"]
    pc, rv = ctx.get("prev_close"), ctx.get("rvol")
    if not pc:
        return None, "previous close unknown"
    c = [b["c"] for b in bars]
    day_bars = bars[f:k + 1]
    o_day = bars[f]["o"]
    gap = (o_day / pc - 1) * 100.0
    d = 1 if gap > 0 else -1
    g = abs(gap)
    if g < cfg["gap_min_pct"]:
        return None, "gap is %+.1f%%, below the %.1f%% needed for an early mover" % (gap, cfg["gap_min_pct"])
    if g > cfg["gap_max_pct"]:
        return None, "gap is %+.1f%%, bigger than %.1f%%: exhaustion and circuit risk, not an entry" % (gap, cfg["gap_max_pct"])
    if d == -1 and not cfg["allow_short"]:
        return None, "short signals are switched off"
    if rv is None or rv < cfg["gap_min_rvol"]:
        return None, "volume is only %s normal for this time, below the %.1fx needed" % ("n/a" if rv is None else "%.1fx" % rv, cfg["gap_min_rvol"])
    close = c[k]
    day_move = (close / pc - 1) * 100.0
    if day_move * d <= 0:
        return None, "price has fallen back through the previous close"
    cap = cfg.get("max_day_move_pct")
    if cap and day_move * d > cap:
        return None, "already %+.1f%% on the day, past your %.1f%% chase limit" % (day_move, cap)
    hi, lo = max(b["h"] for b in day_bars), min(b["l"] for b in day_bars)
    gap_half = pc + 0.5 * (o_day - pc)
    if (d == 1 and lo <= gap_half) or (d == -1 and hi >= gap_half):
        return None, "the gap is filling: price traded back through half of the gap"
    vw = ind["vwap"][k]
    if vw is None or (close <= vw if d == 1 else close >= vw):
        return None, "price is on the wrong side of VWAP"
    loc = (close - lo) / (hi - lo) if hi > lo else 0.5
    loc = loc if d == 1 else 1 - loc
    if loc < 0.6:
        return None, "price is only in the %d%% mark of today's range, not strong enough" % round(loc * 100)
    orh, orl = or_levels(bars, ind, k, n_range)
    if orh is None:
        return None, "opening range unknown"
    level = orh if d == 1 else orl
    hit = (lambda j: c[j] > orh) if d == 1 else (lambda j: c[j] < orl)
    window = range(max(f + n_range, k - age + 1), k + 1)
    first_break = next((j for j in range(f + n_range, k + 1) if hit(j)), None)
    if first_break is None or first_break not in window or not all(hit(j) for j in range(first_break, k + 1)):
        return None, "no fresh close beyond the opening range in the last %d candles" % age
    entry = round(close, 2)
    stop = tick_down(orl) if d == 1 else tick_up(orh)
    risk = abs(entry - stop)
    if risk <= 0 or (d == 1 and stop >= entry) or (d == -1 and stop <= entry):
        return None, "stop could not be placed"
    if risk / entry * 100 > cfg["max_stop_pct"]:
        return None, "stop (opening-range %s) is %.1f%% away, wider than the %.1f%% limit" % ("low" if d == 1 else "high", risk / entry * 100, cfg["max_stop_pct"])
    if risk / entry * 100 < 0.15:
        return None, "stop is only %.2f%% away: too tight, noise would stop it out" % (risk / entry * 100)
    r1, r2 = max(cfg["gap_t1_r"], cfg["min_rr"]), max(cfg["gap_t2_r"], cfg["gap_t1_r"] + 0.5)
    t1 = tick_up(entry + r1 * risk) if d == 1 else tick_down(entry - r1 * risk)
    t2 = tick_up(entry + r2 * risk) if d == 1 else tick_down(entry - r2 * risk)
    atr = ind["atr"][k] or risk / 1.5
    nifty = ctx.get("nifty_change_pct")
    rs_diff = None if nifty is None else (day_move - nifty) * d
    parts = {"Volume surge": (min(1.0, rv / 8.0), 30), "Gap quality": (max(0.0, 1.0 - abs(g - 3.0) / 3.5), 15), "Strength in range": (min(1.0, (loc - 0.6) / 0.4), 20),
             "Breakout freshness": (max(0.0, 1 - (k - first_break) / max(1, age)), 15), "Relative strength": (0.5 if rs_diff is None else (max(-1.0, min(1.0, rs_diff / 3.0)) + 1) / 2, 20)}
    score = sum(v * w for v, w in parts.values())
    checks = {"Gap %.1f%% (needs %.1f%% to %.1f%%)" % (g, cfg["gap_min_pct"], cfg["gap_max_pct"]): True, "Volume %.1fx normal (needs %.1fx)" % (rv, cfg["gap_min_rvol"]): True, "Gap is holding": True,
              "Right side of VWAP": True, "Strong part of today's range": True, "Fresh close beyond the opening range": True, "Not past the chase limit": True}
    why = ["Opened %+.1f%% from yesterday's close (Rs %.2f) on %.1fx the usual volume for this time" % (gap, pc, rv),
           "The gap is holding (day %s Rs %.2f is beyond half the gap) and price is %s VWAP Rs %.2f" % ("low" if d == 1 else "high", lo if d == 1 else hi, "above" if d == 1 else "below", vw),
           "Closed %s the %d-minute opening range (Rs %.2f) within the last %d candles; stock is %+.1f%% on the day, inside your %.1f%% chase limit" % ("above" if d == 1 else "below", cfg["or_minutes"], level, age, day_move, cap or 99),
           "Stop at the opening-range %s Rs %.2f (%.1f%% away); targets %.1fR and %.1fR" % ("low" if d == 1 else "high", stop, risk / entry * 100, r1, r2)]
    return {
        "direction": "BUY" if d == 1 else "SELL", "d": d, "bar_index": k, "bar_start": bars[k]["start"], "signal_time": t_end,
        "entry": entry, "stop": stop, "target1": t1, "target2": t2, "risk_per_share": round(risk, 2), "rr1": round(r1, 2), "rr2": round(r2, 2), "atr": round(atr, 2),
        "strategy": STRATEGY_NAMES["GAP"], "strategy_code": "GAP", "strategies": [STRATEGY_NAMES["GAP"]], "timeframe": "5-minute (opening range, before %s)" % cfg["early_until"],
        "score": round(score, 1), "score_parts": {nm: round(v * w, 1) for nm, (v, w) in parts.items()}, "score_max": {nm: w for nm, (_, w) in parts.items()},
        "checks": checks, "rsi": None if ind["rsi"][k] is None else round(ind["rsi"][k], 1), "rel_volume": round(rv, 2), "vwap": round(vw, 2), "htf": d, "room_r": None,
        "or_high": orh, "or_low": orl, "reasons": why,
    }, ""


def primary_order(names):
    return [x for x in ("ORB", "VWAP", "EMAX", "ST") if x in names]


def _rsi_pref(rsi, d):
    r = rsi if d == 1 else 100 - rsi
    if 55 <= r <= 70:
        return 1.0
    if r < 55:
        return max(0.0, (r - 45) / 10)
    return max(0.0, 1 - (r - 70) / 10)
