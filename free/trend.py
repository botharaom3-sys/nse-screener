"""Paper-only HOLD or CASH signal: Nifty 50 month-end close against its 200-day average. Says nothing about which stock to buy."""
import datetime
import json
import os

import upstox_data as upx


def decide(closes, today):
    """closes: {date: close}. Uses the last finished month-end only."""
    days = sorted(closes)
    if len(days) < 200 or (today - days[-1]).days > 5:
        return {"signal": "NO SIGNAL", "reason": "Nifty history is missing or old"}
    for i in range(len(days) - 1, 198, -1):
        following = days[i + 1] if i + 1 < len(days) else today
        if (following.year, following.month) != (days[i].year, days[i].month):
            average = sum(closes[d] for d in days[i - 199:i + 1]) / 200.0
            return {"signal": "HOLD" if closes[days[i]] > average else "CASH", "date": days[i].isoformat(),
                    "close": round(closes[days[i]]), "average": round(average)}
    return {"signal": "NO SIGNAL", "reason": "no finished month to judge"}


def update(data_dir, today):
    url = "%s/v3/historical-candle/%s/days/1/%s/%s" % (upx.API, upx.urllib.parse.quote("NSE_INDEX|Nifty 50", safe=""),
                                                      today.isoformat(), (today - datetime.timedelta(days=600)).isoformat())
    rows = (upx.get_json(url, upx.token()).get("data") or {}).get("candles") or []
    doc = decide({datetime.date.fromisoformat(c[0][:10]): float(c[4]) for c in rows}, today)
    with open(os.path.join(data_dir, "trend.json"), "w", encoding="utf-8") as f:
        json.dump(doc, f)
    return "trend signal: " + doc["signal"]
