"""Tests for the calculations that decide how much money is at risk: position size, trading costs, and the trade simulator that the
back-test and the forward journal both rely on. Each expected number below is worked out by hand in the comment next to it."""
import datetime
import json
import os
import random

import pytest

import scanner as sc          # backend/engine/scanner.py
import swing as sw            # backend/engine/swing.py

CFG = json.load(open(os.path.join(os.path.dirname(__file__), "..", "engine", "config.json")))


# ------------------------------------------------------------------ position sizing
def test_size_never_breaks_the_risk_or_cash_limit_and_is_maximal():
    r = random.Random(1)
    for _ in range(5000):
        entry = r.uniform(5, 5000)
        stop = entry * r.uniform(0.80, 0.995)
        capital, max_loss, pct = r.choice([15000, 50000, 200000]), r.choice([50, 150, 200, 1000]), r.choice([20, 40, 100])
        z = sc.size_position(entry, stop, capital, max_loss, pct)
        risk = entry - stop
        assert z["shares"] >= 0
        assert z["shares"] * risk <= max_loss + 1e-6                          # never risks more than the budget
        assert z["shares"] * entry <= capital * pct / 100 + 1e-6              # never uses more cash than allowed
        one_more = z["shares"] + 1                                            # and it is the LARGEST size that fits both
        assert one_more * risk > max_loss or one_more * entry > capital * pct / 100


def test_size_hand_examples():
    # risk per share 5, budget 150 -> 30 shares; cash cap 40% of 15,000 = 6,000 / 100 = 60 shares -> risk binds
    z = sc.size_position(100.0, 95.0, 15000, 150, 40)
    assert (z["shares"], z["bound_by"], z["max_loss"], z["cost"]) == (30, "max loss", 150.0, 3000.0)
    # a 2,800 stock with 128.6 risk per share: 150 // 128.6 = 1 share
    assert sc.size_position(2817.45, 2688.85, 15000, 150, 100)["shares"] == 1
    # one share would risk more than the budget -> zero shares (the trade must be refused, not rounded up)
    assert sc.size_position(2000.0, 1800.0, 15000, 150, 100)["shares"] == 0
    # cash binds: 6,000 / 1,000 = 6 shares even though risk would allow 150 // 1 = 150
    z = sc.size_position(1000.0, 999.0, 15000, 150, 40)
    assert (z["shares"], z["bound_by"]) == (6, "cash")


def test_size_rejects_a_stop_on_the_wrong_side():
    assert sc.size_position(100.0, 100.0, 15000, 150, 40) is None
    assert sc.size_position(100.0, 105.0, 15000, 150, 40) is None


# ------------------------------------------------------------------ trading costs
def test_charges_hand_calculation():
    # buy 10 @ 100 = 1,000; sell 10 @ 101 = 1,010
    # brokerage 0.03% each leg: 0.30 + 0.303 = 0.603 | STT 0.025% of sell: 0.2525 | exchange 0.00297% of 2,010: 0.0597
    # SEBI Rs 10 per crore of 2,010: 0.00201 | stamp 0.003% of buy: 0.03 | GST 18% of (0.603 + 0.0597 + 0.00201) = 0.1196
    assert sc.estimate_charges(100.0, 101.0, 10, CFG["charges"]) == pytest.approx(1.07, abs=0.011)


def test_brokerage_is_capped_per_order():
    big = sc.estimate_charges(1000.0, 1000.0, 1000, CFG["charges"])           # Rs 10 lakh each way: 0.03% would be Rs 300, capped at Rs 20 per order
    # brokerage 20 + 20 = 40 | STT 0.025% of 10,00,000 = 250 | exchange 0.00297% of 20,00,000 = 59.4
    # SEBI Rs 10 per crore: 20,00,000 / 1,00,00,000 = 0.2 crore -> Rs 2 | stamp 0.003% of 10,00,000 = 30 | GST 18% of (40 + 59.4 + 2) = 18.252
    assert big == pytest.approx(40 + 250 + 59.4 + 2 + 30 + 0.18 * (40 + 59.4 + 2), abs=0.01)
    uncapped = 2 * 1000000 * 0.03 / 100                                       # what brokerage would be without the cap
    assert uncapped == 600 and big < 600                                       # the cap is doing its job: total costs stay well under uncapped brokerage alone


def test_charges_grow_with_size_and_are_never_negative():
    last = 0
    for q in (1, 5, 50, 500):
        c = sc.estimate_charges(250.0, 251.0, q, CFG["charges"])
        assert c > last >= 0
        last = c


# ------------------------------------------------------------------ the trade simulator
SW = {"cost_roundtrip_pct": 0.25, "slippage_pct_per_side": 0.10, "chase_atr": 0.5}
F = {"swing": SW}
D0 = datetime.date(2026, 3, 2)


def bars(rows):
    return [{"d": D0 + datetime.timedelta(days=k), "o": o, "h": h, "l": l, "c": c} for k, (o, h, l, c) in enumerate(rows)]


def sig(**kw):
    base = {"setup": "T", "entry_type": "stop", "trigger": 100.0, "stop": 95.0, "target": 110.0, "risk": 5.0, "valid_days": 3, "max_days": 10, "exit_rule": None,
            "use_target": True, "atr": 2.0, "reasons": []}
    base.update(kw)
    return base


IND = {"sma5": [None] * 30, "sma50": [None] * 30}


def test_a_clean_target_hit():
    b = bars([(99, 100, 98, 99), (99, 101, 99, 100.5), (101, 111, 100, 110)])                 # signal bar, entry day (trigger 100), target day
    r = sw.simulate(b, IND, sig(), 0, F)
    assert r["status"] == "CLOSED" and r["reason"] == "target" and r["entry"] == 100.0 and r["exit"] == 110.0
    assert r["R"] == pytest.approx(2.0)                                                         # (110 - 100) / 5
    cost = 100.0 * (0.25 + 2 * 0.10) / 100                                                      # 0.45 per share
    assert r["R_net"] == pytest.approx((10 - cost) / 5, abs=1e-3)                               # costs always come off


def test_stop_and_target_in_the_same_candle_counts_as_a_loss():
    b = bars([(99, 100, 98, 99), (99, 112, 94, 100)])                                           # one candle spans both the stop (95) and the target (110)
    r = sw.simulate(b, IND, sig(), 0, F)
    assert r["reason"] == "stop" and r["exit"] == 95.0 and r["R"] == pytest.approx(-1.0)


def test_a_gap_through_the_stop_fills_at_the_open_not_the_stop():
    b = bars([(99, 100, 98, 99), (99, 101, 99, 100.5), (90, 91, 88, 89)])                      # next day opens at 90, below the 95 stop
    r = sw.simulate(b, IND, sig(), 0, F)
    assert r["reason"] == "stop" and r["exit"] == 90.0 and r["R"] == pytest.approx(-2.0)       # a 2R loss, not the 1R the stop promised


def test_a_gap_past_the_target_fills_at_the_open():
    b = bars([(99, 100, 98, 99), (99, 101, 99, 100.5), (115, 116, 114, 115)])
    r = sw.simulate(b, IND, sig(), 0, F)
    assert r["reason"] == "target" and r["exit"] == 115.0 and r["R"] == pytest.approx(3.0)


def test_a_breakout_that_gaps_far_above_the_trigger_is_skipped_not_chased():
    b = bars([(99, 100, 98, 99), (108, 109, 107, 108)])                                         # opens 8 above the trigger; limit is 0.5 x ATR = 1
    assert sw.simulate(b, IND, sig(), 0, F)["status"] == "EXPIRED"


def test_a_signal_that_never_triggers_expires():
    b = bars([(99, 100, 98, 99)] + [(97, 99.5, 96, 98)] * 5)                                    # never reaches the 100 trigger within 3 days
    assert sw.simulate(b, IND, sig(), 0, F)["status"] == "EXPIRED"


def test_time_exit_closes_at_the_close_of_the_last_day():
    b = bars([(99, 100, 98, 99), (99, 101, 99, 100.5)] + [(100, 102, 98, 101)] * 4)
    r = sw.simulate(b, IND, sig(max_days=3), 0, F)
    assert r["reason"] == "time" and r["days"] == 3 and r["exit"] == 101


def test_an_open_trade_stays_open_when_history_ends():
    b = bars([(99, 100, 98, 99), (99, 101, 99, 100.5), (100, 102, 99, 101)])
    assert sw.simulate(b, IND, sig(), 0, F)["status"] == "OPEN"


def test_entry_at_or_below_the_stop_is_refused():
    b = bars([(99, 100, 98, 99), (99, 101, 99, 100.5)])
    assert sw.simulate(b, IND, sig(stop=100.0), 0, F)["status"] == "EXPIRED"
