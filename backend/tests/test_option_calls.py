"""Option-call engine on a Black-Scholes chain: strike choice, open-interest walls, premium stop and targets, refusal cases."""


def _check(cond, msg):
    assert cond, msg


def test_option_call_engine():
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
    P = _check
    # 1) clean bullish call, OI supportive: put OI heavy at 270 and added today, call OI heavy at 320 (beyond target)
    ce = lambda K: 150000 * (3 if K == 320 else 1) / 1.0 * 1; pe = lambda K: 150000 * (4 if K == 270 else 1)
    ce = lambda K: 80 * LOT * (6 if K == 320 else 1); pe = lambda K: 80 * LOT * (6 if K == 270 else 1)
    peprev = lambda K: pe(K) - (30 * LOT if K in (275, 280, 285, 290) else 0); ceprev = lambda K: ce(K) + (5 * LOT if K in (285, 290, 295) else 0)
    call, why = run(bull, chain(ce_oi=ce, pe_oi=pe, ce_prev=ceprev, pe_prev=peprev))
    P(call is not None, "1) supportive OI -> a call is issued" + ("" if call else " | refused: " + why))
    if call:
        print("\n" + call["text"] + "\n"); print("   rank-quality %.1f | oi_score %d | delta %.2f | POP %s | rr %.2f | SL -%d%% | breakeven %g (%.1f%%)" % (call["quality"], call["oi_score"], call["delta"], call["pop"], call["rr"], call["premium_loss_pct"], call["breakeven"], call["breakeven_pct"]))
        for w in call["why"]: print("   -", w[:170])
        P(0.35 <= call["delta"] <= 0.6 and call["entry_low"] <= call["entry_high"] and call["sl"] < call["entry_low"] < call["t1"] < call["t2"], "   levels are ordered SL < entry < T1 < T2, delta in range")
        P(call["rr"] >= 1.5 and call["spread_pct"] <= 7, "   reward:risk >= 1.5 and spread <= 7%")
    # 2) a heavy call-writer wall between price and the first target must block it
    wall = lambda K: 80 * LOT * (8 if K == 290 else 1)
    call2, why2 = run(bull, chain(ce_oi=wall, pe_oi=pe, ce_prev=wall, pe_prev=pe))
    P(call2 is None and "call writing" in why2, "2) call wall at 290 before target 296 -> refused: " + why2[:110])
    # 3) OI against the trade: call OI being added near the money, put OI unwinding, PCR low
    ce3 = lambda K: 80 * LOT * (3 if 280 <= K <= 295 else 1) * 2; pe3 = lambda K: 80 * LOT * 0.5
    ce3p = lambda K: ce3(K) - (60 * LOT if 280 <= K <= 295 else 0); pe3p = lambda K: pe3(K) + (40 * LOT if 280 <= K <= 290 else 0)
    call3, why3 = run(bull, chain(ce_oi=ce3, pe_oi=pe3, ce_prev=ce3p, pe_prev=pe3p))
    P(call3 is None, "3) OI against (call writing, put unwinding, low PCR) -> refused: " + why3[:120])
    # 4) thin market: volume far below 10 lots, OI below 50 lots
    call4, why4 = run(bull, chain(ce_oi=lambda K: 5 * LOT, pe_oi=lambda K: 5 * LOT, vol_lots=2))
    P(call4 is None and "thin" in why4, "4) illiquid chain -> refused: " + why4[:100])
    # 5) wide bid-ask
    call5, why5 = run(bull, chain(ce_oi=ce, pe_oi=pe, widen=0.25))
    P(call5 is None and "spread" in why5, "5) 25% wide spread -> refused: " + why5[:100])
    # 6) bearish idea -> BUY PE with a put-friendly OI picture (call OI added near money, put wall far below target)
    bear = {**bull, "direction": "SELL", "entry": 285.0, "stop": 294.0, "target1": 274.0, "target2": 265.0}
    ceb = lambda K: 80 * LOT * (6 if K == 300 else 1); peb = lambda K: 80 * LOT * (6 if K == 255 else 1)
    cebp = lambda K: ceb(K) - (30 * LOT if K in (285, 290, 295) else 0); pebp = lambda K: peb(K) + (3 * LOT if K in (275, 280, 285) else 0)
    call6, why6 = run(bear, chain(ce_oi=ceb, pe_oi=peb, ce_prev=cebp, pe_prev=pebp))
    P(call6 is not None and call6["side"] == "PE", "6) bearish idea -> BUY PE" + ("" if call6 else " | refused: " + why6))
    if call6: print("\n" + call6["text"] + "\n"); P(call6["sl"] < call6["entry_low"] < call6["t1"] and call6["breakeven"] < call6["strike"], "   put levels ordered, breakeven below strike")
    # 7) chasing / already beyond stop / already past target
    P(run({**bull, "entry": 270.0, "stop": 262.0}, chain(ce_oi=ce, pe_oi=pe))[0] is None, "7a) price far above the entry (chasing) -> refused")
    P("beyond the stop" in run({**bull, "stop": 290.0, "entry": 295.0, "target1": 310.0}, chain(ce_oi=ce, pe_oi=pe))[1], "7b) price already beyond the stop -> refused")
    P("past the first target" in run({**bull, "target1": 280.0, "target2": 290.0}, chain(ce_oi=ce, pe_oi=pe))[1], "7c) price already past target 1 -> refused")
    # 8) contracts and expiry choice
    cdoc = {"data": [{"instrument_type": "CE", "expiry": "2026-12-29", "lot_size": 1600, "tick_size": 0.05}, {"instrument_type": "PE", "expiry": "2026-12-29", "lot_size": 1600, "tick_size": 0.05},
                     {"instrument_type": "CE", "expiry": "2027-01-27", "lot_size": 1600, "tick_size": 0.05}, {"instrument_type": "FUT", "expiry": "2026-12-29", "lot_size": 1600}]}
    c = O.parse_contracts(cdoc)
    P(len(c["expiries"]) == 2 and c["lot"][datetime.date(2026, 12, 29)] == 1600, "8a) contracts parsed: 2 expiries, lot 1600, futures ignored")
    P(O.pick_expiry(c["expiries"], TODAY, 12) == datetime.date(2026, 12, 29) and O.pick_expiry(c["expiries"], datetime.date(2026, 12, 20), 12) == datetime.date(2027, 1, 27) and O.pick_expiry(c["expiries"], TODAY, 90) is None, "8b) swing needs 12+ days: Dec 29 now, Jan 27 once Dec is too close, None if nothing qualifies")
    # 9) end to end through build() with a fake API
    import urllib.parse
    def fake_get(url, tok):
        if "/v2/option/contract" in url: return cdoc
        if "/v2/option/chain" in url: return chain(ce_oi=ce, pe_oi=pe, ce_prev=ceprev, pe_prev=peprev)
        raise AssertionError(url)
    ideas = [bull, {**bull, "symbol": "NOKEY"}, {**bull, "symbol": "TMPV2", "direction": "SELL", "entry": 285.0, "stop": 294.0, "target1": 274.0, "target2": 265.0}]
    keys = {"TMPV": "NSE_EQ|INE1", "TMPV2": "NSE_EQ|INE2"}
    now = datetime.datetime(2026, 12, 12, 4, 0)
    doc = O.build(ideas, keys.get, fake_get, "T", now, pause=0)
    P(len(doc["calls"]) >= 1 and any(s["symbol"] == "NOKEY" for s in doc["skipped"]) and [c["rank"] for c in doc["calls"]] == list(range(1, len(doc["calls"]) + 1)), "9a) build(): %d call(s), unmapped stock skipped with a reason, ranks 1..N" % len(doc["calls"]))
    def auth_fail(url, tok): raise U.UpstoxAuthError("expired")
    try: O.build([bull], keys.get, auth_fail, "T", now, pause=0); P(False, "9b) auth error must propagate")
    except U.UpstoxAuthError: P(True, "9b) a rejected token stops option calls with the auth error (caller shows the reason)")
    def flaky(url, tok): raise U.UpstoxError("HTTP 503")
    d2 = O.build([bull], keys.get, flaky, "T", now, pause=0); P(d2["calls"] == [] and "unavailable" in d2["skipped"][0]["reason"], "9c) an API outage skips the stock with a reason, no crash")
    # 10) idea normalisation from real rec shapes
    sw = {"symbol": "tmpv", "direction": "BUY", "entry_low": 283, "entry_high": 287, "stop": 276, "target1": 296, "target2": 305, "setup": "PULLBACK", "research": {"grade": "B"}, "score": 70, "horizon": "swing"}
    it = {"symbol": "ABC", "direction": "SELL", "entry": 100, "stop": 102, "target1": 97, "target2": 95, "strategy": "ORB", "score": 80}
    a, b = O.norm_idea(sw, "swing"), O.norm_idea(it, "intraday")
    P(a["entry"] == 285 and a["symbol"] == "TMPV" and a["grade"] == "B" and b["horizon"] == "intraday" and b["direction"] == "SELL" and O.norm_idea({"symbol": "X"}, "swing") is None, "10) swing and intraday recs normalised; junk rejected")
    P(len(O.collect_ideas({"intraday": {"recs": [it]}, "swing": {"recs": [sw, {**sw, "symbol": "ABC"}]}})) == 2, "11) ideas collected from both docs, duplicates by symbol removed")

