import datetime
import random

import dataquality as dq


def make(n=300, seed=1, start=100.0, vol=0.012, v=100000, skip_weekends=True):
    r = random.Random(seed)
    d, p, out = datetime.date(2025, 1, 1), start, []
    while len(out) < n:
        if d.weekday() < 5 or not skip_weekends:
            o = p
            p = p * (1 + r.gauss(0, vol))
            out.append({"d": d, "o": o, "h": max(o, p) * 1.003, "l": min(o, p) * 0.997, "c": p, "v": v})
        d += datetime.timedelta(days=1)
    return out


def test_clean_history_passes():
    r = dq.check_daily(make())
    assert r["ok"] and r["reasons"] == [] and r["jump"] is None


def test_an_unadjusted_two_for_one_split_is_blocked_with_its_date():
    b = make()
    for k in range(200, len(b)):                                  # prices halve from bar 200 on, exactly as an unadjusted 1:2 split looks
        for f in ("o", "h", "l", "c"):
            b[k][f] /= 2.0
    r = dq.check_daily(b)
    assert not r["ok"] and "jump" in r["kinds"]
    assert r["jump"]["date"] == b[200]["d"].isoformat() and abs(r["jump"]["close_change_pct"] + 50) < 6


def test_a_bonus_issue_gap_down_and_a_gap_up_are_both_caught():
    for factor in (0.6, 1.5):
        b = make()
        for k in range(250, len(b)):
            for f in ("o", "h", "l", "c"):
                b[k][f] *= factor
        assert "jump" in dq.check_daily(b)["kinds"]


def test_a_real_20_percent_circuit_move_is_not_a_jump():
    for factor in (1.20, 0.80):                                   # the largest move a banded stock can make in a day
        b = make()
        b[280]["c"] *= factor
        b[280]["h"] = max(b[280]["h"], b[280]["c"]); b[280]["l"] = min(b[280]["l"], b[280]["c"])
        for k in range(281, len(b)):
            for f in ("o", "h", "l", "c"):
                b[k][f] *= factor
        assert dq.check_daily(b)["ok"], factor


def test_an_old_jump_outside_the_window_no_longer_blocks():
    b = make(n=400)
    for k in range(40, len(b)):
        for f in ("o", "h", "l", "c"):
            b[k][f] /= 2.0                                        # the split is 360 bars ago: older than the 250-bar look-back
    assert dq.check_daily(b)["ok"]


def test_a_trading_halt_in_the_last_60_bars_is_blocked():
    b = make()
    for k in range(270, len(b)):
        b[k]["d"] += datetime.timedelta(days=14)                  # a two-week hole in the history
    r = dq.check_daily(b)
    assert not r["ok"] and "halt" in r["kinds"]


def test_normal_holiday_clusters_are_not_halts():
    b = make()
    for k in range(270, len(b)):
        b[k]["d"] += datetime.timedelta(days=4)                   # a long weekend plus a festival
    assert "halt" not in dq.check_daily(b)["kinds"]


def test_missing_volume_is_blocked():
    b = make()
    for k in range(len(b) - 30, len(b)):
        b[k]["v"] = 0
    r = dq.check_daily(b)
    assert not r["ok"] and "volume" in r["kinds"]


def test_too_little_history_is_blocked_not_guessed():
    r = dq.check_daily(make(n=60))
    assert not r["ok"] and r["kinds"] == ["short"]


def test_summary_counts():
    good, split = make(seed=1), make(seed=2)
    for k in range(250, len(split)):
        for f in ("o", "h", "l", "c"):
            split[k][f] /= 2.0
    res = {"GOOD": dq.check_daily(good), "SPLITCO": dq.check_daily(split), "NEW": dq.check_daily(make(n=40))}
    s = dq.summarize(res)
    assert s["checked"] == 3 and s["blocked"] == 2 and s["by_kind"] == {"jump": 1, "short": 1}
    assert [e["symbol"] for e in s["examples"]] == ["NEW", "SPLITCO"]
