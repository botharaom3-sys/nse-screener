"""scanner.py: the engine of nse-day-scanner (NSE only, rupees, IST).

Pure functions plus the Yahoo fetch. The command-line program is run.py.
Data: Yahoo Finance charts (SYMBOL.NS). NSE session 9:15 to 15:30 IST.
Not financial advice. Nothing here places an order.
"""
import csv
import datetime
import io
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

IST = datetime.timedelta(hours=5, minutes=30)
OPEN = datetime.time(9, 15)
CLOSE = datetime.time(15, 30)
BAR_MIN = 5
TICK = 0.05  # NSE tick size for almost all equities
YAHOO_HOSTS = ["https://query2.finance.yahoo.com", "https://query1.finance.yahoo.com"]
UA = "Mozilla/5.0 (X11; Linux x86_64) trader-india-scanner/1.0"
BATCH = 20
PAUSE = 0.4
MIN_DAILY_BARS = 30
MAX_CONFIRM = 60
STARTER = ["RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "SBIN", "ITC", "LT", "AXISBANK",
           "KOTAKBANK", "BHARTIARTL", "HINDUNILVR", "SUNPHARMA", "WIPRO", "ONGC", "NTPC",
           "POWERGRID", "COALINDIA", "TATASTEEL", "M&M"]  # fallback only: liquid names, edit freely
DEFAULTS = {
    "capital": 15000, "max_loss_per_trade": 150, "max_position_pct": 100,
    "min_price": 20, "max_price": None, "min_value": 2500000,
    "no_entries_after": "15:00", "flat_by": "15:10",
    "max_trades_per_day": 2, "max_daily_loss": 300,
    "charges": {"brokerage_pct": 0.03, "brokerage_cap": 20, "stt_sell_pct": 0.025,
                "exchange_pct": 0.00297, "sebi_per_crore": 10, "stamp_buy_pct": 0.003, "gst_pct": 18},
    # Delivery (CNC) charges for swing trades. Approximate: replace with your broker's calculator.
    "delivery_charges": {"brokerage_pct": 0.0, "brokerage_cap": 20, "stt_pct": 0.1, "exchange_pct": 0.00297,
                         "sebi_per_crore": 10, "stamp_buy_pct": 0.015, "gst_pct": 18, "dp_per_sell": 15.93},
    # data_source: "auto" = Upstox when a token is found, else Yahoo; or force "upstox" / "yahoo".
    "data_source": "auto",
    "upstox": {"history_years": 6, "max_requests_per_run": 1800, "shortlist": 150},
    "swing": {"max_position_pct": 40, "max_open_positions": 3, "min_traded_value": 20000000,
              "min_stop_atr": 1.5, "max_stop_atr": 3.5, "rs_min": 70, "regime_filter": True,
              "max_charge_share": 0.30, "min_trades_to_pass": 100, "min_t_to_pass": 2.0,
              "cost_roundtrip_pct": 0.25, "slippage_pct_per_side": 0.10, "rsi2_below": 10,
              "chase_atr": 0.5, "candidates_cap": 350, "backtest_top": 150},
}


class ScanError(Exception):
    pass


# ---------------------------------------------------------------- time (IST)

def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def to_ist(utc):
    return utc + IST


def ts_to_ist(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).replace(tzinfo=None) + IST


def parse_now(text):
    """'2026-11-27 10:15' = IST. A trailing Z means UTC. Returns naive UTC."""
    t = text.strip()
    utc = t.endswith("Z")
    t = t.rstrip("Z").replace("T", " ")
    try:
        d = datetime.datetime.strptime(t, "%Y-%m-%d %H:%M")
    except ValueError:
        raise ScanError('--now wants "YYYY-MM-DD HH:MM" in IST')
    return d if utc else d - IST


def parse_hhmm(text, flag="--at"):
    try:
        h, m = text.strip().split(":")
        return datetime.time(int(h), int(m))
    except (ValueError, AttributeError):
        raise ScanError("%s wants HH:MM, like 10:00" % flag)


def clock(t):
    return t.strftime("%H:%M")


def slot(day, k):
    return datetime.datetime.combine(day, OPEN) + datetime.timedelta(minutes=BAR_MIN * k)


# ---------------------------------------------------------------- network

def http_get(url, timeout=20, headers=None):
    h = {"User-Agent": UA, "Accept": "*/*"}
    h.update(headers or {})
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def yahoo_get(path):
    last = "no answer"
    for attempt in (0, 1):
        saw_429 = False
        for host in YAHOO_HOSTS:
            try:
                return http_get(host + path)
            except urllib.error.HTTPError as e:
                last = "HTTP %d" % e.code
                if e.code == 429:
                    saw_429 = True
                    continue
                if e.code >= 500:
                    continue
                raise ScanError("Yahoo answered %s" % last)
            except (urllib.error.URLError, OSError) as e:
                last = str(getattr(e, "reason", e))
        if attempt == 0 and saw_429:
            time.sleep(3)
            continue
        break
    raise ScanError("Yahoo answered %s" % last)


def ysym(sym):
    return urllib.parse.quote(sym.upper() + ".NS", safe=".-")  # M&M -> M%26M.NS


def spark_path(symbols, rng, interval):
    return "/v7/finance/spark?symbols=%s&range=%s&interval=%s" % (
        ",".join(ysym(s) for s in symbols), rng, interval)


def index_chart_path(yahoo_symbol, rng, interval):
    return "/v8/finance/chart/%s?range=%s&interval=%s" % (urllib.parse.quote(yahoo_symbol, safe=""), rng, interval)


def chart_path(sym, rng, interval):
    return "/v8/finance/chart/%s?range=%s&interval=%s" % (ysym(sym), rng, interval)


# ---------------------------------------------------------------- parsing

def series_from_result(res):
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0] or {}
    t = res.get("timestamp") or []
    n = len(t)

    def col(k):
        v = q.get(k)
        return list(v) + [None] * (n - len(v)) if isinstance(v, list) else None
    return {"t": list(t), "c": col("close") or [None] * n, "h": col("high"), "l": col("low"),
            "v": col("volume"), "o": col("open"), "meta": res.get("meta") or {}}


def strip_ns(y):
    y = urllib.parse.unquote(y).upper()
    return y[:-3] if y.endswith(".NS") else y


def parse_spark(text_or_doc):
    doc = json.loads(text_or_doc) if isinstance(text_or_doc, str) else text_or_doc
    sp = doc.get("spark") if isinstance(doc, dict) else None
    if not isinstance(sp, dict):
        raise ScanError("Yahoo's spark answer is not the shape this tool knows")
    out = {}
    for item in sp.get("result") or []:
        resp = item.get("response") or []
        if resp:
            out[strip_ns(item.get("symbol") or "")] = series_from_result(resp[0])
    return out


def parse_chart(text_or_doc, sym=""):
    try:
        doc = json.loads(text_or_doc) if isinstance(text_or_doc, str) else text_or_doc
        res = doc["chart"].get("result")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ScanError("Yahoo returned something unexpected for %s" % sym)
    if not res:
        raise ScanError("no data for %s" % sym)
    return series_from_result(res[0])


# ---------------------------------------------------------------- universe

def parse_equity_csv(text):
    """NSE EQUITY_L.csv -> [(SYMBOL, name)] for series EQ only (no SME, BE, trade-to-trade)."""
    out, seen = [], set()
    rd = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    for row in rd:
        row = {(k or "").strip().upper(): (v or "").strip() for k, v in row.items()}
        sym, series = row.get("SYMBOL", ""), row.get("SERIES", "")
        if not sym or series != "EQ" or sym in seen:
            continue
        seen.add(sym)
        out.append((sym, row.get("NAME OF COMPANY", "")))
    return sorted(out)


def write_universe(rows, path):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.writelines("%s|%s\n" % (s, n) for s, n in rows)


# ---------------------------------------------------------------- daily setups

def rsi(closes, n=14):
    if len(closes) < n + 1:
        return None
    g = [max(0.0, closes[i] - closes[i - 1]) for i in range(1, len(closes))]
    lo = [max(0.0, closes[i - 1] - closes[i]) for i in range(1, len(closes))]
    ag, al = sum(g[:n]) / n, sum(lo[:n]) / n
    for i in range(n, len(g)):
        ag = (ag * (n - 1) + g[i]) / n
        al = (al * (n - 1) + lo[i]) / n
    return 100 - 100 / (1 + ag / al) if al else 100.0


def daily_closes(series, now_utc):
    """[(date, close)] of COMPLETE daily bars (today's dropped until 15:30 IST)."""
    now = to_ist(now_utc)
    today_done = now.time() >= CLOSE
    out = {}
    for ts, c in zip(series["t"], series["c"]):
        if c is None:
            continue
        d = ts_to_ist(ts).date()
        if d > now.date() or (d == now.date() and not today_done):
            continue
        out[d] = float(c)
    return sorted(out.items())


def find_setups(c):
    last = c[-1]
    hi20 = max(c[-21:-1])
    ma20 = sum(c[-20:]) / 20.0
    ma20_prev = sum(c[-21:-1]) / 20.0
    run = c[-6] / c[-16] - 1
    rng5 = (max(c[-5:]) - min(c[-5:])) / last
    r, r_prev = rsi(c), rsi(c[:-1])
    tags = []
    if last > hi20:
        tags.append("breakout_20d")
    if run > 0.10 and rng5 < 0.05:
        tags.append("bull_flag")
    if c[-2] < ma20_prev and last > ma20:
        tags.append("reclaim_ma20")
    if r is not None and r < 30:
        tags.append("oversold")
    if r_prev is not None and r_prev < 30 and last > c[-2]:
        tags.append("oversold_bounce")
    return tags, r


def scan_daily(data, symbols, now_utc, f):
    hits = []
    counts = {"requested": len(symbols), "fetched": 0, "filtered": 0, "short": 0, "scanned": 0}
    for sym in symbols:
        s = data.get(sym)
        if not s:
            continue
        counts["fetched"] += 1
        bars = daily_closes(s, now_utc)
        meta = s.get("meta") or {}
        price = meta.get("regularMarketPrice") or (bars[-1][1] if bars else None)
        vol = meta.get("regularMarketVolume")
        if (price is None or price < f["min_price"] or price > f["max_price"]
                or (vol is not None and price * vol < f["min_value"] / 10.0)):
            counts["filtered"] += 1  # daily volume bar: a tenth of the intraday bar is a loose floor
            continue
        if len(bars) < MIN_DAILY_BARS:
            counts["short"] += 1
            continue
        counts["scanned"] += 1
        closes = [c for _, c in bars]
        tags, r = find_setups(closes)
        if tags:
            hits.append({"symbol": sym, "setups": tags, "price": round(closes[-1], 2),
                         "close_date": bars[-1][0].isoformat(), "rsi": round(r, 1) if r else None,
                         "traded_value": round(price * vol) if vol else None})
    hits.sort(key=lambda h: (-(h["traded_value"] or 0), h["symbol"]))
    counts["hits"] = len(hits)
    return hits, counts


# ---------------------------------------------------------------- opening-range breakout

def session_bars(series, day, cutoff):
    """5-minute bars of `day` complete at `cutoff` (naive IST), on the grid, with a close."""
    out = {}
    hs, ls, vs = series.get("h"), series.get("l"), series.get("v")
    for i, ts in enumerate(series["t"]):
        c = series["c"][i]
        if c is None:
            continue
        t = ts_to_ist(ts)
        if t.date() != day or t.second or t.minute % BAR_MIN:
            continue
        if t.time() < OPEN or t.time() >= CLOSE:
            continue
        if t + datetime.timedelta(minutes=BAR_MIN) > cutoff:
            continue
        out[t] = {"start": t, "c": float(c),
                  "h": None if not hs or hs[i] is None else float(hs[i]),
                  "l": None if not ls or ls[i] is None else float(ls[i]),
                  "v": (vs[i] or 0) if vs else 0}
    return [out[k] for k in sorted(out)]


def usable(bars, day, cutoff, n_range):
    end = min(cutoff, datetime.datetime.combine(day, CLOSE))
    want = int((end - slot(day, 0)).total_seconds() // (BAR_MIN * 60))
    return (want >= n_range and len(bars) == want
            and all(b["start"] == slot(day, k) for k, b in enumerate(bars)))


def orb_candidate(bars, n_range):
    top = max(b["c"] for b in bars[:n_range])
    return any(b["c"] >= top for b in bars[n_range:])


def tick(x, up=False):
    f = math.ceil if up else math.floor
    return round(f(round(x / TICK, 6)) * TICK, 2)


def size_position(entry, stop, capital, max_loss, max_pos_pct):
    """Whole shares: bound by the max loss at the stop AND by the cash you allow in one trade."""
    risk = entry - stop
    if risk <= 0:
        return None
    by_risk = int(max_loss // risk)
    by_cash = int((capital * max_pos_pct / 100.0) // entry)
    q = min(by_risk, by_cash)
    return {"risk_per_share": round(risk, 2), "shares": q,
            "bound_by": "max loss" if by_risk <= by_cash else "cash",
            "cost": round(q * entry, 2), "max_loss": round(q * risk, 2)}


def orb_hit(bars, n_range, f):
    rng = bars[:n_range]
    if any(b["h"] is None or b["l"] is None for b in rng):
        return None
    oh, ol = max(b["h"] for b in rng), min(b["l"] for b in rng)
    for k in range(n_range, len(bars)):
        b = bars[k]
        if b["c"] > oh:
            entry = round(b["c"], 2)
            stop = tick((oh + ol) / 2.0)
            h = {"price": entry, "at": clock(b["start"] + datetime.timedelta(minutes=BAR_MIN)),
                 "bar_index": k, "or_high": round(oh, 2), "or_low": round(ol, 2),
                 "pct_over": round((b["c"] / oh - 1) * 100, 2), "stop": stop,
                 "_t": b["start"]}
            sz = size_position(entry, stop, f["capital"], f["max_loss_per_trade"], f["max_position_pct"])
            if sz:
                h["target_1R"] = tick(entry + sz["risk_per_share"], up=True)
                h.update(sz)
            return h
    return None


def orb_window(now_utc, at, or_minutes, until, day=None):
    now = to_ist(now_utc)
    day = day or now.date()
    if or_minutes < BAR_MIN or or_minutes % BAR_MIN or or_minutes > 120:
        raise ScanError("--or-minutes wants a multiple of 5 from 5 to 120 (15 is the classic)")
    if day.weekday() >= 5:
        raise ScanError("%s is a weekend: NSE is closed." % day.isoformat())
    first_close = slot(day, or_minutes // BAR_MIN + 1)
    close_dt = datetime.datetime.combine(day, CLOSE)
    if at is not None:
        cutoff = datetime.datetime.combine(day, at)
        if cutoff > now + datetime.timedelta(seconds=59):
            raise ScanError("--at %s is later than now (%s IST)." % (clock(at), clock(now)))
        if cutoff > close_dt:
            raise ScanError("--at %s is after the 15:30 close." % clock(at))
    else:
        cutoff = now.replace(second=0, microsecond=0)
        if cutoff >= close_dt:
            raise ScanError("NSE closed at 15:30 IST. Replay today with --at 10:00.")
    if cutoff < first_close:
        raise ScanError("It is %s IST: the %d-minute opening range runs 9:15 to %s and the first bar after "
                        "it closes at %s. Run again after %s."
                        % (clock(cutoff), or_minutes, clock(slot(day, or_minutes // BAR_MIN)),
                           clock(first_close), clock(first_close)))
    if until is not None and cutoff.time() > until:
        raise ScanError("It is %s IST, after %s, your last time for new entries. Run tomorrow after %s."
                        % (clock(cutoff), clock(until), clock(first_close)))
    return day, cutoff


def scan_orb(stage1, symbols, day, cutoff, or_minutes, f, confirm=None, max_confirm=MAX_CONFIRM):
    n_range = or_minutes // BAR_MIN
    counts = {"requested": len(symbols), "fetched": 0, "unusable": 0, "filtered": 0, "scanned": 0,
              "candidates": 0, "confirmed": 0, "unconfirmed": 0}
    hits, failed, cands = [], {}, []
    for sym in symbols:
        s = stage1.get(sym)
        if not s:
            continue
        counts["fetched"] += 1
        bars = session_bars(s, day, cutoff)
        if not usable(bars, day, cutoff, n_range):
            counts["unusable"] += 1
            continue
        value = sum(b["c"] * b["v"] for b in bars)
        last = bars[-1]["c"]
        if last < f["min_price"] or last > f["max_price"] or value < f["min_value"]:
            counts["filtered"] += 1
            continue
        counts["scanned"] += 1
        if orb_candidate(bars, n_range):
            cands.append((sym, bars, value))
    counts["candidates"] = len(cands)
    if confirm is not None and max_confirm and len(cands) > max_confirm:
        cands.sort(key=lambda x: -x[2])
        counts["unconfirmed"] = len(cands) - max_confirm
        cands = cands[:max_confirm]
    for sym, bars, _ in cands:
        full = bars
        if confirm is not None:
            try:
                full = session_bars(confirm(sym), day, cutoff)
            except ScanError as e:
                failed[sym] = str(e)
                continue
            if not usable(full, day, cutoff, n_range):
                failed[sym] = "the chart has a missing bar"
                continue
        counts["confirmed"] += 1
        h = orb_hit(full, n_range, f)
        if h:
            hits.append(dict({"symbol": sym, "setups": ["orb"]}, **h))
    hits.sort(key=lambda x: (x["_t"], x["symbol"]))
    for h in hits:
        del h["_t"]
    counts["hits"] = len(hits)
    return hits, counts, failed


# ---------------------------------------------------------------- config, fetching, charges

def read_config(path):
    f = json.loads(json.dumps(DEFAULTS))  # deep copy
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, ValueError) as e:
            raise ScanError("cannot read %s: %s" % (path, e))
        for k, v in doc.items():
            if k in ("charges", "delivery_charges", "swing", "upstox") and isinstance(v, dict):
                f[k].update(v)
            elif k in DEFAULTS and v is not None:
                f[k] = v
    if f["max_price"] is None:
        f["max_price"] = f["capital"] / 5.0  # room for at least 5 shares
    for k in ("capital", "max_loss_per_trade", "max_position_pct", "min_price", "max_price", "min_value",
              "max_trades_per_day", "max_daily_loss"):
        if not isinstance(f[k], (int, float)) or f[k] < 0:
            raise ScanError("config: %s must be a number, 0 or more" % k)
    if f["capital"] <= 0 or f["max_loss_per_trade"] <= 0:
        raise ScanError("config: capital and max_loss_per_trade must be above 0")
    if f["max_loss_per_trade"] > f["capital"] * 0.05:
        print("Warning: max_loss_per_trade is above 5%% of capital (Rs %.0f). 1%% is the usual ceiling."
              % (f["capital"] * 0.05), file=sys.stderr)
    return f


def load_universe(path):
    """[(SYMBOL, name)] from a universe file of SYMBOL|Name lines."""
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                s, _, n = line.rstrip("\n").partition("|")
                out.append((s.strip().upper(), n.strip()))
    return out


def fetch_spark(symbols, rng, interval, pause=PAUSE, log=None):
    """Batches of 20. -> (data {SYM: series}, failed_batches, total_batches)."""
    data, failed = {}, 0
    batches = [symbols[i:i + BATCH] for i in range(0, len(symbols), BATCH)]
    for k, chunk in enumerate(batches):
        if k:
            time.sleep(pause)
        try:
            data.update(parse_spark(yahoo_get(spark_path(chunk, rng, interval))))
        except (ScanError, ValueError) as e:
            failed += 1
            if log:
                log("  batch %d of %d failed: %s" % (k + 1, len(batches), e))
        if log and len(batches) > 20 and (k + 1) % 25 == 0:
            log("  %d of %d requests done" % (k + 1, len(batches)))
    return data, failed, len(batches)


def write_json(doc, path):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)


def inr(x):
    return "Rs {:,.2f}".format(x)


def estimate_charges(buy_price, sell_price, qty, ch):
    """Rough intraday (MIS) round-trip cost in rupees from the config's rates.
    Rates differ by broker and change over time: check your broker's charge calculator."""
    b, s = buy_price * qty, sell_price * qty
    brokerage = sum(min(t * ch["brokerage_pct"] / 100.0, ch["brokerage_cap"]) for t in (b, s))
    stt = s * ch["stt_sell_pct"] / 100.0
    exch = (b + s) * ch["exchange_pct"] / 100.0
    sebi = (b + s) * ch["sebi_per_crore"] / 1e7
    stamp = b * ch["stamp_buy_pct"] / 100.0
    gst = (brokerage + exch + sebi) * ch["gst_pct"] / 100.0
    return round(brokerage + stt + exch + sebi + stamp + gst, 2)
