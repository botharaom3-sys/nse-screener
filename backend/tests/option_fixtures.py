"""Shared fixtures for the option-call tests: a Black-Scholes-priced option chain with controllable open interest."""
import math, datetime, json
import options_calls as O, upstox_data as U
N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2))); n = lambda x: math.exp(-x * x / 2) / math.sqrt(2 * math.pi)
def bs(S, K, T, iv, r=0.07, call=True):
    d1 = (math.log(S / K) + (r + iv * iv / 2) * T) / (iv * math.sqrt(T)); d2 = d1 - iv * math.sqrt(T)
    price = S * N(d1) - K * math.exp(-r * T) * N(d2) if call else K * math.exp(-r * T) * N(-d2) - S * N(-d1)
    delta = N(d1) if call else N(d1) - 1; gamma = n(d1) / (S * iv * math.sqrt(T))
    theta = (-(S * n(d1) * iv) / (2 * math.sqrt(T)) - (r * K * math.exp(-r * T) * N(d2) if call else -r * K * math.exp(-r * T) * N(-d2))) / 365
    return price, delta, gamma, theta
TODAY = datetime.date(2026, 12, 12); EXP = datetime.date(2026, 12, 29); LOT = 1600
def chain(spot=285.0, ce_oi=None, pe_oi=None, ce_prev=None, pe_prev=None, vol_lots=40, iv=0.38, tick=0.05, widen=0.0, step=5):
    T = (EXP - TODAY).days / 365.0; rows = []
    for K in [x for x in range(220, 361, step)]:
        leg = {}
        for nm, call in (("call_options", True), ("put_options", False)):
            p, d, g, th = bs(spot, K, T, iv, call=call); p = max(round(round(p / tick) * tick, 2), tick)
            oi = (ce_oi if call else pe_oi)(K) if ((ce_oi if call else pe_oi)) else 4000 * LOT / 100
            prv = ((ce_prev if call else pe_prev)(K) if (ce_prev if call else pe_prev) else oi)
            half = max(tick, round(p * widen / 2 / tick) * tick) if widen else tick
            leg[nm] = {"instrument_key": "NSE_FO|%s%d" % ("C" if call else "P", K), "market_data": {"ltp": p, "close_price": round(p * 0.97, 2), "volume": vol_lots * LOT, "oi": oi, "prev_oi": prv, "bid_price": round(p - half, 2), "ask_price": round(p + half, 2)},
                       "option_greeks": {"delta": d, "gamma": g, "theta": th, "vega": 0.1, "iv": iv * 100, "pop": round((d if call else -d) * 100 * 0.9, 1)}}
        rows.append({"expiry": EXP.isoformat(), "strike_price": float(K), "underlying_spot_price": spot, "pcr": 1.0, **leg})
    return {"status": "success", "data": rows}
bull = {"symbol": "TMPV", "direction": "BUY", "entry": 285.0, "stop": 276.0, "target1": 296.0, "target2": 305.0, "setup": "PULLBACK", "grade": "B", "horizon": "swing", "score": 70}
def run(idea, ch, lot=LOT, exp=EXP):
    return O.plan_call(idea, O.parse_chain(ch), lot, 0.05, exp, TODAY)
