"""5-minute candle cache: earlier sessions are stored once; each run only asks Upstox for today's candles."""
import datetime
import json
import os
import urllib.parse
from typing import Dict, List

from .. import engine_bridge as eb

up = eb.up
IST = datetime.timedelta(hours=5, minutes=30)
KEEP_DAYS = 12


def _path(sym):
    return os.path.join(eb.cache_dir(), "m5", urllib.parse.quote(sym, safe="") + ".json")


def _load(sym):
    try:
        with open(_path(sym), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"checked": "", "days": {}}


def _save(sym, doc):
    p = _path(sym)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    os.replace(p + ".tmp", p)


def _split_by_day(series: Dict) -> Dict[str, List]:
    days: Dict[str, List] = {}
    for i, t in enumerate(series["t"]):
        d = (datetime.datetime.fromtimestamp(t, datetime.timezone.utc).replace(tzinfo=None) + IST).date().isoformat()
        days.setdefault(d, []).append([t, series["o"][i], series["h"][i], series["l"][i], series["c"][i], series["v"][i]])
    return days


def _series(rows: List[List]) -> Dict:
    rows = sorted(rows)
    return {"t": [r[0] for r in rows], "o": [r[1] for r in rows], "h": [r[2] for r in rows], "l": [r[3] for r in rows],
            "c": [r[4] for r in rows], "v": [r[5] for r in rows], "meta": {}}


def load(client, key: str, sym: str, today: datetime.date, history_days: int = 10, include_today: bool = True) -> Dict:
    """Series of the last sessions plus today's candles so far. History is requested at most once per stock per day."""
    doc = _load(sym)
    have = [d for d in doc["days"] if d < today.isoformat()]
    if doc.get("checked") != today.isoformat() or len(have) < 3:
        from_d = today - datetime.timedelta(days=history_days + 6)
        cand = up.parse_candles(client.get("/v3/historical-candle/%s/minutes/5/%s/%s" % (up._enc(key), (today - datetime.timedelta(days=1)).isoformat(), from_d.isoformat())))
        got = _split_by_day(up.series_from(cand))
        for d, rows in got.items():
            if d < today.isoformat():
                doc["days"][d] = rows
        for d in sorted(doc["days"])[:-KEEP_DAYS]:
            del doc["days"][d]
        doc["checked"] = today.isoformat()
        _save(sym, doc)
    rows = [r for d in sorted(doc["days"]) if d < today.isoformat() for r in doc["days"][d]]
    if include_today:
        s = up.fetch_intraday_5m(client, key)
        for d, rs in _split_by_day(s).items():
            if d == today.isoformat():
                rows += rs
    return _series(rows)


def load_history(client, key: str, today: datetime.date, days: int) -> Dict:
    """For back-tests: up to ~a month of 5-minute candles in one call (Upstox's limit per request), no caching."""
    cand = up.parse_candles(client.get("/v3/historical-candle/%s/minutes/5/%s/%s" % (up._enc(key), today.isoformat(), (today - datetime.timedelta(days=days)).isoformat())))
    s = up.series_from(cand)
    try:
        s2 = up.fetch_intraday_5m(client, key)
        merged = {t: i for i, t in enumerate(s["t"])}
        rows = [[s["t"][i], s["o"][i], s["h"][i], s["l"][i], s["c"][i], s["v"][i]] for i in range(len(s["t"]))]
        rows += [[s2["t"][i], s2["o"][i], s2["h"][i], s2["l"][i], s2["c"][i], s2["v"][i]] for i in range(len(s2["t"])) if s2["t"][i] not in merged]
        return _series(rows)
    except up.AuthError:
        raise
    except up.UpstoxError:
        return s
