"""The forward journal is the evidence that decides whether any setup deserves real money. These tests protect its three promises:
an old call can never be changed unnoticed, nothing is ever deleted, and a restart is never silent."""
import copy
import datetime
import json
import os
import tempfile

import forward_journal as fj

NOW = datetime.datetime(2026, 12, 14, 4, 0)


def rec(sym="MANKIND", setup="COIL", date="2026-12-11", stop=2661.15, wl=True):
    return {"symbol": sym, "name": sym + " Ltd", "setup": setup, "signal_date": date, "entry_type": "stop", "trigger": 2817.45, "stop": stop, "target": 2982.65, "valid_days": 3,
            "max_days": 10, "exit_rule": None, "atr": 58.2, "risk_per_share": 128.6, "shares": 1, "watchlist": wl, "research": {"grade": "A"}, "fno": False}


def journal():
    return {"version": 1, "created": "2026-12-01T09:00", "trades": {}}


def test_fingerprint_covers_the_call_not_the_result():
    j = journal()
    fj.add_ideas(j, {"swing": {"status": "ok", "recs": [rec()]}}, "2026-12-11T16:40")
    t = next(iter(j["trades"].values()))
    fp = fj.fingerprint(t)
    t.update(status="CLOSED", exit=2982.65, R=1.0, R_net=0.9, reason="target")                  # results arrive later: the fingerprint must not move
    assert fj.fingerprint(t) == fp
    t["stop"] = 2000.0                                                                           # but moving the stop changes the call
    assert fj.fingerprint(t) != fp


def test_a_changed_call_is_detected_flagged_and_left_out_of_the_statistics():
    j = journal()
    fj.add_ideas(j, {"swing": {"status": "ok", "recs": [rec("AAA"), rec("BBB")]}}, "2026-12-11T16:40")
    altered, stamped = fj.stamp_and_verify(j)
    assert altered == [] and stamped == 2
    for t in j["trades"].values():
        t.update(status="CLOSED", R=1.0, R_net=1.0, reason="target")
    victim = next(k for k in j["trades"] if "BBB" in k)
    j["trades"][victim]["stop"] = 1.0                                                            # someone edits a stop-loss after the fact
    altered, stamped = fj.stamp_and_verify(j)
    assert altered == [victim] and stamped == 0 and j["trades"][victim]["altered"] is True
    closed = {g["key"]: g for g in fj.summary(j)}
    assert sum(g["n"] for g in closed.values() if g["key"] in ("swing", "swing_watch")) == 1     # only the untouched trade counts


def test_the_fno_view_upgrade_keeps_the_original_call():
    j = journal()
    first = rec(stop=2661.15)
    fj.add_ideas(j, {"fno_swing": {"status": "ok", "recs": [first]}}, "2026-12-11T16:40")        # first seen in the F&O-only view
    tid = next(iter(j["trades"]))
    assert j["trades"][tid]["fno_only"] is True and j["trades"][tid]["stop"] == 2661.15
    later = rec(stop=2500.0)                                                                     # a later scan re-issues it with different levels
    fj.add_ideas(j, {"swing": {"status": "ok", "recs": [later]}}, "2026-12-12T16:40")
    t = j["trades"][tid]
    assert t["fno_only"] is False and t["stop"] == 2661.15 and t["logged_at"] == "2026-12-11T16:40"
    assert len(j["trades"]) == 1


def test_a_logged_call_is_never_replaced_by_a_later_identical_id():
    j = journal()
    fj.add_ideas(j, {"swing": {"status": "ok", "recs": [rec(stop=2661.15)]}}, "2026-12-11T16:40")
    fj.add_ideas(j, {"swing": {"status": "ok", "recs": [rec(stop=2000.0)]}}, "2026-12-12T16:40")  # same id, different stop
    t = next(iter(j["trades"].values()))
    assert len(j["trades"]) == 1 and t["stop"] == 2661.15


def test_old_finished_rows_are_slimmed_never_deleted():
    j = journal()
    old, new, pending_old = rec("OLD", date="2024-01-02"), rec("NEW", date="2026-12-11"), rec("WAIT", date="2024-01-03")
    fj.add_ideas(j, {"swing": {"status": "ok", "recs": [old, new, pending_old]}}, "x")
    ids = {t["symbol"]: k for k, t in j["trades"].items()}
    j["trades"][ids["OLD"]].update(status="CLOSED", R_net=-1.0)
    n = fj.compact_old(j, "2026-12-14")
    assert n == 1 and "sim" not in j["trades"][ids["OLD"]] and j["trades"][ids["OLD"]]["R_net"] == -1.0 and j["trades"][ids["OLD"]]["stop"] == 2661.15
    assert "sim" in j["trades"][ids["NEW"]] and "sim" in j["trades"][ids["WAIT"]]               # recent and still-open rows are untouched
    assert len(j["trades"]) == 3


class _Stub:
    CLOSE = None
    def __getattr__(self, name):
        raise AssertionError("no network in this test: " + name)


def _run_update(d, log):
    f = {"charges": {}}
    settings = {"risk": {"slippage_pct": 0.1}}
    return fj.update(d, NOW, settings, f, _Stub(), _Stub(), _Stub(), 0, log)


def test_update_keeps_year_old_results_and_reports_integrity():
    with tempfile.TemporaryDirectory() as d:
        j = journal()
        fj.add_ideas(j, {"swing": {"status": "ok", "recs": [rec("ANCIENT", date="2024-01-02")]}}, "2024-01-02T16:40")
        t = next(iter(j["trades"].values())); t.update(status="CLOSED", R=-1.0, R_net=-1.1, reason="stop")
        json.dump(j, open(os.path.join(d, "journal.json"), "w"))
        logs = []
        _run_update(d, logs.append)
        out = json.load(open(os.path.join(d, "journal.json")))
        assert len(out["trades"]) == 1                                                           # a 2-year-old result is still there
        k = next(iter(out["trades"])); assert out["trades"][k]["R_net"] == -1.1 and "sim" not in out["trades"][k]
        assert out["integrity"]["altered_count"] == 0 and out["integrity"]["trades"] == 1


def test_update_reports_a_tampered_row_and_survives_it():
    with tempfile.TemporaryDirectory() as d:
        j = journal()
        fj.add_ideas(j, {"swing": {"status": "ok", "recs": [rec("AAA", date="2026-12-01"), rec("BBB", date="2026-12-01")]}}, "x")
        fj.stamp_and_verify(j)
        for t in j["trades"].values():
            t.update(status="CLOSED", R=0.5, R_net=0.4, reason="target")
        bad = next(k for k in j["trades"] if "BBB" in k)
        j["trades"][bad]["target"] = 9999.0
        json.dump(j, open(os.path.join(d, "journal.json"), "w"))
        logs = []
        _run_update(d, logs.append)
        out = json.load(open(os.path.join(d, "journal.json")))
        assert out["integrity"]["altered_count"] == 1 and out["integrity"]["altered_ids"] == [bad] and any("ALTERED" in l for l in logs)
        assert sum(g["n"] for g in out["summary"] if g["key"] in ("swing", "swing_watch")) == 1


def test_a_new_journal_is_disclosed_not_silent():
    with tempfile.TemporaryDirectory() as d:
        os.environ.pop("GITHUB_REPOSITORY", None)
        logs = []
        _run_update(d, logs.append)
        out = json.load(open(os.path.join(d, "journal.json")))
        assert out["restarts"] == ["2026-12-14T09:30"] and any("NEW JOURNAL" in l for l in logs)
        _run_update(d, logs.append)                                                              # the next run loads it normally: no second restart
        assert json.load(open(os.path.join(d, "journal.json")))["restarts"] == ["2026-12-14T09:30"]
