"""A deterministic SYNTHETIC market that answers the Upstox endpoints the engine uses.

Only used when DEMO_MODE=true so the whole application can be tried without Upstox credentials.
Prices are random-walk inventions, not real prices; the UI labels everything 'DEMO DATA'.
"""
import datetime
import hashlib
import json
import math
import os
import random
import re
import urllib.parse

IST = datetime.timedelta(hours=5, minutes=30)
DEMO_SYMBOLS = ("RELIANCE TCS HDFCBANK INFY ICICIBANK SBIN ITC LT AXISBANK KOTAKBANK BHARTIARTL HINDUNILVR SUNPHARMA WIPRO ONGC NTPC "
                "POWERGRID COALINDIA TATASTEEL M&M MARUTI TITAN ULTRACEMCO ASIANPAINT BAJFINANCE NESTLEIND TECHM HCLTECH DRREDDY CIPLA "
                "EICHERMOT HEROMOTOCO BPCL IOC GAIL VEDL HINDALCO JSWSTEEL ADANIENT ADANIPORTS DIVISLAB GRASIM BRITANNIA APOLLOHOSP "
                "TATAMOTORS TATAPOWER PNB BANKBARODA CANBK IDFCFIRSTB FEDERALBNK SAIL NMDC RECLTD PFC IRCTC DLF GODREJCP PIDILITIND "
                "HAVELLS SIEMENS ABB").split()
INDEX_KEYS = {"NSE_INDEX|Nifty 50": ("Nifty 50", 24500.0), "NSE_INDEX|Nifty Bank": ("Nifty Bank", 52000.0)}


def _seed(*parts):
    return int(hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:12], 16)


def sim_now_ist(real_utc=None):
    pinned = os.environ.get("DEMO_NOW")                       # e.g. 2026-11-26T11:05 : freeze the simulated clock (tests, screenshots)
    if pinned:
        return datetime.datetime.fromisoformat(pinned)
    real = (real_utc or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)) + IST
    t = real.time()
    if real.weekday() < 5 and datetime.time(9, 20) <= t <= datetime.time(15, 30):
        return real.replace(second=0, microsecond=0, minute=real.minute - real.minute % 5)
    d = real.date()
    if real.weekday() < 5 and t < datetime.time(9, 20):
        d -= datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return datetime.datetime.combine(d, datetime.time(11, 0))


def trading_days(end, n):
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= datetime.timedelta(days=1)
    return sorted(out)


class World:
    def __init__(self, sim_now):
        self.sim_now = sim_now
        self.today = sim_now.date()
        self.days = trading_days(self.today, 1750)
        rng = random.Random(7)
        self.mkt = {d: rng.gauss(0.0004 + (0.0009 if i >= len(self.days) - 330 else 0.0), 0.009) for i, d in enumerate(self.days)}   # a rising final year, so every setup type can appear
        self.symbols = list(DEMO_SYMBOLS)
        self.keys = {s: "NSE_EQ|DEMO%s" % re.sub(r"[^A-Z0-9]", "", s) for s in self.symbols}
        self.key_sym = {v: k for k, v in self.keys.items()}
        self._daily = {}

    # ---- daily history
    def daily(self, sym):
        if sym in self._daily:
            return self._daily[sym]
        r = random.Random(_seed("daily", sym))
        is_index = sym in {v[0] for v in INDEX_KEYS.values()}
        base = {v[0]: v[1] for v in INDEX_KEYS.values()}.get(sym) or r.uniform(60, 2600)
        beta = 1.0 if is_index else r.uniform(0.6, 1.4)
        idio = 0.0 if is_index else r.uniform(0.008, 0.017)
        drift, price, rows = r.uniform(-0.0001, 0.0008), base * 0.55, []
        anchor = base
        mom = 0.0
        vol0 = r.uniform(4e5, 3e6) if not is_index else 2e8
        for d in self.days:
            mom = 0.97 * mom + r.gauss(0, 0.0012 * (0.2 if is_index else 1.0))                    # slow trend regimes so trending stocks exist
            pull = -0.0015 * math.log(price / anchor) if not is_index else 0.0004          # keeps prices in a believable band; the index drifts up
            ret = drift + pull + mom + beta * self.mkt[d] + r.gauss(0, idio)
            o = price * (1 + r.gauss(0, 0.003))
            c = o * (1 + ret)
            rngp = abs(r.gauss(0.012, 0.006)) * (1 if not is_index else 0.6)
            h = max(o, c) * (1 + rngp * r.random())
            l = min(o, c) * (1 - rngp * r.random())
            v = vol0 * math.exp(r.gauss(0, 0.35)) * (1 + 6 * abs(ret))
            rows.append([d, round(o, 2), round(h, 2), round(l, 2), round(c, 2), int(v)])
            price = c
        # make today interesting: a few stocks trend hard on heavy volume so the intraday screen has something to show
        if not is_index and _seed("hot", sym, self.today) % 6 == 0:
            up = _seed("dir", sym, self.today) % 2 == 0
            t = rows[-1]
            o = t[1]
            c = o * (1.032 if up else 0.968)
            t[4] = round(c, 2)
            t[2] = round(max(t[2], c * 1.002), 2)
            t[3] = round(min(t[3], o * 0.998), 2)
            t[5] = int(t[5] * 2.8)
        self._daily[sym] = rows
        return rows

    def daily_candles(self, sym, d_from, d_to):
        final_after_close = self.sim_now.time() >= datetime.time(15, 45)
        out = []
        for d, o, h, l, c, v in self.daily(sym):
            if d < d_from or d > d_to or (d == self.today and not final_after_close):
                continue
            out.append(["%sT00:00:00+05:30" % d.isoformat(), o, h, l, c, v, 0])
        return list(reversed(out))                                     # Upstox answers newest first

    # ---- intraday path for one day (deterministic)
    def intraday(self, sym, day):
        row = next((r for r in self.daily(sym) if r[0] == day), None)
        if row is None:
            return []
        _, o, h, l, c, v = row
        r = random.Random(_seed("m5", sym, day))
        n = 75
        hot = _seed("hot", sym, day) % 6 == 0 and day == self.today
        up_dir = 1 if _seed("dir", sym, day) % 2 == 0 else -1
        sig = max((h - l) / 14.0, o * 0.0006)
        # a hot stock holds a tight opening range, then pushes out of it 1-3 bars before the simulated 'now' (so a live-looking breakout exists)
        now_bar = max(4, int(((self.sim_now.hour * 60 + self.sim_now.minute) - 555) / 5) - 1)
        push_at = max(4, min(70, now_bar - (_seed("push", sym, day) % 3)))
        pts = [o]
        for k in range(1, n + 1):
            if hot:
                if k < push_at:
                    x = pts[-1] + r.gauss(0, sig * 0.12)
                else:
                    x = pts[-1] + up_dir * sig * 1.05 + r.gauss(0, sig * 0.25)
            else:
                x = pts[-1] + (c - o) / n + r.gauss(0, sig)
            pts.append(x)
        pts[-1] = c
        if hot:
            h, l = max(h, max(pts) * 1.0005), min(l, min(pts) * 0.9995)
        ih, il = r.randrange(n), r.randrange(n)
        weights = [1.7 - 1.3 * math.sin(math.pi * k / n) for k in range(n)]
        total = sum(weights)
        bars = []
        for k in range(n):
            bo, bc = pts[k], pts[k + 1]
            bh = max(bo, bc) + abs(r.gauss(0, sig * 0.3))
            bl = min(bo, bc) - abs(r.gauss(0, sig * 0.3))
            bo, bc = min(max(bo, l), h), min(max(bc, l), h)
            bh, bl = min(h, max(bh, bo, bc)), max(l, min(bl, bo, bc))
            if k == ih:
                bh = h
            if k == il:
                bl = l
            vol = v * weights[k] / total * (1 + r.gauss(0, 0.25)) * ((1.6 * (3.0 if k >= push_at else 1.0)) if hot else 1.0)
            start = datetime.datetime.combine(day, datetime.time(9, 15)) + datetime.timedelta(minutes=5 * k)
            bars.append((start, round(bo, 2), round(bh, 2), round(bl, 2), round(bc, 2), max(1, int(vol))))
        return bars

    def m5_candles(self, sym, d_from, d_to, include_today_partial=False):
        out = []
        for d in self.days:
            if d < d_from or d > d_to:
                continue
            if d == self.today and not include_today_partial:
                continue
            for s, o, h, l, c, v in self.intraday(sym, d):
                if d == self.today and s + datetime.timedelta(minutes=5) > self.sim_now:
                    continue
                out.append(["%s+05:30" % s.isoformat(), o, h, l, c, v, 0])
        return list(reversed(out))

    def quote(self, sym):
        bars = [b for b in self.intraday(sym, self.today) if b[0] + datetime.timedelta(minutes=5) <= self.sim_now]
        prev = [r for r in self.daily(sym) if r[0] < self.today]
        if not bars or not prev:
            return None
        vwap_n = sum((b[2] + b[3] + b[4]) / 3 * b[5] for b in bars)
        vol = sum(b[5] for b in bars)
        last = bars[-1][4]
        return {"instrument_token": self.keys.get(sym) or sym, "symbol": sym, "last_price": last,
                "ohlc": {"open": bars[0][1], "high": max(b[2] for b in bars), "low": min(b[3] for b in bars), "close": prev[-1][4]},
                "net_change": round(last - prev[-1][4], 2), "volume": vol, "average_price": round(vwap_n / vol, 2)}


class DemoClient:
    """Same `.get(path)` surface as upstox.Client, answering from the synthetic World."""

    def __init__(self, world):
        self.world = world

    def _sym(self, key):
        key = urllib.parse.unquote(key)
        if key in INDEX_KEYS:
            return INDEX_KEYS[key][0]
        return self.world.key_sym.get(key)

    def get(self, path, retries=3):
        w = self.world
        m = re.match(r"^/v3/historical-candle/intraday/([^/]+)/minutes/5$", path)
        if m:
            sym = self._sym(m.group(1))
            return {"status": "success", "data": {"candles": w.m5_candles(sym, w.today, w.today, True) if sym else []}}
        m = re.match(r"^/v3/historical-candle/([^/]+)/minutes/5/([\d-]+)/([\d-]+)$", path)
        if m:
            sym = self._sym(m.group(1))
            to_d, from_d = datetime.date.fromisoformat(m.group(2)), datetime.date.fromisoformat(m.group(3))
            return {"status": "success", "data": {"candles": w.m5_candles(sym, from_d, to_d) if sym else []}}
        m = re.match(r"^/v3/historical-candle/([^/]+)/days/1/([\d-]+)/([\d-]+)$", path)
        if m:
            sym = self._sym(m.group(1))
            to_d, from_d = datetime.date.fromisoformat(m.group(2)), datetime.date.fromisoformat(m.group(3))
            return {"status": "success", "data": {"candles": w.daily_candles(sym, from_d, to_d) if sym else []}}
        m = re.match(r"^/v2/market-quote/quotes\?instrument_key=(.+)$", path)
        if m:
            data = {}
            for k in m.group(1).split(","):
                sym = self._sym(k)
                if sym is None:
                    continue
                if urllib.parse.unquote(k) in INDEX_KEYS:
                    d = w.daily(sym)
                    bars = [r for r in d if r[0] < w.today]
                    t = d[-1]
                    frac = max(0.05, min(1.0, ((w.sim_now.hour * 60 + w.sim_now.minute) - 555) / 375.0))
                    last = bars[-1][4] + (t[4] - bars[-1][4]) * frac
                    q = {"instrument_token": urllib.parse.unquote(k), "symbol": sym, "last_price": round(last, 2),
                         "ohlc": {"open": t[1], "high": max(t[1], last), "low": min(t[1], last), "close": bars[-1][4]},
                         "net_change": round(last - bars[-1][4], 2), "volume": 0}
                else:
                    q = w.quote(sym)
                if q:
                    data[("NSE_INDEX:%s" if urllib.parse.unquote(k) in INDEX_KEYS else "NSE_EQ:%s") % sym] = q
            return {"status": "success", "data": data}
        raise RuntimeError("DemoClient: unsupported path %s" % path)


def write_instruments(cache_dir, world):
    """Seed the engine's instrument cache for the simulated day so up.load_instruments() never touches the network."""
    os.makedirs(cache_dir, exist_ok=True)
    rows = [{"symbol": s, "key": world.keys[s], "name": s.title() + " Ltd (demo)", "isin": "DEMO"} for s in world.symbols]
    p = os.path.join(cache_dir, "instruments_%s.json" % world.today.isoformat())
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(rows, fh)
    return rows
