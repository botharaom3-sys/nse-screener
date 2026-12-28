"""PAPER Nifty futures hedge: SELL when the month-end signal is CASH, BUY BACK when it is HOLD. Places no orders."""
import datetime
import gzip
import json
import os
import urllib.request

import strategy_journal
import upstox_data as upx

MASTER = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
IST = datetime.timedelta(hours=5, minutes=30)


def futures():
    """[(expiry, instrument key, symbol, lot)] for Nifty, nearest first."""
    with urllib.request.urlopen(MASTER, timeout=60) as r:
        rows = json.loads(gzip.decompress(r.read()))
    out = [(datetime.datetime.fromtimestamp(x["expiry"] / 1000, datetime.timezone.utc).replace(tzinfo=None) + IST, x["instrument_key"],
            x.get("trading_symbol", "NIFTY FUT"), int(x["lot_size"])) for x in rows
           if x.get("segment") == "NSE_FO" and x.get("instrument_type") == "FUT" and x.get("underlying_key") == "NSE_INDEX|Nifty 50"]
    return sorted((e.date(), k, s, lot) for e, k, s, lot in out)


def price(key, tok):
    data = upx.get_json(upx.API + "/v2/market-quote/ltp?" + upx.urllib.parse.urlencode({"instrument_key": key}), tok).get("data") or {}
    value = float(next(iter(data.values()))["last_price"]) if data else 0.0
    if value <= 0:
        raise ValueError("no futures price")
    return value


def step(state, signal, now, contracts, get_price):
    """One scan inside market hours. Changes state and returns the current quote."""
    today = (now + IST).date()
    near = next(c for c in contracts if (c[0] - today).days > 2)         # never start or stay in a contract about to expire
    stamp = (now + IST).strftime("%Y-%m-%d %H:%M")
    trade = state.get("open")

    def close(why):
        p = get_price(trade["key"])
        cost = (trade["sell"] + p) * trade["lot"] * 0.00035 + 50       # estimate of tax, fees and brokerage
        state["closed"].append(dict(trade, buy=p, closed=stamp, why=why, pnl=round((trade["sell"] - p) * trade["lot"] - cost)))
        state["open"] = None

    if trade and signal == "HOLD":
        close("HOLD signal")
    elif trade and (datetime.date.fromisoformat(trade["expiry"]) - today).days <= 2:
        close("rolled to next month")
    quote = {"symbol": near[2], "lot": near[3], "price": get_price(near[1]), "time": stamp}
    if signal == "CASH" and not state.get("open"):
        state["open"] = {"key": near[1], "symbol": near[2], "lot": near[3], "expiry": near[0].isoformat(), "sell": quote["price"], "opened": stamp}
    if state.get("open"):
        state["open"]["now"] = get_price(state["open"]["key"])
    return quote


def update(data_dir, now, holidays=()):
    path = os.path.join(data_dir, "hedgecall.json")
    state = {"open": None, "closed": []}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            state = json.load(f)                        # a damaged record raises here and is never overwritten
    with open(os.path.join(data_dir, "trend.json"), encoding="utf-8") as f:
        trend = json.load(f)
    state["signal"], state["trend"] = trend.get("signal"), trend
    if state["signal"] in ("HOLD", "CASH") and strategy_journal.market_open(now, holidays):
        tok = upx.token()
        state["quote"] = step(state, state["signal"], now, futures(), lambda k: price(k, tok))
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(path + ".tmp", path)
    return "hedge call: %s, %s" % (state["signal"], "SOLD" if state.get("open") else "no hedge")
