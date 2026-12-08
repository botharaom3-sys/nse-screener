"""upstox.py: Upstox as the data source for nse-day-scanner. READ-ONLY market data: this module never places orders.

Built from Upstox's public API documentation (v3 candle endpoints, v2 market quotes, BOD instrument files):
  * candles   GET /v3/historical-candle/{key}/{unit}/{interval}/{to}/{from}   (days: up to 1 decade per call)
              GET /v3/historical-candle/intraday/{key}/{unit}/{interval}       (today's candles)
  * quotes    GET /v2/market-quote/quotes?instrument_key=a,b,...               (many stocks per call)
  * limits    50 requests/second, 500/minute, 2,000 per 30 minutes (the limiter below stays under all three)
  * login     OAuth 2.0 code flow, or a token copied from your developer dashboard. Tokens are short-lived.
"""
import datetime
import gzip
import io
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections import deque

import scanner as sc

API = "https://api.upstox.com"
ASSETS = "https://assets.upstox.com/market-quote/instruments/exchange/"
INDEX_KEY, INDEX_NAME = "NSE_INDEX|Nifty 50", "_NIFTY50"
QUOTE_CHUNK = 120            # the docs allow 500 keys per call; a shorter URL is safer for proxies and servers
SYNC_AFTER = datetime.time(15, 45)     # daily candle is treated as final after this time (IST)
TOKEN_HELP = "Your Upstox token is missing or expired (tokens are short-lived). Run: python run.py upstox-login"


class UpstoxError(sc.ScanError):
    pass


class AuthError(UpstoxError):
    pass


class NoHistoryError(UpstoxError):
    pass


PERSIST_PATH = None          # set by run.py: where the limiter remembers recent requests between runs


# ---------------------------------------------------------------- HTTP (replaceable in tests)
def http_request(method, url, headers=None, data=None, timeout=25):
    """-> (status, body bytes, response headers). Network failures raise UpstoxError."""
    req = urllib.request.Request(url, data=data, method=method, headers=dict({"User-Agent": "nse-day-scanner"}, **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers or {})
    except (urllib.error.URLError, OSError) as e:
        raise UpstoxError("cannot reach Upstox: %s" % e)


# ---------------------------------------------------------------- rate limiter
class RateLimiter:
    """Keeps requests under Upstox's three limits, with a margin: per second, per minute, per 30 minutes."""

    def __init__(self, per_sec=40, per_min=450, per_30min=1800, clock=None, sleep=None, persist=None):
        self.limits = [(1.0, per_sec), (60.0, per_min), (1800.0, per_30min)]
        self.clock = clock or sc.time.time
        self.sleep = sleep or sc.time.sleep
        self.q = deque()
        self.persist = persist
        if persist and os.path.exists(persist):          # a stopped-and-restarted run must still respect the 30-minute cap
            try:
                with open(persist, encoding="utf-8") as fh:
                    now = self.clock()
                    self.q.extend(sorted(t for t in json.load(fh) if isinstance(t, (int, float)) and 0 <= now - t < 1800.0))
            except (OSError, ValueError):
                pass

    def _save(self):
        if not self.persist:
            return
        try:
            os.makedirs(os.path.dirname(self.persist), exist_ok=True)
            with open(self.persist, "w", encoding="utf-8") as fh:
                json.dump(list(self.q), fh)
        except OSError:
            pass

    def wait(self):
        while True:
            now = self.clock()
            while self.q and now - self.q[0] >= 1800.0:
                self.q.popleft()
            need = 0.0
            for span, cap in self.limits:
                recent = [t for t in self.q if now - t < span]
                if len(recent) >= cap:
                    need = max(need, span - (now - recent[len(recent) - cap]))
            if need <= 0:
                self.q.append(now)
                self._save()
                return
            self.sleep(need + 0.01)


# ---------------------------------------------------------------- client
class Client:
    def __init__(self, token, limiter=None):
        if not token:
            raise AuthError(TOKEN_HELP)
        self.token = token
        self.limiter = limiter or RateLimiter(persist=PERSIST_PATH)

    def get(self, path, retries=3):
        url = API + path
        last = None
        for attempt in range(retries + 1):
            self.limiter.wait()
            status, body, hdr = http_request("GET", url, {"Accept": "application/json", "Authorization": "Bearer " + self.token})
            if status == 401:
                raise AuthError(TOKEN_HELP)
            if status in (429, 500, 502, 503, 504):
                last = "HTTP %d" % status
                sc.time.sleep((1, 4, 10, 20)[min(attempt, 3)] * (3 if status == 429 else 1))
                continue
            try:
                doc = json.loads(body.decode("utf-8"))
            except ValueError:
                raise UpstoxError("Upstox sent something that is not JSON (HTTP %d)" % status)
            if status != 200 or doc.get("status") != "success":
                errs = doc.get("errors") or [{}]
                raise UpstoxError("%s (%s)" % (errs[0].get("message", "HTTP %d" % status), errs[0].get("errorCode", status)))
            return doc
        raise UpstoxError("Upstox kept answering %s: wait a minute and run it again" % last)


# ---------------------------------------------------------------- token and login
def load_token(base_dir, env=None):
    env = os.environ if env is None else env
    if env.get("UPSTOX_ACCESS_TOKEN"):
        return env["UPSTOX_ACCESS_TOKEN"].strip()
    p = os.path.join(base_dir, "upstox_token.json")
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as fh:
                return (json.load(fh).get("access_token") or "").strip() or None
        except (OSError, ValueError):
            return None
    return None


def save_token(base_dir, token, now_utc):
    p = os.path.join(base_dir, "upstox_token.json")
    with open(p, "w", encoding="utf-8") as fh:
        json.dump({"access_token": token, "saved_at": sc.to_ist(now_utc).strftime("%Y-%m-%d %H:%M IST")}, fh)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return p


def load_app(base_dir, env=None):
    """API key, secret and redirect URI from env vars or upstox_app.json (keep that file private)."""
    env = os.environ if env is None else env
    app = {"api_key": env.get("UPSTOX_API_KEY"), "api_secret": env.get("UPSTOX_API_SECRET"), "redirect_uri": env.get("UPSTOX_REDIRECT_URI")}
    p = os.path.join(base_dir, "upstox_app.json")
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as fh:
                doc = json.load(fh)
            for k in app:
                app[k] = app[k] or doc.get(k)
        except (OSError, ValueError):
            pass
    return app


def login_url(app):
    q = urllib.parse.urlencode({"response_type": "code", "client_id": app["api_key"], "redirect_uri": app["redirect_uri"]})
    return API + "/v2/login/authorization/dialog?" + q


def extract_code(text):
    """Accepts the whole address you were sent to (https://...?code=abc&state=..) or just the code."""
    text = (text or "").strip()
    if "code=" in text:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(text).query)
        return (qs.get("code") or [""])[0]
    return text


def exchange_code(app, code):
    body = urllib.parse.urlencode({"code": code, "client_id": app["api_key"], "client_secret": app["api_secret"],
                                   "redirect_uri": app["redirect_uri"], "grant_type": "authorization_code"}).encode()
    status, raw, _ = http_request("POST", API + "/v2/login/authorization/token",
                                  {"accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}, body)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise UpstoxError("Upstox sent something that is not JSON (HTTP %d)" % status)
    if status != 200 or not doc.get("access_token"):
        errs = doc.get("errors") or [{}]
        raise UpstoxError("login failed: %s. The code works only once: restart the login." % errs[0].get("message", "HTTP %d" % status))
    return doc["access_token"]


# ---------------------------------------------------------------- instruments (NSE cash stocks)
def _download_gz(url):
    status, raw, _ = http_request("GET", url, timeout=60)
    if status != 200:
        raise UpstoxError("could not download %s (HTTP %d)" % (url.rsplit("/", 1)[-1], status))
    return json.loads(gzip.decompress(raw).decode("utf-8"))


def parse_instruments(rows, suspended_keys=()):
    out, seen = [], set()
    for r in rows:
        if r.get("segment") != "NSE_EQ" or r.get("instrument_type") != "EQ":
            continue
        sym, key = (r.get("trading_symbol") or "").strip().upper(), r.get("instrument_key")
        if not sym or not key or key in suspended_keys or sym in seen:
            continue
        seen.add(sym)
        out.append({"symbol": sym, "key": key, "name": r.get("name") or "", "isin": r.get("isin") or ""})
    return out


def load_instruments(cache_dir, now_utc):
    """NSE EQ-series stocks tradable on Upstox. Refreshed once a day; suspended stocks are left out."""
    today = sc.to_ist(now_utc).date().isoformat()
    p = os.path.join(cache_dir, "instruments_%s.json" % today)
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    rows = _download_gz(ASSETS + "NSE.json.gz")
    try:
        susp = {r.get("instrument_key") for r in _download_gz(ASSETS + "suspended-instrument.json.gz")}
    except (UpstoxError, OSError, ValueError):
        susp = set()
    inst = parse_instruments(rows, susp)
    if not inst:
        raise UpstoxError("Upstox's NSE instrument file had no NSE_EQ / EQ stocks: its format may have changed")
    os.makedirs(cache_dir, exist_ok=True)
    for old in os.listdir(cache_dir):
        if old.startswith("instruments_") and old != os.path.basename(p):
            try:
                os.remove(os.path.join(cache_dir, old))
            except OSError:
                pass
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(inst, fh)
    return inst


# ---------------------------------------------------------------- candles
def _enc(key):
    return urllib.parse.quote(key, safe="")


def parse_candles(doc):
    """Upstox rows: [ISO time, open, high, low, close, volume, open interest]. Rows with a missing price are dropped."""
    out = []
    for r in ((doc.get("data") or {}).get("candles") or []):
        if len(r) < 6 or any(x is None for x in r[:5]):
            continue
        o, h, l, c = (float(x) for x in r[1:5])
        if min(o, h, l, c) <= 0 or h < l:
            continue
        out.append((r[0], o, h, l, c, float(r[5] or 0)))
    return out


def daily_rows(candles):
    """-> [[date, o, h, l, c, v]] oldest first, one per date."""
    by = {}
    for ts, o, h, l, c, v in candles:
        by[ts[:10]] = [ts[:10], o, h, l, c, v]
    return [by[k] for k in sorted(by)]


def fetch_daily(client, key, from_d, to_d):
    doc = client.get("/v3/historical-candle/%s/days/1/%s/%s" % (_enc(key), to_d.isoformat(), from_d.isoformat()))
    return daily_rows(parse_candles(doc))


def series_from(candles):
    """Candles -> the dict shape the intraday scanner already uses (t = epoch seconds at bar start)."""
    rows = {}
    for ts, o, h, l, c, v in candles:
        rows[int(datetime.datetime.fromisoformat(ts).timestamp())] = (o, h, l, c, v)
    t = sorted(rows)
    return {"t": t, "o": [rows[k][0] for k in t], "h": [rows[k][1] for k in t], "l": [rows[k][2] for k in t],
            "c": [rows[k][3] for k in t], "v": [rows[k][4] for k in t], "meta": {}}


def fetch_intraday_5m(client, key):
    """Today's 5-minute candles."""
    return series_from(parse_candles(client.get("/v3/historical-candle/intraday/%s/minutes/5" % _enc(key))))


def fetch_5m_days(client, key, from_d, to_d):
    """Earlier days' 5-minute candles (a month at most per call) merged with today's, if to_d is today."""
    doc = client.get("/v3/historical-candle/%s/minutes/5/%s/%s" % (_enc(key), to_d.isoformat(), from_d.isoformat()))
    cs = parse_candles(doc)
    try:
        cs += parse_candles(client.get("/v3/historical-candle/intraday/%s/minutes/5" % _enc(key)))
    except UpstoxError as e:
        if isinstance(e, AuthError):
            raise
    return series_from(cs)


def parse_quotes(doc):
    """{instrument_key: {symbol,last,open,high,low,prev_close,volume}} from a quotes response."""
    out = {}
    for k, q in ((doc.get("data") or {}).items()):
        o = q.get("ohlc") or {}
        last, net = q.get("last_price"), q.get("net_change")
        if last is None:
            continue
        out[q.get("instrument_token") or k] = {
            "symbol": (q.get("symbol") or k.split(":", 1)[-1]).upper(), "last": float(last), "open": o.get("open"),
            "high": o.get("high"), "low": o.get("low"), "prev_close": (float(last) - float(net)) if net is not None else None,
            "volume": float(q.get("volume") or 0), "avg_price": q.get("average_price")}
    return out


def fetch_quotes(client, keys, log=None):
    out = {}
    for i in range(0, len(keys), QUOTE_CHUNK):
        chunk = keys[i:i + QUOTE_CHUNK]
        doc = client.get("/v2/market-quote/quotes?instrument_key=" + ",".join(_enc(k) for k in chunk))
        out.update(parse_quotes(doc))
    return out


# ---------------------------------------------------------------- daily cache (one small gzip file per stock)
def _cpath(cache_dir, sym):
    return os.path.join(cache_dir, "daily", urllib.parse.quote(sym, safe="") + ".json.gz")


def cache_load(cache_dir, sym):
    p = _cpath(cache_dir, sym)
    if not os.path.exists(p):
        return None
    try:
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError, EOFError):
        return None


def cache_save(cache_dir, sym, doc):
    p = _cpath(cache_dir, sym)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with gzip.open(tmp, "wt", encoding="utf-8") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    os.replace(tmp, p)


def expected_session(now_utc):
    """The most recent trading day whose daily candle should be final: today after 15:45 IST, else the day before.
    Weekends are skipped; NSE holidays are not known (the cache still works: it records that it checked)."""
    t = sc.to_ist(now_utc)
    d = t.date() if t.time() >= SYNC_AFTER else t.date() - datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d


def merge_rows(old, new):
    by = {r[0]: r for r in (old or [])}
    by.update({r[0]: r for r in new})
    return [by[k] for k in sorted(by)]


def avg_traded_value(rows, n=20):
    last = rows[-n:]
    return sum(r[4] * r[5] for r in last) / len(last) if last else 0.0


def sync_daily(client, instruments, cache_dir, now_utc, years=6, max_requests=1800, active_only=False,
               min_value=0.0, log=None, include_index=True):
    """Bring the daily cache up to date. Resumable: each stock is saved as soon as it arrives, so you can stop
    and run it again. Only stocks that have not been checked for the latest session are requested."""
    exp = expected_session(now_utc)
    today = sc.to_ist(now_utc).date()
    jobs = []
    items = ([{"symbol": INDEX_NAME, "key": INDEX_KEY}] if include_index else []) + list(instruments)
    for it in items:
        c = cache_load(cache_dir, it["symbol"])
        if c and c.get("synced_for") == exp.isoformat():
            continue
        tv = avg_traded_value(c["rows"]) if c and c.get("rows") else -1.0
        if active_only and (c is None or tv < min_value):
            continue
        jobs.append((0 if it["symbol"] == INDEX_NAME else 1, -tv, it, c))
    jobs.sort(key=lambda j: (j[0], j[1]))
    summary = {"expected": exp.isoformat(), "stale": len(jobs), "requested": 0, "updated": 0, "failed": {}, "remaining": 0}
    for n, (_, _, it, c) in enumerate(jobs):
        if summary["requested"] >= max_requests:
            summary["remaining"] = len(jobs) - n
            break
        if c and c.get("rows"):
            from_d = datetime.date.fromisoformat(c["rows"][-1][0]) - datetime.timedelta(days=10)
        else:
            from_d = today - datetime.timedelta(days=int(365.25 * years))
        summary["requested"] += 1
        try:
            rows = fetch_daily(client, it["key"], from_d, today)
        except AuthError:
            raise
        except UpstoxError as e:
            summary["failed"][it["symbol"]] = str(e)
            if "invalid" in str(e).lower() or "not found" in str(e).lower():       # a bad key: do not retry all day
                cache_save(cache_dir, it["symbol"], {"key": it["key"], "rows": (c or {}).get("rows", []), "synced_for": exp.isoformat(), "error": str(e)})
            continue
        merged = merge_rows((c or {}).get("rows"), rows)
        cache_save(cache_dir, it["symbol"], {"key": it["key"], "rows": merged, "synced_for": exp.isoformat()})
        summary["updated"] += 1
        if log and summary["requested"] % 100 == 0:
            log("  %d of %d requested" % (summary["requested"], min(len(jobs), max_requests)))
    return summary


def bars_from_rows(rows, now_utc):
    """Cache rows -> bar dicts for swing.py. A bar dated today is dropped until 15:30 IST (it is still forming)."""
    t = sc.to_ist(now_utc)
    out = []
    for d, o, h, l, c, v in rows:
        dd = datetime.date.fromisoformat(d)
        if dd > t.date() or (dd == t.date() and t.time() < sc.CLOSE):
            continue
        if min(o, h, l, c) <= 0 or h < l or h < max(o, c) - 1e-9 or l > min(o, c) + 1e-9:
            continue
        out.append({"d": dd, "o": o, "h": h, "l": l, "c": c, "v": v})
    return out


def load_cached_bars(cache_dir, symbols, now_utc, min_bars=1):
    """{symbol: bars} for every cached stock with at least min_bars usable bars, plus the Nifty bars (or None)."""
    out = {}
    for s in symbols:
        c = cache_load(cache_dir, s)
        if c and c.get("rows"):
            b = bars_from_rows(c["rows"], now_utc)
            if len(b) >= min_bars:
                out[s] = b
    ci = cache_load(cache_dir, INDEX_NAME)
    idx = bars_from_rows(ci["rows"], now_utc) if ci and ci.get("rows") else None
    return out, (idx if idx and len(idx) >= 200 else None)


# ---------------------------------------------------------------- intraday shortlist from quotes
def shortlist_from_quotes(quotes, key_to_sym, avg_value, f, n):
    """Cheap filter on live quotes (one call per ~120 stocks) so 5-minute candles are fetched for ~n stocks, not 2,400.
    Keeps stocks that are up on the day and trading in the upper part of today's range; ranks by money traded."""
    ranked = []
    for key, q in quotes.items():
        sym = key_to_sym.get(key)
        o, h, l, last = q.get("open"), q.get("high"), q.get("low"), q["last"]
        if not sym or not (o and h and l) or h <= l:
            continue
        if last < f["min_price"] or last > f["max_price"]:
            continue
        value = last * q["volume"]
        if value < f["min_value"] / 3.0:
            continue
        if last < o or (last - l) / (h - l) < 0.6:
            continue
        pc = q.get("prev_close")
        move = abs(last / pc - 1) if pc else 0.0
        ranked.append((value * (1 + 10 * move), sym))
    ranked.sort(reverse=True)
    return [s for _, s in ranked[:n]]
