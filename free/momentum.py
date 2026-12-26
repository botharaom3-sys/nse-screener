"""PAPER list: monthly top 5 momentum F&O stocks, CASH when Nifty's month-end close is under its 200-day average. Places no orders."""
import csv
import datetime
import json
import math
import os
import time

import upstox_data as upx

HERE = os.path.dirname(os.path.abspath(__file__))
NIFTY = "NSE_INDEX|Nifty 50"


def daily(key, today, tok, pause):
    url = "%s/v3/historical-candle/%s/days/1/%s/%s" % (upx.API, upx.urllib.parse.quote(key, safe=""), today.isoformat(),
                                                      (today - datetime.timedelta(days=1500)).isoformat())
    time.sleep(pause)
    return {datetime.date.fromisoformat(c[0][:10]): float(c[4]) for c in (upx.get_json(url, tok).get("data") or {}).get("candles") or []}


def month_ends(days, today):
    nxt = days[1:] + [today]
    return [i for i, d in enumerate(days) if (d.year, d.month) != (nxt[i].year, nxt[i].month)]


def score(series, i):
    if i < 252:
        return None
    w = series[i - 252:i + 1]
    if None in w:
        return None
    r = [b / a - 1 for a, b in zip(w, w[1:])]
    if max(map(abs, r)) > 0.35:                      # probably an unadjusted split
        return None
    mean = sum(r) / len(r)
    vol = math.sqrt(sum((x - mean) ** 2 for x in r) / len(r) * 252)
    return ((w[-1] / w[-127] - 1) + (w[-1] / w[0] - 1)) / 2 / vol if vol > 0 else None


def picks_at(prices, days, ends):
    """Replays the rule over the last 24 month-ends, so the answer does not depend on any saved file."""
    held = []
    for i in [e for e in ends if e >= 252][-24:]:
        found = [(score(p, i), s) for s, p in prices.items()]
        ranked = [s for v, s in sorted([x for x in found if x[0] is not None and x[0] > 0], reverse=True)]
        held = [s for s in held if s in ranked[:10]]
        held += [s for s in ranked if s not in held][:5 - len(held)]
    return held


def update(data_dir, today, keys, pause=0.5):
    path = os.path.join(data_dir, "momentum.json")
    doc = {"periods": []}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)                       # a damaged record raises here and is never overwritten
    if doc.get("updated") == today.isoformat():
        return "momentum list: already current today"
    tok = upx.token()
    nifty = daily(NIFTY, today, tok, pause)
    days = sorted(nifty)
    if len(days) < 500 or (today - days[-1]).days > 5:
        return "momentum list: Nifty history missing or old"
    ends = month_ends(days, today)
    end = ends[-1]
    month_end = days[end].isoformat()
    periods = doc["periods"]
    if not periods or periods[-1]["month_end"] != month_end:
        cash = nifty[days[end]] <= sum(nifty[d] for d in days[end - 199:end + 1]) / 200.0
        symbols = []
        if not cash:
            with open(os.path.join(HERE, "fno_backup.csv"), encoding="utf-8") as f:
                symbols = [r["symbol"] for r in csv.DictReader(f) if r["symbol"] in keys]
        prices = {}
        for s in symbols:
            try:
                h = daily(keys[s], today, tok, pause)
                prices[s] = [h.get(d) for d in days]
            except upx.UpstoxAuthError:
                raise
            except upx.UpstoxError:
                pass
        if not cash and len(prices) < 0.95 * len(symbols):
            return "momentum list: too many price downloads failed, will retry"
        # the first list starts from the latest close (never backdated); later ones from the first close after the month end
        start = days[-1] if not periods else (days[end + 1] if end + 1 < len(days) else None)
        if start is None:
            return "momentum list: waiting for the first close after the month end"
        picks = picks_at(prices, days, ends) if not cash else []
        if periods:
            close_period(periods[-1], start, keys, today, tok, pause, nifty)
        periods.append({"month_end": month_end, "start": start.isoformat(), "signal": "CASH" if cash else "HOLD",
                        "stocks": [{"symbol": s, "entry": prices[s][days.index(start)], "last": prices[s][days.index(start)]} for s in picks],
                        "nifty_entry": nifty[start], "nifty_last": nifty[start], "as_of": start.isoformat()})
    close_period(periods[-1], days[-1], keys, today, tok, pause, nifty)
    doc["updated"] = today.isoformat()
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(doc, f)
    os.replace(path + ".tmp", path)
    return "momentum list: " + (", ".join(x["symbol"] for x in periods[-1]["stocks"]) or periods[-1]["signal"])


def close_period(p, day, keys, today, tok, pause, nifty):
    for x in p["stocks"]:
        h = daily(keys[x["symbol"]], today, tok, pause)
        if h.get(day):
            x["last"] = h[day]
    p["nifty_last"], p["as_of"] = nifty[day], day.isoformat()
