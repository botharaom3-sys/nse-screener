"""STUDY ONLY: daily order-block zones and traded value by sector for F&O stocks. Not tested signals. Places no orders."""
import csv
import datetime
import io
import json
import os
import time
import urllib.request

import upstox_data as upx

HERE = os.path.dirname(os.path.abspath(__file__))
SECTOR_URLS = ("https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
               "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv")


def sector_map():
    for url in SECTOR_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "text/csv,*/*"})
            with urllib.request.urlopen(req, timeout=30) as r:
                rows = csv.DictReader(io.StringIO(r.read().decode("utf-8-sig")))
                found = {x["Symbol"].strip(): x["Industry"].strip() for x in rows}
            if len(found) > 300:
                return found
        except Exception:
            continue
    return {}


def zones(bars):
    """Order block: the last opposite candle before a strong break of the previous 10 candles.
    bars: [(date, open, high, low, close, volume)]. A zone dies when price CLOSES through it."""
    live = []
    tr = [bars[0][2] - bars[0][3]] + [max(b[2] - b[3], abs(b[2] - a[4]), abs(b[3] - a[4])) for a, b in zip(bars, bars[1:])]
    for i in range(14, len(bars) - 1):
        atr = sum(tr[i - 13:i + 1]) / 14.0
        o, hi, lo, c = bars[i][1:5]
        side = "BUY" if c < o else "SELL" if c > o else None
        if not side:
            continue
        ref = max(b[2] for b in bars[i - 10:i + 1]) if side == "BUY" else min(b[3] for b in bars[i - 10:i + 1])
        for j in range(i + 1, min(i + 4, len(bars))):
            broke = bars[j][4] > ref and bars[j][4] - c >= 1.5 * atr if side == "BUY" else bars[j][4] < ref and c - bars[j][4] >= 1.5 * atr
            if broke:
                later = bars[j + 1:]
                dead = any(b[4] < lo if side == "BUY" else b[4] > hi for b in later)
                if not dead:
                    touched = any(b[3] <= hi if side == "BUY" else b[2] >= lo for b in later)
                    live.append({"side": side, "date": bars[i][0], "low": lo, "high": hi, "tested": touched})
                break
    return live


def nearest(bars, within=3.0):
    """Closest live zone to the last close: support below (BUY) or resistance above (SELL)."""
    last = bars[-1][4]
    near = []
    for z in zones(bars):
        gap = (last - z["high"]) if z["side"] == "BUY" else (z["low"] - last)
        pct = max(gap, 0.0) / last * 100
        if pct <= within:
            near.append(dict(z, distance=round(pct, 2), close=last))
    return min(near, key=lambda z: (z["distance"], z["tested"])) if near else None


def sector_table(data, sectors):
    out = {}
    for sym, bars in data.items():
        name = sectors.get(sym)
        if not name or len(bars) < 21:
            continue
        value = lambda b: b[4] * b[5]
        s = out.setdefault(name, {"sector": name, "stocks": 0, "up": 0, "today": 0.0, "usual": 0.0, "moved": 0.0})
        s["stocks"] += 1
        s["up"] += bars[-1][4] > bars[-2][4]
        s["today"] += value(bars[-1])
        s["usual"] += sum(value(b) for b in bars[-21:-1]) / 20.0
        s["moved"] += value(bars[-1]) * (bars[-1][4] / bars[-2][4] - 1) * 100
    for s in out.values():
        s["change"] = round(s.pop("moved") / s["today"], 2) if s["today"] else 0.0
        s["vs_usual"] = round(s["today"] / s["usual"], 2) if s["usual"] else 0.0
        s["crore"] = round(s.pop("today") / 1e7)
        del s["usual"]
    return sorted(out.values(), key=lambda s: -s["crore"])


def shortlist(data, zones_found, sector_rows, sectors):
    """Fixed rules: untested support block, stock up on the day, its sector up with at least usual activity."""
    strong = {s["sector"] for s in sector_rows if s["change"] > 0 and s["vs_usual"] >= 1.0}
    out = []
    for z in zones_found:
        bars = data[z["symbol"]]
        if z["side"] == "BUY" and not z["tested"] and sectors.get(z["symbol"]) in strong and bars[-1][4] > bars[-2][4] and bars[-1][4] > z["high"]:
            out.append({"symbol": z["symbol"], "sector": sectors[z["symbol"]], "close": bars[-1][4], "stop": z["low"], "distance": z["distance"]})
    return sorted(out, key=lambda x: x["distance"])[:5]


def follow(item, bars):
    """Paper result of one listed stock. Entry is the open of the first day AFTER the day it was listed."""
    after = [b for b in bars if b[0] > item["listed"]]
    if not after or item["status"] not in ("WAITING", "OPEN"):
        return item
    entry, stop = after[0][1], item["stop"]
    if entry <= stop or entry > item["close"] * 1.03:
        return dict(item, status="SKIPPED")
    risk = entry - stop
    target = entry + 2 * risk
    done = lambda status, price: dict(item, status=status, entry=entry, last=price, r=round((price - entry - entry * 0.0025) / risk, 2))
    for n, b in enumerate(after[:20], 1):
        if b[3] <= stop:                                    # a day touching both counts as the stop
            return done("STOP", min(b[1], stop) if n > 1 else stop)
        if b[2] >= target:
            return done("TARGET", max(b[1], target) if n > 1 else target)
        if n == 20:
            return done("TIME", b[4])
    return done("OPEN", after[-1][4])


def update(data_dir, today, keys, pause=0.5):
    path = os.path.join(data_dir, "flow.json")
    old = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            old = json.load(f)                             # a damaged record raises here and is never overwritten
        if old.get("checked") == today.isoformat() and "record" in old:
            return "order blocks and sectors: already done today"
    tok = upx.token()
    with open(os.path.join(HERE, "fno_backup.csv"), encoding="utf-8") as f:
        symbols = [r["symbol"] for r in csv.DictReader(f) if r["symbol"] in keys]
    data = {}
    for sym in symbols:
        url = "%s/v3/historical-candle/%s/days/1/%s/%s" % (upx.API, upx.urllib.parse.quote(keys[sym], safe=""),
                                                          today.isoformat(), (today - datetime.timedelta(days=250)).isoformat())
        try:
            time.sleep(pause)
            rows = (upx.get_json(url, tok).get("data") or {}).get("candles") or []
        except upx.UpstoxAuthError:
            raise
        except upx.UpstoxError:
            continue
        bars = sorted((c[0][:10], float(c[1]), float(c[2]), float(c[3]), float(c[4]), float(c[5])) for c in rows)
        if len(bars) >= 40:
            data[sym] = bars
    if len(data) < 0.9 * len(symbols) or not data:
        return "order blocks and sectors: too many downloads failed, will retry"
    date = max(b[-1][0] for b in data.values())
    current = {s: b for s, b in data.items() if b[-1][0] == date}
    found = [dict(z, symbol=s) for s, z in ((s, nearest(b)) for s, b in current.items()) if z]
    sectors = sector_map()
    doc = {"checked": today.isoformat(), "date": date, "stocks": len(current), "sectors": sector_table(current, sectors),
           "zones": sorted(found, key=lambda z: (z["tested"], z["distance"]))}
    record = [follow(x, data[x["symbol"]]) if x["symbol"] in data else x for x in old.get("record", [])]
    doc["shortlist"] = shortlist(current, doc["zones"], doc["sectors"], sectors)
    busy = {x["symbol"] for x in record if x["status"] in ("WAITING", "OPEN")}
    record += [dict(x, listed=today.isoformat(), status="WAITING") for x in doc["shortlist"] if x["symbol"] not in busy]
    doc["record"] = record[-300:]
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(doc, f)
    os.replace(path + ".tmp", path)
    return "order blocks: %d zones; sectors: %d" % (len(doc["zones"]), len(doc["sectors"]))
