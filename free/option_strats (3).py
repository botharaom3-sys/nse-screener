"""Option strategies from the live option chain: defined-risk structures first, honest about what each one really is.

What this module does, for an index or an F&O stock:
  1. builds each structure from the chain at the prices you would really get (buy at the ask, sell at the bid, never the mid),
  2. works out maximum profit, maximum loss (or 'unlimited'), breakevens, the chance of profit, and the expected result after real charges,
  3. compares the implied volatility you are paid for with the volatility the stock or index has actually realised (the 'variance risk premium'),
  4. says plainly whether the structure fits YOUR loss limit and how much capital it would really need.

Structures (all built from the chain, none from opinion):
  defined-risk credit   bull put spread, bear call spread, iron condor, iron butterfly      (limited loss, capped profit, you sell time)
  defined-risk debit    bull call spread, bear put spread                                    (limited loss, capped profit, you buy direction)
  convex                long call, long put, long straddle, long strangle, call and put ratio backspreads
                        (limited loss; profit is uncapped on the side you want: the only family that gives limited loss with unlimited profit)
  hedge                 protective collar (needs the shares as well)
  unlimited risk        short straddle, short strangle: analysed for education, NEVER suggested.
No structure gives limited loss, unlimited profit and a high win rate at once: the convex family pays for its upside with a low chance of profit.

Honesty rules: no live data is invented; a missing price, volatility or event source is reported, never assumed; margin is not guessed (defined-risk
margin is taken as the maximum loss, which is the usual floor, and your broker's figure governs); charge rates change, so confirm them with your broker.
Pure functions plus one thin fetcher, so everything is tested offline.
"""
import datetime
import math
from typing import Callable, Dict, List, Optional, Tuple

import options_calls as oc

IST = datetime.timedelta(hours=5, minutes=30)
RISK_FREE = oc.RISK_FREE

CFG = {
    "dte_min": 14, "credit_delta": 0.25, "condor_delta": 0.16, "debit_long_delta": 0.55, "convex_delta": 0.45, "strangle_delta": 0.25,
    "backspread_short_delta": 0.50, "backspread_long_delta": 0.30, "collar_delta": 0.25,
    "width_steps": (1, 2, 3, 4, 5),                 # spread widths in multiples of the strike step
    "max_spread_pct": 6.0, "max_spread_ticks": 2,   # a leg is liquid if its bid-ask gap is under 6% of its mid OR within 2 ticks (cheap options)
    "min_oi_lots": 50, "min_credit_to_width": 0.15, "max_cost_share": 0.20,
    "max_loss_limit": 150.0, "risk_pct": 1.0,       # your loss limit per trade, and the % of capital a single trade may risk (for 'capital needed')
    "hv_blend": 0.5, "iv_history_min": 30,
}

# Charge rates for index/stock options in India. They change, so these are estimates: confirm with your broker.
CHARGES = {"brokerage_per_order": 20.0, "stt_sell_pct": 0.15, "exch_pct": 0.03503, "sebi_pct": 0.0001, "stamp_buy_pct": 0.003, "gst_pct": 18.0}

LABEL = {
    "bull_put_spread": "Bull put spread", "bear_call_spread": "Bear call spread", "iron_condor": "Iron condor", "iron_butterfly": "Iron butterfly",
    "bull_call_spread": "Bull call spread", "bear_put_spread": "Bear put spread", "long_call": "Long call", "long_put": "Long put",
    "long_straddle": "Long straddle", "long_strangle": "Long strangle", "call_backspread": "Call ratio backspread (1 x 2)", "put_backspread": "Put ratio backspread (1 x 2)",
    "protective_collar": "Protective collar (with shares)", "short_straddle": "Short straddle", "short_strangle": "Short strangle"}
CATEGORY = {
    "bull_put_spread": "DEFINED CREDIT", "bear_call_spread": "DEFINED CREDIT", "iron_condor": "DEFINED CREDIT", "iron_butterfly": "DEFINED CREDIT",
    "bull_call_spread": "DEFINED DEBIT", "bear_put_spread": "DEFINED DEBIT", "long_call": "CONVEX", "long_put": "CONVEX", "long_straddle": "CONVEX",
    "long_strangle": "CONVEX", "call_backspread": "CONVEX", "put_backspread": "CONVEX", "protective_collar": "HEDGE", "short_straddle": "UNLIMITED RISK", "short_strangle": "UNLIMITED RISK"}
VIEW = {"bullish": ("bull_put_spread", "bull_call_spread", "long_call", "call_backspread"), "bearish": ("bear_call_spread", "bear_put_spread", "long_put", "put_backspread"),
        "neutral": ("iron_condor", "iron_butterfly", "long_straddle", "long_strangle")}
SELLS_PREMIUM = ("bull_put_spread", "bear_call_spread", "iron_condor", "iron_butterfly", "short_straddle", "short_strangle")


def _n(x) -> Optional[float]:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x == x else None


# ---------------------------------------------------------------- payoff maths
def intrinsic(side: str, strike: float, s: float) -> float:
    return max(s - strike, 0.0) if side == "CE" else max(strike - s, 0.0)


def net_premium(legs: List[Dict]) -> float:
    """Money received (+) or paid (-) per share at entry, options only (a long leg pays its ask, a short leg receives its bid)."""
    return sum(-l["qty"] * l["price"] for l in legs if l["side"] in ("CE", "PE"))


def pnl(legs: List[Dict], s: float) -> float:
    """Profit or loss per share at expiry if the underlying finishes at s (before charges)."""
    tot = net_premium(legs)
    for l in legs:
        tot += l["qty"] * ((s - l["strike"]) if l["side"] == "STK" else intrinsic(l["side"], l["strike"], s))
    return tot


def _slope_up(legs: List[Dict]) -> float:
    """Profit per rupee of further rise once the underlying is above every strike."""
    return sum(l["qty"] for l in legs if l["side"] in ("CE", "STK"))


def extremes(legs: List[Dict]) -> Dict:
    """Exact maximum profit and loss for a piecewise-linear payoff: look at every kink, at zero, and at the slope beyond the highest strike."""
    pts = sorted({0.0} | {l["strike"] for l in legs})
    vals = [pnl(legs, p) for p in pts]
    up = _slope_up(legs)
    out = {"max_profit": max(vals), "max_loss": min(vals), "unlimited_profit": up > 1e-12, "unlimited_loss": up < -1e-12}
    if out["unlimited_profit"]:
        out["max_profit"] = None
    if out["unlimited_loss"]:
        out["max_loss"] = None
    return out


def breakevens(legs: List[Dict]) -> List[float]:
    """Every price at expiry where the result is exactly zero (exact, because the payoff is made of straight segments)."""
    pts = sorted({0.0} | {l["strike"] for l in legs})
    vals = [pnl(legs, p) for p in pts]
    out = []
    for i in range(len(pts) - 1):
        a, b, fa, fb = pts[i], pts[i + 1], vals[i], vals[i + 1]
        if fa == 0.0 and i > 0:
            out.append(a)
        elif fa * fb < 0:
            out.append(a + (b - a) * (-fa) / (fb - fa))
    if vals[-1] == 0.0 and len(pts) > 1:
        out.append(pts[-1])
    up = _slope_up(legs)
    if abs(up) > 1e-12:
        root = pts[-1] - vals[-1] / up
        if root > pts[-1] + 1e-9:
            out.append(root)
    return sorted({round(x, 2) for x in out if x > 0})


def terminal_grid(spot: float, vol: float, t: float, drift: float, step: float = 0.01, zmax: float = 6.0):
    """(price, probability weight) pairs for a lognormal terminal price: the standard way to price and score option payoffs."""
    n = int(zmax / step)
    pairs, tot = [], 0.0
    for i in range(-n, n + 1):
        z = i * step
        w = math.exp(-0.5 * z * z)
        pairs.append((spot * math.exp((drift - 0.5 * vol * vol) * t + vol * math.sqrt(t) * z), w))
        tot += w
    return [(s, w / tot) for s, w in pairs]


def expect(legs: List[Dict], lot: int, spot: float, vol: float, t: float, drift: float, costs: float) -> Tuple[float, float]:
    """(expected result per lot after charges, probability the result after charges is positive) if the underlying follows a lognormal with this volatility."""
    ev = pop = 0.0
    for s, w in terminal_grid(spot, vol, t, drift):
        r = pnl(legs, s) * lot - costs
        ev += w * r
        if r > 0:
            pop += w
    return ev, pop


# ---------------------------------------------------------------- charges
def option_charges(legs: List[Dict], lot: int, ch: Dict = CHARGES) -> float:
    """Round-trip charges per lot: every option leg is traded in and out (entry premium used for both sides, an estimate). Stock legs are not included."""
    opts = [l for l in legs if l["side"] in ("CE", "PE")]
    if not opts:
        return 0.0
    turnover = sum(l["price"] * lot * abs(l["qty"]) for l in opts)          # each leg is bought once and sold once
    brokerage = ch["brokerage_per_order"] * 2 * len(opts)
    exch = 2 * turnover * ch["exch_pct"] / 100.0
    sebi = 2 * turnover * ch["sebi_pct"] / 100.0
    stt = turnover * ch["stt_sell_pct"] / 100.0
    stamp = turnover * ch["stamp_buy_pct"] / 100.0
    return brokerage + exch + sebi + stt + stamp + ch["gst_pct"] / 100.0 * (brokerage + exch + sebi)


# ---------------------------------------------------------------- volatility
def realized_vol(closes: List[float], window: int) -> Optional[float]:
    """Annualised standard deviation of daily log returns over the last `window` returns."""
    c = [x for x in closes if isinstance(x, (int, float)) and x > 0]
    if len(c) < window + 1:
        return None
    r = [math.log(c[i] / c[i - 1]) for i in range(len(c) - window, len(c))]
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(252.0)


def blended_hv(closes: List[float], w: float = CFG["hv_blend"]) -> Optional[float]:
    a, b = realized_vol(closes, 20), realized_vol(closes, 60)
    if a is None and b is None:
        return None
    if a is None or b is None:
        return a if b is None else b
    return w * a + (1 - w) * b


def atm_iv(rows: List[Dict], spot: float, t: float) -> Optional[float]:
    """Implied volatility at the money, from the MID prices of the nearest call and put (average of the two)."""
    if not rows or t <= 0:
        return None
    k = min(rows, key=lambda r: abs(r["strike"] - spot))
    ivs = []
    for side, leg in (("CE", k.get("ce")), ("PE", k.get("pe"))):
        if leg and leg.get("bid") and leg.get("ask") and leg["ask"] >= leg["bid"] > 0:
            iv = oc.implied_vol((leg["bid"] + leg["ask"]) / 2.0, spot, k["strike"], t, side)
            if iv:
                ivs.append(iv)
    return sum(ivs) / len(ivs) if ivs else None


def iv_percentile(history: List, iv: float, min_obs: int = CFG["iv_history_min"]) -> Optional[float]:
    """Share of past ATM implied-volatility readings that were lower than today's. None until enough days have been recorded."""
    vals = [v for _, v in history if isinstance(v, (int, float))]
    if len(vals) < min_obs or iv is None:
        return None
    return 100.0 * sum(1 for v in vals if v < iv) / len(vals)


def record_iv(hist: Dict, name: str, date: str, iv: Optional[float], keep: int = 400) -> None:
    if iv is None:
        return
    series = hist.setdefault(name, [])
    if not series or series[-1][0] != date:
        series.append([date, round(iv, 4)])
    else:
        series[-1][1] = round(iv, 4)
    del series[:-keep]


# ---------------------------------------------------------------- building structures from a chain
def _bs_delta_abs(spot: float, k: float, t: float, iv: float, side: str) -> float:
    d1 = (math.log(spot / k) + (RISK_FREE + iv * iv / 2.0) * t) / (iv * math.sqrt(t))
    nd1 = oc._ncdf(d1)
    return nd1 if side == "CE" else 1.0 - nd1


def leg_delta(leg: Optional[Dict], side: str, spot: float, k: float, t: float) -> Optional[float]:
    if not leg:
        return None
    d = _n(leg.get("delta"))
    if d is not None:
        return abs(d)
    if leg.get("bid") and leg.get("ask") and leg["ask"] >= leg["bid"] > 0 and t > 0:
        iv = oc.implied_vol((leg["bid"] + leg["ask"]) / 2.0, spot, k, t, side)
        if iv:
            return _bs_delta_abs(spot, k, t, iv, side)
    return None


def liquid(leg: Optional[Dict], lot: int, tick: float, cfg: Dict, selling: bool) -> bool:
    """A leg is usable if it has a real quote, a tight enough bid-ask gap, and open interest. A bought leg needs an ask; a sold leg needs a bid."""
    if not leg:
        return False
    bid, ask = _n(leg.get("bid")) or 0.0, _n(leg.get("ask")) or 0.0
    if ask <= 0 or ask < bid or (selling and bid <= 0):
        return False
    if bid > 0:
        gap = ask - bid
        if gap / ((ask + bid) / 2.0) * 100.0 > cfg["max_spread_pct"] and gap > cfg["max_spread_ticks"] * tick + 1e-9:
            return False
    elif ask > 5 * tick * cfg["max_spread_ticks"]:
        return False                                          # no bid on anything but a very cheap wing: you could not get out
    return (_n(leg.get("oi")) or 0.0) / max(lot, 1) >= cfg["min_oi_lots"]


class Chain:
    """Rows of a parsed chain with the lookups the builders need."""

    def __init__(self, rows: List[Dict], spot: float, t: float, lot: int, tick: float, cfg: Dict):
        self.rows, self.spot, self.t, self.lot, self.tick, self.cfg = rows, spot, t, lot, tick, cfg
        self.by = {r["strike"]: r for r in rows}
        diffs = sorted(abs(rows[i + 1]["strike"] - rows[i]["strike"]) for i in range(len(rows) - 1))
        self.step = diffs[len(diffs) // 2] if diffs else 0.0

    def leg(self, strike: float, side: str) -> Optional[Dict]:
        r = self.by.get(strike)
        return r.get("ce" if side == "CE" else "pe") if r else None

    def ok(self, strike: float, side: str, selling: bool) -> bool:
        return liquid(self.leg(strike, side), self.lot, self.tick, self.cfg, selling)

    def pick(self, side: str, target: float, otm_only: bool = True) -> Optional[float]:
        """Strike whose absolute delta is closest to target (out of the money only unless told otherwise)."""
        best, bd = None, 9.0
        for r in self.rows:
            k = r["strike"]
            if otm_only and ((side == "CE" and k <= self.spot) or (side == "PE" and k >= self.spot)):
                continue
            d = leg_delta(r.get("ce" if side == "CE" else "pe"), side, self.spot, k, self.t)
            if d is not None and abs(d - target) < bd:
                best, bd = k, abs(d - target)
        return best

    def atm(self) -> Optional[float]:
        return min(self.by, key=lambda k: abs(k - self.spot)) if self.by else None


def _price(ch: Chain, strike: float, side: str, qty: int) -> Optional[Dict]:
    leg = ch.leg(strike, side)
    if not leg:
        return None
    p = _n(leg["ask"]) if qty > 0 else _n(leg["bid"])
    return {"side": side, "strike": strike, "qty": qty, "price": p} if p and p > 0 else None


def _legs(ch: Chain, spec: List[Tuple[float, str, int]]) -> Optional[List[Dict]]:
    out = []
    for k, side, q in spec:
        if not ch.ok(k, side, q < 0):
            return None
        l = _price(ch, k, side, q)
        if not l:
            return None
        out.append(l)
    return out


def candidates(strategy: str, ch: Chain, stock_price: Optional[float] = None) -> List[List[Dict]]:
    """Every buildable version of a strategy (several widths where it has a width). Illiquid or unquoted legs make a version impossible, never approximate."""
    c, out = ch.cfg, []
    widths = [w * ch.step for w in c["width_steps"]] if ch.step else []
    add = lambda spec: out.append(spec) if spec else None
    if strategy in ("bull_put_spread", "bear_call_spread", "iron_condor"):
        sp = ch.pick("PE", c["condor_delta"] if strategy == "iron_condor" else c["credit_delta"])
        sc_ = ch.pick("CE", c["condor_delta"] if strategy == "iron_condor" else c["credit_delta"])
        for w in widths:
            if strategy == "bull_put_spread" and sp:
                add(_legs(ch, [(sp, "PE", -1), (sp - w, "PE", 1)]))
            elif strategy == "bear_call_spread" and sc_:
                add(_legs(ch, [(sc_, "CE", -1), (sc_ + w, "CE", 1)]))
            elif strategy == "iron_condor" and sp and sc_:
                add(_legs(ch, [(sp, "PE", -1), (sp - w, "PE", 1), (sc_, "CE", -1), (sc_ + w, "CE", 1)]))
    elif strategy == "iron_butterfly":
        k0 = ch.atm()
        for w in widths:
            if k0:
                add(_legs(ch, [(k0, "CE", -1), (k0, "PE", -1), (k0 + w, "CE", 1), (k0 - w, "PE", 1)]))
    elif strategy in ("bull_call_spread", "bear_put_spread"):
        side = "CE" if strategy == "bull_call_spread" else "PE"
        lk = ch.pick(side, c["debit_long_delta"], otm_only=False)
        for w in widths:
            if lk:
                add(_legs(ch, [(lk, side, 1), (lk + w if side == "CE" else lk - w, side, -1)]))
    elif strategy in ("long_call", "long_put"):
        side = "CE" if strategy == "long_call" else "PE"
        k = ch.pick(side, c["convex_delta"], otm_only=False)
        if k:
            add(_legs(ch, [(k, side, 1)]))
    elif strategy == "long_straddle" or strategy == "short_straddle":
        k0, q = ch.atm(), (1 if strategy == "long_straddle" else -1)
        if k0:
            add(_legs(ch, [(k0, "CE", q), (k0, "PE", q)]))
    elif strategy in ("long_strangle", "short_strangle"):
        d, q = (c["strangle_delta"] if strategy == "long_strangle" else c["condor_delta"]), (1 if strategy == "long_strangle" else -1)
        kc, kp = ch.pick("CE", d), ch.pick("PE", d)
        if kc and kp:
            add(_legs(ch, [(kc, "CE", q), (kp, "PE", q)]))
    elif strategy in ("call_backspread", "put_backspread"):
        side = "CE" if strategy == "call_backspread" else "PE"
        ks, kl = ch.pick(side, c["backspread_short_delta"], otm_only=False), ch.pick(side, c["backspread_long_delta"])
        if ks and kl and ((side == "CE" and kl > ks) or (side == "PE" and kl < ks)):
            add(_legs(ch, [(ks, side, -1), (kl, side, 2)]))
    elif strategy == "protective_collar" and stock_price:
        kp, kc = ch.pick("PE", c["collar_delta"]), ch.pick("CE", c["collar_delta"])
        if kp and kc:
            legs = _legs(ch, [(kp, "PE", 1), (kc, "CE", -1)])
            if legs:
                add([{"side": "STK", "strike": stock_price, "qty": 1, "price": 0.0}] + legs)
    return out


# ---------------------------------------------------------------- analysis, fit and ranking
def analyze(strategy: str, legs: List[Dict], ch: Chain, hv: Optional[float], iv: Optional[float], limit: float, capital: Optional[float] = None,
            charges: Dict = CHARGES) -> Dict:
    lot, spot, t, cfg = ch.lot, ch.spot, ch.t, ch.cfg
    ex, np_ = extremes(legs), net_premium(legs)
    costs = option_charges(legs, lot, charges)
    ev_hv = pop_hv = None
    if hv:
        # Drift is the risk-free rate, the same drift the option prices assume, so this tests ONLY the volatility view (is the volatility you are paid for
        # higher or lower than what the market has recently delivered?) and carries no opinion on market direction. A zero drift would wrongly punish
        # bullish structures and flatter bearish ones.
        ev_hv, pop_hv = expect(legs, lot, spot, hv, t, RISK_FREE, costs)
    ev_iv, pop_iv = expect(legs, lot, spot, iv or hv or 0.2, t, RISK_FREE, costs)    # if the market's own volatility is right (fair-price world: about minus charges)
    mp = None if ex["max_profit"] is None else ex["max_profit"] * lot
    ml = None if ex["max_loss"] is None else -ex["max_loss"] * lot if ex["max_loss"] < 0 else 0.0
    be = breakevens(legs)
    d = {"strategy": strategy, "label": LABEL[strategy], "category": CATEGORY[strategy], "legs": [dict(l) for l in legs],
         "net": round(np_, 2), "net_per_lot": round(np_ * lot, 0), "max_profit": None if mp is None else round(mp, 0), "max_loss": None if ml is None else round(ml, 0),
         "unlimited_profit": ex["unlimited_profit"], "unlimited_loss": ex["unlimited_loss"], "breakevens": be,
         "breakeven_pct": [round(100.0 * (b / spot - 1.0), 1) for b in be], "pop": round(100.0 * pop_iv, 1), "pop_hv": None if pop_hv is None else round(100.0 * pop_hv, 1),
         "ev_hv": None if ev_hv is None else round(ev_hv, 0), "ev_iv": round(ev_iv, 0), "costs": round(costs, 0),
         "cost_share": None if not mp else round(costs / mp, 3), "rr": None if (mp is None or not ml) else round(mp / ml, 2), "lot": lot}
    risk_base = ml if ml else (abs(np_ * lot) or 1.0)
    d["score"] = round(((ev_hv if ev_hv is not None else ev_iv) / risk_base), 4)
    flags = []
    if ex["unlimited_loss"]:
        flags.append("UNLIMITED LOSS: excluded by your limited-loss rule")
    if d["category"] == "DEFINED CREDIT" and mp is not None and ml:
        if mp / (mp + ml) < cfg["min_credit_to_width"]:
            flags.append("credit is under %d%% of the spread width: you risk too much for what you collect" % round(100 * cfg["min_credit_to_width"]))
    if d["cost_share"] is not None and d["cost_share"] > cfg["max_cost_share"]:
        flags.append("charges take %d%% of the maximum profit" % round(100 * d["cost_share"]))
    if strategy in SELLS_PREMIUM and hv and iv and iv <= hv:
        flags.append("implied volatility (%.0f%%) is not above realised (%.0f%%): you are not paid for selling" % (100 * iv, 100 * hv))
    d["flags"] = flags
    fits = ml is not None and ml <= limit and not ex["unlimited_loss"]
    d["fits"] = bool(fits)
    d["capital_needed"] = None if ml is None else round(round(ml, 0) / (cfg["risk_pct"] / 100.0), 0)       # from the loss as displayed, so the two figures agree
    if ex["unlimited_loss"]:
        d["verdict"] = "EXCLUDED: unlimited risk"
    elif fits:
        d["verdict"] = "FITS your ₹%d loss limit" % limit
    else:
        d["verdict"] = "TOO BIG: can lose ₹%s per lot (%.0fx your limit); a %.0f%% risk rule needs about ₹%s of capital" % (
            "{:,.0f}".format(ml or 0), (ml or 0) / limit if limit else 0, cfg["risk_pct"], "{:,.0f}".format(d["capital_needed"] or 0))
    return d


def best_per_strategy(strategies: List[str], ch: Chain, hv: Optional[float], iv: Optional[float], limit: float, stock_price: Optional[float] = None) -> List[Dict]:
    out = []
    for s in strategies:
        cands = [analyze(s, legs, ch, hv, iv, limit) for legs in candidates(s, ch, stock_price)]
        cands = [c for c in cands if c["net"] != 0]
        if cands:
            out.append(max(cands, key=lambda c: c["score"]))
    return out


# ---------------------------------------------------------------- scanning an underlying and building the document
def view_from_bars(closes: List[float]) -> Optional[str]:
    """bullish / bearish / neutral from the price vs its 50 and 200 day averages (the same trend idea the equity setups use)."""
    if len(closes) < 200:
        return None
    sma = lambda n: sum(closes[-n:]) / n
    c, s50, s200 = closes[-1], sma(50), sma(200)
    return "bullish" if c > s50 > s200 else "bearish" if c < s50 < s200 else "neutral"


def scan_underlying(name: str, chain_doc: Dict, contracts: Dict, today: datetime.date, closes: Optional[List[float]], view: Optional[str], limit: float,
                    cfg: Dict = CFG, events: Optional[List[Dict]] = None, hist: Optional[Dict] = None, holds_shares: bool = False) -> Dict:
    exp = oc.pick_expiry(contracts["expiries"], today, cfg["dte_min"])
    if not exp:
        return {"name": name, "status": "skipped", "reason": "no expiry at least %d days away" % cfg["dte_min"]}
    lot, tick = contracts["lot"].get(exp), contracts["tick"].get(exp) or 0.05
    parsed = oc.parse_chain(chain_doc)
    if not lot or not parsed["spot"] or len(parsed["rows"]) < 6:
        return {"name": name, "status": "skipped", "reason": "lot size, spot or chain missing"}
    dte = (exp - today).days
    t = dte / 365.0
    ch = Chain(parsed["rows"], parsed["spot"], t, int(lot), tick, cfg)
    iv = atm_iv(parsed["rows"], ch.spot, t)
    hv = blended_hv(closes or [])
    if hist is not None:
        record_iv(hist, name, today.isoformat(), iv)
    ivp = iv_percentile(hist.get(name, []), iv) if hist is not None and iv else None
    n_obs = len((hist or {}).get(name, []))
    blocked = [e for e in (events or []) if e.get("kind") == "RESULTS" and e.get("date") and str(e["date"]) <= exp.isoformat()]
    banned = any(e.get("kind") == "F&O BAN" for e in (events or []))
    unverified = any(e.get("kind") == "UNVERIFIED" for e in (events or []))
    why = ("stock is in the F&O ban" if banned else "results before expiry" if blocked else
           "results dates or ban list not verified, so no selling trade" if unverified else "")
    strategies = list(VIEW.get(view or "neutral", VIEW["neutral"]))
    strategies += [s for s in ("iron_condor", "iron_butterfly", "long_straddle", "long_strangle") if s not in strategies]
    strategies += ["short_strangle", "short_straddle"]                      # analysed for education only, flagged as excluded
    if holds_shares:
        strategies.append("protective_collar")
    found = best_per_strategy(strategies, ch, hv, iv, limit, ch.spot if holds_shares else None)
    for c in found:
        c["view_match"] = c["strategy"] in VIEW.get(view or "neutral", ())
        if why and c["strategy"] in SELLS_PREMIUM:
            c["flags"].append("results on %s fall before expiry: selling premium into results is not allowed here" % blocked[0]["date"] if blocked else why)
            c["verdict"] = "BLOCKED: " + why
            c["fits"] = False
    found.sort(key=lambda c: (c["category"] == "UNLIMITED RISK", not c["view_match"], -c["score"]))
    move = ch.spot * iv * math.sqrt(t) if iv else None
    return {"name": name, "status": "ok", "spot": round(ch.spot, 2), "expiry": exp.isoformat(), "dte": dte, "lot": ch.lot, "view": view, "iv": None if iv is None else round(100 * iv, 1),
            "hv": None if hv is None else round(100 * hv, 1), "vrp": None if (iv is None or hv is None) else round(100 * (iv - hv), 1), "iv_percentile": None if ivp is None else round(ivp, 0),
            "iv_days": n_obs, "expected_move": None if move is None else round(move, 0), "expected_move_pct": None if move is None else round(100 * move / ch.spot, 1),
            "events_blocked": bool(blocked), "block_reason": why, "strategies": found}


def build(underlyings: List[Dict], get_json: Callable, tok: str, now_utc: datetime.datetime, closes_of: Callable, view_of: Callable, events_of: Callable,
          hist: Dict, limit: float, cfg: Dict = CFG, log: Callable[[str], None] = lambda m: None, pause: float = 0.15, api: str = "") -> Dict:
    """underlyings: [{'name', 'key', 'kind': 'index'|'stock'}]. Never raises for data problems: they are listed in 'skipped'."""
    import time
    import upstox_data as upx
    today = (now_utc + IST).date()
    out, skipped = [], []
    for u in underlyings:
        try:
            c = oc.parse_contracts(get_json((api or upx.API) + "/v2/option/contract?instrument_key=" + upx.urllib.parse.quote(u["key"], safe=""), tok))
            time.sleep(pause)
            exp = oc.pick_expiry(c["expiries"], today, cfg["dte_min"])
            if not exp:
                skipped.append({"name": u["name"], "reason": "no expiry at least %d days away" % cfg["dte_min"]})
                continue
            chain_doc = get_json((api or upx.API) + "/v2/option/chain?" + upx.urllib.parse.urlencode({"instrument_key": u["key"], "expiry_date": exp.isoformat()}, safe="|"), tok)
            time.sleep(pause)
        except upx.UpstoxAuthError:
            raise
        except upx.UpstoxError as e:
            skipped.append({"name": u["name"], "reason": "option data unavailable: %s" % e})
            log("  strategies %s: %s" % (u["name"], e))
            continue
        res = scan_underlying(u["name"], chain_doc, c, today, closes_of(u["name"]), view_of(u["name"]), limit, cfg, events_of(u["name"]), hist, u.get("kind") == "holding")
        (out if res["status"] == "ok" else skipped).append(res if res["status"] == "ok" else {"name": u["name"], "reason": res["reason"]})
    return {"underlyings": out, "skipped": skipped, "as_of": (now_utc + IST).isoformat(timespec="minutes"),
            "limits": {"max_loss": limit, "risk_pct": cfg["risk_pct"]},
            "note": "Prices are at the bid and ask you would really get, not the mid. Charges are estimates (confirm rates with your broker). Margin is taken as the maximum loss for "
                    "defined-risk structures: your broker's figure governs. The chance of profit and the expected result assume smooth (lognormal) price moves at one volatility; real "
                    "markets gap and have fat tails, so a seller's real results are worse than shown and a buyer's are somewhat better. Nothing here places an order."}
