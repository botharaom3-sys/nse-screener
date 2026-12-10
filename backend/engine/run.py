#!/usr/bin/env python3
"""nse-day-scanner: NSE day-trading scanner for a small account (Indian stocks only, rupees, IST).

    python run.py check               is Yahoo reachable from this computer?
    python run.py setup               build data/universe_nse.txt from data/EQUITY_L.csv
    python run.py daily               pre-market: daily-chart setups (tags only)
    python run.py swing               after the close: swing ideas with entry, stop, target, duration, size
    python run.py swing-backtest      measure each swing setup on 5 years of history (do this first)
    python run.py swing-log 1 2       paper-log swing idea 1 and 2 from the last screen
    python run.py swing-settle        replay logged swing ideas on daily bars
    python run.py swing-report        your swing paper record, net of delivery charges
    python run.py scan                after 9:35 IST: opening-range breakouts, sized to your money
    python run.py log 1 2             paper-log hit number 1 and 2 from the last scan
    python run.py settle              after 15:10: replay the day, close the paper trades
    python run.py report              your paper-trading record, net of estimated charges
    python run.py charges --buy 503 --sell 505.5 --qty 29

Standard library only. Python 3.8 or newer. No orders are ever placed: you trade by hand.
Not financial advice. Most day traders lose money.
"""
import argparse
import datetime
import os
import sys

import journal
import scanner as sc
import swing
import upstox as up

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(BASE, "config.json")
CSV_DEFAULT = os.path.join(BASE, "data", "EQUITY_L.csv")
UNIVERSE = os.path.join(BASE, "data", "universe_nse.txt")
WATCHLIST = os.path.join(BASE, "output", "watchlist.json")
DAILY_OUT = os.path.join(BASE, "output", "daily.json")
JOURNAL = os.path.join(BASE, "journal", "trades.csv")
CACHE_DIR = os.path.join(BASE, "data", "cache")
up.PERSIST_PATH = os.path.join(CACHE_DIR, "ratelimit.json")
LAST_SYNC = {}
SWING_JSON = os.path.join(BASE, "output", "swing.json")
SWING_HTML = os.path.join(BASE, "output", "swing.html")
SWING_STATS = os.path.join(BASE, "output", "swing_stats.json")
SWING_JOURNAL = os.path.join(BASE, "journal", "swing_trades.csv")


def say(msg):
    print(msg, file=sys.stderr)


def now_utc(a):
    return sc.parse_now(a.now) if getattr(a, "now", None) else sc.utc_now()


def symbols_for(a):
    if getattr(a, "symbols", None):
        return [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    if not os.path.exists(UNIVERSE):
        say("No universe file yet: building it from %s first." % CSV_DEFAULT)
        build_universe(CSV_DEFAULT)
    syms = [s for s, _ in sc.load_universe(UNIVERSE)]
    return syms[:a.limit] if getattr(a, "limit", None) else syms


def build_universe(csv_path):
    if not os.path.exists(csv_path):
        raise sc.ScanError("cannot find %s. Put NSE's EQUITY_L.csv in the data folder." % csv_path)
    with open(csv_path, encoding="utf-8-sig", errors="replace") as fh:
        text = fh.read()
    rows = sc.parse_equity_csv(text)
    if not rows:
        raise sc.ScanError("no EQ-series rows in %s: is it NSE's EQUITY_L.csv?" % csv_path)
    sc.write_universe(rows, UNIVERSE)
    return rows


def apply_overrides(f, a):
    for k in ("min_price", "max_price", "min_value"):
        v = getattr(a, k, None)
        if v is not None:
            f[k] = v
    return f



# ---------------------------------------------------------------- data source (Yahoo or Upstox)
def resolve_source(a, f):
    """-> ("upstox", client) or ("yahoo", None). "auto" uses Upstox when a token is found."""
    want = getattr(a, "source", None) or f.get("data_source", "auto")
    if want == "yahoo":
        return "yahoo", None
    token = up.load_token(BASE)
    if not token:
        if want == "upstox":
            raise up.AuthError(up.TOKEN_HELP)
        say("No Upstox token found, so this run uses Yahoo data. To use Upstox: python run.py upstox-login")
        return "yahoo", None
    return "upstox", up.Client(token)


def upstox_universe(a, now):
    inst = up.load_instruments(CACHE_DIR, now)
    if getattr(a, "symbols", None):
        want = {s.strip().upper() for s in a.symbols.split(",") if s.strip()}
        inst = [i for i in inst if i["symbol"] in want]
    elif getattr(a, "limit", None):
        inst = inst[:a.limit]
    return inst


def cmd_upstox_login(a):
    if a.token:
        print("Saved to %s (valid only for a short time: log in again when it stops working)." % up.save_token(BASE, a.token.strip(), now_utc(a)))
        return 0
    app = up.load_app(BASE)
    missing = [k for k, v in app.items() if not v]
    if missing:
        print("Upstox login needs your app details (%s)." % ", ".join(missing))
        print("1. Log in at https://account.upstox.com/developer/apps and create an app. Copy its API key and API secret.")
        print("2. Give it a redirect URL (any address you control, or https://127.0.0.1 is fine: the page may not open, that is OK).")
        print("3. Create a file called upstox_app.json in this folder (keep it private):")
        print('   {"api_key": "...", "api_secret": "...", "redirect_uri": "https://127.0.0.1"}')
        print("4. Run this command again.")
        print("Shortcut: copy a ready-made token from your app page in the dashboard and run: python run.py upstox-login --token <token>")
        return 1
    print("1. Open this address in your browser and log in to Upstox:\n   %s" % up.login_url(app))
    print("2. You will be sent to your redirect address. Copy that WHOLE address (or just the code after code=) and paste it below.")
    code = up.extract_code(input("Paste here: "))
    if not code:
        raise up.UpstoxError("nothing pasted")
    token = up.exchange_code(app, code)
    print("Logged in. Token saved to %s" % up.save_token(BASE, token, now_utc(a)))
    return 0


def cmd_upstox_check(a):
    f = sc.read_config(CONFIG)
    now = now_utc(a)
    client = up.Client(up.load_token(BASE))
    inst = up.load_instruments(CACHE_DIR, now)
    print("OK: instrument list loaded: %d NSE stocks (EQ series) on Upstox." % len(inst))
    ref = next((i for i in inst if i["symbol"] == "RELIANCE"), inst[0])
    q = up.fetch_quotes(client, [ref["key"]])
    if not q:
        print("FAILED: the quote call returned nothing for %s." % ref["symbol"])
        return 1
    last = list(q.values())[0]["last"]
    print("OK: live quote works. %s last price %s." % (ref["symbol"], sc.inr(last)))
    today = sc.to_ist(now).date()
    rows = up.fetch_daily(client, ref["key"], today - datetime.timedelta(days=20), today)
    print("OK: daily candles work. %s: %d days returned, latest %s." % (ref["symbol"], len(rows), rows[-1][0] if rows else "none"))
    print("Next: python run.py upstox-sync   (downloads daily history for all stocks; the first run takes about 35 minutes)")
    return 0


def cmd_upstox_sync(a):
    f = sc.read_config(CONFIG)
    now = now_utc(a)
    client = up.Client(up.load_token(BASE))
    inst = upstox_universe(a, now)
    uc = f["upstox"]
    budget = a.max_requests or uc["max_requests_per_run"]
    say("%d stocks on Upstox. Fetching what is out of date (at most %d requests this run)..." % (len(inst), budget))
    s = up.sync_daily(client, inst, CACHE_DIR, now, years=uc["history_years"], max_requests=budget,
                      active_only=a.active_only, min_value=f["swing"]["min_traded_value"] / 5.0, log=say)
    LAST_SYNC.clear()
    LAST_SYNC.update(s)
    print("Daily history up to the session of %s: %d stocks were out of date, %d updated, %d failed."
          % (s["expected"], s["stale"], s["updated"], len(s["failed"])))
    for sym, why in list(s["failed"].items())[:5]:
        print("  %s: %s" % (sym, why))
    if s["remaining"]:
        print("%d stocks are still out of date (the per-run limit was reached). Run the same command again; it carries on where it stopped." % s["remaining"])
    return 0


# ---------------------------------------------------------------- commands

def cmd_check(a):
    try:
        txt = sc.yahoo_get(sc.chart_path("RELIANCE", "1d", "5m"))
        s = sc.parse_chart(txt, "RELIANCE")
        n = len([c for c in s["c"] if c is not None])
        print("OK: Yahoo answered. RELIANCE.NS returned %d five-minute bars." % n)
        print("(Zero or few bars before 9:20 IST, or on a market holiday, is normal.)")
    except sc.ScanError as e:
        print("FAILED: %s" % e)
        print("Check your internet connection, a VPN/firewall/proxy, or try again in a minute (rate limit).")
        return 1
    return 0


def cmd_setup(a):
    rows = build_universe(a.csv or CSV_DEFAULT)
    print("%d NSE EQ-series stocks written to %s" % (len(rows), UNIVERSE))
    print("(BE/BZ trade-for-trade and SME stocks are left out on purpose: no normal intraday trading.)")


def cmd_daily(a):
    f = apply_overrides(sc.read_config(CONFIG), a)
    syms = symbols_for(a)
    now = now_utc(a)
    say("Daily scan of %d stocks (about %d requests)..." % (len(syms), -(-len(syms) // sc.BATCH)))
    data, failed, total = sc.fetch_spark(syms, "3mo", "1d", a.pause, log=say)
    if not data:
        raise sc.ScanError("Yahoo returned no charts (%d of %d requests failed). Run: python run.py check" % (failed, total))
    hits, counts = sc.scan_daily(data, syms, now, f)
    print("Daily scan, %s IST. Price Rs %.0f to Rs %.0f. %d charts, %d scanned, %d hits."
          % (sc.to_ist(now).strftime("%Y-%m-%d %H:%M"), f["min_price"], f["max_price"],
             counts["fetched"], counts["scanned"], counts["hits"]))
    for h in hits[:a.show]:
        print("  %-12s %12s  rsi %-5s  %s" % (h["symbol"], sc.inr(h["price"]), h["rsi"], ", ".join(h["setups"])))
    sc.write_json({"as_of": sc.to_ist(now).isoformat(), "hits": hits, "counts": counts}, DAILY_OUT)
    if failed:
        print("Note: %d of %d requests failed, so some stocks are missing." % (failed, total))
    print("Daily setups are ideas for a watchlist, not entries. Saved to %s" % DAILY_OUT)


def upstox_scan_data(a, f, client, now):
    """Live quotes for the whole market (a few calls), then 5-minute candles for the shortlist only."""
    inst = upstox_universe(a, now)
    key_to_sym = {i["key"]: i["symbol"] for i in inst}
    say("Reading live quotes for %d stocks (%d calls)..." % (len(inst), -(-len(inst) // up.QUOTE_CHUNK)))
    quotes = up.fetch_quotes(client, [i["key"] for i in inst])
    if not quotes:
        raise sc.ScanError("Upstox returned no quotes. If today is an NSE holiday or before 9:15 IST there are none. Otherwise run: python run.py upstox-check")
    n = a.shortlist or f["upstox"]["shortlist"]
    short = up.shortlist_from_quotes(quotes, key_to_sym, None, f, n)
    say("Shortlisted %d stocks that are up and near their day's high. Fetching their 5-minute candles..." % len(short))
    sym_key = {i["symbol"]: i["key"] for i in inst}
    stage1, failed = {}, 0
    for s in short:
        try:
            stage1[s] = up.fetch_intraday_5m(client, sym_key[s])
        except up.AuthError:
            raise
        except up.UpstoxError:
            failed += 1
    return stage1, failed, len(short)


def cmd_scan(a):
    f = apply_overrides(sc.read_config(CONFIG), a)
    syms = symbols_for(a)
    now = now_utc(a)
    until = sc.parse_hhmm(str(f["no_entries_after"]), "no_entries_after")
    at = sc.parse_hhmm(a.at) if a.at else None
    day, cutoff = sc.orb_window(now, at, a.or_minutes, until)
    src, client = resolve_source(a, f)
    if src == "upstox":
        if a.at or (a.now and sc.to_ist(sc.parse_now(a.now)).date() != sc.to_ist(sc.utc_now()).date()):
            raise sc.ScanError("replaying an earlier time or day needs Yahoo data: add --source yahoo")
        stage1, failed, total = upstox_scan_data(a, f, client, now)
        syms = list(stage1)

        def confirm(s):
            return stage1[s]
    else:
        say("Scanning %d stocks (about %d requests)..." % (len(syms), -(-len(syms) // sc.BATCH)))
        stage1, failed, total = sc.fetch_spark(syms, "1d", "5m", a.pause, log=say)
        if not stage1:
            raise sc.ScanError("Yahoo returned no charts. If today is an NSE holiday there are none. "
                               "Otherwise run: python run.py check")

        def confirm(s):
            sc.time.sleep(a.pause)
            return sc.parse_chart(sc.yahoo_get(sc.chart_path(s, "1d", "5m")), s)
    hits, counts, cfail = sc.scan_orb(stage1, syms, day, cutoff, a.or_minutes, f, confirm=confirm)
    for i, h in enumerate(hits, 1):
        h["n"] = i
    print("NSE opening-range breakouts, %s %s IST. Range 9:15 to %s (%d min), 5-minute bars."
          % (day.isoformat(), sc.clock(cutoff), sc.clock(sc.slot(day, a.or_minutes // sc.BAR_MIN)), a.or_minutes))
    print("%d charts, %d passed the price/liquidity filter, %d candidates, %d hits."
          % (counts["fetched"], counts["scanned"], counts["candidates"], counts["hits"]))
    print("Capital %s | max loss per trade %s | charges NOT in the numbers below."
          % (sc.inr(f["capital"]), sc.inr(f["max_loss_per_trade"])))
    if not hits:
        print("No breakouts right now. That is a normal result: do not force a trade.")
    for h in hits[:a.show]:
        if h.get("shares"):
            print("  #%-2d %-11s %s  entry %s  stop %s  target %s  buy %d sh = %s  max loss %s (%s-bound)"
                  % (h["n"], h["symbol"], h["at"], sc.inr(h["price"]), sc.inr(h["stop"]), sc.inr(h["target_1R"]),
                     h["shares"], sc.inr(h["cost"]), sc.inr(h["max_loss"]), h["bound_by"]))
        else:
            print("  #%-2d %-11s %s  entry %s  stop %s  SKIP: 1 share already breaks your limits"
                  % (h["n"], h["symbol"], h["at"], sc.inr(h["price"]), sc.inr(h["stop"])))
    for s, why in list(cfail.items())[:3]:
        print("  could not confirm %s: %s" % (s, why))
    if failed:
        print("Note: %d of %d requests failed, so some stocks are missing." % (failed, total))
    rows = journal.load(JOURNAL)
    today = day.isoformat()
    print("Today's limits: max %d trades, stop for the day after a net loss of %s, out by %s IST. "
          "Logged today: %d."
          % (f["max_trades_per_day"], sc.inr(f["max_daily_loss"]), f["flat_by"],
             sum(1 for r in rows if r["date"] == today)))
    sc.write_json({"date": today, "as_of": "%s %s IST" % (today, sc.clock(cutoff)), "hits": hits}, WATCHLIST)
    print("Paper-log one with: python run.py log <number>   (hits saved to %s)" % WATCHLIST)


def cmd_log(a):
    import json
    f = sc.read_config(CONFIG)
    if not os.path.exists(WATCHLIST):
        raise sc.ScanError("no scan saved yet. Run: python run.py scan")
    with open(WATCHLIST, encoding="utf-8") as fh:
        wl = json.load(fh)
    today = sc.to_ist(now_utc(a)).date().isoformat()
    if wl.get("date") != today:
        raise sc.ScanError("the saved scan is from %s, not today (%s). Run the scan again." % (wl.get("date"), today))
    rows = journal.load(JOURNAL)
    by_n = {h["n"]: h for h in wl["hits"]}
    for n in a.numbers:
        if n not in by_n:
            print("  #%d: not in the last scan" % n)
            continue
        row, why = journal.add_trade(rows, by_n[n], today, f)
        if row:
            print("  Logged PAPER trade %d: %s, %d sh, entry %s, stop %s, target %s (nothing was ordered)."
                  % (row["id"], row["symbol"], row["shares"], sc.inr(row["entry"]), sc.inr(row["stop"]),
                     sc.inr(row["target"])))
        else:
            print("  #%d not logged: %s" % (n, why))
    journal.save(JOURNAL, rows)


def cmd_settle(a):
    f = sc.read_config(CONFIG)
    now = now_utc(a)
    day = datetime.date.fromisoformat(a.date) if a.date else sc.to_ist(now).date()
    flat = sc.parse_hhmm(str(f["flat_by"]), "flat_by")
    rows = journal.load(JOURNAL)
    todo = [r for r in rows if r["date"] == day.isoformat() and r["status"] == "OPEN"]
    if not todo:
        print("No open paper trades for %s." % day.isoformat())
        return
    if day == sc.to_ist(now).date() and sc.to_ist(now).time() < datetime.time(flat.hour, flat.minute):
        raise sc.ScanError("it is %s IST: wait until %s (flat-by) so the day's bars are in."
                           % (sc.clock(sc.to_ist(now)), sc.clock(flat)))
    cutoff = datetime.datetime.combine(day, sc.CLOSE)
    src, client = resolve_source(a, f)
    keys = {i["symbol"]: i["key"] for i in up.load_instruments(CACHE_DIR, now)} if src == "upstox" else {}
    for r in todo:
        try:
            if src == "upstox":
                if r["symbol"] not in keys:
                    raise sc.ScanError("%s is not in Upstox's NSE list today" % r["symbol"])
                series = up.fetch_5m_days(client, keys[r["symbol"]], day - datetime.timedelta(days=3), day)
            else:
                series = sc.parse_chart(sc.yahoo_get(sc.chart_path(r["symbol"], "5d", "5m")), r["symbol"])
            upd, why = journal.settle_trade(r, sc.session_bars(series, day, cutoff), flat, f["charges"])
        except sc.ScanError as e:
            upd, why = None, str(e)
        sc.time.sleep(a.pause)
        if upd:
            r.update(upd)
            print("  #%d %-10s %-7s exit %s at %s  gross %s  charges ~%s  NET %s"
                  % (r["id"], r["symbol"], upd["exit_reason"].upper(), sc.inr(upd["exit_price"]), upd["exit_time"],
                     sc.inr(upd["gross_pnl"]), sc.inr(upd["charges"]), sc.inr(upd["net_pnl"])))
        else:
            print("  #%d %s left OPEN: %s" % (r["id"], r["symbol"], why))
    journal.save(JOURNAL, rows)


def cmd_report(a):
    rows = journal.load(JOURNAL)
    s = journal.summary(rows)
    if not rows:
        print("No paper trades yet. Scan, then: python run.py log <number>")
        return
    print("Paper trades: %d (%d closed, %d open)" % (s["trades"], s["closed"], s["open"]))
    if s["closed"]:
        print("Win rate (after charges): %.1f%%  (%d wins, %d losses)" % (s["win_rate"], s["wins"], s["losses"]))
        print("Gross %s | est. charges %s | NET %s" % (sc.inr(s["gross"]), sc.inr(s["charges"]), sc.inr(s["net"])))
        print("Average win %s | average loss %s" % (sc.inr(s["avg_win"]), sc.inr(s["avg_loss"])))
        print("Exits: %(target)d target, %(stop)d stop, %(flat_by)d flat-by" % s["by_exit"])
        if s["closed"] < 30:
            print("Only %d closed trades: far too few to say anything. Aim for 30 or more before judging." % s["closed"])
        if s["net"] <= 0:
            print("Net is not positive. Do not move to real money on this record.")



# ---------------------------------------------------------------- swing screener
def load_json(path):
    import json
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def fetch_index_bars(now, rng):
    """Nifty 50 daily bars for the market-regime check; None if Yahoo will not give them."""
    try:
        series = sc.parse_chart(sc.yahoo_get(sc.index_chart_path("^NSEI", rng, "1d")), "^NSEI")
        bars = swing.daily_bars(series, now)
        return bars if len(bars) >= 200 else None
    except sc.ScanError:
        return None


def stage1_closes(stage1, ranked, now):
    return {s: [{"d": d, "c": c} for d, c in sc.daily_closes(stage1[s], now)] for _, s in ranked}


def swing_data_yahoo(a, f, now):
    sw = f["swing"]
    syms = symbols_for(a)
    say("Swing screen of %d stocks. Step 1 of 2: quick pass (about %d requests)..." % (len(syms), -(-len(syms) // sc.BATCH)))
    stage1, failed, total = sc.fetch_spark(syms, "1y", "1d", a.pause, log=say)
    if not stage1:
        raise sc.ScanError("Yahoo returned no charts (%d of %d requests failed). Run: python run.py check" % (failed, total))
    ranked = swing.liquid_rank(stage1, syms, f)
    like = stage1_closes(stage1, ranked, now)
    cands = []
    for _, s in ranked:
        cl = [b["c"] for b in like[s]]
        if len(cl) < 205 or cl[-1] <= sum(cl[-200:]) / 200.0:
            continue
        if cl[-1] >= 0.75 * max(cl[-252:]) or (sc.rsi(cl, 2) or 100) < sw["rsi2_below"]:
            cands.append(s)
    cands = cands[:a.top or sw["candidates_cap"]]
    idx = fetch_index_bars(now, "2y")
    say("Step 2 of 2: full daily history for %d candidates..." % len(cands))
    loaded_bars, cfail = {}, {}
    for s in cands:
        sc.time.sleep(a.pause)
        try:
            ser = sc.parse_chart(sc.yahoo_get(sc.chart_path(s, "2y", "1d")), s)
        except sc.ScanError as e:
            cfail[s] = str(e)
            continue
        bars = swing.daily_bars(ser, now)
        if len(bars) >= swing.WARMUP + 5:
            loaded_bars[s] = bars
    if not loaded_bars:
        raise sc.ScanError("no usable daily history came back (%d requests failed)" % len(cfail))
    notes = []
    if cfail:
        notes.append("%d detail charts failed, so some candidates are missing." % len(cfail))
    if failed:
        notes.append("%d of %d quick-pass requests failed, so some stocks are missing." % (failed, total))
    return loaded_bars, like, idx, {"universe": len(syms), "charts": len(stage1), "liquid": len(ranked),
                                    "detailed": len(loaded_bars), "cfail": len(cfail), "notes": notes}


def avg_value20(bars):
    last = bars[-20:]
    return sum(b["c"] * b["v"] for b in last) / len(last) if last else 0.0


def swing_data_upstox(a, f, client, now, min_bars):
    """Daily history for the whole market comes from the on-disk cache; only out-of-date active stocks are re-fetched."""
    sw, uc = f["swing"], f["upstox"]
    inst = upstox_universe(a, now)
    notes, failed = [], 0
    if not getattr(a, "no_sync", False):
        say("Updating daily history from Upstox for the active stocks (stocks already up to date are skipped)...")
        s = up.sync_daily(client, inst, CACHE_DIR, now, years=uc["history_years"], max_requests=uc["max_requests_per_run"],
                          active_only=True, min_value=sw["min_traded_value"] / 5.0, log=say)
        failed = len(s["failed"])
        if s["remaining"]:
            notes.append("%d active stocks could not be updated within the request limit and are left out today. Run: python run.py upstox-sync" % s["remaining"])
        if failed:
            notes.append("%d stocks could not be updated (first: %s)." % (failed, next(iter(s["failed"].items()))))
    bars_by, idx = up.load_cached_bars(CACHE_DIR, [i["symbol"] for i in inst], now, min_bars=min_bars)
    if not bars_by:
        raise up.NoHistoryError("no price history is cached yet. Run: python run.py upstox-sync  (the first run takes about 35 minutes; it can be stopped and resumed)")
    cap = sw.get("max_price") or f["capital"] * sw["max_position_pct"] / 100.0
    liquid = {s: b for s, b in bars_by.items() if f["min_price"] <= b[-1]["c"] <= cap and avg_value20(b) >= sw["min_traded_value"]}
    return liquid, liquid, idx, {"universe": len(inst), "charts": len(bars_by), "liquid": len(liquid),
                                 "detailed": len(liquid), "cfail": failed, "notes": notes}


def cmd_swing(a):
    f = apply_overrides(sc.read_config(CONFIG), a)
    sw = f["swing"]
    now = now_utc(a)
    src, client = resolve_source(a, f)
    if src == "upstox":
        loaded_bars, like, idx, info = swing_data_upstox(a, f, client, now, swing.WARMUP + 5)
    else:
        loaded_bars, like, idx, info = swing_data_yahoo(a, f, now)
    raw, by_date = swing.build_rs(like)
    regime, level = swing.regime_label(idx) if idx else ("UNKNOWN", None)
    evid_doc = load_json(SWING_STATS) or {}
    evid = {k: dict(v.get("stats", {}), verdict=v.get("verdict")) for k, v in (evid_doc.get("setups") or {}).items()}
    picks = []
    newest = max(b[-1]["d"] for b in loaded_bars.values())
    for s, bars in loaded_bars.items():
        if bars[-1]["d"] != newest:
            continue                      # stale: suspended, or the last bar is missing
        i = len(bars) - 1
        ind = swing.indicators(bars)
        rs = swing.rs_pct(raw, by_date, s, len(like[s]) - 1, like[s][-1]["d"]) if s in like else None
        for name, fn in swing.SETUPS.items():
            if regime == "DOWN" and sw["regime_filter"] and name in swing.MOMENTUM:
                continue
            sig = fn(bars, ind, i, f, rs)
            if sig:
                picks.append(swing.plan_pick(s, sig, bars, ind, i, f, rs, evid.get(name)))
    if a.only_passed:
        picks = [p for p in picks if (p["evidence"] or {}).get("verdict") == "PASSED"]
    picks.sort(key=lambda p: (p["status"] != "OK", -p["score"], p["symbol"]))
    note = {"UP": " (Nifty above a rising 200-day average: all setups allowed)",
            "MIXED": " (Nifty is between its averages: be selective)",
            "DOWN": " (Nifty is below its 200-day average: breakout, pullback and squeeze setups are switched off; only the RSI-2 dip setup runs)" if sw["regime_filter"] else " (regime filter is off)",
            "UNKNOWN": " (could not load the Nifty chart: no regime check was applied)"}[regime]
    doc = {"signal_date": newest.isoformat(), "as_of": sc.to_ist(now).strftime("%Y-%m-%d %H:%M"), "regime": regime,
           "regime_note": note, "picks": picks,
           "counts": {"universe": info["universe"], "charts": info["charts"], "liquid": info["liquid"], "detailed": info["detailed"], "failed": info["cfail"], "picks": len(picks)}, "source": src}
    for k, p in enumerate(picks, 1):
        p["n"] = k
    sc.write_json(doc, SWING_JSON)
    sc.write_json(doc, os.path.join(os.path.dirname(SWING_JSON), "swing_%s.json" % newest.isoformat()))   # dated copy = your record
    os.makedirs(os.path.dirname(SWING_HTML), exist_ok=True)
    with open(SWING_HTML, "w", encoding="utf-8") as fh:
        fh.write(swing.render_html(doc))
    ok = [p for p in picks if p["status"] == "OK"]
    print("Swing screen for the close of %s. Market: %s%s" % (newest.isoformat(), regime, note))
    print("%d stocks, %d liquid, %d checked in detail, %d ideas (%d sized OK, %d skipped)."
          % (info["universe"], info["liquid"], info["detailed"], len(picks), len(ok), len(picks) - len(ok)))
    print("Data: %s." % ("Upstox (daily history cached on this computer)" if src == "upstox" else "Yahoo Finance (free, unofficial)"))
    print("Capital %s | max loss per idea %s | charges are for delivery (CNC) and approximate."
          % (sc.inr(f["capital"]), sc.inr(f["max_loss_per_trade"])))
    if not ok:
        print("No idea met the rules. That is a normal result: do not force a trade.")
    for p in ok[:a.show]:
        ev = p["evidence"]
        print("\n#%-2d %-11s %-9s score %-4.0f RS %s" % (p["n"], p["symbol"], p["setup"], p["score"], "-" if p["rs"] is None else p["rs"]))
        print("    %s" % p["entry_text"])
        print("    stop %s (%.1f%% below)   target %s%s (R:R 1:%.1f)" % (sc.inr(p["stop"]), p["risk_pct"], sc.inr(p["target"]),
                                                                       " as a guide" if p["target_is_guide"] else "", p["reward_risk"]))
        print("    hold up to %d trading days, review by %s.  %s" % (p["max_days"], p["review_by"], p["rule_text"]))
        print("    buy %d sh = %s, risk %s.  net if target %s, if stop %s (charges ~%s)"
              % (p["shares"], sc.inr(p["cost"]), sc.inr(p["max_loss"]), sc.inr(p["net_if_target"]), sc.inr(p["net_if_stop"]), sc.inr(p["charges_if_target"])))
        print("    why: %s" % "; ".join(p["reasons"]))
        print("    evidence: %s" % (("%s on %d past trades: %+.2fR per trade (edge over control %s), win %.0f%%, avg %.1f days"
                                      % (ev["verdict"], ev["n"], ev["exp_R"], "%+.2fR" % ev["edge_R"] if ev.get("edge_R") is not None else "n/a",
                                         ev["win_pct"], ev["avg_days"])) if ev and ev.get("n")
                                     else "UNTESTED on your data. Run: python run.py swing-backtest"))
    for p in picks:
        if p["status"] != "OK":
            print("  skipped %-10s %-9s %s" % (p["symbol"], p["setup"], p["status"]))
    for n in info["notes"]:
        print("Note: %s" % n)
    print("\nSaved: %s (open it in a browser) and %s. Paper-log one with: python run.py swing-log <number>" % (SWING_HTML, SWING_JSON))
    print("Ideas for the next sessions, not orders. Confirm prices in your broker. Not financial advice.")




def trim_years(bars, now, rng):
    years = {"2y": 2, "5y": 5, "10y": 10}.get(rng)
    if not years:
        return bars
    cut = sc.to_ist(now).date() - datetime.timedelta(days=int(365.25 * years))
    return [b for b in bars if b["d"] >= cut]


def cmd_swing_backtest(a):
    f = apply_overrides(sc.read_config(CONFIG), a)
    sw = f["swing"]
    now = now_utc(a)
    src, client = resolve_source(a, f)
    idx_bars = None
    if src == "upstox":
        a.no_sync = getattr(a, "no_sync", False)
        liquid, _, idx_bars, info = swing_data_upstox(a, f, client, now, swing.WARMUP + 50)
        order = sorted(liquid, key=lambda s_: -avg_value20(liquid[s_]))[:a.top or sw["backtest_top"]]
        bars_by = {s_: trim_years(liquid[s_], now, a.range) for s_ in order}
        bars_by = {s_: b for s_, b in bars_by.items() if len(b) >= swing.WARMUP + 50}
        say("Testing the %d most liquid stocks from the Upstox cache (history there: up to %d years)." % (len(bars_by), f["upstox"]["history_years"]))
    else:
        syms = symbols_for(a)
        say("Backtest: ranking %d stocks by liquidity first..." % len(syms))
        stage1, failed, total = sc.fetch_spark(syms, "1y", "1d", a.pause, log=say)
        ranked = swing.liquid_rank(stage1, syms, f)
        top = [s_ for _, s_ in ranked][:a.top or sw["backtest_top"]]
        say("Downloading %s of daily history for %d stocks (about %d seconds)..." % (a.range, len(top), int(len(top) * (a.pause + 0.5))))
        bars_by, bad = {}, 0
        for k, s_ in enumerate(top, 1):
            sc.time.sleep(a.pause)
            try:
                bars = swing.daily_bars(sc.parse_chart(sc.yahoo_get(sc.chart_path(s_, a.range, "1d")), s_), now)
            except sc.ScanError:
                bad += 1
                continue
            if len(bars) >= swing.WARMUP + 50:
                bars_by[s_] = bars
            if k % 25 == 0:
                say("  %d of %d downloaded" % (k, len(top)))
    if len(bars_by) < 20:
        raise sc.ScanError("only %d stocks have enough history: the relative-strength rank needs at least 20" % len(bars_by))
    regime = None
    if not a.no_regime:
        idx = idx_bars if src == "upstox" else fetch_index_bars(now, a.range)
        regime = swing.regime_series(idx) if idx else None
        if regime is None:
            say("Could not load the Nifty chart: running without the market-regime filter.")
    say("Replaying every setup on every day (no peeking at later bars)...")
    ctl = {}
    res = swing.backtest(bars_by, f, regime=regime, progress=say, controls=ctl, range_regime=swing.range_series(idx) if idx else None)
    doc = {"as_of": sc.to_ist(now).strftime("%Y-%m-%d %H:%M"), "stocks": len(bars_by), "range": a.range,
           "regime_filter_used": regime is not None, "setups": {}}
    print("Swing backtest: %d stocks (%s data), %s of history, daily bars, long only, net of cost assumptions "
          "(%.2f%% round trip + %.2f%% slippage per side)." % (len(bars_by), "Upstox" if src == "upstox" else "Yahoo", a.range, sw["cost_roundtrip_pct"], sw["slippage_pct_per_side"]))
    print("%-9s %6s %6s %8s %8s %8s %6s %8s %8s %5s  %s"
          % ("setup", "trades", "win%", "exp R", "control", "edge R", "edge t", "1st half", "2nd half", "days", "verdict"))
    for name, trades in res.items():
        st = swing.stats(trades, ctl.get(name))
        v = swing.verdict(st, f)
        doc["setups"][name] = {"stats": st, "verdict": v}
        if st["n"]:
            print("%-9s %6d %6.1f %+8.3f %8s %8s %6s %+8.3f %+8.3f %5.1f  %s"
                  % (name, st["n"], st["win_pct"], st["exp_R"],
                     "%+.3f" % st["control_exp_R"] if st["control_exp_R"] is not None else "-",
                     "%+.3f" % st["edge_R"] if st["edge_R"] is not None else "-",
                     st["edge_t"] if st["edge_t"] is not None else "-",
                     st["exp_first_half"] or 0, st["exp_second_half"] or 0, st["avg_days"], v))
        else:
            print("%-9s %6d  no trades" % (name, 0))
    sc.write_json(doc, SWING_STATS)
    print("\nHow to read this: exp R is the average result per trade in multiples of the risk taken, after costs.")
    print("control = the same stocks, a random day in the same kind of up-trend, same stop distance, target and time limit.")
    print("edge R = exp R minus control: what the setup adds beyond simply being long a rising stock.")
    print("PASSED = %d+ trades, positive in BOTH halves of the history, and an edge t of %.1f or more over the control."
          % (sw["min_trades_to_pass"], sw["min_t_to_pass"]))
    print("It means 'did not fail these checks', not 'will work'.")
    print("Limits: today's NSE list only (stocks that later vanished are missing, which flatters results); free data; trades on the same")
    print("days are not independent, so t is generous; every trade is treated alone, with no portfolio limit. Saved to %s" % SWING_STATS)


def cmd_swing_log(a):
    f = sc.read_config(CONFIG)
    doc = load_json(SWING_JSON)
    if not doc:
        raise sc.ScanError("no swing screen saved yet. Run: python run.py swing")
    today = sc.to_ist(now_utc(a)).date().isoformat()
    by_n = {p["n"]: p for p in doc["picks"]}
    rows = swing.jload(SWING_JOURNAL)
    for n in a.numbers:
        p = by_n.get(n)
        if not p:
            print("  #%d: not in the last screen" % n)
            continue
        if p["valid_until"] < today:
            print("  #%d %s: this idea expired on %s. Run the screen again." % (n, p["symbol"], p["valid_until"]))
            continue
        row, why = swing.jadd(rows, p, f)
        if row:
            print("  Logged PAPER idea %d: %s %s, %d sh, trigger %s, stop %s, target %s (nothing was ordered)."
                  % (row["id"], row["symbol"], row["setup"], row["shares"], sc.inr(row["trigger"] or p["entry_ref"]), sc.inr(row["stop"]), sc.inr(row["target"])))
        else:
            print("  #%d not logged: %s" % (n, why))
    swing.jsave(SWING_JOURNAL, rows)


def cmd_swing_settle(a):
    f = sc.read_config(CONFIG)
    now = now_utc(a)
    rows = swing.jload(SWING_JOURNAL)
    todo = [r for r in rows if r["status"] in ("PENDING", "OPEN")]
    if not todo:
        print("No live swing paper ideas.")
        return
    src, client = resolve_source(a, f)
    keys = {i["symbol"]: i["key"] for i in up.load_instruments(CACHE_DIR, now)} if src == "upstox" else {}
    for r in todo:
        sc.time.sleep(a.pause)
        try:
            if src == "upstox":
                if r["symbol"] not in keys:
                    raise sc.ScanError("%s is not in Upstox's NSE list today" % r["symbol"])
                today = sc.to_ist(now).date()
                bars = up.bars_from_rows(up.fetch_daily(client, keys[r["symbol"]], today - datetime.timedelta(days=400), today), now)
            else:
                bars = swing.daily_bars(sc.parse_chart(sc.yahoo_get(sc.chart_path(r["symbol"], "1y", "1d")), r["symbol"]), now)
            upd, why = swing.jsettle(r, bars, f)
        except sc.ScanError as e:
            upd, why = {}, str(e)
        if why:
            print("  #%d %s left as is: %s" % (r["id"], r["symbol"], why))
            continue
        r.update(upd)
        if r["status"] == "CLOSED":
            print("  #%d %-10s %-6s %s -> %s  %d days  gross %s  charges ~%s  NET %s"
                  % (r["id"], r["symbol"], r["exit_reason"].upper(), sc.inr(r["entry"]), sc.inr(r["exit"]), r["days"],
                     sc.inr(r["gross_pnl"]), sc.inr(r["charges"]), sc.inr(r["net_pnl"])))
        else:
            print("  #%d %-10s %s%s" % (r["id"], r["symbol"], r["status"],
                                        (" since %s at %s, day %d" % (r["entry_date"], sc.inr(r["entry"]), r["days"])) if r["status"] == "OPEN" else ""))
    swing.jsave(SWING_JOURNAL, rows)


def cmd_swing_report(a):
    rows = swing.jload(SWING_JOURNAL)
    if not rows:
        print("No swing paper ideas yet. Run: python run.py swing, then: python run.py swing-log <number>")
        return
    s = swing.jsummary(rows)
    print("Swing paper ideas: %d (%d closed, %d open, %d waiting for their trigger, %d expired untriggered)"
          % (s["ideas"], s["closed"], s["open"], s["pending"], s["expired"]))
    if s["closed"]:
        print("Win rate (after charges): %.1f%% (%d of %d). Average holding: %.1f trading days." % (s["win_rate"], s["wins"], s["closed"], s["avg_days"]))
        print("Gross %s | est. charges %s | NET %s" % (sc.inr(s["gross"]), sc.inr(s["charges"]), sc.inr(s["net"])))
        print("Net by setup: " + ", ".join("%s %s" % (k, sc.inr(v)) for k, v in s["by_setup"].items()))
        if s["closed"] < 30:
            print("Only %d closed ideas: far too few to say anything. Aim for 30 or more before judging." % s["closed"])
        if s["net"] <= 0:
            print("Net is not positive. Do not move to real money on this record.")


def cmd_charges(a):
    f = sc.read_config(CONFIG)
    total = sc.estimate_charges(a.buy, a.sell, a.qty, f["charges"])
    gross = (a.sell - a.buy) * a.qty
    print("Round trip: buy %d at %s, sell at %s" % (a.qty, sc.inr(a.buy), sc.inr(a.sell)))
    print("Gross %s | estimated charges %s | net %s" % (sc.inr(gross), sc.inr(total), sc.inr(gross - total)))
    print("The price must rise about %s a share just to cover charges." % sc.inr(total / a.qty))
    print("Rates are in config.json and approximate: confirm in your broker's own charge calculator.")


def main(argv=None):
    ap = argparse.ArgumentParser(description="NSE day-trading scanner for a small account", usage="python run.py <command> [options]")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("check", help="test the connection to Yahoo").set_defaults(fn=cmd_check)
    p = sub.add_parser("setup", help="build the stock list from EQUITY_L.csv")
    p.add_argument("--csv")
    p.set_defaults(fn=cmd_setup)

    def common(p):
        p.add_argument("--symbols", help="only these NSE symbols, comma separated (M&M works)")
        p.add_argument("--limit", type=int, help="only the first N stocks of the universe")
        p.add_argument("--min-price", dest="min_price", type=float)
        p.add_argument("--max-price", dest="max_price", type=float)
        p.add_argument("--min-value", dest="min_value", type=float)
        p.add_argument("--now", help='pretend it is "YYYY-MM-DD HH:MM" IST (for replays and tests)')
        p.add_argument("--pause", type=float, default=sc.PAUSE)
        p.add_argument("--show", type=int, default=30)
        p.add_argument("--source", choices=["auto", "upstox", "yahoo"], help="data source (default from config.json: auto)")
    p = sub.add_parser("daily", help="daily-chart setups (pre-market)")
    common(p)
    p.set_defaults(fn=cmd_daily)
    p = sub.add_parser("scan", help="opening-range breakouts with sizing (9:35 to 15:00 IST)")
    common(p)
    p.add_argument("--or-minutes", type=int, default=15)
    p.add_argument("--shortlist", type=int, help="Upstox: how many stocks to fetch 5-minute candles for (default from config)")
    p.add_argument("--at", help="replay today up to HH:MM IST")
    p.set_defaults(fn=cmd_scan)
    p = sub.add_parser("swing", help="swing ideas with entry, stop, target and duration (after the close)")
    common(p)
    p.add_argument("--top", type=int, help="most candidates to check in detail (default from config)")
    p.add_argument("--only-passed", dest="only_passed", action="store_true", help="only setups whose backtest verdict is PASSED")
    p.add_argument("--no-sync", dest="no_sync", action="store_true", help="Upstox: use the cached history as it is, do not update it first")
    p.set_defaults(fn=cmd_swing)
    p = sub.add_parser("swing-backtest", help="measure each swing setup on past data")
    common(p)
    p.add_argument("--top", type=int, help="how many of the most liquid stocks to test (default from config)")
    p.add_argument("--range", default="5y", choices=["2y", "5y", "10y", "max"])
    p.add_argument("--no-regime", dest="no_regime", action="store_true", help="do not apply the Nifty market filter")
    p.add_argument("--no-sync", dest="no_sync", action="store_true", help="Upstox: use the cached history as it is")
    p.set_defaults(fn=cmd_swing_backtest)
    p = sub.add_parser("swing-log", help="paper-log swing ideas from the last screen")
    p.add_argument("numbers", type=int, nargs="+")
    p.add_argument("--now")
    p.set_defaults(fn=cmd_swing_log)
    p = sub.add_parser("swing-settle", help="replay logged swing ideas on daily bars")
    p.add_argument("--now")
    p.add_argument("--source", choices=["auto", "upstox", "yahoo"])
    p.add_argument("--pause", type=float, default=sc.PAUSE)
    p.set_defaults(fn=cmd_swing_settle)
    sub.add_parser("swing-report", help="your swing paper record").set_defaults(fn=cmd_swing_report)
    p = sub.add_parser("upstox-login", help="log in to Upstox (or save a token you copied from your dashboard)")
    p.add_argument("--token", help="a ready-made access token")
    p.add_argument("--now")
    p.set_defaults(fn=cmd_upstox_login)
    p = sub.add_parser("upstox-check", help="test the Upstox token, quotes and candles")
    p.add_argument("--now")
    p.set_defaults(fn=cmd_upstox_check)
    p = sub.add_parser("upstox-sync", help="download / update daily history for all NSE stocks (resumable)")
    p.add_argument("--symbols")
    p.add_argument("--limit", type=int)
    p.add_argument("--max-requests", dest="max_requests", type=int, help="stop after this many requests (default from config)")
    p.add_argument("--active-only", dest="active_only", action="store_true", help="only stocks already cached and liquid")
    p.add_argument("--now")
    p.set_defaults(fn=cmd_upstox_sync)
    p = sub.add_parser("log", help="paper-log hits from the last scan")
    p.add_argument("numbers", type=int, nargs="+")
    p.add_argument("--now")
    p.set_defaults(fn=cmd_log)
    p = sub.add_parser("settle", help="close today's paper trades from the day's bars")
    p.add_argument("--date", help="YYYY-MM-DD (default today)")
    p.add_argument("--now")
    p.add_argument("--pause", type=float, default=sc.PAUSE)
    p.set_defaults(fn=cmd_settle)
    sub.add_parser("report", help="your paper record").set_defaults(fn=cmd_report)
    p = sub.add_parser("charges", help="estimate round-trip charges")
    p.add_argument("--buy", type=float, required=True)
    p.add_argument("--sell", type=float, required=True)
    p.add_argument("--qty", type=int, required=True)
    p.set_defaults(fn=cmd_charges)
    a = ap.parse_args(argv)
    if not a.cmd:
        print(__doc__)
        return 0
    try:
        return a.fn(a) or 0
    except up.AuthError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 2
    except up.NoHistoryError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 3
    except sc.ScanError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace")
    except AttributeError:
        pass
    sys.exit(main())
