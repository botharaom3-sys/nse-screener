"""Option BUY calls (CE or PE) built from the screener's F&O stock ideas, using the live Upstox option chain.

A bullish stock idea becomes a BUY CE call, a bearish one becomes a BUY PE call. For each idea this module:
  1. picks the expiry (enough days left that time decay does not eat the trade),
  2. reads the whole option chain and judges OPEN INTEREST: where writers have built walls, how much put and call OI was added today near the
     money, the put-call ratio, and whether the contract itself shows long buildup or only short covering,
  3. picks ONE contract: delta 0.35 to 0.60 (not a lottery ticket), liquid, tight bid-ask, real probability of profit,
  4. turns the stock's own stop and targets into premium levels (delta and gamma for the move, theta for the time),
  5. refuses the call unless the first target pays at least 1.5 for each 1 risked on the premium.
No capital limit is applied here: every call is shown for one lot. The money figures per lot are information, not a recommendation to size up.
Pure functions plus thin fetchers, so everything can be tested offline.
"""
import datetime
import math
from typing import Callable, Dict, List, Optional, Tuple

import upstox_data as upx

CFG = {
    "delta_min": 0.35, "delta_max": 0.60, "delta_pref": 0.45,
    "min_oi_lots": 50, "min_volume_lots": 10,            # open interest and volume today, in lots
    "max_spread_pct": 7.0, "min_premium": 2.0, "min_pop": 30.0,
    "min_rr": 1.5, "max_premium_loss_pct": 45.0, "min_target_gain_pct": 20.0,
    "min_oi_score": 45, "wall_factor": 1.5,              # a strike is a "wall" when its OI is 1.5x the average strike's
    "dte_intraday": 3, "dte_swing": 12, "max_ideas": 10, "near_strikes": 3,
}
MONTHS = ("JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER")


# ---------------------------------------------------------------- pricing (exact re-pricing, not a delta-gamma approximation)
RISK_FREE = 0.065


def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_price(spot: float, strike: float, t_years: float, iv: float, side: str, r: float = RISK_FREE) -> float:
    """Black-Scholes value of a European call ('CE') or put ('PE'). At or past expiry it is the intrinsic value."""
    if t_years <= 0 or iv <= 0:
        return max(spot - strike, 0.0) if side == "CE" else max(strike - spot, 0.0)
    d1 = (math.log(spot / strike) + (r + iv * iv / 2.0) * t_years) / (iv * math.sqrt(t_years))
    d2 = d1 - iv * math.sqrt(t_years)
    disc = strike * math.exp(-r * t_years)
    return spot * _ncdf(d1) - disc * _ncdf(d2) if side == "CE" else disc * _ncdf(-d2) - spot * _ncdf(-d1)


def implied_vol(price: float, spot: float, strike: float, t_years: float, side: str, r: float = RISK_FREE) -> Optional[float]:
    """The volatility that makes Black-Scholes equal the market price (bisection). None when no sensible volatility fits."""
    if price <= 0 or spot <= 0 or strike <= 0 or t_years <= 0:
        return None
    lo, hi = 0.02, 4.0
    if not (bs_price(spot, strike, t_years, lo, side, r) - 1e-9 <= price <= bs_price(spot, strike, t_years, hi, side, r)):
        return None
    for _ in range(80):
        mid = (lo + hi) / 2.0
        if bs_price(spot, strike, t_years, mid, side, r) < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


# ---------------------------------------------------------------- parsing
def _num(x, default=None):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else default


def parse_contracts(doc: Dict) -> Dict:
    """Option contracts of one underlying -> {'expiries': [date...], 'lot': {date: lot_size}, 'tick': {date: tick}}"""
    exp, lot, tick = set(), {}, {}
    for c in (doc or {}).get("data") or []:
        if not isinstance(c, dict) or c.get("instrument_type") not in ("CE", "PE"):
            continue
        try:
            d = datetime.date.fromisoformat(str(c.get("expiry"))[:10])
        except ValueError:
            continue
        exp.add(d)
        ls = _num(c.get("lot_size") or c.get("minimum_lot"))
        if ls and ls > 0:
            lot[d] = int(ls)
        ts = _num(c.get("tick_size"))
        if ts and ts > 0:
            tick[d] = ts
    return {"expiries": sorted(exp), "lot": lot, "tick": tick}


def pick_expiry(expiries: List[datetime.date], today: datetime.date, min_dte: int) -> Optional[datetime.date]:
    for d in expiries:
        if (d - today).days >= min_dte:
            return d
    return None


def _leg(x: Optional[Dict]) -> Optional[Dict]:
    if not isinstance(x, dict):
        return None
    md, g = x.get("market_data") or {}, x.get("option_greeks") or {}
    return {"key": x.get("instrument_key"), "ltp": _num(md.get("ltp"), 0.0), "close": _num(md.get("close_price")), "volume": _num(md.get("volume"), 0.0),
            "oi": _num(md.get("oi"), 0.0), "prev_oi": _num(md.get("prev_oi")), "bid": _num(md.get("bid_price"), 0.0), "ask": _num(md.get("ask_price"), 0.0),
            "delta": _num(g.get("delta")), "gamma": _num(g.get("gamma")), "theta": _num(g.get("theta")), "iv": _num(g.get("iv")), "pop": _num(g.get("pop"))}


def parse_chain(doc: Dict) -> Dict:
    """Option chain -> {'spot': float, 'rows': [{'strike', 'ce', 'pe'}...]} sorted by strike."""
    rows, spot = [], None
    for r in (doc or {}).get("data") or []:
        if not isinstance(r, dict) or not isinstance(r.get("strike_price"), (int, float)):
            continue
        spot = spot or _num(r.get("underlying_spot_price"))
        rows.append({"strike": float(r["strike_price"]), "ce": _leg(r.get("call_options")), "pe": _leg(r.get("put_options"))})
    rows.sort(key=lambda x: x["strike"])
    return {"spot": spot, "rows": rows}


# ---------------------------------------------------------------- open interest
def _oi_chg(leg: Optional[Dict]) -> float:
    return (leg["oi"] - leg["prev_oi"]) if leg and leg.get("prev_oi") is not None else 0.0


def oi_view(chain: Dict, near: int = 3, wall_factor: float = 1.5) -> Dict:
    """What open interest says about the stock: walls, PCR, and where OI was added today near the money."""
    rows, spot = chain["rows"], chain["spot"]
    ce_oi = sum((r["ce"] or {}).get("oi", 0.0) for r in rows)
    pe_oi = sum((r["pe"] or {}).get("oi", 0.0) for r in rows)
    pcr = (pe_oi / ce_oi) if ce_oi > 0 else None
    above = [r for r in rows if r["strike"] >= spot and r["ce"]]
    below = [r for r in rows if r["strike"] <= spot and r["pe"]]
    avg_ce = ce_oi / max(1, sum(1 for r in rows if r["ce"] and r["ce"]["oi"] > 0))
    avg_pe = pe_oi / max(1, sum(1 for r in rows if r["pe"] and r["pe"]["oi"] > 0))
    cw = max(above, key=lambda r: r["ce"]["oi"], default=None)
    pw = max(below, key=lambda r: r["pe"]["oi"], default=None)
    atm = min(rows, key=lambda r: abs(r["strike"] - spot)) if rows else None
    i = rows.index(atm) if atm else 0
    nearby = rows[max(0, i - near): i + near + 1]
    return {"pcr": None if pcr is None else round(pcr, 2), "total_ce_oi": ce_oi, "total_pe_oi": pe_oi,
            "call_wall": None if not cw else {"strike": cw["strike"], "oi": cw["ce"]["oi"], "strong": cw["ce"]["oi"] >= wall_factor * avg_ce},
            "put_wall": None if not pw else {"strike": pw["strike"], "oi": pw["pe"]["oi"], "strong": pw["pe"]["oi"] >= wall_factor * avg_pe},
            "near_ce_chg": sum(_oi_chg(r["ce"]) for r in nearby), "near_pe_chg": sum(_oi_chg(r["pe"]) for r in nearby), "atm": atm["strike"] if atm else None,
            "walls_ce": [(r["strike"], r["ce"]["oi"]) for r in rows if r["ce"] and r["ce"]["oi"] >= wall_factor * avg_ce],
            "walls_pe": [(r["strike"], r["pe"]["oi"]) for r in rows if r["pe"] and r["pe"]["oi"] >= wall_factor * avg_pe]}


def buildup(leg: Dict) -> Tuple[str, str]:
    """('LONG BUILDUP' | 'SHORT COVERING' | 'SHORT BUILDUP' | 'LONG UNWINDING' | 'UNKNOWN', plain meaning) for the contract itself."""
    if not leg or leg.get("close") in (None, 0) or leg.get("prev_oi") is None or not leg.get("ltp"):
        return "UNKNOWN", "not enough data to read the contract's buildup"
    up, oi_up = leg["ltp"] > leg["close"], leg["oi"] > leg["prev_oi"]
    if up and oi_up:
        return "LONG BUILDUP", "price up with open interest rising: fresh buyers are in"
    if up and not oi_up:
        return "SHORT COVERING", "price up but open interest falling: writers closing, not new buying (weaker)"
    if not up and oi_up:
        return "SHORT BUILDUP", "price down with open interest rising: writers are adding (against the buyer)"
    return "LONG UNWINDING", "price down with open interest falling: buyers leaving"


def oi_score(side: str, spot: float, stop: float, t1: float, t2: float, view: Dict, leg: Dict, lot: int) -> Tuple[int, List[str], Optional[str]]:
    """0-100 score for how well open interest supports a BUY of `side` ('CE' or 'PE'), the reasons, and a hard-block reason if one exists."""
    score, notes, block = 50, [], None
    lakh = lambda v: "%.1f lakh" % (v / 1e5)
    pcr, cw, pw, cc, pc = view["pcr"], view["call_wall"], view["put_wall"], view["near_ce_chg"], view["near_pe_chg"]
    bull = side == "CE"
    if pcr is not None:
        if bull:
            score += 10 if 0.9 <= pcr <= 1.6 else (-10 if pcr < 0.7 else 0)
        else:
            score += 10 if 0.5 <= pcr <= 1.1 else (-10 if pcr > 1.3 else 0)
        notes.append("Put-call ratio %.2f (%s)" % (pcr, "puts outnumber calls: supportive" if pcr >= 1.0 else "calls outnumber puts: resistance heavy"))
    if bull:
        if pc > 0 and pc > cc:
            score += 15; notes.append("Put OI added %s near the money vs %s of call OI: writers are defending the downside" % (lakh(pc), lakh(max(cc, 0))))
        elif cc > 0 and cc > 1.5 * max(pc, 1):
            score -= 12; notes.append("Call OI added %s near the money vs %s of put OI: writers are capping the upside" % (lakh(cc), lakh(max(pc, 0))))
        if pw and pw["strike"] <= spot:
            gap = (spot - pw["strike"]) / spot * 100
            if pw["strike"] >= stop * 0.995 and gap <= 6:
                score += 12; notes.append("Biggest put OI at %g (%s), %.1f%% below the price and at or above your stop: a floor sits under the trade" % (pw["strike"], lakh(pw["oi"]), gap))
        if cw:
            if cw["strong"] and spot <= cw["strike"] < t1:
                block = "heavy call writing at %g (%s of OI) sits between the price and the first target (%g): writers will fight this move" % (cw["strike"], lakh(cw["oi"]), t1)
                score -= 30
            elif cw["strike"] >= t2:
                score += 8; notes.append("Biggest call OI at %g is beyond the second target: no wall in the way" % cw["strike"])
    else:
        if cc > 0 and cc > pc:
            score += 15; notes.append("Call OI added %s near the money vs %s of put OI: writers are capping the upside" % (lakh(cc), lakh(max(pc, 0))))
        elif pc > 0 and pc > 1.5 * max(cc, 1):
            score -= 12; notes.append("Put OI added %s near the money vs %s of call OI: writers are defending the downside" % (lakh(pc), lakh(max(cc, 0))))
        if cw and cw["strike"] >= spot:
            gap = (cw["strike"] - spot) / spot * 100
            if cw["strike"] <= stop * 1.005 and gap <= 6:
                score += 12; notes.append("Biggest call OI at %g (%s), %.1f%% above the price and at or below your stop: a ceiling sits over the trade" % (cw["strike"], lakh(cw["oi"]), gap))
        if pw:
            if pw["strong"] and t1 < pw["strike"] <= spot:
                block = "heavy put writing at %g (%s of OI) sits between the price and the first target (%g): writers will fight this move" % (pw["strike"], lakh(pw["oi"]), t1)
                score -= 30
            elif pw["strike"] <= t2:
                score += 8; notes.append("Biggest put OI at %g is beyond the second target: no wall in the way" % pw["strike"])
    kind, meaning = buildup(leg)
    adj = {"LONG BUILDUP": 10, "SHORT COVERING": -4, "SHORT BUILDUP": -15, "LONG UNWINDING": -10}.get(kind, 0)
    score += adj
    if kind != "UNKNOWN":
        notes.append("This contract shows %s: %s" % (kind, meaning))
    return int(max(0, min(100, score))), notes, block


# ---------------------------------------------------------------- one call
def _floor(x, tick):
    return round(math.floor(x / tick + 1e-9) * tick, 2)


def _ceil(x, tick):
    return round(math.ceil(x / tick - 1e-9) * tick, 2)


def plan_call(idea: Dict, chain: Dict, lot: int, tick: float, expiry: datetime.date, today: datetime.date, cfg: Dict = CFG) -> Tuple[Optional[Dict], str]:
    """Returns (call, '') or (None, reason it was refused)."""
    spot, side = chain["spot"], ("CE" if idea["direction"] == "BUY" else "PE")
    if not spot or not chain["rows"]:
        return None, "no option chain data"
    sgn = 1 if side == "CE" else -1
    stop, t1, t2 = idea["stop"], idea["target1"], idea.get("target2") or idea["target1"]
    r_u, m1, m2 = sgn * (spot - stop), sgn * (t1 - spot), sgn * (t2 - spot)
    if r_u <= 0:
        return None, "the price (%g) is already beyond the stop (%g)" % (spot, stop)
    if m1 <= 0:
        return None, "the price (%g) is already past the first target (%g)" % (spot, t1)
    if sgn * (spot - idea["entry"]) > 0.5 * abs(idea["entry"] - stop):
        return None, "the price has already run more than half the stop distance beyond the entry (%g): chasing" % idea["entry"]
    view = oi_view(chain, cfg["near_strikes"], cfg["wall_factor"])
    legs = []
    for r in chain["rows"]:
        lg = r["ce"] if side == "CE" else r["pe"]
        if not lg or lg["delta"] is None:
            continue
        d = abs(lg["delta"])
        if cfg["delta_min"] <= d <= cfg["delta_max"]:
            legs.append((abs(d - cfg["delta_pref"]), r["strike"], lg))
    if not legs:
        return None, "no strike with delta between %.2f and %.2f" % (cfg["delta_min"], cfg["delta_max"])
    legs.sort(key=lambda x: x[0])
    why_not = []
    for _, strike, lg in legs:                                      # nearest to the preferred delta first; take the first that passes every test
        bid, ask = lg["bid"], lg["ask"]
        if not (bid > 0 and ask > 0 and ask >= bid):
            why_not.append("%g: no two-sided quote" % strike); continue
        mid = (bid + ask) / 2.0
        spread = (ask - bid) / mid * 100
        if ask < cfg["min_premium"]:
            why_not.append("%g: premium %.2f is below %.1f (lottery ticket)" % (strike, ask, cfg["min_premium"])); continue
        if spread > cfg["max_spread_pct"]:
            why_not.append("%g: bid-ask spread %.1f%% is too wide" % (strike, spread)); continue
        if lg["oi"] < cfg["min_oi_lots"] * lot or lg["volume"] < cfg["min_volume_lots"] * lot:
            why_not.append("%g: too thin (OI %.0f lots, volume %.0f lots)" % (strike, lg["oi"] / lot, lg["volume"] / lot)); continue
        if lg["pop"] is not None and lg["pop"] < cfg["min_pop"]:
            why_not.append("%g: probability of profit %.0f%% is below %.0f%%" % (strike, lg["pop"], cfg["min_pop"])); continue
        d, g, th = abs(lg["delta"]), max(lg["gamma"] or 0.0, 0.0), abs(lg["theta"] or 0.0)
        swing = idea["horizon"] != "intraday"
        t_days, s_days = (3.0, 2.0) if swing else (0.3, 0.2)         # how long the trade is expected to take to reach a target / the stop
        premium = ask                                                # you pay the ask
        t_exp = max((expiry - today).days, 1) / 365.0
        iv_m = implied_vol(mid, spot, strike, t_exp, side)           # the volatility that reproduces today's market price
        if iv_m is None:
            why_not.append("%g: the market price cannot be reproduced by the pricing model" % strike); continue
        base = bs_price(spot, strike, t_exp, iv_m, side)

        def after(move, days):                                       # change in the option's value if the stock moves `move` (+ = in your favour) after `days`
            return bs_price(spot + sgn * move, strike, max(t_exp - days / 365.0, 1.0 / 365.0 / 24.0), iv_m, side) - base
        sl_raw = premium + after(-r_u, s_days)                       # volatility is assumed unchanged: a deliberately plain assumption
        floor_sl = premium * (1 - cfg["max_premium_loss_pct"] / 100.0)
        sl = _ceil(max(sl_raw, floor_sl), tick)
        capped = sl_raw < floor_sl
        if sl <= 0 or sl >= premium:
            why_not.append("%g: cannot place a sensible stop" % strike); continue
        p1, p2 = _floor(premium + after(m1, t_days), tick), _floor(premium + after(m2, t_days), tick)
        p2 = max(p1, p2)
        gain_pct = (p1 / premium - 1) * 100
        if gain_pct < cfg["min_target_gain_pct"]:
            why_not.append("%g: first target adds only %.0f%% to the premium" % (strike, gain_pct)); continue
        rr = (p1 - premium) / (premium - sl)
        if rr < cfg["min_rr"]:
            why_not.append("%g: premium reward:risk is only %.2f" % (strike, rr)); continue
        score, notes, block = oi_score(side, spot, stop, t1, t2, view, lg, lot)
        if block:
            why_not.append("%g: %s" % (strike, block)); continue
        if score < cfg["min_oi_score"]:
            why_not.append("%g: open interest does not support this trade (score %d of 100)" % (strike, score)); continue
        low = min(max(bid, _floor(lg["ltp"] if bid <= lg["ltp"] <= ask else mid, tick)), ask)
        be = strike + premium if side == "CE" else strike - premium
        series = "%s SERIES" % MONTHS[expiry.month - 1]
        e_txt = "%.2f-%.2f" % (low, ask)
        text = "%s\nBUY %s %g %s @ %s\nTarget %.2f / %.2f\nSL %.2f\nLot Size %d\nTotal investment Rs %s per lot (at %.2f)" % (
            series, idea["symbol"], strike, side, e_txt, p1, p2, sl, lot, format(round(lot * ask), ",d"), ask)
        call = {"symbol": idea["symbol"], "side": side, "strike": strike, "expiry": expiry.isoformat(), "series": series, "dte": (expiry - today).days, "lot": lot,
                "entry_low": round(low, 2), "entry_high": round(ask, 2), "sl": sl, "t1": p1, "t2": p2, "rr": round(rr, 2), "premium_loss_pct": round((1 - sl / premium) * 100, 0),
                "sl_capped": capped, "gain_t1_pct": round(gain_pct, 0), "gain_t2_pct": round((p2 / premium - 1) * 100, 0), "delta": round(d, 2), "theta": round(-th, 2), "iv": lg["iv"], "iv_model": round(iv_m * 100, 1),
                "t1_stock_level": round(spot + sgn * m1, 2), "t1_move_pct": round(m1 / spot * 100, 1), "t2_stock_level": round(spot + sgn * m2, 2), "t2_move_pct": round(m2 / spot * 100, 1), "pop": lg["pop"], "oi": lg["oi"],
                "oi_lots": round(lg["oi"] / lot), "volume_lots": round(lg["volume"] / lot), "spread_pct": round(spread, 1), "breakeven": round(be, 2),
                "breakeven_pct": round(sgn * (be - spot) / spot * 100, 1), "spot": round(spot, 2), "investment": round(lot * ask), "loss_per_lot_at_sl": round(lot * (premium - sl)),
                "oi_score": score, "oi_notes": notes, "buildup": buildup(lg)[0], "pcr": view["pcr"],
                "call_wall": view["call_wall"] and {"strike": view["call_wall"]["strike"], "oi_lots": round(view["call_wall"]["oi"] / lot)},
                "put_wall": view["put_wall"] and {"strike": view["put_wall"]["strike"], "oi_lots": round(view["put_wall"]["oi"] / lot)},
                "idea": {k: idea.get(k) for k in ("direction", "entry", "stop", "target1", "target2", "setup", "grade", "horizon", "score")}, "text": text,
                "exit_by": "15:15 IST today" if idea["horizon"] == "intraday" else "your stock stop, target or 3 trading days before expiry, whichever comes first"}
        call["quality"] = round(0.45 * score + 0.25 * min(100.0, lg["pop"] or 40.0) + 0.30 * min(100.0, rr * 40.0), 1)
        call["why"] = ["Stock idea: %s %s (%s). Stop %g, targets %g / %g, price now %g" % (idea["direction"], idea["symbol"], idea.get("setup") or idea["horizon"], stop, t1, t2, spot),
                       "Strike %g %s, expiry %s (%d days): delta %.2f, probability of profit %s, IV %s" % (strike, side, expiry.strftime("%d %b"), (expiry - today).days, d,
                                                                                                          "n/a" if lg["pop"] is None else "%.0f%%" % lg["pop"], "n/a" if lg["iv"] is None else "%.0f%%" % lg["iv"]),
                       "Needs the stock to %s to %g (%.1f%%) for target 1 and to %g (%.1f%%) for target 2. Target 2 is the stretch: %s." % (
                           "rise" if side == "CE" else "fall", spot + sgn * m1, m1 / spot * 100, spot + sgn * m2, m2 / spot * 100,
                           "a move that size inside %d days is uncommon" % max(1, round(t_days)) if m2 / spot * 100 > 8 else "within normal swing range"),
                       "Liquidity: spread %.1f%%, open interest %d lots, volume today %d lots" % (spread, round(lg["oi"] / lot), round(lg["volume"] / lot)),
                       "Premiums are re-priced with Black-Scholes at the volatility implied by today's price (%.0f%%), assuming it does not change and %.0f day(s) pass." % (iv_m * 100, t_days)] + notes
        if capped:
            call["why"].append("The stock's own stop would cost more than %.0f%% of the premium, so the premium stop is capped at %.2f: exit on the premium even if the stock has not hit its stop" % (cfg["max_premium_loss_pct"], sl))
        return call, ""
    return None, "; ".join(why_not[:4]) or "no contract passed"


# ---------------------------------------------------------------- ideas -> calls
def norm_idea(rec: Dict, kind: str) -> Optional[Dict]:
    try:
        lo, hi = rec.get("entry_low"), rec.get("entry_high")
        entry = rec.get("entry") if rec.get("entry") is not None else ((lo + hi) / 2.0 if lo is not None and hi is not None else None)
        d = (rec.get("direction") or "BUY").upper()
        if entry is None or rec.get("stop") is None or rec.get("target1") is None or d not in ("BUY", "SELL"):
            return None
        return {"symbol": str(rec["symbol"]).upper(), "direction": d, "entry": float(entry), "stop": float(rec["stop"]), "target1": float(rec["target1"]),
                "target2": float(rec["target2"]) if rec.get("target2") is not None else None, "setup": rec.get("setup_label") or rec.get("strategy") or rec.get("setup"),
                "grade": (rec.get("research") or {}).get("grade") if isinstance(rec.get("research"), dict) else rec.get("grade"), "score": rec.get("score"),
                "horizon": "intraday" if kind == "intraday" else ("positional" if rec.get("horizon") == "positional" else "swing")}
    except (KeyError, TypeError, ValueError):
        return None


def collect_ideas(docs: Dict[str, Dict], cfg: Dict = CFG) -> List[Dict]:
    out, seen = [], set()
    for kind in ("intraday", "swing"):
        for rec in ((docs.get(kind) or {}).get("recs") or [])[: cfg["max_ideas"]]:
            idea = None if rec.get("strict") is False else norm_idea(rec, kind)
            if idea and idea["symbol"] not in seen:
                seen.add(idea["symbol"])
                out.append(idea)
    return out[: cfg["max_ideas"] * 2]


def build(ideas: List[Dict], key_of: Callable[[str], Optional[str]], get_json: Callable, tok: str, now_utc: datetime.datetime, cfg: Dict = CFG,
          log: Callable[[str], None] = lambda m: None, pause: float = 0.15) -> Dict:
    import time
    today = (now_utc + upx.IST).date()
    calls, skipped = [], []
    for idea in ideas:
        sym = idea["symbol"]
        key = key_of(sym)
        if not key:
            skipped.append({"symbol": sym, "reason": "no Upstox instrument for this stock"}); continue
        try:
            c = parse_contracts(get_json(upx.API + "/v2/option/contract?instrument_key=" + upx.urllib.parse.quote(key, safe=""), tok))
            time.sleep(pause)
            exp = pick_expiry(c["expiries"], today, cfg["dte_intraday"] if idea["horizon"] == "intraday" else cfg["dte_swing"])
            if not exp:
                skipped.append({"symbol": sym, "reason": "no expiry with enough days left"}); continue
            chain = parse_chain(get_json(upx.API + "/v2/option/chain?" + upx.urllib.parse.urlencode({"instrument_key": key, "expiry_date": exp.isoformat()}, safe="|"), tok))
            time.sleep(pause)
        except upx.UpstoxAuthError:
            raise
        except upx.UpstoxError as e:
            skipped.append({"symbol": sym, "reason": "option data unavailable: %s" % e}); log("  options %s: %s" % (sym, e)); continue
        call, reason = plan_call(idea, chain, c["lot"].get(exp) or 0, c["tick"].get(exp) or 0.05, exp, today, cfg) if c["lot"].get(exp) else (None, "lot size unknown")
        if call:
            calls.append(call)
        else:
            skipped.append({"symbol": sym, "reason": reason})
    calls.sort(key=lambda x: -x["quality"])
    for i, c in enumerate(calls, 1):
        c["rank"] = i
    return {"calls": calls, "skipped": skipped, "ideas_checked": len(ideas), "as_of": (now_utc + upx.IST).isoformat(timespec="minutes"),
            "note": "Each call buys one lot. No capital limit is applied here. Premium stops and targets are estimates from delta, gamma and theta, not guarantees: "
                    "confirm live prices in your broker. Buying options loses the whole premium if the stock does not move enough, in time."}
