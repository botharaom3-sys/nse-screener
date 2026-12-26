"""One-click intraday screen: live quotes -> breadth -> two-sided shortlist -> 5-minute candles -> signals -> risk-checked, ranked ideas."""
import datetime
from typing import Callable, Dict, List

from .. import engine_bridge as eb
from .. import intraday_plus as ip
from .. import settings_store as ss
from .sizing import size_trade
from . import market, m5cache, paper

sc, up = eb.sc, eb.up
IST = datetime.timedelta(hours=5, minutes=30)
INTRADAY_MAX_CHARGE_SHARE = 0.20   # skip an idea when charges would eat more than this share of the profit at the first target
INTRADAY_MIN_NET_RR = 1.25         # ...or when, after charges, the first target pays less than this for each 1 risked (gross is 1.5)
STALE_GRACE_MIN = 12          # the last complete candle may not be older than this when the screen runs


def shortlist_both_sides(quotes: Dict, key_to_sym: Dict, f: Dict, n: int) -> List[str]:
    """Engine shortlist for the long side (up and near the day's high) plus its mirror image for the short side."""
    longs = up.shortlist_from_quotes(quotes, key_to_sym, None, f, n)
    ranked = []
    for key, q in quotes.items():
        sym = key_to_sym.get(key)
        o, h, l, last = q.get("open"), q.get("high"), q.get("low"), q["last"]
        if not sym or not (o and h and l) or h <= l or last < f["min_price"] or last > f["max_price"]:
            continue
        if last * q["volume"] < f["min_value"] / 3.0 or last > o or (h - last) / (h - l) < 0.6:
            continue
        pc = q.get("prev_close")
        ranked.append((last * q["volume"] * (1 + 10 * (abs(last / pc - 1) if pc else 0.0)), sym))
    ranked.sort(reverse=True)
    shorts = [s for _, s in ranked[:n]]
    out, seen = [], set()
    for a, b in zip(longs + [None] * n, shorts + [None] * n):                # interleave so neither side crowds the other out
        for s in (a, b):
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    return out[:n]


def run(client, now_utc, settings: Dict, progress: Callable[[str], None] = lambda m: None, evidence: Dict = None) -> Dict:
    """Upstox version: live quotes -> breadth -> shortlist -> 5-minute candles (cached) -> analyze()."""
    f = ss.engine_config(settings, sc)
    cfg = ss.intraday_cfg(settings)
    base = base_doc(settings, now_utc)
    early = gate(base, now_utc, cfg)
    if early:
        return early
    t = now_utc + IST
    inst = up.load_instruments(eb.cache_dir(), now_utc)
    key_to_sym = {i["key"]: i["symbol"] for i in inst}
    sym_key = {i["symbol"]: i["key"] for i in inst}
    names = {i["symbol"]: i["name"] for i in inst}
    progress("Reading live quotes for %d stocks..." % len(inst))
    quotes = up.fetch_quotes(client, [i["key"] for i in inst] + [up.INDEX_KEY, market.BANKNIFTY_KEY])
    stocks_q = {k: v for k, v in quotes.items() if k in key_to_sym}
    if not stocks_q:
        raise sc.ScanError("Upstox returned no stock quotes (holiday, or before 9:15 IST).")
    idx = market.indices(client, now_utc, quotes)
    br = market.breadth(quotes, key_to_sym, f)
    short = shortlist_both_sides(stocks_q, key_to_sym, f, settings["intraday"]["shortlist"])
    by_sym = {key_to_sym[k]: v for k, v in stocks_q.items()}
    doc = analyze(short, lambda sym: m5cache.load(client, sym_key[sym], sym, t.date()), by_sym, names, idx, br, now_utc, settings, base,
                  {"universe": len(inst), "quotes": len(stocks_q)}, progress, evidence, STALE_GRACE_MIN, base["limits"])
    doc["source"] = "Upstox"
    return doc


def base_doc(settings: Dict, now_utc, limits: Dict = None) -> Dict:
    return {"kind": "intraday", "computed_at": (now_utc + IST).isoformat(timespec="seconds"), "market": market.market_status(now_utc), "recs": [], "skipped": [],
            "indices": {}, "breadth": None, "counts": {}, "limits": limits or paper.today_limits(settings, now_utc),
            "disclaimer": "Ideas for a research and paper-trading tool, not orders or advice."}


def gate(base: Dict, now_utc, cfg: Dict):
    """Returns a ready-made 'closed' / 'waiting' document when intraday ideas cannot be made right now, else None."""
    st = base["market"]
    t = now_utc + IST
    if st["state"] != "OPEN":
        return dict(base, status="closed", message="The market is %s (%s). Intraday ideas are only produced while NSE is open; the last saved scan is shown as history, not as live." % (st["state"], st["reason"]))
    ready = datetime.datetime.combine(t.date(), ip.OPEN_T) + datetime.timedelta(minutes=cfg["or_minutes"] + ip.BAR_MIN)
    if t.replace(tzinfo=None) < ready:
        return dict(base, status="waiting", message="The %d-minute opening range completes at %s IST; the first signal bar closes at %s." %
                    (cfg["or_minutes"], (ready - datetime.timedelta(minutes=5)).strftime("%H:%M"), ready.strftime("%H:%M")))
    return None


def analyze(short: List[str], load: Callable, by_sym: Dict, names: Dict, idx: Dict, br: Dict, now_utc, settings: Dict, base: Dict, counts0: Dict,
            progress: Callable[[str], None], evidence: Dict, stale_grace_min: int, lim: Dict) -> Dict:
    """Data-source independent: load(sym) -> 5-minute series for the stock (several sessions, today last). by_sym[sym] = {last, prev_close,...}."""
    f = ss.engine_config(settings, sc)
    cfg = ss.intraday_cfg(settings)
    t = now_utc + IST
    nifty_chg = (idx.get("NIFTY 50") or {}).get("change_pct")
    progress("Shortlisted %d stocks; reading their 5-minute candles..." % len(short))
    cutoff = t.replace(second=0, microsecond=0, tzinfo=None)
    cutoff -= datetime.timedelta(minutes=cutoff.minute % ip.BAR_MIN)
    counts = dict(counts0, shortlisted=len(short), fetched=0, failed=0, stale=0, evaluated=0, signals=0)
    signals, skipped, stage1, newest, reviewed = [], [], {}, None, {}
    for n, sym in enumerate(short):
        try:
            series = load(sym)
        except up.AuthError:
            raise
        except sc.ScanError:
            counts["failed"] += 1
            continue
        counts["fetched"] += 1
        stage1[sym] = series
        bars = ip.bars_from_series(series, cutoff)
        if not bars or bars[-1]["start"].date() != t.date():
            counts["failed"] += 1
            continue
        last_end = bars[-1]["start"] + datetime.timedelta(minutes=ip.BAR_MIN)
        if (cutoff - last_end).total_seconds() / 60 > stale_grace_min:
            counts["stale"] += 1
            skipped.append({"symbol": sym, "reason": "stale data: last candle ends %s" % last_end.strftime("%H:%M")})
            continue
        newest = max(newest, last_end) if newest else last_end
        counts["evaluated"] += 1
        q = by_sym.get(sym)
        ctx = {"day_change_pct": ((q["last"] / q["prev_close"] - 1) * 100) if q and q.get("prev_close") else None, "nifty_change_pct": nifty_chg}
        ind = ip.prepare(bars, cfg)
        sig, why = ip.evaluate(bars, ind, len(bars) - 1, cfg, ctx)
        gctx = dict(ctx, prev_close=(q or {}).get("prev_close"), rvol=(q or {}).get("rvol"))
        gsig, gwhy = ip.evaluate_gap(bars, ind, len(bars) - 1, cfg, gctx)
        if gsig:
            sig = gsig                       # the early-mover rules are the more specific description of this stock, so they win
        elif not sig:
            pc_ = gctx.get("prev_close")
            gap_ = (bars[ind["first"][ind["days"][-1]]]["o"] / pc_ - 1) * 100.0 if pc_ else 0.0
            reviewed[sym] = ("%s | early-mover rules: %s" % (why, gwhy)) if abs(gap_) >= 0.6 * cfg["gap_min_pct"] else why
        if sig and settings["intraday"]["market_alignment"]:
            nd = (idx.get("NIFTY 50") or {}).get("direction")
            if nd and ((sig["direction"] == "BUY" and nd == "BEARISH") or (sig["direction"] == "SELL" and nd == "BULLISH")):
                skipped.append({"symbol": sym, "reason": "%s idea goes against the Nifty trend (Nifty is %s)" % (sig["direction"], nd)})
                reviewed[sym] = "%s idea goes against the Nifty trend (Nifty is %s)" % (sig["direction"], nd)
                sig = None
            elif nd:
                sig["checks"]["With the Nifty trend"] = True
        if sig:
            counts["signals"] += 1
            sig.update(rvol=(q or {}).get("rvol"), nifty_dir=(idx.get("NIFTY 50") or {}).get("direction"))
            sig.update(symbol=sym, name=names.get(sym, sym), data_as_of=last_end.isoformat(timespec="minutes"))
            signals.append(sig)
        if (n + 1) % 25 == 0:
            progress("  checked %d of %d stocks" % (n + 1, len(short)))
    # the notebook's own opening-range scan, as a cross-check on the ORB trigger
    classic = set()
    try:
        day, cut = sc.orb_window(now_utc, None, cfg["or_minutes"], sc.parse_hhmm(cfg["no_entries_after"], "no_entries_after"))
        hits, _, _ = sc.scan_orb(stage1, list(stage1), day, cut, cfg["or_minutes"], f)
        classic = {h["symbol"] for h in hits}
    except sc.ScanError:
        pass
    # risk filter: position size and stop must fit the configured limits, otherwise the idea is NOT recommended
    recs = []
    signals.sort(key=lambda s: -s["score"])
    for s in signals:
        if lim["limit_hit"]:
            skipped.append({"symbol": s["symbol"], "reason": "daily loss limit reached: no new ideas today"})
            continue
        room_loss = min(f["max_loss_per_trade"], lim["remaining_risk"])
        z = size_trade(s["entry"], s["stop"], f["capital"], room_loss, f["max_position_pct"])
        if not z or z["shares"] < 1:
            skipped.append({"symbol": s["symbol"], "reason": "one share already risks more than Rs %.0f, or costs more than the cash limit (stop %.2f from entry %.2f)" % (room_loss, s["risk_per_share"], s["entry"])})
            continue
        d_ = s.get("d", 1)                                   # costs at the first target and at the stop, for the position actually sized
        c_t = sc.estimate_charges(s["entry"], s["target1"], z["shares"], f["charges"]) if d_ == 1 else sc.estimate_charges(s["target1"], s["entry"], z["shares"], f["charges"])
        c_s = sc.estimate_charges(s["entry"], s["stop"], z["shares"], f["charges"]) if d_ == 1 else sc.estimate_charges(s["stop"], s["entry"], z["shares"], f["charges"])
        gross_t = abs(s["target1"] - s["entry"]) * z["shares"]
        if gross_t <= 0 or c_t / gross_t > INTRADAY_MAX_CHARGE_SHARE:
            skipped.append({"symbol": s["symbol"], "reason": "costs would take %.0f%% of the profit at the first target (limit %.0f%%): too small a position for the charges" % (100.0 * c_t / gross_t if gross_t > 0 else 100, 100 * INTRADAY_MAX_CHARGE_SHARE)})
            continue
        net_reward, net_risk = gross_t - c_t, abs(s["entry"] - s["stop"]) * z["shares"] + c_s
        s["charges_t1"], s["charges_stop"], s["net_rr1"] = round(c_t, 2), round(c_s, 2), round(net_reward / net_risk, 2) if net_risk > 0 else None
        if s["net_rr1"] is None or s["net_rr1"] < INTRADAY_MIN_NET_RR:
            skipped.append({"symbol": s["symbol"], "reason": "after about Rs %.0f of charges the first target pays only %s for each 1 risked (needs %.2f): the stop is too tight for the costs" % (c_t, "n/a" if s["net_rr1"] is None else "%.2f" % s["net_rr1"], INTRADAY_MIN_NET_RR)})
            continue
        s["reasons"] = list(s["reasons"]) + ["After about Rs %.0f of charges, the first target pays %.2f for each 1 risked (before costs: %.2f)" % (c_t, s["net_rr1"] or 0, s["rr1"])]
        s.update(z, status="OK", atr_mult=cfg["atr_mult"], flat_by=cfg["flat_by"], classic_orb_confirmed=s["symbol"] in classic, signal_hhmm=s["signal_time"].strftime("%H:%M"),
                 signal_time=s["signal_time"].isoformat(timespec="minutes"), bar_start=s["bar_start"].isoformat(timespec="minutes"),
                 reason=" | ".join(s["reasons"]), confidence=s["score"], confidence_note="Rank score 0-100 built from the parts shown. It is NOT a probability of success.")
        s["rr1_check"] = s["rr1"] >= settings["risk"]["min_rr"]
        if evidence and evidence.get(s["strategy_code"]):
            s["evidence"] = evidence[s["strategy_code"]]
        recs.append(s)
        s.pop("d", None)
    cap = settings["risk"]["max_recommendations"]
    extra = recs[cap:]
    recs = recs[:cap]
    for e in extra:
        skipped.append({"symbol": e["symbol"], "reason": "below the top %d (max_recommendations)" % cap})
    # open-risk budget: never recommend more total risk than the day's remaining loss budget
    budget, kept = lim["remaining_risk"], []
    for r in recs:
        if r["max_loss"] <= budget + 1e-9:
            budget -= r["max_loss"]
            kept.append(r)
        else:
            skipped.append({"symbol": r["symbol"], "reason": "together the ideas would risk more than today's remaining loss budget (Rs %.0f)" % lim["remaining_risk"]})
    for n, r in enumerate(kept, 1):
        r["n"] = n
    counts.update(recommended=len(kept), skipped=len(skipped))
    return dict(base, status="ok", recs=kept, skipped=skipped[:60], indices=idx, breadth=br, counts=counts, reviewed=dict(list(reviewed.items())[:200]), data_as_of=newest.isoformat(timespec="minutes") if newest else None,
                message="%d ideas from %d shortlisted stocks." % (len(kept), len(short)))
