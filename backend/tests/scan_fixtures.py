"""Synthetic market for scan tests: six stocks with 5-minute candles for yesterday and today (a pullback that holds, an extended runner, a locked stock, a broken one, an illiquid one, a quiet one)."""
import datetime
import runners  # noqa
from app import intraday_plus as ip  # noqa

IST = datetime.timedelta(hours=5, minutes=30)
NOW = datetime.datetime(2026, 12, 9, 6, 30)          # 12:00 IST (utc)
def day_series(day, path, vol=100000):
    """path = list of (o,h,l,c) per 5m bar from 09:15."""
    t, o, h, l, c, v = [], [], [], [], [], []
    start = datetime.datetime.combine(day, datetime.time(9, 15))
    for i, (a, b, d, e) in enumerate(path):
        ts = (start + datetime.timedelta(minutes=5 * i) - IST).replace(tzinfo=datetime.timezone.utc).timestamp()
        t.append(ts); o.append(a); h.append(b); l.append(d); c.append(e); v.append(vol if not callable(vol) else vol(i))
    return t, o, h, l, c, v
def merge(*parts):
    out = [[] for _ in range(6)]
    for p in parts:
        for k in range(6): out[k] += p[k]
    return {"t": out[0], "o": out[1], "h": out[2], "l": out[3], "c": out[4], "v": out[5]}
prev = datetime.date(2026, 12, 8); today = datetime.date(2026, 12, 9)
prevday = day_series(prev, [(100, 101, 99, 100)] * 75, vol=50000)

def bars(prices, spread=0.3):
    return [(p, p + spread, p - spread, p) for p in prices]

cases = {}
# pullback and hold: gap to 108, run to 113.5 (13.5%), pull to 111, hold, small higher low
p = [108 + i*0.6 for i in range(10)] + [113.5, 113, 112.4, 111.8, 111.5, 111.6, 111.8, 112.0, 112.1, 112.2, 111.9, 112.0]
cases["PULL"] = merge(prevday, day_series(today, bars(p), vol=60000))
# extended: still at highs
p = [100 + i*0.6 for i in range(20)]; p += [112.0, 112.3, 112.5, 112.4]
cases["EXT"] = merge(prevday, day_series(today, bars(p), vol=60000))
# locked at 20% (120), flat
cases["LOCK"] = merge(prevday, day_series(today, [(100,101,99,101)] * 2 + [(120, 120, 120, 120)] * 22, vol=2000))
# broken: ran to 114 then fell to 106 (below vwap?), gave back >50%
p = [100 + i*1.4 for i in range(10)] + [113.5, 112, 110, 108, 107, 106.5, 106.2, 106, 106.3, 106.1, 106.0, 110.3]
cases["BROKE"] = merge(prevday, day_series(today, bars(p), vol=60000))
# illiquid: same as pull but tiny volume
p = [108 + i*0.6 for i in range(10)] + [113.5, 113, 112.4, 111.8, 111.5, 111.6, 111.8, 112.0, 112.1, 112.2, 111.9, 112.0]
cases["ILLIQ"] = merge(prevday, day_series(today, bars(p), vol=50))
# not a 10% mover
p = [100 + i*0.2 for i in range(20)]
cases["SMALL"] = merge(prevday, day_series(today, bars(p), vol=60000))

