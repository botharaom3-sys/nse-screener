"""Runners: stocks up (or down) 10-20% on the day, judged for TRADABILITY and given a mechanical plan.

Why a separate list: the normal intraday scan refuses anything past its chase limit, so stocks running 10-20% never reach you.
Here they are all shown, each with an honest verdict:

  LOCKED     sitting at an exchange price limit (about +5/+10/+20%). You usually cannot buy, and you cannot sell if it breaks. Skip.
  ILLIQUID   too little money traded, or below your minimum price. Skip.
  BROKEN     has given back too much of the move, or trades under VWAP. The run is failing. Skip.
  EXTENDED   still at the highs. No entry (chasing). Wait for a pullback.
  PLAN       has pulled back and is holding. A re-break entry, stop and quantity are worked out for YOUR risk limit.

Pure functions (no network) so they can be tested. Information and a plan to paper-trade, not a recommendation.
"""
import datetime
import math
from typing import Callable, Dict, List, Optional

IST = datetime.timedelta(hours=5, minutes=30)
BAR_MIN = 5
BANDS = (5.0, 10.0, 20.0)          # common NSE price bands; the real band for a stock is not in free Yahoo data

DEFAULTS = {
    "min_move_pct": 10.0,           # the "10 to 20%" the user asked for
    "max_move_pct": 20.6,           # 20% limit plus rounding
    "min_turnover_cr": 5.0,         # Rs crore traded so far today; below this the exit door is too small
    "min_rvol": 2.0,                # volume vs normal for this time of day
    "max_giveback_frac": 0.5,       # BROKEN if more than this share of the day's gain has been given back
    "pullback_min_pct": 1.5,        # EXTENDED if closer than this to the day's high
    "max_stop_pct": 6.0,            # a plan whose stop is wider than this is refused (the quantity would be tiny)
    "limit_tol_pct": 0.45,          # how close to a price band counts as "at the limit"
    "max_names": 25,                # runners analysed in detail per scan (most traded first)
}


def cfg_of(settings: Dict) -> Dict:
    out = dict(DEFAULTS)
    out.update((settings or {}).get("runners") or {})
    return out


def today_bars(series: Dict, now_utc, bars_from_series: Callable) -> List[Dict]:
    t = now_utc + IST
    cutoff = t.replace(second=0, microsecond=0, tzinfo=None)
    return [b for b in bars_from_series(series, cutoff) if b["start"].date() == t.date()]


def prior_day_turnover_cr(series: Dict, now_utc, bars_from_series: Callable) -> Optional[float]:
    """Average full-day traded value (Rs crore) over the earlier sessions in the 5-day chart, for context."""
    t = now_utc + IST
    cutoff = t.replace(second=0, microsecond=0, tzinfo=None)
    per = {}
    for b in bars_from_series(series, cutoff):
        d = b["start"].date()
        if d < t.date():
            per[d] = per.get(d, 0.0) + b["c"] * b["v"]
    vals = [v for v in per.values() if v > 0]
    return round(sum(vals) / len(vals) / 1e7, 1) if vals else None


def at_limit(chg: float, last: float, high: float, low: float, tol: float) -> Optional[float]:
    """The price band the stock appears to be locked at, or None. Needs: sitting at the day's extreme (high if up, low if down), within tol of a band."""
    if chg > 0 and last < high * 0.9995:
        return None
    if chg < 0 and last > low * 1.0005:
        return None
    for band in BANDS:
        if abs(abs(chg) - band) <= tol:
            return band
    return None


def analyse(sym: str, bars: List[Dict], prev_close: float, rvol: Optional[float], hist_turnover_cr: Optional[float],
            risk: Dict, filters: Dict, c: Dict) -> Optional[Dict]:
    """One stock -> a row for the Runners table, or None if it is not a 10-20% runner."""
    if not bars or not prev_close:
        return None
    last, hi, lo, op = bars[-1]["c"], max(b["h"] for b in bars), min(b["l"] for b in bars), bars[0]["o"]
    chg = (last / prev_close - 1) * 100.0
    if abs(chg) < c["min_move_pct"] or abs(chg) > c["max_move_pct"]:
        return None
    up = chg > 0
    vol = sum(b["v"] for b in bars)
    value_cr = sum(b["c"] * b["v"] for b in bars) / 1e7
    vwap = (sum((b["h"] + b["l"] + b["c"]) / 3 * b["v"] for b in bars) / vol) if vol else last
    gap = (op / prev_close - 1) * 100.0
    day_gain = (hi - prev_close) if up else (prev_close - lo)
    gave_back = ((hi - last) / day_gain) if (up and day_gain > 0) else (((last - lo) / day_gain) if day_gain > 0 else 0.0)
    from_high = (hi - last) / hi * 100.0 if up else (last - lo) / lo * 100.0
    i_hi = max(range(len(bars)), key=lambda i: bars[i]["h"])
    since_high = len(bars) - 1 - i_hi
    dd_low = min(b["l"] for b in bars[i_hi:])
    drawdown = ((hi - dd_low) / day_gain) if (up and day_gain > 0) else 0.0         # deepest give-back since the high, even if it has bounced since
    cum_pv = cum_v = 0.0
    chart_c, chart_v = [], []
    for b in bars:                                                     # running VWAP for the mini chart
        cum_pv += (b["h"] + b["l"] + b["c"]) / 3 * b["v"]
        cum_v += b["v"]
        chart_c.append(round(b["c"], 2))
        chart_v.append(round(cum_pv / cum_v, 2) if cum_v else round(b["c"], 2))
    row = {"chart": {"c": chart_c, "vwap": chart_v, "t0": bars[0]["start"].strftime("%H:%M")}, "symbol": sym, "last": round(last, 2), "prev_close": round(prev_close, 2), "change_pct": round(chg, 2), "gap_pct": round(gap, 2),
           "open": round(op, 2), "high": round(hi, 2), "low": round(lo, 2), "vwap": round(vwap, 2), "from_high_pct": round(from_high, 1),
           "gave_back_pct": round(max(gave_back, drawdown) * 100, 0), "rvol": None if rvol is None else round(rvol, 1), "value_cr": round(value_cr, 1),
           "typical_value_cr": hist_turnover_cr, "direction": "UP" if up else "DOWN", "bars": len(bars), "since_high_bars": since_high,
           "plan": None, "verdict": "", "why": []}
    why = row["why"]
    band = at_limit(chg, last, hi, lo, c["limit_tol_pct"])
    if band:
        row.update(verdict="LOCKED", band=band)
        why.append("Sitting at the day's extreme right on a %d%% price limit. Locked stocks usually have buyers queued and nothing to buy, and if the limit breaks, nobody to sell to. Check your broker's circuit price." % band)
        return row
    if last < filters["min_price"]:
        row["verdict"] = "ILLIQUID"
        why.append("Price Rs %.2f is below your minimum Rs %.0f." % (last, filters["min_price"]))
        return row
    if value_cr < c["min_turnover_cr"]:
        row["verdict"] = "ILLIQUID"
        why.append("Only Rs %.1f cr traded so far (needs at least Rs %.0f cr). A small account can still get stuck: thin stocks gap through stops." % (value_cr, c["min_turnover_cr"]))
        return row
    if not up:
        row["verdict"] = "FALLING"
        why.append("Down %.1f%%. Cash shorting is intraday only and F&O needs a lot you cannot size here. Information only." % abs(chg))
        return row
    if last < vwap:
        row["verdict"] = "BROKEN"
        why.append("Trading below VWAP (Rs %.2f): the average buyer today is losing money. Failed runners keep falling." % vwap)
        return row
    if max(gave_back, drawdown) > c["max_giveback_frac"]:
        row["verdict"] = "BROKEN"
        why.append("Gave back %.0f%% of the day's gain at its worst (Rs %.2f). A run that loses half its move and bounces is a trap more often than a re-start." % (max(gave_back, drawdown) * 100, dd_low))
        return row
    if from_high < c["pullback_min_pct"] or since_high < 2:
        row["verdict"] = "EXTENDED"
        why.append("Still within %.1f%% of the day's high (Rs %.2f). Buying here is chasing: wait for a pullback that holds above VWAP, then it will get a plan." % (from_high, hi))
        return row
    # ---- a pullback that is holding: re-break entry
    tail = bars[i_hi:]
    pull_low = min(b["l"] for b in tail)
    entry = round(max(b["h"] for b in tail[-3:]) * 1.001, 2)           # re-break of the last three candles' high
    if entry >= hi:                                                    # not yet a lower high: use the day's high as the trigger
        entry = round(hi * 1.001, 2)
    stop = round(pull_low * 0.998, 2)                                  # just under the pullback low
    rps = entry - stop
    if rps <= 0:
        row["verdict"] = "EXTENDED"
        why.append("No valid stop below the entry yet.")
        return row
    stop_pct = rps / entry * 100.0
    qty_risk = int(risk["max_loss_per_trade"] // rps)
    qty_cap = int((risk["capital"] * risk["max_position_pct"] / 100.0) // entry)
    qty = max(0, min(qty_risk, qty_cap))
    t1 = round(entry + risk["min_rr"] * rps, 2)
    room_r = (hi - entry) / rps
    plan = {"entry": entry, "stop": stop, "target1": t1, "risk_per_share": round(rps, 2), "stop_pct": round(stop_pct, 1), "qty": qty,
            "cost": round(qty * entry, 0), "max_loss": round(qty * rps, 0), "rr1": round(risk["min_rr"], 2), "room_to_high_r": round(room_r, 2),
            "trigger": "Buy ONLY if price trades above Rs %.2f (re-break of the last 3 candles) while still above VWAP. Not before." % entry,
            "invalid": "Do not buy if it loses VWAP (Rs %.2f) first, or Rs %.2f is already behind you. Exit at once below Rs %.2f." % (vwap, entry, stop)}
    row["plan"] = plan
    if stop_pct > c["max_stop_pct"]:
        row["verdict"] = "WIDE STOP"
        why.append("The logical stop (Rs %.2f) is %.1f%% away, wider than %.0f%%. At your Rs %.0f risk limit that is only %d shares. Not worth the slippage risk." % (stop, stop_pct, c["max_stop_pct"], risk["max_loss_per_trade"], qty))
        return row
    if qty < 1:
        row["verdict"] = "TOO BIG"
        why.append("One share risks Rs %.2f and costs Rs %.2f, which does not fit your Rs %.0f loss limit or Rs %.0f capital. Cannot be sized." % (rps, entry, risk["max_loss_per_trade"], risk["capital"]))
        return row
    if room_r < 0.5 and t1 > hi:
        why.append("Little room below the day's high (%.1fR): the first target needs a NEW high, which is also where late buyers get trapped." % room_r)
    if rvol is not None and rvol < c["min_rvol"]:
        row["verdict"] = "WATCH"
        why.append("Pulled back and holding, but volume is only %.1fx normal for this time (wants %.1fx). Weak interest." % (rvol, c["min_rvol"]))
        return row
    row["verdict"] = "PLAN"
    why.append("Up %.1f%%, pulled back %.1f%% from the high and holding above VWAP on %.1fx normal volume, Rs %.0f cr traded." % (chg, from_high, rvol or 0.0, value_cr))
    why.append("Risk Rs %.0f for %d shares (about Rs %s deployed). Once it is 1R in profit, move the stop up to your entry." % (plan["max_loss"], qty, format(plan["cost"], ",.0f")))
    return row


POS_WORDS = ("order", "contract", "wins", "bags", "secures", "profit", "revenue", "results", "acquir", "approval", "partnership", "launch", "upgrade", "record", "deal", "expansion")
NEG_WORDS = ("probe", "fraud", "default", "sebi", "penalty", "resign", "raid", "downgrade", "loss", "insolven", "ed ", "pledge", "block deal sell", "delist", "falls", "plunge")


def short_name(name: str, sym: str) -> str:
    n = (name or sym)
    for suf in (" Limited", " Ltd.", " Ltd", " LIMITED", " LTD"):
        n = n.replace(suf, "")
    return n.strip() or sym


def fetch_news(sym: str, name: str, fetch: Callable[[str], str] = None, max_items: int = 3) -> Optional[List[Dict]]:
    """Latest headlines (last 2 days) from Google News for the company. Returns [] when there are none, None when the check itself failed.
    Headlines are shown as links; the screener does not judge whether they are true."""
    import urllib.parse
    import urllib.request
    import xml.etree.ElementTree as ET
    q = '"%s" (share OR stock OR NSE) when:2d' % short_name(name, sym)
    url = "https://news.google.com/rss/search?q=%s&hl=en-IN&gl=IN&ceid=IN:en" % urllib.parse.quote(q)
    try:
        text = fetch(url) if fetch else urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=12).read().decode("utf-8", "replace")
        root = ET.fromstring(text)
    except Exception:
        return None
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        if not title:
            continue
        src = (it.findtext("source") or "").strip()
        out.append({"title": title[:160], "source": src, "date": (it.findtext("pubDate") or "")[:22], "link": it.findtext("link") or ""})
        if len(out) >= max_items:
            break
    return out


def catalyst_score(news: Optional[List[Dict]]) -> (float, str):
    if news is None:
        return 3.0, "News check unavailable this scan: open the News link yourself."
    if not news:
        return 2.0, "No headline in the last 2 days: the move has no visible reason. Highest risk of a fade."
    text = " ".join(n["title"].lower() for n in news)
    neg = [w for w in NEG_WORDS if w in text]
    pos = [w for w in POS_WORDS if w in text]
    if neg:
        return 2.0, "Headlines contain warning words (%s). Read them before anything else." % ", ".join(neg[:3])
    if pos:
        return 7.0 if len(news) >= 2 else 6.0, "Headlines found with business-news words (%s). Confirm the filing on NSE." % ", ".join(pos[:3])
    return 5.0, "Headlines found but no clear business trigger in the titles."


WEIGHTS = (("tradability", 0.25), ("entry", 0.25), ("catalyst", 0.20), ("volume", 0.10), ("quality", 0.10), ("fit", 0.10))
LABEL = {"tradability": "Tradability", "entry": "Entry risk", "catalyst": "Catalyst", "volume": "Volume", "quality": "Move quality", "fit": "Fit for your account"}
HARD_STOP = ("LOCKED", "ILLIQUID", "BROKEN", "FALLING")


def score_row(r: Dict, news: Optional[List[Dict]], risk: Dict) -> Dict:
    """0-10 scores on six parts, weighted. Hard-stop verdicts (locked, illiquid, broken, falling) are capped at 3 so they can never outrank a tradable stock."""
    v, val, rv = r["verdict"], r["value_cr"], r.get("rvol")
    trad = 0 if v == "LOCKED" else 10 if val >= 100 else 9 if val >= 50 else 8 if val >= 20 else 7 if val >= 10 else 5 if val >= 5 else 1
    entry = {"PLAN": 9, "WATCH": 6, "EXTENDED": 4, "WIDE STOP": 3, "TOO BIG": 2, "BROKEN": 1}.get(v, 0)
    if v == "PLAN" and r["plan"]["stop_pct"] > 4:
        entry -= 1
    if v == "PLAN" and r["plan"]["room_to_high_r"] < 0.5:
        entry -= 1
    cat, cat_note = catalyst_score(news)
    vol = 4 if rv is None else 10 if rv >= 10 else 9 if rv >= 5 else 8 if rv >= 3 else 6 if rv >= 2 else 4 if rv >= 1.5 else 2
    hi, lo, last = r["high"], r["low"], r["last"]
    pos = (last - lo) / (hi - lo) if hi > lo else 1.0
    typ = r.get("typical_value_cr")
    qual = 8 if 0.5 <= pos <= 0.92 else 5 if pos > 0.92 else 3
    if typ and r["value_cr"] >= 3 * typ:
        qual = min(10, qual + 1)
    if r["gap_pct"] > 0.7 * r["change_pct"]:
        qual -= 1                                                       # most of the move happened at the open: nothing to buy into
    p = r.get("plan")
    if p and p.get("qty"):
        fit = 9 if p["qty"] >= 10 else 7 if p["qty"] >= 3 else 4
    else:
        fit = 8 if last <= risk["capital"] / 10 else 6 if last <= risk["capital"] / 4 else 3
    parts = {"tradability": trad, "entry": entry, "catalyst": cat, "volume": vol, "quality": qual, "fit": fit}
    total = sum(parts[k] * w for k, w in WEIGHTS)
    if v in HARD_STOP:
        total = min(total, 3.0)
    if cat <= 2.0 and total > 4.5:
        total = 4.5                                                     # no visible reason, or bad news: never better than a C
    total = round(max(0.0, min(10.0, total)), 1)
    rating = "A" if total >= 7.5 else "B" if total >= 6.0 else "C" if total >= 4.5 else "D"
    return {"parts": {k: round(float(x), 1) for k, x in parts.items()}, "total": total, "rating": rating, "catalyst_note": cat_note}


ORDER = {"PLAN": 0, "WATCH": 1, "EXTENDED": 2, "WIDE STOP": 3, "TOO BIG": 4, "BROKEN": 5, "LOCKED": 6, "ILLIQUID": 7, "FALLING": 8}


def build_runners(quotes: Dict, rvol: Dict, names: Dict, settings: Dict, now_utc, load: Callable[[str], Dict], bars_from_series: Callable,
                  log: Callable[[str], None] = lambda m: None, pause_fn: Callable[[], None] = lambda: None, news_fn: Callable = fetch_news) -> Dict:
    """Finds every stock in `quotes` already up/down min_move_pct to max_move_pct, reads its candles, and judges it."""
    c = cfg_of(settings)
    risk, filters = settings["risk"], settings["filters"]
    cands = []
    for sym, q in quotes.items():
        pc, last = q.get("prev_close"), q.get("last")
        if not pc or not last:
            continue
        chg = abs(last / pc - 1) * 100.0
        if c["min_move_pct"] - 0.6 <= chg <= c["max_move_pct"] + 0.6:        # small margin: price moves between the quote and the candles
            cands.append((last * q.get("volume", 0), sym))
    cands.sort(reverse=True)
    total = len(cands)
    rows, failed = [], 0
    for _, sym in cands[: c["max_names"]]:
        try:
            pause_fn()
            series = load(sym)
            bars = today_bars(series, now_utc, bars_from_series)
            r = analyse(sym, bars, quotes[sym]["prev_close"], rvol.get(sym), prior_day_turnover_cr(series, now_utc, bars_from_series), risk, filters, c)
        except Exception as e:                                                # one bad stock never stops the list
            failed += 1
            log("  runners: skip %s: %s" % (sym, e))
            continue
        if r:
            r["name"] = names.get(sym, sym)
            r["links"] = {"News": "https://www.google.com/search?q=%s+share+news&tbm=nws" % sym, "NSE page and announcements": "https://www.nseindia.com/get-quotes/equity?symbol=%s" % sym,
                          "Fundamentals": "https://www.screener.in/company/%s/" % sym, "Chart": "https://in.tradingview.com/chart/?symbol=NSE%%3A%s" % sym}
            rows.append(r)
    for r in rows:                                                       # the "search the internet" step: latest headlines per stock
        r["news"] = None
        if r["verdict"] not in ("LOCKED", "ILLIQUID", "FALLING"):
            try:
                pause_fn()
                r["news"] = news_fn(r["symbol"], r["name"])
            except Exception:
                r["news"] = None
        r["score"] = score_row(r, r["news"], risk)
    live = sorted((r for r in rows if r["verdict"] not in HARD_STOP), key=lambda r: (-r["score"]["total"], ORDER.get(r["verdict"], 9), -(r["rvol"] or 0)))
    for i, r in enumerate(live, 1):
        r["rank"] = i
    for r in rows:
        r.setdefault("rank", None)
    rows.sort(key=lambda r: (r["rank"] is None, r["rank"] or 0, ORDER.get(r["verdict"], 9), -r["value_cr"]))
    top = next((r for r in rows if r["rank"] == 1 and r["verdict"] == "PLAN" and r["score"]["total"] >= 6.0), None)
    if top:
        top["top_pick"] = True
    n_plan = sum(1 for r in rows if r["verdict"] == "PLAN")
    return {"top_pick": top["symbol"] if top else None, "rows": rows, "found": total, "analysed": min(total, c["max_names"]), "failed": failed, "plans": n_plan,
            "config": {k: c[k] for k in ("min_move_pct", "max_move_pct", "min_turnover_cr", "min_rvol")},
            "note": "A stock up 10-20% is moving on news, results or an operator. The screener cannot read the news. Open the News link first: no clear catalyst means no trade."}


def tag_fno(rows: List[Dict], fno: Dict, risk_cap: float) -> None:
    """Marks runners that are in the F&O list and, where a plan exists, what ONE lot would lose if the plan's stop is hit."""
    syms = fno["symbols"]
    for r in rows:
        lot = syms.get(str(r.get("symbol", "")).upper())
        r["fno"] = str(r.get("symbol", "")).upper() in syms
        if not r["fno"]:
            continue
        r["lot_size"] = lot
        p = r.get("plan")
        if lot and p:
            r["fno_lot_risk"] = round(lot * p["risk_per_share"], 0)
            r["fno_lot_fits"] = r["fno_lot_risk"] <= risk_cap
            r["fno_note"] = "One F&O lot = %d shares: stopped out it loses about Rs %s, %s your Rs %s limit. Margin and premium are not checked here." % (
                lot, format(r["fno_lot_risk"], ",.0f"), "within" if r["fno_lot_fits"] else "ABOVE", format(risk_cap, ",.0f"))
        else:
            r["fno_note"] = "In the F&O list." + (" Lot size %d." % lot if lot else " Lot size unknown here.")
