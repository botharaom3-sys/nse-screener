"""The option premium targets come from exact Black-Scholes re-pricing. These tests check the pricing against textbook values and
check the properties any correct option price must have."""
import datetime
import math

import pytest

import options_calls as O


def test_black_scholes_matches_the_textbook_example():
    # S = K = 100, one year, volatility 20%, rate 5%: call 10.4506, put 5.5735 (standard published values)
    assert O.bs_price(100, 100, 1.0, 0.20, "CE", 0.05) == pytest.approx(10.4506, abs=1e-3)
    assert O.bs_price(100, 100, 1.0, 0.20, "PE", 0.05) == pytest.approx(5.5735, abs=1e-3)


@pytest.mark.parametrize("S,K,T,iv", [(100, 90, 0.25, 0.3), (100, 110, 0.1, 0.5), (1195, 1220, 15 / 365, 0.46), (50, 50, 2.0, 0.15)])
def test_put_call_parity(S, K, T, iv):
    r = 0.065
    assert O.bs_price(S, K, T, iv, "CE", r) - O.bs_price(S, K, T, iv, "PE", r) == pytest.approx(S - K * math.exp(-r * T), abs=1e-9)


def test_expiry_value_is_intrinsic():
    assert O.bs_price(1250, 1220, 0, 0.4, "CE") == 30 and O.bs_price(1250, 1220, 0, 0.4, "PE") == 0
    assert O.bs_price(1180, 1220, 0, 0.4, "PE") == 40


@pytest.mark.parametrize("side", ["CE", "PE"])
def test_implied_vol_round_trip(side):
    for iv in (0.12, 0.3, 0.46, 0.9):
        px = O.bs_price(1195, 1220, 15 / 365, iv, side)
        assert O.implied_vol(px, 1195, 1220, 15 / 365, side) == pytest.approx(iv, abs=1e-5)


def test_implied_vol_refuses_impossible_prices():
    assert O.implied_vol(0.0, 1195, 1220, 0.04, "CE") is None
    assert O.implied_vol(5000, 1195, 1220, 0.04, "CE") is None             # more than the stock itself
    assert O.implied_vol(1.0, 1195, 1000, 0.04, "CE") is None              # below intrinsic value


def test_a_call_gains_value_as_the_stock_rises_but_never_more_than_the_stock():
    prev = -1
    for S in range(1000, 1600, 25):
        px = O.bs_price(S, 1220, 15 / 365, 0.46, "CE")
        assert px > prev and px <= S
        prev = px


def test_time_decay_hurts_the_buyer():
    now = O.bs_price(1195, 1220, 15 / 365, 0.46, "CE")
    later = O.bs_price(1195, 1220, 10 / 365, 0.46, "CE")
    assert later < now


def test_the_target_premium_never_exceeds_the_value_the_stock_level_can_support():
    """The old delta-gamma estimate grows without limit as the move grows; exact re-pricing can not exceed the stock price minus the strike
    plus the remaining time value. Check a +25% move on the LODHA-like contract."""
    S0, K, T, iv = 1195.0, 1220.0, 15 / 365, 0.465
    base = O.bs_price(S0, K, T, iv, "CE")
    target = S0 * 1.25
    exact = 35.3 + (O.bs_price(target, K, T - 3 / 365, iv, "CE") - base)
    intrinsic = target - K
    assert intrinsic <= exact <= intrinsic + 0.1 * target * iv * math.sqrt(T) * 2 + 35.3         # intrinsic plus a bounded time value, plus what was paid


def test_calls_carry_the_stock_move_each_target_needs():
    import option_fixtures as F
    ce = lambda K: 80 * F.LOT * (6 if K == 320 else 1)
    pe = lambda K: 80 * F.LOT * (6 if K == 270 else 1)
    peprev = lambda K: pe(K) - (30 * F.LOT if K in (275, 280, 285, 290) else 0)
    call, why = F.O.plan_call(F.bull, F.O.parse_chain(F.chain(ce_oi=ce, pe_oi=pe, pe_prev=peprev)), F.LOT, 0.05, F.EXP, F.TODAY)
    assert call, why
    assert call["t1_stock_level"] == pytest.approx(F.bull["target1"]) and call["t2_stock_level"] == pytest.approx(F.bull["target2"])
    assert call["t1_move_pct"] == pytest.approx((F.bull["target1"] / call["spot"] - 1) * 100, abs=0.06)
    assert 0 < call["t1_move_pct"] < call["t2_move_pct"] and call["t2"] >= call["t1"] > call["entry_high"] > call["sl"]
    assert any("Needs the stock to rise to" in w for w in call["why"]) and any("Black-Scholes" in w for w in call["why"])
    assert call["iv_model"] > 0 and call["gain_t2_pct"] >= call["gain_t1_pct"] > 0


def test_a_bearish_call_asks_for_a_fall():
    import option_fixtures as F
    bear = dict(F.bull, direction="SELL", entry=285.0, stop=294.0, target1=274.0, target2=265.0)
    ceb = lambda K: 80 * F.LOT * (6 if K == 300 else 1)
    peb = lambda K: 80 * F.LOT * (6 if K == 255 else 1)
    cebp = lambda K: ceb(K) - (30 * F.LOT if K in (285, 290, 295) else 0)
    call, why = F.O.plan_call(bear, F.O.parse_chain(F.chain(ce_oi=ceb, pe_oi=peb, ce_prev=cebp)), F.LOT, 0.05, F.EXP, F.TODAY)
    assert call and call["side"] == "PE" and call["t1_stock_level"] < call["spot"] and call["t2_stock_level"] < call["t1_stock_level"]
    assert call["sl"] < call["entry_low"] < call["t1"] <= call["t2"]
    assert any("Needs the stock to fall to" in w for w in call["why"])
