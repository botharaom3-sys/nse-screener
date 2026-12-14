import json, copy, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = sys.argv[1]
rec = json.load(open(os.path.join(HERE, "..", "fixtures", "intraday_rec.json")))
D = os.path.join(OUT, "data") + "/"
os.makedirs(D, exist_ok=True)
def w(name, doc): json.dump(doc, open(D + name, "w"))
def intraday(as_of, mode, recs=None):
    return {"status": "ok", "data_as_of": as_of, "recs": recs if recs is not None else [rec], "skipped": [], "counts": {"universe": 150, "shortlisted": 20, "signals": 3, "recommended": 1}, "data_source": {"mode": mode, "provider": "Upstox" if mode == "LIVE" else "Yahoo Finance", "reason": "", "quotes_live": 146 if mode == "LIVE" else 0, "quotes_total": 150, "candles_live": 20, "candles_failed": 0}, "indices": {}, "breadth": {"bullish": 40, "bearish": 30}}
for name, as_of, mode in (("live", "2026-12-14T11:05", "LIVE"), ("delayed", "2026-12-14T11:00", "DELAYED"), ("stale", "2026-12-14T10:20", "LIVE"), ("yesterday", "2026-12-12T15:10", "LIVE")):
    w("intraday_%s.json" % name, intraday(as_of, mode))
def swingrec(sym, date, valid=3, wl=True):
    return {"symbol": sym, "name": sym + " Ltd", "direction": "BUY", "setup": "NR7", "signal_date": date, "valid_days": valid, "current_price": 100, "entry_low": 102, "entry_high": 104, "stop": 96, "target1": 112, "target2": 118, "reward_risk": 2.5, "risk_per_share": 8, "shares": 10, "max_loss": 80,
            "confirm_score": 80, "engine_score": 75, "score": 70, "rs": 90, "vol_ratio": 1.3, "holding": "up to 10 days", "horizon": "swing", "explanation": "x", "weekly": "UP", "technical": ["t"], "reasons": ["r"], "research": {"grade": "A", "checks": [], "stress_loss": 80, "planned_loss": 80}, "watchlist": wl, "watchlist_reason": "NR7 back-test NOT PASSED."}
w("swing_fresh.json", {"signal_date": "2026-12-11", "recs": [swingrec("FRESHCO", "2026-12-11"), swingrec("OLDCO", "2026-12-04", 3)], "regime": "UP", "regime_note": "x", "today_verdict": "x", "skipped": [], "data_quality": {"checked": 400, "blocked": 3, "by_kind": {"jump": 2, "volume": 1}, "examples": [{"symbol": "SPLITCO", "reason": "a one-day move of -50% on 2026-09-02 (probably an unadjusted split, bonus or relisting)"}]}})
w("swing_stale.json", {"signal_date": "2026-12-04", "recs": [swingrec("STALECO", "2026-12-04")], "regime": "UP", "regime_note": "x", "today_verdict": "x", "skipped": []})
yrs = lambda vals: [{"year": str(2021 + i), "n": 60, "exp_R": v} for i, v in enumerate(vals)]
w("backtest_ev.json", {"as_of": "2026-12-12 10:00", "stocks": 373, "range": "5y", "setups": {
    "NR7": {"label": "NR7", "verdict": "NOT PASSED", "stats": {"n": 1037, "exp_R": -0.045, "by_year": yrs([0.1, -0.2, -0.1, 0.05, -0.15])}, "curve": []},
    "RANGE": {"label": "Range", "verdict": "TOO FEW TRADES", "stats": {"n": 38, "exp_R": 0.1, "by_year": yrs([0.3])[:1]}, "curve": []},
    "PULLBACK": {"label": "Pullback", "verdict": "PASSED", "stats": {"n": 300, "exp_R": 0.12, "by_year": yrs([0.1, 0.2, 0.15, -0.05, 0.1])}, "curve": []}}, "notes": [], "data_quality": {"checked": 400, "blocked": 27, "by_kind": {"jump": 20, "short": 7}, "examples": []}})
def tr(i, sym, setup, kind, R, status="CLOSED", **kw):
    t = {"id": "t%d" % i, "kind": kind, "symbol": sym, "setup": setup, "status": status, "direction": "BUY", "signal_date": "2026-11-%02d" % (1 + i % 27), "R": R, "R_net": R, "reason": "target" if R > 0 else "stop", "entry": 100, "exit": 101, "group": "swing_watch"}
    t.update(kw); return t
trades = {}
for i in range(34): trades["p%d" % i] = tr(i, "PB%d" % i, "PULLBACK", "swing", 0.2)                       # forward-positive pullback
for i in range(12): trades["o%d" % i] = tr(100 + i, "OR%d" % i, "ORB", "intraday", 0.1 if i % 2 else -0.05)
trades["x1"] = tr(200, "TAMPER", "NR7", "swing", 9.0, altered=True)
trades["x2"] = tr(201, "MISSED", "NR7", "swing", 0, status="NO_ENTRY")
trades["x3"] = tr(202, "LIVEPOS", "NR7", "swing", 0, status="OPEN")
trades["x4"] = tr(203, "WAITING", "NR7", "swing", 0, status="PENDING")
w("journal_ev.json", {"created": "2026-11-01T09:00", "updated": "2026-12-14T11:00", "method": "m", "trades": trades, "summary": [], "integrity": {"checked_at": "2026-12-14T11:00", "trades": len(trades), "altered_count": 1, "altered_ids": ["x1"]}, "restarts": ["2026-12-01T10:00"]})
w("meta.json", {"built_at": "2026-12-14T11:05", "settings": {"capital": 15000, "max_loss_per_trade": 150}, "errors": {}, "holidays": []})
w("meta_err.json", {"built_at": "2026-12-14T11:05", "settings": {"capital": 15000, "max_loss_per_trade": 150}, "errors": {"intraday": "Yahoo returned no data for the quick pass"}, "holidays": []})
w("options_old.json", {"status": "ok", "reason": "", "calls": [], "skipped": [], "as_of": "2026-12-14T09:30", "note": ""})
print("fixtures written:", len(os.listdir(D)))
