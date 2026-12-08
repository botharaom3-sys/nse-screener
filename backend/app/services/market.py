"""Market status, index direction, breadth and data-freshness helpers."""
import datetime
from typing import Dict, List, Optional

from .. import engine_bridge as eb
from ..db import KV, session
from .. import ta

sc, up = eb.sc, eb.up
BANKNIFTY_KEY, BANKNIFTY_NAME = "NSE_INDEX|Nifty Bank", "_BANKNIFTY"
IST = datetime.timedelta(hours=5, minutes=30)


def ist(now_utc) -> datetime.datetime:
    return now_utc + IST


def get_holidays() -> List[str]:
    with session() as s:
        row = s.get(KV, "holidays")
        return list((row.value or {}).get("dates", [])) if row else []


def set_holidays(dates: List[str]):
    clean = sorted({datetime.date.fromisoformat(d).isoformat() for d in dates})
    with session() as s:
        row = s.get(KV, "holidays")
        if row:
            row.value = {"dates": clean}
        else:
            s.add(KV(key="holidays", value={"dates": clean}))
        s.commit()
    return clean


def market_status(now_utc) -> Dict:
    """NSE equity session by the clock (09:15-15:30 IST, Mon-Fri) minus the holidays you list in Settings.
    The exchange's holiday calendar is not built in, so a holiday you did not enter shows as OPEN until data stops arriving."""
    t = ist(now_utc)
    day = t.date().isoformat()
    if t.weekday() >= 5:
        return {"state": "CLOSED", "reason": "weekend", "ist": t.isoformat(timespec="minutes")}
    if day in get_holidays():
        return {"state": "CLOSED", "reason": "market holiday (from your holiday list)", "ist": t.isoformat(timespec="minutes")}
    now_t = t.time()
    if datetime.time(9, 0) <= now_t < datetime.time(9, 15):
        return {"state": "PRE-OPEN", "reason": "pre-open session", "ist": t.isoformat(timespec="minutes")}
    if datetime.time(9, 15) <= now_t < datetime.time(15, 30):
        return {"state": "OPEN", "reason": "regular session", "ist": t.isoformat(timespec="minutes")}
    return {"state": "CLOSED", "reason": "before the open" if now_t < datetime.time(9, 0) else "after the 15:30 close", "ist": t.isoformat(timespec="minutes")}


def _trend_from_rows(rows) -> Optional[Dict]:
    c = [r[4] for r in rows]
    if len(c) < 60:
        return None
    s20, s50 = ta.sma(c, 20)[-1], ta.sma(c, 50)[-1]
    s200 = ta.sma(c, 200)[-1] if len(c) >= 200 else None
    last = c[-1]
    if s200 and last > s200 and s50 > s200 and last > s20:
        label = "UP"
    elif (s200 and last < s200) or last < s50:
        label = "DOWN"
    else:
        label = "MIXED"
    return {"label": label, "above_sma20": last > s20, "above_sma50": last > s50, "above_sma200": (last > s200) if s200 else None}


def _direction(chg_pct: float, last: float, o, h, l) -> str:
    pos = (last - l) / (h - l) if (h and l and h > l) else 0.5
    if chg_pct >= 0.3 and pos >= 0.5:
        return "BULLISH"
    if chg_pct <= -0.3 and pos <= 0.5:
        return "BEARISH"
    return "SIDEWAYS"


def indices(client, now_utc, quotes=None) -> Dict:
    """Nifty 50 and Bank Nifty: live change, intraday direction, and the daily trend from the cached history."""
    keys = [up.INDEX_KEY, BANKNIFTY_KEY]
    q = quotes or up.fetch_quotes(client, keys)
    out = {}
    for name, key, cache_name in (("NIFTY 50", up.INDEX_KEY, up.INDEX_NAME), ("BANK NIFTY", BANKNIFTY_KEY, BANKNIFTY_NAME)):
        row = q.get(key)
        if not row:
            out[name] = None
            continue
        pc = row.get("prev_close")
        chg = (row["last"] / pc - 1) * 100 if pc else 0.0
        cache = up.cache_load(eb.cache_dir(), cache_name)
        out[name] = {"last": round(row["last"], 2), "change_pct": round(chg, 2), "open": row.get("open"), "high": row.get("high"), "low": row.get("low"),
                     "prev_close": pc, "direction": _direction(chg, row["last"], row.get("open"), row.get("high"), row.get("low")),
                     "trend": _trend_from_rows(cache["rows"]) if cache and cache.get("rows") else None}
    return out


def sync_bank_nifty(client, now_utc):
    """Bank Nifty's daily history is tiny; keep it cached next to Nifty's (the engine caches Nifty on its own)."""
    exp = up.expected_session(now_utc)
    c = up.cache_load(eb.cache_dir(), BANKNIFTY_NAME)
    if c and c.get("synced_for") == exp.isoformat():
        return
    today = ist(now_utc).date()
    from_d = datetime.date.fromisoformat(c["rows"][-1][0]) - datetime.timedelta(days=10) if c and c.get("rows") else today - datetime.timedelta(days=900)
    rows = up.fetch_daily(client, BANKNIFTY_KEY, from_d, today)
    up.cache_save(eb.cache_dir(), BANKNIFTY_NAME, {"key": BANKNIFTY_KEY, "rows": up.merge_rows((c or {}).get("rows"), rows), "synced_for": exp.isoformat()})


def breadth(quotes: Dict, key_to_sym: Dict, f: Dict) -> Dict:
    """Bullish = up on the day AND above its own VWAP (Upstox's average price); bearish = the mirror image. Liquid stocks only."""
    bull = bear = neutral = adv = dec = 0
    for key, row in quotes.items():
        if key not in key_to_sym:
            continue
        last, pc = row["last"], row.get("prev_close")
        if not pc or last < f["min_price"] or last > f["max_price"] or last * row["volume"] < f["min_value"] / 3.0:
            continue
        up_day = last > pc
        adv += up_day
        dec += last < pc
        vw = row.get("avg_price")
        if vw and up_day and last > vw:
            bull += 1
        elif vw and last < pc and last < vw:
            bear += 1
        else:
            neutral += 1
    return {"bullish": bull, "bearish": bear, "neutral": neutral, "advancing": adv, "declining": dec, "universe": bull + bear + neutral}
