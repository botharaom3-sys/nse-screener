"""The scan runs twice per build (equity, then the F&O view). The cache lets the second pass reuse what the first one downloaded.
These tests prove it reuses ONLY within one build and one moment, never serves stale or failed data, and changes no result."""
import copy
import datetime

import pytest

import build_site
import scan_fixtures as F
import upstox_data as U
import yahoo_intraday as yi
from app import settings_store as ss  # noqa: F401
from app.services import market

sc = yi.sc
NOW = F.NOW
OLDEST_END = min(max(s["t"]) for s in F.cases.values() if s["t"]) + 300           # the stock with the oldest newest-candle: every stock is fresh at FRESH
FRESH = datetime.datetime.fromtimestamp(OLDEST_END + 120, datetime.timezone.utc).replace(tzinfo=None)


@pytest.fixture()
def world(monkeypatch):
    for k, v in F.cases.items():
        v["meta"] = {"previousClose": 100.0}
    calls = {"spark": [], "chart": [], "ltp": [], "candles": []}
    market_ok = lambda: []
    monkeypatch.setattr(market, "get_holidays", market_ok)
    def fetch_spark(syms, rng, iv, pause, log=None):
        calls["spark"].append(sorted(syms))
        return {k: copy.deepcopy(F.cases[k]) for k in syms if k in F.cases}, 0, len(syms)
    monkeypatch.setattr(sc, "fetch_spark", fetch_spark)
    monkeypatch.setattr(sc, "yahoo_get", lambda path: path)
    def parse_chart(text, sym=""):
        calls["chart"].append(sym)
        if sym in F.cases:
            return copy.deepcopy(F.cases[sym])
        raise sc.ScanError("no data")
    monkeypatch.setattr(sc, "parse_chart", parse_chart)
    monkeypatch.setattr(sc, "load_universe", lambda path: [(k, k + " Ltd") for k in F.cases])
    key = {k: "NSE_EQ|INE" + k for k in F.cases}; rev = {v: k for k, v in key.items()}
    monkeypatch.setattr(U, "token", lambda: "T")
    monkeypatch.setattr(U, "load_instruments", lambda fetch=None: dict(key))
    def ltp(m, tok, get=None, pause=0, log=None):
        calls["ltp"].append(sorted(m))
        return {s: {"last": F.cases[s]["c"][-1], "volume": float(sum(F.cases[s]["v"][75:])), "cp": 100.0} for s in m if s in F.cases} if "NIFTY 50" not in m else {}
    monkeypatch.setattr(U, "fetch_ltp", ltp)
    def candles(k, tok, get=None):
        calls["candles"].append(rev[k])
        return {kk: list(F.cases[rev[k]][kk]) for kk in ("t", "o", "h", "l", "c", "v")}
    monkeypatch.setattr(U, "fetch_candles_today", candles)
    monkeypatch.setattr(yi.time, "sleep", lambda s: None)
    yi._CACHE.clear(); yi._CACHE["stamp"] = None
    import os
    s = build_site.load_settings(os.path.join(os.path.dirname(__file__), "..", "..", "free", "my_settings.json"))
    s["runners"]["min_rvol"] = 1.0
    return calls, s


def total(calls):
    """Every download, EXCEPT the two-row index quote, which is refreshed on every pass on purpose."""
    return len(calls["spark"]) + len(calls["chart"]) + len(calls["candles"]) + sum(1 for k in calls["ltp"] if "NIFTY 50" not in k)


def test_the_second_pass_reuses_the_first_passes_downloads(world):
    calls, s = world
    first = yi.run_intraday(s, FRESH, 0, lambda m: None)
    n1 = total(calls)
    second = yi.run_intraday(s, FRESH, 0, lambda m: None, symbols=["PULL", "EXT", "LOCK"])
    assert n1 > 0 and total(calls) == n1, "a repeat pass over the same moment must not download anything again"
    assert first["status"] == second["status"] == "ok"
    assert second["data_source"]["mode"] == "LIVE"


def test_a_new_moment_never_reuses_the_old_data(world):
    calls, s = world
    yi.run_intraday(s, FRESH, 0, lambda m: None)
    n1 = total(calls)
    yi.run_intraday(s, FRESH + datetime.timedelta(seconds=1), 0, lambda m: None)                 # even one second later is a different build
    assert total(calls) == 2 * n1


def test_cached_results_equal_fresh_results(world):
    calls, s = world
    yi.run_intraday(s, FRESH, 0, lambda m: None)
    cached = yi.run_intraday(s, FRESH, 0, lambda m: None)
    yi._CACHE.clear(); yi._CACHE["stamp"] = None
    fresh = yi.run_intraday(s, FRESH, 0, lambda m: None)
    key = lambda d: sorted((r["symbol"], r["verdict"], r["change_pct"]) for r in d["runners"]["rows"])
    assert key(cached) == key(fresh) and cached["counts"] == fresh["counts"]


def test_a_failed_download_is_not_cached_and_is_retried(world, monkeypatch):
    calls, s = world
    real = sc.parse_chart
    state = {"fail": True}
    def flaky(text, sym=""):
        if sym == "PULL" and state["fail"]:
            calls["chart"].append("PULL-FAILED")
            raise sc.ScanError("temporary Yahoo error")
        return real(text, sym)
    monkeypatch.setattr(sc, "parse_chart", flaky)
    yi.run_intraday(s, FRESH, 0, lambda m: None)
    assert "PULL-FAILED" in calls["chart"]
    state["fail"] = False
    before = calls["chart"].count("PULL")
    yi.run_intraday(s, FRESH, 0, lambda m: None)
    assert calls["chart"].count("PULL") > before, "the stock that failed must be downloaded again, not remembered as missing"


def test_changing_one_pass_never_leaks_into_the_cache(world):
    """A pass edits the quotes and series it receives. Those edits must not bleed into what the next pass sees."""
    calls, s = world
    yi.run_intraday(s, FRESH, 0, lambda m: None)
    snap = copy.deepcopy(yi._CACHE)
    yi.run_intraday(s, FRESH, 0, lambda m: None, symbols=["PULL"])
    for name in snap:
        if name not in ("stamp", "hits"):                                                         # the hit counter is meant to change
            assert snap[name] == yi._CACHE[name], name
