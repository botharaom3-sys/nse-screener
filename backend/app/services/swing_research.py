"""Per-trade research and risk grading for swing ideas.

Every idea gets a card of checks (pass / warn / fail), a stress test against its own worst overnight gaps, a letter grade, and the back-test
evidence for its setup. Ideas that fail a critical check are dropped; quantity is cut so a bad gap through the stop cannot lose far more than planned.
This reduces risk. It cannot remove it: gaps, news and market falls can still cause larger losses than planned.
"""
import datetime
import math
from typing import Dict, List, Optional

GRADE_ORDER = {"A": 0, "B": 1, "C": 2}
RESULT_SEASONS = ((1, 10, 2, 20), (4, 10, 5, 25), (7, 10, 8, 25), (10, 10, 11, 25))       # (start month, day, end month, day)
CRITICAL = {"regime", "weekly", "extension", "volatility", "gap_size"}


def _pct(sorted_vals: List[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    k = max(0, min(len(sorted_vals) - 1, int(math.floor(q * len(sorted_vals)))))
    return sorted_vals[k]


def gap_profile(bars: List[Dict], lookback: int = 250) -> Dict:
    """Overnight gaps (open vs the previous close) over the last year."""
    gaps = []
    for j in range(max(1, len(bars) - lookback), len(bars)):
        pc = bars[j - 1]["c"]
        if pc > 0:
            gaps.append(bars[j]["o"] / pc - 1.0)
    down = sorted(gaps)
    return {"n": len(gaps), "worst": down[0] if down else 0.0, "p1": _pct(down, 0.01), "p5": _pct(down, 0.05),
            "big_down": sum(1 for g in gaps if g <= -0.03), "big_up": sum(1 for g in gaps if g >= 0.03)}


def in_results_season(d: datetime.date) -> bool:
    for m1, d1, m2, d2 in RESULT_SEASONS:
        if (d.month, d.day) >= (m1, d1) and (d.month, d.day) <= (m2, d2):
            return True
    return False


def correlation(a: List[float], b: List[float]) -> Optional[float]:
    n = min(len(a), len(b))
    if n < 30:
        return None
    a, b = a[-n:], b[-n:]
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((x - mb) ** 2 for x in b)
    if va <= 0 or vb <= 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)


def returns(bars: List[Dict], n: int = 60) -> List[float]:
    out = []
    for j in range(max(1, len(bars) - n), len(bars)):
        out.append(bars[j]["c"] / bars[j - 1]["c"] - 1.0 if bars[j - 1]["c"] > 0 else 0.0)
    return out


def links(sym: str) -> Dict[str, str]:
    return {"NSE company page": "https://www.nseindia.com/get-quotes/equity?symbol=" + sym,
            "NSE results calendar": "https://www.nseindia.com/companies-listing/corporate-filings-event-calendar",
            "Screener.in": "https://www.screener.in/company/%s/" % sym,
            "News": "https://news.google.com/search?q=%s%%20share%%20NSE" % sym,
            "Chart": "https://in.tradingview.com/chart/?symbol=NSE%3A" + sym}


def assess(p: Dict, bars: List[Dict], ind: Dict, settings: Dict, regime: str, evidence: Optional[Dict]) -> Dict:
    """Adds p['research'] and may reduce p['shares']. Returns p. Grade 'C' means it should not be shown."""
    sw, risk = settings["swing"], settings["risk"]
    i = len(bars) - 1
    close, atr = bars[i]["c"], p["atr"]
    ref = p["entry_ref"]
    checks: List[Dict] = []

    def add(cid, name, status, detail):
        checks.append({"id": cid, "name": name, "status": status, "detail": detail})

    # 1 market regime
    if regime == "RANGE":
        add("regime", "Market trend (Nifty)", "pass", "Nifty is moving sideways (low ADX): this is the market the range playbook is built for.")
    elif regime == "UP":
        add("regime", "Market trend (Nifty)", "pass", "Nifty is above a rising 200-day average.")
    elif regime == "MIXED" and not sw["require_regime_up"]:
        add("regime", "Market trend (Nifty)", "warn", "Nifty is between its averages: be selective.")
    else:
        add("regime", "Market trend (Nifty)", "fail", "Nifty is not in a clear up-trend (%s). Momentum trades fail more often here." % regime)
    # 2 weekly trend
    wk = p.get("weekly")
    add("weekly", "Weekly trend", "pass" if wk == "UP" else "warn" if (wk in ("MIXED", "UNKNOWN") or (regime == "RANGE" and wk == "DOWN")) else "fail",
        {"UP": "Weekly close is above its 10- and 30-week averages.", "MIXED": "Weekly trend is not clearly up.", "DOWN": "Weekly trend is down." + (" Expected for a bounce off range support: the stop sits under the range floor." if regime == "RANGE" else ""), "UNKNOWN": "Not enough weekly history."}.get(wk, ""))
    # 3 extension above the 20-day average
    e20 = ind["ema20"][i]
    ext = (close - e20) / atr if (e20 and atr) else None
    s50 = ind["sma50"][i]
    above50 = (close / s50 - 1) * 100 if s50 else None
    if ext is None:
        add("extension", "Not over-extended", "warn", "Could not measure.")
    elif ext > sw["max_extension_atr"]:
        add("extension", "Not over-extended", "fail", "Price is %.1f ATR above its 20-day average (limit %.1f): chasing a stretched move." % (ext, sw["max_extension_atr"]))
    elif ext > sw["max_extension_atr"] * 0.65 or (above50 is not None and above50 > 25):
        add("extension", "Not over-extended", "warn", "Price is %.1f ATR above its 20-day average and %s above its 50-day: somewhat stretched." % (ext, "%.0f%%" % above50 if above50 is not None else "?"))
    else:
        add("extension", "Not over-extended", "pass", "Price is %.1f ATR above its 20-day average (limit %.1f)." % (ext, sw["max_extension_atr"]))
    # 4 volatility
    atr_pct = atr / close * 100 if close else 0
    add("volatility", "Calm enough to hold", "fail" if atr_pct > sw["max_atr_pct"] else "warn" if atr_pct > sw["max_atr_pct"] * 0.75 else "pass",
        "Average daily range is %.1f%% of the price (limit %.1f%%)." % (atr_pct, sw["max_atr_pct"]))
    # 5 gap stress test on its own history
    g = gap_profile(bars)
    stress_ps = max(p["risk_per_share"], ref - min(p["stop"], ref * (1 + g["p1"])))
    cap = risk["max_loss_per_trade"] * sw["gap_stress_mult"]
    shares = p["shares"]
    by_stress = int(cap // stress_ps) if stress_ps > 0 else 0
    note = ""
    if by_stress < shares:
        shares = by_stress
        note = "Quantity cut from %d to %d so a 1-in-100 overnight gap cannot lose more than Rs %.0f." % (p["shares"], shares, cap)
    if shares < 1:
        add("gap_size", "Gap-risk stress test", "fail", "In a bad gap (%.1f%% down) one share could lose Rs %.1f, above your Rs %.0f stress limit." % (-g["p1"] * 100, stress_ps, cap))
    else:
        add("gap_size", "Gap-risk stress test", "pass" if not note else "warn",
            "Worst overnight gap this year %.1f%%; a 1-in-100 gap is %.1f%%. In that case the loss would be about Rs %.0f (planned Rs %.0f).%s" %
            (g["worst"] * 100, g["p1"] * 100, shares * stress_ps, shares * p["risk_per_share"], (" " + note) if note else ""))
    # 6 recent news-type gap
    recent = 0.0
    for j in range(max(1, len(bars) - 10), len(bars)):
        recent = max(recent, abs(bars[j]["o"] / bars[j - 1]["c"] - 1) * bars[j - 1]["c"] / atr if atr else 0)
    add("recent_gap", "No recent shock", "warn" if recent > 2.5 else "pass", ("A gap of %.1f ATR happened in the last 10 sessions: find out why before buying." % recent) if recent > 2.5 else "No unusual gap in the last 10 sessions.")
    # 7 results-season proxy (real result dates are not available from free data)
    sig_date = bars[i]["d"]
    if in_results_season(sig_date):
        add("results", "Results-season risk", "warn", "We are inside the usual results season. Results-day gaps of 5-10% are common: CHECK this company's result date; do not hold through it.")
    else:
        add("results", "Results-season risk", "pass", "Outside the usual results season (still check the company's result date).")
    # 8 liquidity
    last20 = bars[-20:]
    avg_val = sum(b["c"] * b["v"] for b in last20) / len(last20)
    pos_val = shares * ref
    add("liquidity", "Easy to trade", "pass" if avg_val > 0 and pos_val / avg_val <= 0.005 else "warn", "Your position is %.3f%% of the stock's average daily traded value (Rs %s)." % (pos_val / avg_val * 100 if avg_val else 0, "{:,.0f}".format(avg_val)))
    # 9 relative strength and reward/risk
    rs = p.get("rs")
    add("strength", "Market-beating strength", "pass" if rs is not None and rs >= 85 else "warn" if rs is not None and rs >= sw["rs_min"] else "fail", "Relative-strength rank %s of 100 (stronger than that percentage of stocks)." % (rs if rs is not None else "n/a"))
    rr = p["reward_risk"]
    add("reward", "Reward worth the risk", "pass" if rr >= 2.0 else "warn" if rr >= risk["min_rr"] else "fail", "Target is %.1f times the risk." % rr)
    # 10 back-test evidence for this setup
    ev = evidence or p.get("evidence") or {}
    verdict = ev.get("verdict")
    if verdict == "PASSED":
        add("evidence", "Back-test of this setup", "pass", "Passed the back-test: %s trades, %s%% won, edge over control trades %s R." % (ev.get("n"), ev.get("win_pct"), ev.get("edge_R")))
    elif verdict:
        add("evidence", "Back-test of this setup", "warn", "Back-test verdict: %s (%s trades). Treat this setup as unproven." % (verdict, ev.get("n")))
    else:
        add("evidence", "Back-test of this setup", "warn", "No back-test has been run yet for this setup. Treat it as unproven.")

    pts = sum(1.0 if c["status"] == "pass" else 0.5 if c["status"] == "warn" else 0.0 for c in checks)
    pct = pts / len(checks)
    crit_fail = [c for c in checks if c["id"] in CRITICAL and c["status"] == "fail"]
    fails = [c for c in checks if c["status"] == "fail"]
    warns = [c for c in checks if c["status"] == "warn"]
    grade = "C" if (crit_fail or len(fails) > 1) else "A" if (pct >= 0.88 and not fails and len(warns) <= 2) else "B" if pct >= 0.65 else "C"
    stop_msg = "Place the stop-loss order at Rs %.2f as soon as you are filled. Never widen it." % p["stop"]
    dont = ["Skip it if the stock opens above the entry range (Rs %.2f): you would be chasing." % p["entry_high"],
            "Skip it if its result date is within the next 3 trading days.",
            "Skip it if Nifty opens more than 1%% lower, or there is bad news on the stock.",
            "Do not hold more than %d trading days (review by %s)." % (p["max_days"], p["review_by"])]
    p["shares"] = shares
    p["cost"] = round(shares * ref, 2)
    p["max_loss"] = round(shares * p["risk_per_share"], 2)
    p["research"] = {"grade": grade, "points_pct": round(pct * 100), "checks": checks, "gap": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in g.items()},
                     "stress_loss": round(shares * stress_ps, 2), "planned_loss": round(shares * p["risk_per_share"], 2), "size_note": note, "evidence": ev or None,
                     "do_not_buy_if": dont, "stop_note": stop_msg, "links": links(p["symbol"]),
                     "summary": "Grade %s: %d pass, %d warn, %d fail." % (grade, sum(1 for c in checks if c["status"] == "pass"), len(warns), len(fails))}
    return p
