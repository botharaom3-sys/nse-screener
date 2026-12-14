"""One-click swing screen: the notebook's four setups (BREAKOUT, PULLBACK, NR7, RSI2) plus trend/momentum/weekly confirmation, risk checks and ranking."""
import datetime
import types
from typing import Callable, Dict, List, Optional

from .. import engine_bridge as eb
from .. import settings_store as ss
from .. import ta
from . import market, swing_research

sc, swing, up, run = eb.sc, eb.swing, eb.up, eb.engine_run
dataquality = eb.dataquality
IST = datetime.timedelta(hours=5, minutes=30)


def weekly_closes(bars: List[Dict]) -> List[float]:
    out, last = [], None
    for b in bars:
        key = b["d"].isocalendar()[:2]
        if key != last:
            out.append(b["c"])
            last = key
        else:
            out[-1] = b["c"]
    return out


def weekly_trend(bars: List[Dict]) -> Dict:
    wc = weekly_closes(bars)
    s10, s30 = ta.sma(wc, 10)[-1], ta.sma(wc, 30)[-1]
    if s10 is None or s30 is None:
        return {"label": "UNKNOWN", "text": "not enough weekly history"}
    c = wc[-1]
    if c > s10 > s30:
        return {"label": "UP", "text": "weekly close %.2f above its 10-week (%.2f) and 30-week (%.2f) averages" % (c, s10, s30)}
    if c < s30:
        return {"label": "DOWN", "text": "weekly close %.2f is below its 30-week average (%.2f)" % (c, s30)}
    return {"label": "MIXED", "text": "weekly close %.2f is between its 10-week (%.2f) and 30-week (%.2f) averages" % (c, s10, s30)}


def enrich(p: Dict, bars: List[Dict], ind: Dict, f: Dict, settings: Dict) -> Dict:
    i = len(bars) - 1
    c = [b["c"] for b in bars]
    h = [b["h"] for b in bars]
    l = [b["l"] for b in bars]
    adx, pdi, mdi = ta.adx(h, l, c, 14)
    stl, std = ta.supertrend(h, l, c, 10, 3.0)
    macd_line, macd_sig, hist = ta.macd(c)
    wk = weekly_trend(bars)
    rsi = ind["rsi14"][i]
    ref = p["entry_ref"]
    atr = p["atr"]
    # support / resistance from confirmed 5-bar swing points over the last year
    res, sup = [], []
    for j in range(max(2, i - 252), i - 2):
        if h[j] == max(h[j - 2:j + 3]):
            res.append(h[j])
        if l[j] == min(l[j - 2:j + 3]):
            sup.append(l[j])
    hh = ind["hh252"][i]
    if hh:
        res.append(hh)
    above = [x for x in res if x > ref * 1.001]
    below = [x for x in sup + [ind["sma50"][i] or 0, ind["ema20"][i] or 0] if 0 < x < ref]
    next_res = min(above) if above else None
    next_sup = max(below) if below else None
    tv = p["target"]
    t1 = sc.tick(ref + 0.5 * (tv - ref), up=True)
    lo = p["trigger"] if p["entry_type"] == "stop" else p["close"]
    hi = sc.tick(lo + f["swing"]["chase_atr"] * atr, up=True)
    adx_v = adx[i]
    trend = 0.5 * (min(1.0, max(0.0, ((adx_v or 0) - 15) / 20.0)) if (pdi[i] or 0) > (mdi[i] or 0) else 0.0) + 0.5 * (1.0 if std[i] == 1 else 0.0)
    macd_ok = hist[i] is not None and hist[i] > 0 and (hist[i - 1] is None or hist[i] >= hist[i - 1])
    rsi_s = 1.0 if 50 <= rsi <= 70 else 0.5 if rsi > 70 else 0.3 if rsi >= 40 else 0.0
    mom = 0.5 * (1.0 if macd_ok else 0.0) + 0.5 * rsi_s
    htf = {"UP": 1.0, "MIXED": 0.4, "DOWN": 0.0, "UNKNOWN": 0.4}[wk["label"]]
    ext = 100 * (0.4 * trend + 0.3 * mom + 0.3 * htf)
    rank = round(0.6 * p["score"] + 0.4 * ext, 1)
    tech = [
        "Daily trend: close %.2f vs 20-day EMA %.2f, 50-day %.2f, 200-day %.2f" % (c[i], ind["ema20"][i], ind["sma50"][i], ind["sma200"][i]),
        "Weekly: " + wk["text"],
        "RSI(14) %.0f; MACD histogram %s; ADX %.0f (+DI %s -DI)" % (rsi, "positive" if (hist[i] or 0) > 0 else "negative", adx_v or 0, ">" if (pdi[i] or 0) > (mdi[i] or 0) else "<"),
        "Supertrend (10,3) is %s" % ("up" if std[i] == 1 else "down"),
        "Volume %.1fx its 50-day average; relative strength rank %s of 100" % (p["vol_ratio"], "n/a" if p["rs"] is None else p["rs"]),
        ("Next resistance Rs %.2f (%.1fR away)" % (next_res, (next_res - ref) / p["risk_per_share"])) if next_res else "No resistance above on the 1-year chart",
        ("Nearest support Rs %.2f" % next_sup) if next_sup else "No close support found",
    ]
    p.update(name=p.get("name", p["symbol"]), direction="BUY", current_price=p["close"], entry_low=lo, entry_high=hi, target1=t1, target2=tv,
             strategy=p["setup_label"], timeframe="Daily (weekly confirmation)", technical=tech, explanation=" ".join(p["reasons"]),
             holding="up to %d trading days (review by %s)" % (p["max_days"], p["review_by"]), weekly=wk["label"], adx=round(adx_v or 0, 1),
             supertrend="UP" if std[i] == 1 else "DOWN", rsi=round(rsi, 1), next_resistance=next_res, next_support=next_sup,
             engine_score=p["score"], confirm_score=round(ext, 1), score=rank, confidence=rank,
             confidence_note="Rank score 0-100 (60% the notebook's rank score, 40% trend/momentum/weekly confirmation). NOT a probability of success.")
    return p


def run_screen(client, now_utc, settings: Dict, progress: Callable[[str], None] = lambda m: None, sync: bool = True, evidence: Optional[Dict] = None) -> Dict:
    f = ss.engine_config(settings, sc)
    a = types.SimpleNamespace(symbols=None, limit=None, no_sync=not sync)
    progress("Loading daily history (only missing days are fetched)...")
    bars_by, like, idx, info = run.swing_data_upstox(a, f, client, now_utc, swing.WARMUP + 5)
    try:
        market.sync_bank_nifty(client, now_utc)
    except up.AuthError:
        raise
    except sc.ScanError:
        pass
    inst = {i["symbol"]: i["name"] for i in up.load_instruments(eb.cache_dir(), now_utc)}
    doc = screen_loaded(bars_by, like, idx, info, now_utc, settings, inst, progress, evidence)
    doc["source"] = "Upstox (daily cache)"
    return doc


def screen_loaded(bars_by, like, idx, info, now_utc, settings: Dict, names: Dict, progress: Callable[[str], None] = lambda m: None, evidence: Optional[Dict] = None) -> Dict:
    """Data-source independent: daily bars already loaded (Upstox cache or Yahoo) -> ranked, risk-checked swing ideas."""
    f = ss.engine_config(settings, sc)
    sw = f["swing"]
    raw, by_date = swing.build_rs(like)
    regime, level = swing.regime_label(idx) if idx else ("UNKNOWN", None)
    range_ok, rinfo = swing.range_label(idx) if idx else (False, {})
    above50 = above200 = counted = 0                       # market breadth: how many liquid stocks are above their 50 and 200-day averages
    if evidence is None:
        evidence = swing_evidence()
    newest = max(b[-1]["d"] for b in bars_by.values())
    expected = up.expected_session(now_utc)
    picks, skipped = [], []
    sw_min_grade = settings["swing"]["min_grade"]
    progress("Checking %d liquid stocks against the four setups..." % len(bars_by))
    dq_results = {}
    for s, bars in bars_by.items():
        if bars[-1]["d"] != newest:
            continue
        dq_results[s] = dataquality.check_daily(bars)        # a split, halt or missing-volume history is reported and left out, never guessed at
        if not dq_results[s]["ok"]:
            continue
        i = len(bars) - 1
        ind = swing.indicators(bars)
        if ind["sma50"][i] is not None:
            counted += 1
            above50 += 1 if bars[i]["c"] > ind["sma50"][i] else 0
            above200 += 1 if (ind["sma200"][i] is not None and bars[i]["c"] > ind["sma200"][i]) else 0
        rs = swing.rs_pct(raw, by_date, s, len(like[s]) - 1, like[s][-1]["d"]) if s in like else None
        for name, fn in swing.SETUPS.items():
            if name in swing.RANGE_ONLY and not range_ok:
                continue                                   # the sideways playbook only runs when the index is actually sideways
            if regime == "DOWN" and sw["regime_filter"] and name in swing.MOMENTUM:
                continue
            if settings["swing"]["require_regime_up"] and regime != "UP" and name in swing.MOMENTUM:
                continue          # your rule: momentum and positional trades only when Nifty is in a clear up-trend
            sig = fn(bars, ind, i, f, rs)
            if not sig:
                continue
            p = swing.plan_pick(s, sig, bars, ind, i, f, rs, evidence.get(name))
            p["name"] = names.get(s, s)
            if p["status"] != "OK":
                skipped.append({"symbol": s, "setup": name, "reason": p["status"]})
                continue
            if p["reward_risk"] < settings["risk"]["min_rr"]:
                skipped.append({"symbol": s, "setup": name, "reason": "reward/risk 1:%.2f is below your minimum 1:%.2f" % (p["reward_risk"], settings["risk"]["min_rr"])})
                continue
            p = enrich(p, bars, ind, f, settings)
            if p["weekly"] == "DOWN" and name in swing.MOMENTUM:
                skipped.append({"symbol": s, "setup": name, "reason": "weekly trend is down (no higher-time-frame confirmation)"})
                continue
            p = swing_research.assess(p, bars, ind, settings, "RANGE" if name in swing.RANGE_ONLY else regime, evidence.get(name))
            rs_ = p["research"]
            if swing_research.GRADE_ORDER[rs_["grade"]] > swing_research.GRADE_ORDER[sw_min_grade]:
                why = [c["name"] + ": " + c["detail"] for c in rs_["checks"] if c["status"] == "fail"] or [rs_["summary"]]
                skipped.append({"symbol": s, "setup": name, "reason": "grade %s, below your minimum %s. %s" % (rs_["grade"], sw_min_grade, why[0])})
                continue
            verdict = (p.get("evidence") or {}).get("verdict")
            if name == "POSITIONAL":
                p["horizon"] = "positional"
            if verdict != "PASSED" and (name == "POSITIONAL" or settings["swing"]["only_passed"]):
                p["watchlist"] = True
                p["watchlist_reason"] = "The back-test of this setup (%s) is '%s', not PASSED, so this is a WATCHLIST idea for paper trading only, not a recommendation." % (name, verdict or "not run yet")
            picks.append(p)
    picks.sort(key=lambda p: (swing_research.GRADE_ORDER[p["research"]["grade"]], -p["score"], p["symbol"]))
    # diversification: two ideas that move together are one bet, so keep only the better one
    kept, rets = [], {}
    for p in picks:
        r = rets.setdefault(p["symbol"], swing_research.returns(bars_by[p["symbol"]]))
        clash = None
        for q in [q for q in kept if bool(q.get("watchlist")) == bool(p.get("watchlist"))]:   # watchlist ideas are compared only with each other
            c = swing_research.correlation(r, rets.setdefault(q["symbol"], swing_research.returns(bars_by[q["symbol"]])))
            if c is not None and c > settings["swing"]["max_correlation"]:
                clash = (q["symbol"], c)
                break
        if clash:
            skipped.append({"symbol": p["symbol"], "setup": p["setup"], "reason": "moves too closely with %s (correlation %.2f): holding both would be one bet" % clash})
        else:
            kept.append(p)
    watch = [p for p in kept if p.get("watchlist")]
    picks = [p for p in kept if not p.get("watchlist")]       # unproven positional ideas never take a recommendation slot
    cap = settings["risk"]["max_recommendations"]
    for p in picks[cap:]:
        skipped.append({"symbol": p["symbol"], "setup": p["setup"], "reason": "below the top %d (max_recommendations)" % cap})
    picks = picks[:cap] + watch[:cap]
    for n, p in enumerate(picks, 1):
        p["n"] = n
    note = {"UP": "Nifty above a rising 200-day average: all setups allowed", "MIXED": "Nifty is between its averages: be selective",
            "DOWN": "Nifty is below its 200-day average: breakout, pullback and squeeze setups are off; only the RSI-2 dip setup runs" if sw["regime_filter"] else "regime filter is off",
            "UNKNOWN": "the Nifty chart is not cached yet, so no regime check was applied"}[regime]
    stale = newest < expected
    b50 = round(100.0 * above50 / counted, 0) if counted else None
    b200 = round(100.0 * above200 / counted, 0) if counted else None
    if range_ok:
        playbook = "SIDEWAYS. Index ADX(14) is %.0f (under 22 means no trend), %+.1f%% from a flat 50-day average. Breakouts fail in markets like this, so the range-bounce setup is active and momentum setups should be treated with suspicion. Size small, take profits at the middle of the range." % (rinfo.get("adx", 0), rinfo.get("dist50_pct", 0))
    elif regime == "UP":
        playbook = "TREND UP. Nifty is above a rising 200-day average and the index is trending (ADX %s). Breakout, pullback and positional setups are on; the range setup is off." % rinfo.get("adx", "n/a")
    elif regime == "DOWN":
        playbook = "TREND DOWN. Nifty is below its 200-day average. Cash is a position: only the short RSI-2 dip setup runs, with smaller size."
    else:
        playbook = "MIXED / UNCLEAR. Index is between its averages with ADX %s. Be selective; prefer fewer, higher-grade ideas." % rinfo.get("adx", "n/a")
    market = {"regime": regime, "sideways": bool(range_ok), "adx": rinfo.get("adx"), "dist50_pct": rinfo.get("dist50_pct"), "slope50_pct": rinfo.get("slope50_pct"),
              "breadth50_pct": b50, "breadth200_pct": b200, "breadth_n": counted,
              "breadth_read": None if b50 is None else ("weak: under a third of stocks are above their 50-day average" if b50 < 35 else "strong: over two thirds are above their 50-day average" if b50 > 65 else "neutral: the market is split"),
              "playbook": playbook}
    rng_real = [p for p in picks if not p.get("watchlist") and p.get("setup") == "RANGE"]
    rng_watch = [p for p in picks if p.get("watchlist") and p.get("setup") == "RANGE"]
    if regime != "UP" and settings["swing"]["require_regime_up"]:
        today = "STAND ASIDE on momentum: Nifty is not in a clear up-trend (%s), so breakout, pullback and positional trades are switched off." % regime
        if range_ok:
            today += " The market is SIDEWAYS, so the range playbook is running: %d range idea(s) passed%s." % (len(rng_real), (" and %d more are on the watchlist because the range setup has not yet passed its back-test" % len(rng_watch)) if rng_watch else "")
        else:
            today += " Waiting is a position too."
    elif not [p for p in picks if not p.get("watchlist")]:
        today = "NO TRADE: no stock passed every quality and risk check on this close."
    else:
        real = [p for p in picks if not p.get("watchlist")]
        n_a = sum(1 for p in real if p["research"]["grade"] == "A")
        today = "%d idea(s) passed: %d grade A, %d grade B. Read each research card before acting." % (len(real), n_a, len(real) - n_a)
    return {"kind": "swing", "status": "ok", "today_verdict": today, "signal_date": newest.isoformat(), "data_as_of": newest.isoformat(), "computed_at": (now_utc + IST).isoformat(timespec="seconds"),
            "regime": regime, "regime_note": note, "market": market, "data_quality": dataquality.summarize(dq_results), "recs": picks, "skipped": skipped[:60], "stale": stale,
            "stale_note": ("The newest daily candle is %s but the latest completed session is %s. Run again; these ideas may be out of date." % (newest, expected)) if stale else "",
            "counts": dict(info, picks=len([p for p in picks if not p.get("watchlist")]), watchlist=len([p for p in picks if p.get("watchlist")]), skipped=len(skipped)), "message": "%d swing ideas (+%d on the watchlist) for the close of %s." % (len([p for p in picks if not p.get("watchlist")]), len([p for p in picks if p.get("watchlist")]), newest)}


def swing_evidence() -> Dict:
    """Back-test evidence per setup from the last swing back-test (the notebook's swing_stats.json), if one has been run."""
    import json
    import os
    p = os.path.join(eb.output_dir(), "swing_stats.json")
    try:
        with open(p, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {k: dict(v.get("stats", {}), verdict=v.get("verdict")) for k, v in (doc.get("setups") or {}).items()}
