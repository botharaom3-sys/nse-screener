"""Intraday ideas from FREE Yahoo Finance data (delayed, unofficial). Same signal engine as the Upstox app, different data source."""
import copy
import datetime
import math
import os
import sys
import time
from typing import Callable, Dict, List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from app import engine_bridge as eb            # noqa: E402
from app import intraday_plus as ip, settings_store as ss      # noqa: E402
from app.services import intraday, market      # noqa: E402
import runners as runners_mod                 # noqa: E402
import upstox_data as upx                     # noqa: E402

sc, run = eb.sc, eb.engine_run
IST = datetime.timedelta(hours=5, minutes=30)
LIVE_GRACE_MIN = 12           # with live Upstox candles, anything older than this is dropped
YAHOO_GRACE_MIN = 35          # free Yahoo data for NSE can lag; anything older than this is dropped, not shown

# ---- SPEED: one build runs this module twice (the equity scan, then the F&O view). Everything the first pass downloads is kept here and
# reused by the second pass, so the same chart is never downloaded twice. The cache belongs to ONE build: it is dropped as soon as the
# build's clock (now_utc) is different, and a failed download is never cached (so it is simply tried again). Nothing else about the scan changes.
_CACHE = {"stamp": None}


def _cache_for(now_utc) -> Dict:
    if _CACHE.get("stamp") != now_utc:
        _CACHE.clear()
        _CACHE.update(stamp=now_utc, spark={}, series={}, today={}, live={}, key_map=None, idx_raw=None, hits=0)
    return _CACHE


def _spark(syms: List[str], pause: float, log: Callable[[str], None], cache: Dict):
    """sc.fetch_spark, but only for stocks not already downloaded earlier in this build. -> (stage1, failed, total) like fetch_spark."""
    have = {s: copy.deepcopy(cache["spark"][s]) for s in syms if s in cache["spark"]}
    missing = [s for s in syms if s not in cache["spark"]]
    failed = total = 0
    if missing:
        got, failed, total = sc.fetch_spark(missing, "1d", "5m", pause, log=log)
        cache["spark"].update(copy.deepcopy(got))
        have.update(got)
    if len(missing) < len(syms):
        cache["hits"] += len(syms) - len(missing)
        log("Reused the quick-pass data already downloaded in this build for %d stocks (downloaded %d new)." % (len(syms) - len(missing), len(missing)))
    return have, failed, total


def _chart_5d(sym: str, pause: float, cache: Dict = None):
    """Yahoo 5-day 5-minute chart of one stock; a second request for the same stock in the same build is answered from memory."""
    if cache is not None and sym in cache["series"]:
        cache["hits"] += 1
        return copy.deepcopy(cache["series"][sym])
    time.sleep(pause)
    ser = sc.parse_chart(sc.yahoo_get(sc.chart_path(sym, "5d", "5m")), sym)
    if cache is not None:
        cache["series"][sym] = copy.deepcopy(ser)
    return ser


def _key_map(cache: Dict) -> Dict:
    if cache["key_map"] is None:
        cache["key_map"] = upx.load_instruments()
    return cache["key_map"]


def _live_quotes(wanted: Dict, tok, log: Callable[[str], None], cache: Dict) -> Dict:
    """upx.fetch_ltp, but only for stocks whose live quote was not already read earlier in this build."""
    have = {s: cache["live"][s] for s in wanted if s in cache["live"]}
    missing = {s: k for s, k in wanted.items() if s not in cache["live"]}
    if missing:
        got = upx.fetch_ltp(missing, tok, log=log)
        cache["live"].update(got)
        have.update(got)
    return have


def _today_candles(key: str, sym: str, tok, cache: Dict):
    """Today's live Upstox candles for one stock, read once per build."""
    if sym in cache["today"]:
        cache["hits"] += 1
        return copy.deepcopy(cache["today"][sym])
    c = upx.fetch_candles_today(key, tok)
    cache["today"][sym] = copy.deepcopy(c)
    return c


def free_limits(settings: Dict) -> Dict:
    """The free edition has no trade journal, so the day's loss budget is simply the configured maximum for the ideas shown together."""
    r = settings["risk"]
    return {"trades_today": 0, "closed_net": 0.0, "open_risk": 0.0, "remaining_risk": r["max_daily_loss"], "max_daily_loss": r["max_daily_loss"],
            "limit_hit": False, "trades_left": r["max_trades_per_day"]}


def derive_quotes(stage1: Dict, now_utc) -> Dict:
    """Quote-like rows (open/high/low/last/volume/VWAP/prev close) from today's 5-minute candles."""
    t = now_utc + IST
    cutoff = t.replace(second=0, microsecond=0, tzinfo=None)
    out = {}
    for sym, ser in stage1.items():
        try:
            bars = [b for b in ip.bars_from_series(ser, cutoff) if b["start"].date() == t.date()]
        except Exception:
            continue
        if not bars:
            continue
        vol = sum(b["v"] for b in bars)
        pv = sum((b["h"] + b["l"] + b["c"]) / 3 * b["v"] for b in bars)
        meta = ser.get("meta") or {}
        out[sym] = {"symbol": sym, "last": bars[-1]["c"], "open": bars[0]["o"], "high": max(b["h"] for b in bars), "low": min(b["l"] for b in bars),
                    "prev_close": meta.get("previousClose") or meta.get("chartPreviousClose"), "volume": vol, "avg_price": (pv / vol) if vol else None}
    return out


def _has_volume(ser: Dict) -> bool:
    v = ser.get("v")
    return bool(v) and any(x for x in v)


def enrich_with_volume(stage1: Dict, settings: Dict, pause: float, log: Callable[[str], None], top_n: int = 150, live: Dict = None, cache: Dict = None) -> Dict:
    """Yahoo's quick 'spark' pass can come back WITHOUT volume (which crashed the scan). If so, pick the stocks that moved most
    today from price alone, then read their full 5-minute charts (which do carry volume) and use those instead."""
    if any(_has_volume(s) for s in stage1.values()):
        return stage1
    f = settings["filters"]
    ranked = []
    for sym, ser in stage1.items():
        if live:                                          # live Upstox prices and volume exist for the whole market: rank LIQUID movers only
            lv = live.get(sym)
            pc = (lv or {}).get("cp") or (ser.get("meta") or {}).get("previousClose") or (ser.get("meta") or {}).get("chartPreviousClose")
            if not lv or not pc or lv["last"] < f["min_price"] or lv["last"] > f["max_price"]:
                continue
            if lv["last"] * (lv.get("volume") or 0.0) < f["min_value"] / 3.0:
                continue                                  # too little money traded to enter and exit safely (same floor the shortlist uses)
            ranked.append((abs(lv["last"] / pc - 1), sym))
            continue
        closes = [c for c in (ser.get("c") or []) if c]
        pc = (ser.get("meta") or {}).get("previousClose") or (ser.get("meta") or {}).get("chartPreviousClose")
        if len(closes) < 3 or not pc:
            continue
        last = closes[-1]
        if last < f["min_price"] or last > f["max_price"]:
            continue
        rng = (max(closes) - min(closes)) / last
        ranked.append((abs(last / pc - 1) + rng, sym))
    ranked.sort(reverse=True)
    picks = [s for _, s in ranked[:top_n]]
    log("Yahoo quick pass had no volume; reading full charts for the %d most active %s stocks..." % (len(picks), "liquid (ranked on live Upstox turnover)" if live else "(ranked on price move only)"))
    out = {}
    for sym in picks:
        try:
            ser = _chart_5d(sym, pause, cache)             # 5 days: today plus earlier days to compare volume at the same time
            if _has_volume(ser):
                out[sym] = ser
        except Exception as e:                      # one bad stock must never stop the scan
            log("  skip %s: %s" % (sym, e))
    if not out:
        raise sc.ScanError("Yahoo gave prices but no volume for any stock, so intraday ideas cannot be judged right now.")
    return out


def rvol_same_time(series: Dict, now_utc, today_volume: float = None):
    """Volume traded so far today divided by the average volume traded by the SAME clock time on the earlier days in the series.
    1.0 = normal, 5.0 = five times normal. None if there is no earlier day to compare with.
    today_volume: live cumulative volume from the quote feed. The earlier days are then measured up to the same moment, counting the
    part of the current 5-minute slot that has passed, so a live figure is compared like for like."""
    t = now_utc + IST
    cutoff = t.replace(second=0, microsecond=0, tzinfo=None)
    try:
        bars = ip.bars_from_series(series, cutoff)
    except Exception:
        return None
    today = [b for b in bars if b["start"].date() == t.date()]
    if today_volume is None:
        if not today:
            return None
        last_end = (today[-1]["start"] + datetime.timedelta(minutes=ip.BAR_MIN)).time()
        cur, frac = sum(b["v"] for b in today), 0.0
    else:
        m = (t.hour * 60 + t.minute) // ip.BAR_MIN * ip.BAR_MIN
        last_end = datetime.time(m // 60, m % 60)
        cur, frac = float(today_volume), ((t.minute % ip.BAR_MIN) * 60 + t.second) / (ip.BAR_MIN * 60.0)
    prior, slot = {}, {}
    for b in bars:
        d = b["start"].date()
        if d >= t.date():
            continue
        if b["start"].time() < last_end:
            prior[d] = prior.get(d, 0.0) + b["v"]
        elif frac > 0 and b["start"].time() == last_end:
            slot[d] = b["v"]
    days = [v + frac * slot.get(d, 0.0) for d, v in prior.items() if v > 0]
    if not days:
        return None
    return cur / (sum(days) / len(days))


def shortlist_free(quotes: Dict, rvol: Dict, f: Dict, n: int, max_move: float) -> List[str]:
    """Stocks worth a closer look for a NEW entry: moving the right way, holding the day's range, trading on unusual volume, and NOT yet past
    the chase limit. (The old ranking multiplied by the size of the move, which handed you stocks that had already run 8 to 12%.)"""
    longs, shorts = [], []
    for sym, q in quotes.items():
        o, h, l, last, pc = q.get("open"), q.get("high"), q.get("low"), q["last"], q.get("prev_close")
        if not (o and h and l and pc) or h <= l or last < f["min_price"] or last > f["max_price"]:
            continue
        value = last * q["volume"]
        if value < f["min_value"] / 3.0:
            continue
        chg = (last / pc - 1) * 100.0
        score = min(rvol.get(sym) or 1.0, 8.0) * (1 + abs(chg)) * math.log10(max(value, 10.0))
        if 0.3 <= chg <= max_move and last >= o and (last - l) / (h - l) >= 0.6:
            longs.append((score, sym))
        elif -max_move <= chg <= -0.3 and last <= o and (h - last) / (h - l) >= 0.6:
            shorts.append((score, sym))
    longs.sort(reverse=True)
    shorts.sort(reverse=True)
    out, seen = [], set()
    for a, b in zip([x for _, x in longs] + [None] * n, [x for _, x in shorts] + [None] * n):      # interleave so neither side crowds the other out
        for s_ in (a, b):
            if s_ and s_ not in seen:
                seen.add(s_)
                out.append(s_)
    return out[:n]


def stage_of(move_abs: float, max_move: float) -> str:
    if move_abs < 5.0:
        return "EARLY: watch the opening-range break or a first pullback"
    if move_abs <= max_move + 2.0:
        return "RUNNING: late, wait for a pullback, do not chase"
    return "STRETCHED: do not chase (reversal and circuit risk)"


def build_movers(quotes: Dict, rvol: Dict, names: Dict, f: Dict, doc: Dict, max_move: float, n: int = 30) -> List[Dict]:
    """The day's biggest movers on unusual volume, with an honest verdict on why the screener did or did not recommend each one. Information only."""
    rec_syms = {r["symbol"] for r in doc.get("recs", [])}
    reviewed = doc.get("reviewed", {})
    skipped = {x["symbol"]: x["reason"] for x in doc.get("skipped", []) if x.get("symbol")}
    rows = []
    for sym, q in quotes.items():
        pc, last = q.get("prev_close"), q["last"]
        if not pc or last < f["min_price"] or last * q["volume"] < f["min_value"] / 3.0:
            continue
        chg = (last / pc - 1) * 100.0
        if abs(chg) < 3.0:
            continue
        rv = rvol.get(sym)
        if rv is not None and rv < 1.5:
            continue
        if sym in rec_syms:
            status = "RECOMMENDED: see the intraday table"
        elif sym in reviewed:
            status = "Not recommended: " + reviewed[sym]
        elif sym in skipped:
            status = "Not recommended: " + skipped[sym]
        elif abs(chg) > max_move or last > f["max_price"]:
            status = "Not scanned: already past your %.1f%% chase limit (or above your price limit)" % max_move
        else:
            status = "Not scanned: outside the shortlist this time"
        h_, l_ = q.get("high"), q.get("low")
        rows.append({"symbol": sym, "name": names.get(sym, sym), "last": round(last, 2), "change_pct": round(chg, 2), "rvol": None if rv is None else round(rv, 1),
                     "value_cr": round(last * q["volume"] / 1e7, 1), "from_high_pct": round((h_ - last) / last * 100, 1) if h_ else None,
                     "direction": "UP" if chg > 0 else "DOWN", "stage": stage_of(abs(chg), max_move), "status": status})
    rows.sort(key=lambda r: -abs(r["change_pct"]) * min(r["rvol"] or 1.0, 10.0))
    return rows[:n]


def apply_live(quotes: Dict, live: Dict) -> int:
    """Lay live price, volume and previous close over the delayed quotes. A stock whose live and delayed figures disagree wildly is left alone."""
    n = 0
    for sym, lv in live.items():
        q = quotes.get(sym)
        if not q or not lv.get("last"):
            continue
        pc_old, pc_new = q.get("prev_close"), lv.get("cp")
        if pc_old and pc_new and not (0.75 <= pc_new / pc_old <= 1.33):
            continue                                       # the two sources disagree about yesterday's close: trust neither
        if q["last"] and not (0.7 <= lv["last"] / q["last"] <= 1.43):
            continue                                       # more than a circuit-limit apart from a 15-minute-old print: a bad tick
        q["last"] = lv["last"]
        if pc_new:
            q["prev_close"] = pc_new
        if lv.get("volume"):
            q["volume"] = max(lv["volume"], q.get("volume") or 0.0)
        q["high"], q["low"] = max(q["high"], q["last"]), min(q["low"], q["last"])
        q["live"] = True
        n += 1
    return n


def apply_live_index(idx: Dict, live: Dict) -> None:
    for name, row in list(idx.items()):
        lv = live.get(name)
        if not row or not lv or not lv.get("last"):
            continue
        pc = lv.get("cp") or row.get("prev_close")
        if not pc:
            continue
        last = lv["last"]
        hi, lo = max(row["high"], last), min(row["low"], last)
        chg = (last / pc - 1) * 100
        row.update(last=round(last, 2), prev_close=pc, high=hi, low=lo, change_pct=round(chg, 2), direction=market._direction(chg, last, row["open"], hi, lo))


def index_row(yahoo_symbol: str, now_utc) -> Dict:
    try:
        ser = sc.parse_chart(sc.yahoo_get(sc.index_chart_path(yahoo_symbol, "1d", "5m")), yahoo_symbol)
    except sc.ScanError:
        return None
    pts = [(c, h, l, o) for c, h, l, o in zip(ser["c"], ser["h"], ser["l"], ser["o"]) if c is not None and h is not None and l is not None and o is not None]
    if not pts:
        return None
    meta = ser.get("meta") or {}
    pc = meta.get("previousClose") or meta.get("chartPreviousClose")
    last = pts[-1][0]
    hi, lo, op = max(p[1] for p in pts), min(p[2] for p in pts), pts[0][3]
    chg = (last / pc - 1) * 100 if pc else 0.0
    return {"last": round(last, 2), "change_pct": round(chg, 2), "open": op, "high": hi, "low": lo, "prev_close": pc, "direction": market._direction(chg, last, op, hi, lo), "trend": None}


def run_intraday(settings: Dict, now_utc, pause: float, log: Callable[[str], None], symbols: List[str] = None) -> Dict:
    cfg = ss.intraday_cfg(settings)
    f = ss.engine_config(settings, sc)
    base = intraday.base_doc(settings, now_utc, limits=free_limits(settings))
    early = intraday.gate(base, now_utc, cfg)
    if early:
        return early
    cache = _cache_for(now_utc)
    syms = symbols or [s for s, _ in sc.load_universe(run.UNIVERSE)]
    names = dict(sc.load_universe(run.UNIVERSE))
    log("Intraday: quick pass over %d stocks (about %d requests)..." % (len(syms), -(-len(syms) // sc.BATCH)))
    stage1, failed, total = _spark(syms, pause, log, cache)
    if not stage1:
        raise sc.ScanError("Yahoo returned no charts (%d of %d requests failed). If today is an NSE holiday there are none; otherwise Yahoo may be blocking this server." % (failed, total))
    tok, key_map, live_pre = upx.token(), {}, None
    if tok:
        try:                                                  # whole-market live quotes: used to pick candidates on real turnover, then reused below
            key_map = _key_map(cache)
            live_pre = _live_quotes({s_: key_map[s_] for s_ in stage1 if s_ in key_map}, tok, log, cache)
            log("Upstox: live quotes for %d of %d stocks" % (len(live_pre), len(stage1)))
        except upx.UpstoxError as e:
            live_pre = None
            log("Upstox whole-market quotes not used: %s" % e)
    stage1 = enrich_with_volume(stage1, settings, pause, log, live=live_pre, cache=cache)
    quotes = derive_quotes(stage1, now_utc)
    if not quotes:
        raise sc.ScanError("Yahoo returned charts but none with candles for today (holiday, or data not started).")
    identity = {s: s for s in quotes}
    if cache["idx_raw"] is None:                              # the two index strips are the same for both passes
        cache["idx_raw"] = {"NIFTY 50": index_row("^NSEI", now_utc), "BANK NIFTY": index_row("^NSEBANK", now_utc)}
    idx = copy.deepcopy(cache["idx_raw"])
    live_on = False
    ds = {"provider": "Yahoo Finance", "mode": "DELAYED", "reason": "No Upstox token is set, so prices are Yahoo's (about 15 minutes late).",
          "quotes_live": 0, "quotes_total": len(quotes), "candles_live": 0, "candles_failed": 0}
    if tok:
        try:                                                  # live data: any failure here leaves the scan exactly as it was, on Yahoo
            key_map = _key_map(cache)
            probe = "RELIANCE" if "RELIANCE" in key_map else next(iter(key_map))
            age = upx.freshness_minutes(_today_candles(key_map[probe], probe, tok, cache), now_utc)
            if age is None or age > LIVE_GRACE_MIN:
                raise upx.UpstoxError("Upstox candles are %s old: the feed is not live right now" % ("missing" if age is None else "%.0f minutes" % age))
            lv = {s_: live_pre[s_] for s_ in quotes if live_pre and s_ in live_pre} or _live_quotes({s_: key_map[s_] for s_ in quotes if s_ in key_map}, tok, log, cache)
            n_live = apply_live(quotes, lv)
            if n_live < 0.5 * len(quotes):
                raise upx.UpstoxError("Upstox quotes matched only %d of %d stocks" % (n_live, len(quotes)))
            try:
                apply_live_index(idx, upx.fetch_ltp({"NIFTY 50": "NSE_INDEX|Nifty 50", "BANK NIFTY": "NSE_INDEX|Nifty Bank"}, tok, pause=0, log=log))
            except upx.UpstoxError as e:
                log("index strip stays on Yahoo: %s" % e)
            live_on = True
            ds.update(provider="Upstox", mode="LIVE", reason="", quotes_live=n_live)
            log("Upstox live: %d of %d stocks priced live" % (n_live, len(quotes)))
        except upx.UpstoxError as e:
            live_on, ds["reason"] = False, "%s. Showing Yahoo's delayed data instead." % str(e).rstrip(".")
            for q_ in quotes.values():
                q_.pop("live", None)
            log("Upstox live data not used: %s" % e)
    br = market.breadth(quotes, identity, f)
    rvol = {sym: rvol_same_time(stage1[sym], now_utc, quotes[sym]["volume"] if quotes[sym].get("live") else None) for sym in quotes if sym in stage1}
    for sym in quotes:
        quotes[sym]["rvol"] = rvol.get(sym)
    max_move = float(cfg.get("max_day_move_pct") or 99.0)
    short = shortlist_free(quotes, rvol, f, settings["intraday"]["shortlist"], max_move)
    log("Shortlist: %d stocks (early movers on unusual volume, within the %.1f%% chase limit)" % (len(short), max_move))

    def load(sym):
        ser = _chart_5d(sym, pause, cache)
        if live_on and sym in key_map:                        # history from Yahoo, today's candles live from Upstox
            try:
                ser = upx.merge_today(ser, _today_candles(key_map[sym], sym, tok, cache), now_utc)
                ds["candles_live"] += 1
            except upx.UpstoxError as e:
                ds["candles_failed"] += 1
                if ds["candles_failed"] <= 3:
                    log("  live candles failed for %s: %s" % (sym, e))
        return ser

    doc = intraday.analyze(short, load, quotes, names, idx, br, now_utc, settings, base, {"universe": len(syms), "quotes": len(quotes)}, log, None, LIVE_GRACE_MIN if live_on else YAHOO_GRACE_MIN, base["limits"])
    doc["data_source"] = ds
    doc["source"] = ("Upstox live quotes and candles (free read-only Analytics Token); history from Yahoo Finance" if live_on else "Yahoo Finance (free, delayed, unofficial)")
    if symbols is None:                                      # the market-wide movers radar (not for the F&O-only pass)
        try:
            doc["movers"] = build_movers(quotes, rvol, names, f, doc, max_move)
        except Exception as e:
            log("movers radar failed: %s" % e)
        try:                                                 # stocks up/down 10-20%: tradability verdicts and mechanical plans (free/runners.py)
            doc["runners"] = runners_mod.build_runners(quotes, rvol, names, settings, now_utc, load, ip.bars_from_series, log, lambda: time.sleep(0.3))
            log("Runners: %d stocks at 10-20%%, %d with a plan" % (doc["runners"]["found"], doc["runners"]["plans"]))
        except Exception as e:
            log("runners failed: %s" % e)
            doc["runners_error"] = "Runners list failed this scan: %s" % e
    if failed:
        doc["note"] = "%d of %d quick-pass requests failed, so some stocks were not looked at." % (failed, total)
    return doc
