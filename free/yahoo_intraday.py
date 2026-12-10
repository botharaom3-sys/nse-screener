"""Intraday ideas from FREE Yahoo Finance data (delayed, unofficial). Same signal engine as the Upstox app, different data source."""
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

sc, run = eb.sc, eb.engine_run
IST = datetime.timedelta(hours=5, minutes=30)
YAHOO_GRACE_MIN = 35          # free Yahoo data for NSE can lag; anything older than this is dropped, not shown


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


def enrich_with_volume(stage1: Dict, settings: Dict, pause: float, log: Callable[[str], None], top_n: int = 150) -> Dict:
    """Yahoo's quick 'spark' pass can come back WITHOUT volume (which crashed the scan). If so, pick the stocks that moved most
    today from price alone, then read their full 5-minute charts (which do carry volume) and use those instead."""
    if any(_has_volume(s) for s in stage1.values()):
        return stage1
    f = settings["filters"]
    ranked = []
    for sym, ser in stage1.items():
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
    log("Yahoo quick pass had no volume; reading full charts for the %d most active stocks..." % len(picks))
    out = {}
    for sym in picks:
        try:
            time.sleep(pause)
            ser = sc.parse_chart(sc.yahoo_get(sc.chart_path(sym, "5d", "5m")), sym)      # 5 days: today plus earlier days to compare volume at the same time
            if _has_volume(ser):
                out[sym] = ser
        except Exception as e:                      # one bad stock must never stop the scan
            log("  skip %s: %s" % (sym, e))
    if not out:
        raise sc.ScanError("Yahoo gave prices but no volume for any stock, so intraday ideas cannot be judged right now.")
    return out


def rvol_same_time(series: Dict, now_utc):
    """Volume traded so far today divided by the average volume traded by the SAME clock time on the earlier days in the series.
    1.0 = normal, 5.0 = five times normal. None if there is no earlier day to compare with."""
    t = now_utc + IST
    cutoff = t.replace(second=0, microsecond=0, tzinfo=None)
    try:
        bars = ip.bars_from_series(series, cutoff)
    except Exception:
        return None
    today = [b for b in bars if b["start"].date() == t.date()]
    if not today:
        return None
    last_end = (today[-1]["start"] + datetime.timedelta(minutes=ip.BAR_MIN)).time()
    cur = sum(b["v"] for b in today)
    prior = {}
    for b in bars:
        d = b["start"].date()
        if d < t.date() and b["start"].time() < last_end:
            prior[d] = prior.get(d, 0.0) + b["v"]
    days = [v for v in prior.values() if v > 0]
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
    syms = symbols or [s for s, _ in sc.load_universe(run.UNIVERSE)]
    names = dict(sc.load_universe(run.UNIVERSE))
    log("Intraday: quick pass over %d stocks (about %d requests)..." % (len(syms), -(-len(syms) // sc.BATCH)))
    stage1, failed, total = sc.fetch_spark(syms, "1d", "5m", pause, log=log)
    if not stage1:
        raise sc.ScanError("Yahoo returned no charts (%d of %d requests failed). If today is an NSE holiday there are none; otherwise Yahoo may be blocking this server." % (failed, total))
    stage1 = enrich_with_volume(stage1, settings, pause, log)
    quotes = derive_quotes(stage1, now_utc)
    if not quotes:
        raise sc.ScanError("Yahoo returned charts but none with candles for today (holiday, or data not started).")
    identity = {s: s for s in quotes}
    idx = {"NIFTY 50": index_row("^NSEI", now_utc), "BANK NIFTY": index_row("^NSEBANK", now_utc)}
    br = market.breadth(quotes, identity, f)
    rvol = {sym: rvol_same_time(stage1[sym], now_utc) for sym in quotes if sym in stage1}
    for sym in quotes:
        quotes[sym]["rvol"] = rvol.get(sym)
    max_move = float(cfg.get("max_day_move_pct") or 99.0)
    short = shortlist_free(quotes, rvol, f, settings["intraday"]["shortlist"], max_move)
    log("Shortlist: %d stocks (early movers on unusual volume, within the %.1f%% chase limit)" % (len(short), max_move))

    def load(sym):
        time.sleep(pause)
        return sc.parse_chart(sc.yahoo_get(sc.chart_path(sym, "5d", "5m")), sym)

    doc = intraday.analyze(short, load, quotes, names, idx, br, now_utc, settings, base, {"universe": len(syms), "quotes": len(quotes)}, log, None, YAHOO_GRACE_MIN, base["limits"])
    doc["source"] = "Yahoo Finance (free, delayed, unofficial)"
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
