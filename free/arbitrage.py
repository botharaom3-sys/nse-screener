"""STUDY ONLY: cash-futures arbitrage scanner (buy shares at the ask, sell the same stock's future at the bid). Places no orders."""
import datetime
import gzip
import json
import os
import urllib.request

import strategy_journal
import upstox_data as upx

MASTER = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
IST = datetime.timedelta(hours=5, minutes=30)
MARGIN, BUFFER, MIN_DAYS = 0.20, 0.10, 6      # assumed futures margin and spare money for a rise; skip contracts near delivery


def contracts(today):
    """{symbol: (expiry, future key, lot)}: the nearest monthly future with more than MIN_DAYS left."""
    with urllib.request.urlopen(MASTER, timeout=60) as r:
        rows = json.loads(gzip.decompress(r.read()))
    out = {}
    for x in rows:
        if x.get("segment") != "NSE_FO" or x.get("instrument_type") != "FUT" or not str(x.get("underlying_key", "")).startswith("NSE_EQ"):
            continue
        exp = (datetime.datetime(1970, 1, 1) + datetime.timedelta(milliseconds=x["expiry"]) + IST).date()
        sym = x.get("underlying_symbol") or x.get("asset_symbol")
        if (exp - today).days > MIN_DAYS and (sym not in out or exp < out[sym][0]):
            out[sym] = (exp, x["instrument_key"], int(x["lot_size"]))
    return out


def quotes(keys, tok):
    out = {}
    for i in range(0, len(keys), 200):
        url = upx.API + "/v2/market-quote/quotes?" + upx.urllib.parse.urlencode({"instrument_key": ",".join(keys[i:i + 200])})
        for q in (upx.get_json(url, tok).get("data") or {}).values():
            out[q.get("instrument_token")] = q
    return out


def best(q, side):
    level = ((q or {}).get("depth") or {}).get(side) or [{}]
    return float(level[0].get("price") or 0), int(level[0].get("quantity") or 0)


def evaluate(sym, ask, bid, lot, days):
    """Held to expiry. Costs: delivery STT both sides, futures sell STT 0.05%, stamp, fees, 4 orders with GST, DP, small slippage."""
    buy, sell = ask * lot, bid * lot
    costs = buy * 0.001 + sell * 0.001 + sell * 0.0005 + buy * 0.00017 + (buy + 2 * sell) * 0.00004 + 80 * 1.18 + 20 + (buy + sell) * 0.0005
    net = sell - buy - costs
    capital = buy + sell * (MARGIN + BUFFER)
    return {"symbol": sym, "ask": ask, "bid": bid, "lot": lot, "days": days, "gap": round((bid / ask - 1) * 100, 2),
            "costs": round(costs), "net": round(net), "capital": round(capital), "yearly": round(net / capital * 365 / days * 100, 2)}


def scan(cons, cash_keys, q, today):
    rows, thin = [], 0
    for sym, (exp, fkey, lot) in cons.items():
        ask, ask_qty = best(q.get(cash_keys.get(sym)), "sell")
        bid, bid_qty = best(q.get(fkey), "buy")
        if ask <= 0 or bid <= 0:
            continue
        if ask_qty < lot or bid_qty < lot:                    # a full lot cannot be filled at the best price
            thin += 1
            continue
        if not -0.05 < bid / ask - 1 < 0.05:                  # a huge gap means a dividend, split or bad quote
            continue
        rows.append(dict(evaluate(sym, ask, bid, lot, (exp - today).days), expiry=exp.isoformat()))
    return sorted(rows, key=lambda r: -r["yearly"]), thin


def update(data_dir, now, keys, holidays=()):
    if not strategy_journal.market_open(now, holidays):
        return "arbitrage: market closed"
    tok, today = upx.token(), (now + IST).date()
    cons = {s: c for s, c in contracts(today).items() if s in keys}
    q = quotes([keys[s] for s in cons] + [c[1] for c in cons.values()], tok)
    rows, thin = scan(cons, keys, q, today)
    with open(os.path.join(data_dir, "arbitrage.json"), "w", encoding="utf-8") as f:
        json.dump({"as_of": (now + IST).strftime("%Y-%m-%dT%H:%M"), "checked": len(cons), "thin": thin, "rows": rows[:15]}, f)
    return "arbitrage: %d of %d with a full lot quoted" % (len(rows), len(cons))
