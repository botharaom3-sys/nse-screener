"""Live market data from Upstox, using the free read-only Analytics Token (valid 1 year, cannot place orders).

What it does, and nothing more:
  * load_instruments()   NSE stock symbol -> Upstox instrument key (public file, no token)
  * fetch_ltp()          last price, volume today and previous close for up to 500 stocks per call (Market Quote V3)
  * fetch_candles_today() today's 5-minute candles for one stock (Intraday Candle V3)
  * merge_today()        today's live candles laid over the delayed Yahoo history, in the engine's own series format

The token is read from the environment (UPSTOX_ANALYTICS_TOKEN, a GitHub Secret). It is sent only as a request header and is never written
to a log, a file or an error message. Every failure raises UpstoxError with a plain-English reason, so the caller can fall back to delayed data.
"""
import datetime
import gzip
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Dict, List, Optional

API = "https://api.upstox.com"
INSTRUMENT_URLS = ("https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz",
                   "https://assets.upstox.com/market-quote/instruments/exchange/complete.json.gz")
IST = datetime.timedelta(hours=5, minutes=30)
UA = "nse-screener/1.0 (+read-only market data)"
CHUNK = 500                 # the documented maximum of instrument keys per quote request


class UpstoxError(Exception):
    pass


class UpstoxAuthError(UpstoxError):
    pass


def token() -> str:
    return (os.environ.get("UPSTOX_ANALYTICS_TOKEN") or "").strip()


def _open(url: str, tok: Optional[str], timeout: int) -> bytes:
    headers = {"Accept": "application/json", "User-Agent": UA}
    if tok:
        headers["Authorization"] = "Bearer " + tok
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
        return r.read()


def http_get(url: str, tok: Optional[str] = None, timeout: int = 25, retries: int = 3) -> bytes:
    """GET with a short retry for rate limits and hiccups. Raises UpstoxAuthError for a rejected token, UpstoxError otherwise."""
    last = "no response"
    for attempt in range(retries):
        try:
            return _open(url, tok, timeout)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise UpstoxAuthError("Upstox rejected the token (HTTP %d). It has expired or was revoked: create a new Analytics Token and update the GitHub Secret." % e.code)
            if e.code == 429 or e.code >= 500:
                last = "HTTP %d" % e.code
                time.sleep(1.5 * (attempt + 1))
                continue
            raise UpstoxError("Upstox returned HTTP %d" % e.code)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = type(e).__name__
            time.sleep(1.0 * (attempt + 1))
    raise UpstoxError("Upstox did not answer (%s)" % last)


def get_json(url: str, tok: Optional[str] = None) -> Dict:
    raw = http_get(url, tok)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise UpstoxError("Upstox returned something that is not JSON")
    if isinstance(doc, dict) and doc.get("status") == "error":
        errs = doc.get("errors") or []
        code = (errs[0].get("errorCode") or errs[0].get("error_code")) if errs and isinstance(errs[0], dict) else ""
        if code in ("UDAPI100050", "UDAPI100010") or "token" in json.dumps(errs).lower():
            raise UpstoxAuthError("Upstox rejected the token (%s). Create a new Analytics Token and update the GitHub Secret." % (code or "token error"))
        raise UpstoxError("Upstox error %s" % (code or "unknown"))
    return doc


# ---------------------------------------------------------------- instruments
_INSTR_CACHE: Dict[str, str] = {}


def parse_instruments(rows: List[Dict]) -> Dict[str, str]:
    """Plain NSE equities only (segment NSE_EQ, instrument type EQ). Symbol -> instrument key."""
    out = {}
    for r in rows:
        if not isinstance(r, dict) or r.get("segment") != "NSE_EQ" or r.get("instrument_type") != "EQ":
            continue
        sym, key = (r.get("trading_symbol") or "").strip().upper(), r.get("instrument_key") or ""
        if sym and key.startswith("NSE_EQ|") and sym not in out:
            out[sym] = key
    return out


def load_instruments(fetch: Callable[[str], bytes] = None) -> Dict[str, str]:
    if _INSTR_CACHE and fetch is None:
        return dict(_INSTR_CACHE)
    fetch = fetch or (lambda u: http_get(u, None, timeout=60))
    errs = []
    for url in INSTRUMENT_URLS:
        try:
            rows = json.loads(gzip.decompress(fetch(url)).decode("utf-8"))
            m = parse_instruments(rows)
            if len(m) > 500:                                   # a real NSE file has about 2,000+ plain equities
                _INSTR_CACHE.clear()
                _INSTR_CACHE.update(m)
                return m
            errs.append("%s had only %d equities" % (url.rsplit("/", 1)[-1], len(m)))
        except UpstoxError as e:
            errs.append(str(e))
        except Exception as e:
            errs.append("%s: %s" % (url.rsplit("/", 1)[-1], type(e).__name__))
    raise UpstoxError("could not read Upstox's instrument list (%s)" % "; ".join(errs))


# ---------------------------------------------------------------- live quotes (up to 500 per call)
def parse_ltp(data: Dict, key_to_sym: Dict[str, str]) -> Dict[str, Dict]:
    """Market Quote V3 'ltp' data -> {symbol: {last, volume, cp}}. Rows are matched by instrument key, falling back to the 'NSE_EQ:SYMBOL' row name."""
    out = {}
    for name, v in (data or {}).items():
        if not isinstance(v, dict):
            continue
        sym = key_to_sym.get(v.get("instrument_token") or v.get("instrument_key") or "")
        if not sym and isinstance(name, str) and name.split(":", 1)[0] in ("NSE_EQ", "NSE_INDEX") and ":" in name:
            sym = name.split(":", 1)[1].strip().upper()
        last = v.get("last_price")
        if not sym or not isinstance(last, (int, float)) or last <= 0:
            continue
        vol, cp = v.get("volume"), v.get("cp")
        out[sym] = {"last": float(last), "volume": float(vol) if isinstance(vol, (int, float)) and vol >= 0 else None,
                    "cp": float(cp) if isinstance(cp, (int, float)) and cp > 0 else None}
    return out


def fetch_ltp(sym_to_key: Dict[str, str], tok: str, get: Callable = None, pause: float = 0.12, log: Callable[[str], None] = lambda m: None) -> Dict[str, Dict]:
    get = get or get_json
    key_to_sym = {k: s for s, k in sym_to_key.items()}
    keys = sorted(key_to_sym)
    out, bad = {}, 0
    for i in range(0, len(keys), CHUNK):
        chunk = keys[i:i + CHUNK]
        url = API + "/v3/market-quote/ltp?" + urllib.parse.urlencode({"instrument_key": ",".join(chunk)}, safe=",")
        try:
            doc = get(url, tok)
        except UpstoxAuthError:
            raise
        except UpstoxError as e:
            bad += 1
            log("  upstox quotes: batch %d failed: %s" % (i // CHUNK + 1, e))
            continue
        out.update(parse_ltp(doc.get("data") or {}, key_to_sym))
        time.sleep(pause)
    if not out:
        raise UpstoxError("Upstox returned no quotes (%d of %d requests failed)" % (bad, max(1, -(-len(keys) // CHUNK))))
    return out


# ---------------------------------------------------------------- 5-minute candles
def _epoch(ts) -> Optional[float]:
    if isinstance(ts, (int, float)):
        return ts / 1000.0 if ts > 1e11 else float(ts)
    if isinstance(ts, str):
        try:
            d = datetime.datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if d.tzinfo is None:
            d = d.replace(tzinfo=datetime.timezone(IST))        # Upstox sends IST; a bare timestamp is read as IST
        return d.timestamp()
    return None


def parse_candles(doc: Dict) -> Dict:
    """Upstox candles ([timestamp, open, high, low, close, volume, oi], newest first) -> the engine's series dict, oldest first."""
    rows = ((doc or {}).get("data") or {}).get("candles") or []
    pts = []
    for r in rows:
        if not isinstance(r, (list, tuple)) or len(r) < 6:
            continue
        t = _epoch(r[0])
        try:
            o, h, l, c, v = (float(x) if x is not None else None for x in r[1:6])
        except (TypeError, ValueError):
            continue
        if t is None or None in (o, h, l, c) or min(o, h, l, c) <= 0 or h < l:
            continue
        pts.append((t, o, h, l, c, v or 0.0))
    pts.sort()
    return {"t": [p[0] for p in pts], "o": [p[1] for p in pts], "h": [p[2] for p in pts], "l": [p[3] for p in pts], "c": [p[4] for p in pts], "v": [p[5] for p in pts]}


def fetch_candles_today(key: str, tok: str, get: Callable = None) -> Dict:
    get = get or get_json
    url = API + "/v3/historical-candle/intraday/" + urllib.parse.quote(key, safe="") + "/minutes/5"
    ser = parse_candles(get(url, tok))
    if not ser["t"]:
        raise UpstoxError("no candles for today")
    return ser


def merge_today(yahoo: Dict, live: Dict, now_utc: datetime.datetime) -> Dict:
    """Earlier days come from Yahoo (not delayed, because they are history); today's candles come from Upstox. Meta (previous close) is kept."""
    t = now_utc + IST
    day_start_ist = datetime.datetime(t.year, t.month, t.day)
    start_epoch = (day_start_ist - IST).replace(tzinfo=datetime.timezone.utc).timestamp()
    keep = [i for i, ts in enumerate(yahoo.get("t") or []) if ts is not None and ts < start_epoch]
    out = {k: [(yahoo.get(k) or [])[i] if i < len(yahoo.get(k) or []) else None for i in keep] for k in ("t", "o", "h", "l", "c", "v")}
    for k in ("t", "o", "h", "l", "c", "v"):
        out[k] = out[k] + [x for ts, x in zip(live["t"], live[k]) if ts >= start_epoch]
    out["meta"] = yahoo.get("meta") or {}
    return out


def freshness_minutes(series: Dict, now_utc: datetime.datetime) -> Optional[float]:
    """Minutes since the end of the newest 5-minute candle (None if there is none)."""
    if not series or not series.get("t"):
        return None
    return (now_utc.replace(tzinfo=datetime.timezone.utc).timestamp() - (max(series["t"]) + 300)) / 60.0
