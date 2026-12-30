#!/usr/bin/env python3
"""Builds the free website (site/) from free Yahoo Finance data. Needs no keys and no account. Runs on GitHub Actions.

    python free/build_site.py --mode swing|intraday|both [--out site] [--pause 0.4]
Each part is independent: if one fails, the previous result stays on the site and the page shows what went wrong.
"""
import argparse
import copy
import datetime
import json
import os
import re
import shutil
import sys
import traceback
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.join(ROOT, "free")
sys.path.insert(0, os.path.join(ROOT, "backend"))
sys.path.insert(0, HERE)

from app import engine_bridge as eb                         # noqa: E402
from app import settings_store as ss                        # noqa: E402
from app.services import market, swing_screen               # noqa: E402
import yahoo_intraday                                       # noqa: E402
import fno as fno_list                                      # noqa: E402
import runners as runners_mod                               # noqa: E402
import sectors as sectors_mod                               # noqa: E402
import options_calls as options_mod                         # noqa: E402
try:                                                          # a missing optional file must not stop the whole site: it is reported on the page instead
    import option_strats as strat_mod                      # noqa: E402
except ImportError:
    strat_mod = None
import upstox_data as upx_                                  # noqa: E402
try:
    import events as ev_                                   # noqa: E402
except ImportError:
    ev_ = None
import best_pick                                            # noqa: E402
import strict                                             # noqa: E402
import forward_journal as journal                         # noqa: E402
from app import intraday_plus as ip                         # noqa: E402

sc, run, swing = eb.sc, eb.engine_run, eb.swing
IST = datetime.timedelta(hours=5, minutes=30)


BUILD_VERSION = "2026-12-22.1"      # index.html and swing.py carry the same stamp; any mismatch is reported on the page
PAGE_MARKERS = (("strategySection", "the option strategies panel"), ("edgeCheck", "the 'Is it luck?' check"), ("eventNote", "company-event notes"),
                ("acctText", "the account replay"), ("PAGE_VERSION", "the version stamp"))
ENGINE_NEEDS = (("account_sim", "the account replay"), ("RESEARCH_SETUPS", "the trailing-exit variants"), ("effective_cost_pct", "realistic costs"), ("ENGINE_VERSION", "the version stamp"))


def check_install(root, here, swing_mod, strat, ev, version=BUILD_VERSION, upx=None):
    """Is every file on GitHub current and in the right folder? Returns (problems, page_path, info). Never raises.
    The page is looked for in free/site (the right place), then free/ and the main folder (a wrong-folder upload still works, with a note)."""
    rel = lambda p: os.path.relpath(p, root).replace(os.sep, "/")
    problems, scored = [], []
    for p in (os.path.join(here, "site", "index.html"), os.path.join(here, "index.html"), os.path.join(root, "index.html")):
        if os.path.isfile(p):
            try:
                t = open(p, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            m = re.search(r'PAGE_VERSION\s*=\s*"([^"]+)"', t)
            scored.append((p, [d for k, d in PAGE_MARKERS if k not in t], m.group(1) if m else None))
    official = os.path.join(here, "site", "index.html")
    good = [x for x in scored if not x[1] and x[2] == version]
    chosen = next((x for x in good if x[0] == official), None) or (good[0] if good else None) or (scored[0] if scored else None)
    page_path = chosen[0] if chosen else official
    if not chosen:
        problems.append("free/site/index.html is missing. Upload the newest index.html into the free/site folder.")
    elif chosen not in good:
        why = ("it lacks " + ", ".join(chosen[1])) if chosen[1] else "its version is %s, not %s" % (chosen[2], version)
        problems.append("%s is out of date (%s). Upload the newest index.html into the free/site folder." % (rel(chosen[0]), why))
    elif chosen[0] != official:
        problems.append("The newest index.html is at %s. It works, but move it into the free/site folder." % rel(chosen[0]))
    missing = [d for a, d in ENGINE_NEEDS if not hasattr(swing_mod, a)]
    if missing or getattr(swing_mod, "ENGINE_VERSION", None) != version:
        problems.append("backend/engine/swing.py is out of date%s. Upload the newest swing.py into the backend/engine folder." % ((" (it lacks " + ", ".join(missing) + ")") if missing else ""))
    if upx is not None and not all(hasattr(upx, a) for a in ("check_swing_doc", "verify_closes")):
        problems.append("free/upstox_data.py is out of date (it lacks the Upstox close check). Upload the newest upstox_data.py into the free folder.")
    if strat is None:
        problems.append("free/option_strats.py is missing. Upload it into the free folder.")
    if ev is None:
        problems.append("free/events.py is missing. Upload it into the free folder.")
    info = {"ok": not problems, "version": version, "problems": problems, "page": rel(page_path), "page_version": chosen[2] if chosen else None}
    return problems, page_path, info


def install_message(problems):
    return "INSTALL CHECK: %d file(s) on GitHub are out of date or in the wrong folder. %s Fix them, then run the workflow again." % (len(problems), " ".join("(%d) %s" % (i + 1, p) for i, p in enumerate(problems)))


def where(e):
    """Short 'file:line in function' of the innermost frames, so a failure on GitHub can be diagnosed without the full log."""
    frames = traceback.extract_tb(e.__traceback__)[-2:]
    return " <- ".join("%s:%d in %s" % (os.path.basename(f.filename), f.lineno, f.name) for f in reversed(frames))


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def load_settings(path):
    patch = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    return ss.merge(ss.with_defaults({}), patch)


def read_holidays(path):
    if not os.path.exists(path):
        return []
    out = []
    for line in open(path, encoding="utf-8"):
        line = line.split("#")[0].strip()
        if line:
            out.append(datetime.date.fromisoformat(line).isoformat())
    return out


def write_json(doc, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    os.replace(path + ".tmp", path)


def load_evidence(data_dir):
    """Back-test evidence per setup from the last weekly back-test (empty until one has run)."""
    try:
        doc = json.load(open(os.path.join(data_dir, "swing_stats.json")))
    except (OSError, ValueError):
        return {}
    return {k: dict(v.get("stats", {}), verdict=v.get("verdict")) for k, v in (doc.get("setups") or {}).items()}


def build_backtest(settings, now, pause, symbols, rng="5y"):
    """The notebook's swing back-test on Yahoo data: every setup, every day, costs and slippage, matched control trades, no peeking."""
    f = ss.engine_config(settings, sc)
    sw = f["swing"]
    a = types.SimpleNamespace(symbols=",".join(symbols) if symbols else None, limit=None, pause=pause, top=None, range=rng, no_regime=False)
    syms = run.symbols_for(a)
    log("Back-test: ranking %d stocks by liquidity..." % len(syms))
    stage1, failed, total = sc.fetch_spark(syms, "1y", "1d", pause, log=log)
    if not stage1:
        raise sc.ScanError("Yahoo returned no charts (%d of %d requests failed). Yahoo may be down or blocking this server." % (failed, total))
    ranked = swing.liquid_rank(stage1, syms, f)
    top = [s_ for _, s_ in ranked][:sw["backtest_top"]]
    log("Downloading %s of daily history for %d stocks..." % (rng, len(top)))
    bars_by = {}
    for k, s_ in enumerate(top, 1):
        sc.time.sleep(pause)
        try:
            bars = swing.daily_bars(sc.parse_chart(sc.yahoo_get(sc.chart_path(s_, rng, "1d")), s_), now)
        except sc.ScanError:
            continue
        if len(bars) >= swing.WARMUP + 50:
            bars_by[s_] = bars
        if k % 25 == 0:
            log("  %d of %d downloaded" % (k, len(top)))
    dq_results = {s_: eb.dataquality.check_daily(b_) for s_, b_ in bars_by.items()}          # leave out stocks whose history cannot be trusted
    dq_sum = eb.dataquality.summarize(dq_results)
    bars_by = {s_: b_ for s_, b_ in bars_by.items() if dq_results[s_]["ok"]}
    if dq_sum["blocked"]:
        log("Back-test data quality: %d of %d stocks left out %s" % (dq_sum["blocked"], dq_sum["checked"], dq_sum["by_kind"]))
    if len(bars_by) < 20:
        raise sc.ScanError("only %d stocks have enough history (the relative-strength rank needs at least 20)" % len(bars_by))
    idx = run.fetch_index_bars(now, rng)
    regime = swing.regime_series(idx) if idx else None
    log("Replaying every setup on every day (no peeking at later bars)...")
    ctl = {}
    range_regime = swing.range_series(idx) if idx else None
    res = swing.backtest(bars_by, f, regime=regime, progress=log, controls=ctl, range_regime=range_regime)
    out = {"as_of": (now + IST).strftime("%Y-%m-%d %H:%M"), "stocks": len(bars_by), "range": rng, "regime_filter_used": regime is not None, "setups": {}, "data_quality": dq_sum}
    engine_doc = {"as_of": out["as_of"], "stocks": len(bars_by), "range": rng, "regime_filter_used": regime is not None, "setups": {}}
    for name, trades in res.items():
        st = swing.stats(trades, ctl.get(name))
        v = swing.verdict(st, f)
        engine_doc["setups"][name] = {"stats": st, "verdict": v}
        cum, curve = 0.0, []
        for t in sorted(trades, key=lambda t_: str(t_["exit_date"])):
            cum += t["R_net"]
            curve.append([str(t["exit_date"]), round(cum, 2)])
        step = max(1, len(curve) // 120)
        out["setups"][name] = {"label": swing.SETUP_LABEL[name], "research": name in swing.RESEARCH_SETUPS, "stats": st, "verdict": v, "account": swing.account_sim(trades, f), "account_control": swing.account_sim(ctl.get(name, []), f), "curve": curve[::step] + ([curve[-1]] if curve and (len(curve) - 1) % step else [])}
    out["setups"] = dict(sorted(out["setups"].items(), key=lambda kv: kv[0] != "RANGE"))      # newest setup first, so it is visible in the short run summary
    out["notes"] = ["Long-only daily trades. Costs are worked out for the position size this account trades (%.2f%% round trip, which includes the flat depository fee) plus slippage (%.2f%% a side)." % (swing.effective_cost_pct(sw, f), sw["slippage_pct_per_side"]),
                    "SURVIVORSHIP BIAS: it tests today's most liquid stocks only. Stocks that were delisted, merged or collapsed during these years are missing, so results are, if anything, too optimistic. A setup that fails here has failed on the easy version of the test.",
                    "Stocks with an unadjusted split or bonus, a trading halt or missing volume in their history are left out (%d of %d checked), because those faults create fake gaps and fake trades." % (dq_sum["blocked"], dq_sum["checked"]),
                    "Walk-forward: every calendar year is also scored separately (column 'By year'). A pass needs at least 60% of the judgeable years positive after costs, so one lucky year cannot carry a setup.",
                    "Yahoo data is unofficial and daily candles only: this tests the swing setups, not the intraday strategies (those are scored forward, in the Journal).",
                    "PASSED means: enough trades, positive in both halves of history and in most years, and an edge over matched control trades, with the t-test clustered by month because trades taken in the same month are not independent. It means 'did not fail', not 'will work'."]
    return out, engine_doc


def build_swing(settings, now, pause, symbols, evidence=None):
    f = ss.engine_config(settings, sc)
    a = types.SimpleNamespace(symbols=",".join(symbols) if symbols else None, limit=None, pause=pause, top=None)
    bars_by, like, idx, info = run.swing_data_yahoo(a, f, now)
    names = dict(sc.load_universe(run.UNIVERSE))
    doc = swing_screen.screen_loaded(bars_by, like, idx, info, now, settings, names, log, evidence=evidence or {})
    doc["source"] = "Yahoo Finance (free, unofficial)"
    upx_.check_swing_doc(doc, now, log)               # every idea's close is cross-checked with Upstox when the token works
    if ev_ is not None:
        ev_.annotate_doc(doc, now, log)               # results dates, ex-dates and the F&O ban list; "unavailable" is reported, never read as "clear"
    if (doc.get("price_check") or {}).get("status") == "checked":
        doc["source"] = "Yahoo Finance daily candles, closes cross-checked with Upstox"
    return doc


def write_if_newer(doc, path):
    """Never replace a result with an OLDER one (a delayed scheduled run once overwrote fresh swing ideas with data from a day earlier)."""
    try:
        with open(path, encoding="utf-8") as fh:
            old = json.load(fh)
        if str(old.get("data_as_of") or "") > str(doc.get("data_as_of") or ""):
            log("kept the existing %s: its data (%s) is newer than the new scan's data (%s)" % (os.path.basename(path), old.get("data_as_of"), doc.get("data_as_of")))
            return False
    except Exception:
        pass
    write_json(doc, path)
    return True


def fno_settings(settings):
    """Same quality rules, but no capital limit: used only for the F&O view, where every idea is shown for one lot."""
    s = copy.deepcopy(settings)
    s["risk"].update(capital=1e7, max_loss_per_trade=50000.0, max_daily_loss=1e6, risk_pct=10.0, max_trades_per_day=50, max_position_pct=100.0)
    s["filters"]["max_price"] = 1e6
    s["swing"]["max_position_pct"] = 100.0
    s["intraday"]["shortlist"] = min(s["intraday"]["shortlist"], 60)
    return s


def build_options_doc(data_dir, now, log):
    """Option BUY calls (CE/PE) from today's F&O stock ideas, using the live Upstox option chain. Never raises for data problems: the reason goes in the doc."""
    stamp = (now + IST).isoformat(timespec="minutes")
    base = {"calls": [], "skipped": [], "as_of": stamp, "note": "", "ideas_checked": 0}
    tok = upx_.token()
    if not tok:
        return {**base, "status": "needs_token", "reason": "Option calls need the live Upstox feed. Add the UPSTOX_ANALYTICS_TOKEN secret (see the Market tab note)."}
    def rd(name):
        try:
            with open(os.path.join(data_dir, name), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None
    today = (now + IST).date().isoformat()
    docs, ideas_as_of = {}, None
    for kind in ("intraday", "swing"):
        d = rd("fno_%s.json" % kind)
        if not d or d.get("status") != "ok":
            continue
        if kind == "intraday" and str(d.get("data_as_of") or "")[:10] != today:
            continue                                          # yesterday's intraday ideas are dead
        docs[kind] = d
        ideas_as_of = max(ideas_as_of or "", str(d.get("data_as_of") or d.get("signal_date") or ""))
    ideas = options_mod.collect_ideas(docs)
    if not ideas:
        return {**base, "status": "ok", "reason": "No F&O stock idea is active right now, so there is nothing to build an option call from.", "ideas_as_of": ideas_as_of}
    try:
        key_map = upx_.load_instruments()
        doc = options_mod.build(ideas, key_map.get, upx_.get_json, tok, now, log=log)
    except upx_.UpstoxError as e:
        return {**base, "status": "unavailable", "reason": "%s. Option calls are paused until it works." % str(e).rstrip("."), "ideas_checked": len(ideas), "ideas_as_of": ideas_as_of}
    doc["status"], doc["reason"], doc["ideas_as_of"] = "ok", "", ideas_as_of
    return doc


def _yahoo_closes(sym, now, index=False):
    """Daily closes for realised volatility and trend (2 years); None if Yahoo will not give them. Never raises."""
    try:
        path = sc.index_chart_path(sym, "2y", "1d") if index else sc.chart_path(sym, "2y", "1d")
        return [b["c"] for b in swing.daily_bars(sc.parse_chart(sc.yahoo_get(path), sym), now)]
    except sc.ScanError:
        return None


def build_strategies_doc(data_dir, now, log, settings):
    """Option strategies (defined risk first) for Nifty, Bank Nifty and up to 4 F&O stocks from today's ideas, from the live Upstox chain.
    Never raises for data problems: the reason goes in the doc. Also grows the ATM implied-volatility history (iv_history.json) one reading per day."""
    stamp = (now + IST).isoformat(timespec="minutes")
    limit = float(ss.effective_max_loss(settings))
    base = {"underlyings": [], "skipped": [], "as_of": stamp, "limits": {"max_loss": limit, "risk_pct": strat_mod.CFG["risk_pct"] if strat_mod else 1.0}, "note": ""}
    if strat_mod is None:
        return {**base, "status": "unavailable", "reason": "free/option_strats.py is missing on GitHub. Upload it into the free folder."}
    tok = upx_.token()
    if not tok:
        return {**base, "status": "needs_token", "reason": "Option strategies need the live Upstox option chain. Add the UPSTOX_ANALYTICS_TOKEN secret."}

    def rd(name):
        try:
            with open(os.path.join(data_dir, name), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None
    today = (now + IST).date().isoformat()
    docs = {}
    for kind in ("intraday", "swing"):
        d = rd("fno_%s.json" % kind)
        if d and d.get("status") == "ok" and not (kind == "intraday" and str(d.get("data_as_of") or "")[:10] != today):
            docs[kind] = d
    index_closes = {"NIFTY": _yahoo_closes("^NSEI", now, True), "BANKNIFTY": _yahoo_closes("^NSEBANK", now, True)}
    try:
        key_map = upx_.load_instruments()
    except upx_.UpstoxError as e:
        return {**base, "status": "unavailable", "reason": "%s. Option strategies are paused until it works." % str(e).rstrip(".")}
    unders = [{"name": "NIFTY", "key": "NSE_INDEX|Nifty 50", "kind": "index"}, {"name": "BANKNIFTY", "key": "NSE_INDEX|Nifty Bank", "kind": "index"}]
    stock_view = {}
    for idea in options_mod.collect_ideas(docs)[:4]:
        key = key_map.get(idea["symbol"])
        if key:
            unders.append({"name": idea["symbol"], "key": key, "kind": "stock"})
            stock_view[idea["symbol"]] = "bullish" if idea["direction"] == "BUY" else "bearish"
    cache = dict(index_closes)

    def closes_of(name):
        if name not in cache:
            cache[name] = _yahoo_closes(name, now)
        return cache[name]
    if ev_ is not None and not ev_._CACHE.get("ev"):
        ev_.annotate_doc({"recs": []}, now, log)              # an intraday-only run has not read NSE yet
    ev = (ev_._CACHE.get("ev") if ev_ is not None else None) or {}
    evs, sources, ban = ev.get("events") or {}, ev.get("sources") or {}, set(ev.get("ban") or [])
    checked = all((sources.get(k) or {}).get("status") == "ok" for k in ("meetings", "ban"))

    def events_of(n):
        if n in ("NIFTY", "BANKNIFTY"):                       # an index has no results and is never banned
            return []
        return evs.get(n, []) + ([{"kind": "F&O BAN"}] if n in ban else []) + ([] if checked else [{"kind": "UNVERIFIED"}])
    hist_path = os.path.join(data_dir, "iv_history.json")
    hist = rd("iv_history.json")
    hist = hist if isinstance(hist, dict) else {}
    try:
        doc = strat_mod.build(unders, upx_.get_json, tok, now, closes_of, lambda n: stock_view.get(n) or strat_mod.view_from_bars(index_closes.get(n) or []),
                              events_of, hist, limit, log=log)
    except upx_.UpstoxError as e:
        return {**base, "status": "unavailable", "reason": "%s. Option strategies are paused until it works." % str(e).rstrip(".")}
    write_json(hist, hist_path)
    doc["status"], doc["reason"] = "ok", ""
    try:
        import strategy_journal
        keys = {u["name"]: u["key"] for u in unders}
        holidays = read_holidays(os.path.join(HERE, "holidays.txt"))
        doc["journal"] = strategy_journal.update(data_dir, doc, keys, upx_.get_json, tok, now, {str(d) for d in holidays}, log)
    except Exception as e:                                     # the journal must never stop the strategies from showing
        doc["journal"] = {"error": "selling journal failed: %s: %s" % (type(e).__name__, e)}
    return doc


def run_fno_part(part, settings, now, pause, fno, evidence):
    """F&O stocks only, capital limits ignored, shown per lot. Never allowed to break the main scan."""
    fs, syms = fno_settings(settings), sorted(fno["symbols"])
    if part == "swing":
        doc = build_swing(fs, now, pause, syms, evidence)
    else:
        doc = yahoo_intraday.run_intraday(fs, now, pause, log, syms)
    if doc.get("status") == "ok":
        fno_list.as_lot(doc.get("recs", []), fno)
        best_pick.mark(doc.get("recs", []), part, 3 if part == "swing" else 2)
        doc["fno_view"] = True
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["swing", "intraday", "both", "backtest"], default="both")
    ap.add_argument("--out", default=os.path.join(ROOT, "site"))
    ap.add_argument("--pause", type=float, default=0.4)
    ap.add_argument("--now", help="pretend it is this IST time (tests), e.g. 2026-11-26 10:30; add Z for UTC")
    ap.add_argument("--symbols", help="comma-separated symbols instead of the whole market (tests)")
    ap.add_argument("--settings", default=os.path.join(HERE, "my_settings.json"))
    ap.add_argument("--holidays", default=os.path.join(HERE, "holidays.txt"))
    args = ap.parse_args(argv)

    eb.configure(os.path.join(args.out, "_work"))            # engine scratch space, not published
    data_dir = os.path.join(args.out, "data")
    os.makedirs(data_dir, exist_ok=True)
    now = sc.parse_now(args.now) if args.now else sc.utc_now()
    meta_path = os.path.join(data_dir, "meta.json")
    meta = json.load(open(meta_path)) if os.path.exists(meta_path) else {}
    meta.update(built_at=(now + IST).isoformat(timespec="seconds"), source="Yahoo Finance (free, delayed, unofficial)")
    errors = meta.setdefault("errors", {})
    errors.pop("install", None)
    install_problems, page_path, install_info = check_install(ROOT, HERE, swing, strat_mod, ev_, upx=upx_)
    meta["install"] = install_info
    if install_problems:
        log(install_message(install_problems))
    symbols = [s.strip().upper() for s in args.symbols.split(",")] if args.symbols else None

    try:
        settings = load_settings(args.settings)
        holidays = read_holidays(args.holidays)
    except (ss.SettingsError, ValueError, OSError) as e:
        errors["settings"] = "Your settings file has a problem and was not used: %s" % e
        meta["last_ok"] = False
        if install_problems:
            errors["install"] = install_message(install_problems)
        write_json(meta, meta_path)
        log(errors["settings"])
        shutil.copy(page_path, os.path.join(args.out, "index.html"))
        return 0
    errors.pop("settings", None)
    swing.HOLIDAYS = set(holidays)                           # signal windows and review-by dates skip NSE holidays too
    market.get_holidays = lambda: holidays                   # the free build has no database; holidays come from free/holidays.txt
    meta["settings"] = {"capital": settings["risk"]["capital"], "max_loss_per_trade": ss.effective_max_loss(settings), "max_daily_loss": settings["risk"]["max_daily_loss"],
                        "min_rr": settings["risk"]["min_rr"]}
    meta["market"] = market.market_status(now)
    meta["holidays"] = holidays

    fno = fno_list.load(log)                                  # F&O stock list + lot sizes (NSE file, or the saved backup)
    meta["fno"] = {"source": fno["source"], "note": fno["note"], "count": len(fno["symbols"])}
    risk_cap = ss.effective_max_loss(settings)
    parts = ("swing", "intraday") if args.mode == "both" else (args.mode,)          # the back-test runs weekly on its own
    for part in parts:
        try:
            if part == "backtest":
                doc, engine_doc = build_backtest(settings, now, args.pause, symbols)
                write_json(doc, os.path.join(data_dir, "backtest.json"))
                write_json(engine_doc, os.path.join(data_dir, "swing_stats.json"))
                meta["backtest_ran_at"] = (now + IST).isoformat(timespec="minutes")
                doc = {"message": "back-test of %d stocks done" % doc["stocks"]}
            elif part == "swing":
                doc = build_swing(settings, now, args.pause, symbols, load_evidence(data_dir))
                fno_list.tag(doc.get("recs", []), fno, risk_cap, "swing")
                best_pick.mark(doc.get("recs", []), "swing", settings["swing"]["max_open_positions"])
                write_if_newer(doc, os.path.join(data_dir, "swing.json"))
                meta["swing_ran_at"] = (now + IST).isoformat(timespec="minutes")
                try:                                          # sector rotation: its own file, and its own failure never touches the swing result
                    def _closes(sym_):
                        ser = sc.parse_chart(sc.yahoo_get(sc.index_chart_path(sym_, "1y", "1d")), sym_)
                        return [b["c"] for b in swing.daily_bars(ser, now)]
                    sec_doc = sectors_mod.build(_closes, log)
                    sec_doc["as_of"] = (now + IST).isoformat(timespec="minutes")
                    if sec_doc["loaded"]:
                        write_json(sec_doc, os.path.join(data_dir, "sectors.json"))
                    log("Sectors: %d of %d loaded" % (sec_doc["loaded"], sec_doc["total"]))
                except Exception as e_:
                    log("sector rotation failed: %s" % e_)
            else:
                doc = yahoo_intraday.run_intraday(settings, now, args.pause, log, symbols)
                if doc.get("status") == "ok":
                    fno_list.tag(doc.get("recs", []), fno, risk_cap, "intraday")
                    best_pick.mark(doc.get("recs", []), "intraday", settings["risk"]["max_trades_per_day"])
                    if doc.get("runners"):
                        runners_mod.tag_fno(doc["runners"].get("rows", []), fno, risk_cap)
                    strict.apply(doc, data_dir, (now + IST).replace(tzinfo=None))
                    write_if_newer(doc, os.path.join(data_dir, "intraday.json"))
                    meta["intraday_ran_at"] = (now + IST).isoformat(timespec="minutes")
                else:
                    meta["intraday_note"] = doc.get("message")
                    meta["intraday_checked_at"] = (now + IST).isoformat(timespec="minutes")
            errors.pop(part, None)
            log("%s: %s" % (part, doc.get("message", "done")))
            if part in ("swing", "intraday") and not symbols:
                try:                                          # the F&O view: separate result file, separate error
                    fdoc = run_fno_part(part, settings, now, args.pause, fno, load_evidence(data_dir))
                    if fdoc.get("status") == "ok":
                        if part == "intraday":
                            strict.apply(fdoc, data_dir, (now + IST).replace(tzinfo=None))
                        write_if_newer(fdoc, os.path.join(data_dir, "fno_%s.json" % part))
                        meta["fno_%s_ran_at" % part] = (now + IST).isoformat(timespec="minutes")
                    errors.pop("fno_" + part, None)
                    log("F&O %s: %s ideas" % (part, len(fdoc.get("recs", []))))
                except Exception as e2:
                    errors["fno_" + part] = "F&O %s view failed: %s" % (part, (str(e2) if isinstance(e2, sc.ScanError) else "%s: %s [at %s]" % (type(e2).__name__, e2, where(e2))))
                    log(traceback.format_exc())
        except Exception as e:                               # keep the old result, tell the page, never crash the deploy
            text = str(e).replace("Run: python run.py check", "Yahoo may be down or blocking this server; the next scheduled run will try again.")
            errors[part] = "%s scan failed: %s" % (part, text if isinstance(e, sc.ScanError) else "%s: %s [at %s]" % (type(e).__name__, text, where(e)))
            log(traceback.format_exc())
    if not symbols:
        try:                                                  # paper-only HOLD / CASH signal
            import trend
            log(trend.update(data_dir, (now + IST).date()))
        except Exception as e:
            log("trend signal failed: %s: %s" % (type(e).__name__, e))
        try:                                                  # paper Nifty futures hedge call
            import hedgecall
            holidays = {str(d) for d in read_holidays(os.path.join(HERE, "holidays.txt"))}
            log(hedgecall.update(data_dir, now, holidays))
        except Exception as e:
            log("hedge call failed: %s: %s" % (type(e).__name__, e))
        try:                                                  # study only: order blocks and sector traded value
            import flow
            log(flow.update(data_dir, (now + IST).date(), upx_.load_instruments()))
        except Exception as e:
            log("order blocks failed: %s: %s" % (type(e).__name__, e))
        try:                                                  # study only: cash-futures arbitrage
            import arbitrage
            log(arbitrage.update(data_dir, now, upx_.load_instruments(), {str(d) for d in read_holidays(os.path.join(HERE, "holidays.txt"))}))
        except Exception as e:
            log("arbitrage failed: %s: %s" % (type(e).__name__, e))
        try:                                                  # paper-only monthly momentum list
            import momentum
            log(momentum.update(data_dir, (now + IST).date(), upx_.load_instruments()))
        except Exception as e:
            log("momentum list failed: %s: %s" % (type(e).__name__, e))
        try:                                                  # automatic forward-test journal: log ideas, replay old ones
            log(journal.update(data_dir, now, settings, ss.engine_config(settings, sc), sc, swing, ip, args.pause, log))
            errors.pop("journal", None)
            meta["journal_updated_at"] = (now + IST).isoformat(timespec="minutes")
        except Exception as e:
            errors["journal"] = "journal update failed: %s: %s [at %s]" % (type(e).__name__, e, where(e))
            log(traceback.format_exc())
    if not symbols and any(p_ in parts for p_ in ("swing", "intraday")):
        try:                                                  # option calls: its own file; data problems are reported inside it, not as a page-wide error
            odoc = build_options_doc(data_dir, now, log)
            write_json(odoc, os.path.join(data_dir, "options.json"))
            errors.pop("options", None)
            log("Option calls: %s (%d calls, %d skipped)%s" % (odoc.get("status"), len(odoc.get("calls", [])), len(odoc.get("skipped", [])), " - " + odoc["reason"] if odoc.get("reason") else ""))
        except Exception as e:
            errors["options"] = "option calls failed: %s: %s [at %s]" % (type(e).__name__, e, where(e))
            log(traceback.format_exc())
    if not symbols and any(p_ in parts for p_ in ("swing", "intraday")):
        try:                                                  # option strategies: optional, so a failure is written into its own file and never flags the whole page
            sdoc = build_strategies_doc(data_dir, now, log, settings)
            log("Option strategies: %s (%d underlyings, %d skipped)%s" % (sdoc.get("status"), len(sdoc.get("underlyings", [])), len(sdoc.get("skipped", [])), " - " + sdoc["reason"] if sdoc.get("reason") else ""))
        except Exception as e:
            sdoc = {"status": "unavailable", "reason": "option strategies failed: %s: %s" % (type(e).__name__, e), "underlyings": [], "skipped": [], "as_of": (now + IST).isoformat(timespec="minutes"),
                    "limits": {"max_loss": 0, "risk_pct": 1.0}, "note": ""}
            log(traceback.format_exc())
        write_json(sdoc, os.path.join(data_dir, "strategies.json"))
    meta["last_ok"] = not errors
    if install_problems:                                     # shown as a red banner on every tab, even by an older index.html; it does not mark the scan itself as failed
        errors["install"] = install_message(install_problems)
    write_json(meta, meta_path)
    shutil.copy(page_path, os.path.join(args.out, "index.html"))
    shutil.rmtree(os.path.join(args.out, "_work"), ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
