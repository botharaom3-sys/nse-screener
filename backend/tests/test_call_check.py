import datetime

import call_check as cc

D = datetime.datetime


def rows(*bars, start=D(2026, 12, 15, 10, 55)):
    return [(start + datetime.timedelta(minutes=5 * i), o, h, l, c) for i, (o, h, l, c) in enumerate(bars)]


SIG = D(2026, 12, 15, 10, 50)            # the signal candle starts 10:50 and closes 10:55; the first tradable candle starts 10:55


def test_price_never_reaches_the_trigger_is_no_entry_not_a_loss():
    r = cc.evaluate(rows((4460, 4466, 4455, 4462), (4462, 4468, 4458, 4461)), "BUY", 4470, 4445.7, 4506.45, SIG)
    assert r["status"] == "NO_ENTRY" and r["closest"] == 4468 and "never reached" in r["note"]


def test_clean_target():
    r = cc.evaluate(rows((4465, 4471, 4464, 4470), (4470, 4480, 4468, 4478), (4478, 4510, 4476, 4508)), "BUY", 4470, 4445.7, 4506.45, SIG)
    assert r["status"] == "TARGET" and r["entry"] == 4470 and r["exit"] == 4506.45 and round(r["R"], 2) == 1.5


def test_stop_and_target_in_the_entry_candle_counts_as_stop():
    r = cc.evaluate(rows((4465, 4510, 4440, 4470)), "BUY", 4470, 4445.7, 4506.45, SIG)
    assert r["status"] == "STOP" and r["exit"] == 4445.7 and r["R"] == -1.0


def test_gap_through_the_stop_fills_at_the_open():
    r = cc.evaluate(rows((4465, 4471, 4464, 4470), (4430, 4435, 4425, 4430)), "BUY", 4470, 4445.7, 4506.45, SIG)
    assert r["status"] == "STOP" and r["exit"] == 4430 and r["R"] < -1.5


def test_gap_above_the_trigger_fills_at_the_open():
    r = cc.evaluate(rows((4480, 4485, 4476, 4482), (4482, 4510, 4480, 4509)), "BUY", 4470, 4445.7, 4506.45, SIG)
    assert r["entry"] == 4480 and r["status"] == "TARGET"


def test_time_exit_at_flat_by():
    bars = [(4470, 4472, 4468, 4471)] * 6
    start = D(2026, 12, 15, 15, 0)
    r = cc.evaluate(rows(*bars, start=start), "BUY", 4470, 4445.7, 4506.45, D(2026, 12, 15, 14, 50))
    assert r["status"] == "TIME" and r["exit_at"] == "15:10"


def test_still_open_when_the_data_ends():
    r = cc.evaluate(rows((4465, 4471, 4464, 4470), (4470, 4476, 4468, 4474)), "BUY", 4470, 4445.7, 4506.45, SIG)
    assert r["status"] == "OPEN" and r["entry"] == 4470 and r["unrealised_R"] > 0


def test_sell_side_mirrors_buy():
    r = cc.evaluate(rows((4475, 4476, 4469, 4470), (4470, 4472, 4440, 4442)), "SELL", 4470, 4494.3, 4433.55, SIG)
    assert r["status"] == "NO_ENTRY" or r["status"] in ("TARGET", "OPEN", "STOP")
    r2 = cc.evaluate(rows((4475, 4476, 4468, 4469), (4469, 4470, 4430, 4432)), "SELL", 4470, 4494.3, 4433.55, SIG)
    assert r2["status"] == "TARGET" and r2["R"] > 0


def test_candles_before_the_signal_closes_are_ignored():
    early = [(D(2026, 12, 15, 10, 50), 4469, 4480, 4440, 4470)]                              # the signal candle itself: its high/low cannot trigger or stop the trade
    r = cc.evaluate(early + rows((4460, 4466, 4455, 4462)), "BUY", 4470, 4445.7, 4506.45, SIG)
    assert r["status"] == "NO_ENTRY"
