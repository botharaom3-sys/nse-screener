"""Automatic forward-test journal (paper trading), kept in site/data/journal.json between scans.

Every idea the screener shows is logged ONCE. Later scans replay what the market did after the idea and record the result in R
(multiples of the planned risk), with costs. Nothing here places an order and nothing here changes which ideas are shown.

Replay rules (fixed, conservative, written down so the results mean something):
  SWING / POSITIONAL: the exact same replay the back-test uses (swing.simulate): buy-stop entry within the valid days, stop and target in
      the same day counts as the stop, gaps fill at the open, no chasing a big gap.
  INTRADAY: a market order at the open of the candle after the signal. Skipped if that open is already more than half the stop distance
      worse than the planned entry. Stop first if a candle touches both stop and target 1. Target 1 is the exit (the card suggests booking half there; the journal uses one simple full exit so results stay comparable). Anything still open at the
      square-off time is closed at that candle's open. Costs: charges plus slippage from your settings.
  F&O-only ideas (not in the normal list): costs are NOT modelled (futures and options costs differ), so only the gross R is used.
"""
import csv
import datetime
import hashlib
import io
import json
import math
import os
import time
import urllib.request

PATH = "journal.json"
CSV = "journal.csv"
MIN_TRADES = 30            # a result on fewer closed trades says almost nothing
COMPACT_AFTER_DAYS = 400   # finished rows older than this lose their replay recipe ('sim'); the row and its result are NEVER deleted
MAX_PENDING_DAYS = 12      # a swing idea that never triggered is closed as NO_ENTRY after this many calendar days beyond its valid window
INTRADAY_DATA_DAYS = 4     # Yahoo keeps only about 5 days of 5-minute candles


# ------------------------------------------------------------------ storage
def load(data_dir, log=lambda m: None):
    p = os.path.join(data_dir, PATH)
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        pass
    repo = os.environ.get("GITHUB_REPOSITORY", "")                      # cache lost: take the last published copy from the site itself
    if "/" in repo:
        owner, name = repo.split("/", 1)
        url = "https://%s.github.io/%s/data/%s" % (owner.lower(), name, PATH)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            doc = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8"))
            if isinstance(doc.get("trades"), dict):
                log("journal: restored %d trades from the published site" % len(doc["trades"]))
                return doc
        except Exception as e:
            log("journal: no saved copy found (%s); starting a new journal" % e)
    return {"version": 1, "created": None, "trades": {}, "fresh_start": True}


# ------------------------------------------------------------------ integrity: an old call can never be changed or removed unnoticed
FP_FIELDS = ("id", "kind", "symbol", "setup", "direction", "signal_date", "signal_time", "entry_planned", "stop", "target", "risk_ps", "qty")
DONE = ("CLOSED", "NO_ENTRY", "NO_DATA", "EXPIRED")


def fingerprint(t):
    """A short hash of the fields that define the CALL (what was recommended, when, at which levels). Results are added later and are not part of it."""
    return hashlib.sha256("|".join(str(t.get(k)) for k in FP_FIELDS).encode("utf-8")).hexdigest()[:16]


def stamp_and_verify(j):
    """Stamps every row that has no fingerprint yet, and checks every stamped row against its fingerprint.
    Returns (ids altered after logging, number stamped now). Altered rows are flagged and excluded from the statistics."""
    altered, stamped = [], 0
    for tid, t in j["trades"].items():
        fp = fingerprint(t)
        if "fp" not in t:
            t["fp"] = fp
            stamped += 1
        elif t["fp"] != fp:
            t["altered"] = True
            altered.append(tid)
    return altered, stamped


def compact_old(j, today_iso, days=COMPACT_AFTER_DAYS):
    """Old FINISHED rows drop their replay recipe to keep the file small. Nothing is deleted, and the call's own fields are untouched."""
    cut = (datetime.date.fromisoformat(today_iso) - datetime.timedelta(days=days)).isoformat()
    n = 0
    for t in j["trades"].values():
        if t.get("status") in DONE and str(t.get("signal_date", "9")) < cut and "sim" in t:
            del t["sim"]
            n += 1
    return n


def _round(x, n=2):
    return None if x is None else round(float(x), n)


# ------------------------------------------------------------------ adding ideas
def _swing_trade(r, fno_only, now_iso):
    grp = ("positional_watch" if r.get("setup") == "POSITIONAL" else "swing_watch") if r.get("watchlist") else ("positional" if r.get("setup") == "POSITIONAL" else "swing")
    return {
        "id": "S|%s|%s|%s" % (r["symbol"], r["setup"], r["signal_date"]), "kind": "swing", "group": grp, "fno": bool(r.get("fno")), "fno_only": fno_only,
        "symbol": r["symbol"], "name": r.get("name", ""), "setup": r["setup"], "direction": "BUY", "signal_date": r["signal_date"], "logged_at": now_iso,
        "grade": (r.get("research") or {}).get("grade"), "best_rank": r.get("best_rank"), "qty": r.get("shares"),
        "entry_planned": _round(r.get("trigger") or r.get("entry_ref")), "stop": _round(r["stop"]), "target": _round(r.get("target")),
        "risk_ps": _round(r.get("risk_per_share")),
        "sim": {"entry_type": r["entry_type"], "trigger": r.get("trigger"), "stop": r["stop"], "target": r.get("target"), "valid_days": r["valid_days"],
                "max_days": r["max_days"], "exit_rule": r.get("exit_rule") or None, "use_target": not r.get("target_is_guide", False), "atr": r["atr"]},
        "status": "PENDING",
    }


def _intraday_trade(r, fno_only, now_iso):
    return {
        "id": "I|%s|%s|%s|%s" % (r["symbol"], r.get("strategy_code") or r.get("strategy"), r["direction"], r["signal_time"]), "kind": "intraday", "group": "intraday",
        "fno": bool(r.get("fno")), "fno_only": fno_only, "symbol": r["symbol"], "name": r.get("name", ""), "setup": r.get("strategy_code") or r.get("strategy"),
        "direction": r["direction"], "signal_date": r["signal_time"][:10], "signal_time": r["signal_time"], "logged_at": now_iso, "grade": None,
        "score": r.get("score"), "best_rank": r.get("best_rank"), "qty": r.get("shares"), "entry_planned": _round(r["entry"]), "stop": _round(r["stop"]),
        "target": _round(r["target1"]), "target2": _round(r.get("target2")), "risk_ps": _round(r.get("risk_per_share")), "flat_by": r.get("flat_by") or "15:10",
        "status": "PENDING",
        "strict": r.get("strict"),
    }


def add_ideas(j, docs, now_iso):
    """docs: {"swing": doc, "intraday": doc, "fno_swing": doc, "fno_intraday": doc} (any may be None). Main-list ideas are logged first,
    so an idea in both lists is treated as the normal equity trade. Returns the number of new rows."""
    n = 0
    for key in ("swing", "intraday", "fno_swing", "fno_intraday"):
        doc = docs.get(key)
        if not doc or doc.get("status", "ok") != "ok":
            continue
        fno_view = key.startswith("fno_")
        for r in doc.get("recs", []):
            try:
                t = _swing_trade(r, fno_view, now_iso) if "swing" in key else _intraday_trade(r, fno_view, now_iso)
            except (KeyError, TypeError):
                continue
            old = j["trades"].get(t["id"])
            if old:
                if old.get("best_rank") is None and t.get("best_rank"):
                    old["best_rank"] = t["best_rank"]                 # a later scan may rank it
                if fno_view is False and old.get("fno_only"):         # it is also in the normal list: it is an equity trade after all
                    old.update(fno_only=False, group=t["group"], fno=t["fno"])     # only the classification changes; the original call and its levels stay exactly as logged
                continue
            j["trades"][t["id"]] = t
            n += 1
    return n


# ------------------------------------------------------------------ replay: swing
def resolve_swing(t, bars, ind, f, swing_mod):
    sig = dict(t["sim"])
    idx = next((k for k, b in enumerate(bars) if b["d"].isoformat() == t["signal_date"]), None)
    if idx is None:
        return None
    res = swing_mod.simulate(bars, ind, sig, idx, f)
    st = res["status"]
    t["checked_at"] = bars[-1]["d"].isoformat()
    if st == "EXPIRED":
        t.update(status="NO_ENTRY", note=res.get("why") or "price never reached the entry within the valid days")
    elif st == "PENDING":
        t["status"] = "PENDING"
        age = (datetime.date.fromisoformat(t["checked_at"]) - datetime.date.fromisoformat(t["signal_date"])).days
        if age > sig["valid_days"] + MAX_PENDING_DAYS:
            t.update(status="NO_ENTRY", note="price never reached the entry")
    elif st == "OPEN":
        t.update(status="OPEN", entry=res["entry"], entry_date=res["entry_date"], days=res["days"])
    else:
        t.update(status="CLOSED", entry=res["entry"], entry_date=res["entry_date"], exit=res["exit"], exit_date=res["exit_date"], reason=res["reason"],
                 days=res["days"], R=res["R"], R_net=None if t.get("fno_only") else res["R_net"])
    return t


# ------------------------------------------------------------------ replay: intraday
def _hhmm(s, default):
    try:
        h, m = (s or default).split(":")
        return datetime.time(int(h), int(m))
    except Exception:
        return datetime.time(15, 10)


def resolve_intraday(t, bars, now_ist, sc, ch, slip_pct):
    """bars: complete 5-minute bars (dict start,o,h,l,c) for any days. Returns the updated trade, or None if the day's data is not final yet."""
    d = 1 if t["direction"] == "BUY" else -1
    sig_end = datetime.datetime.fromisoformat(t["signal_time"])
    day = sig_end.date()
    day_over = now_ist.date() > day or now_ist.time() >= datetime.time(15, 35)
    if not day_over:
        return None
    flat = _hhmm(t.get("flat_by"), "15:10")
    seq = [b for b in bars if b["start"].date() == day and b["start"] >= sig_end]
    if not seq:
        return None
    entry_pl, stop, t1 = t["entry_planned"], t["stop"], t["target"]
    risk_pl = abs(entry_pl - stop)
    fill = seq[0]["o"]
    if (fill - entry_pl) * d > 0.5 * risk_pl:
        t.update(status="NO_ENTRY", note="the next candle opened more than half the stop distance beyond the entry (chasing)")
        return t
    risk = (fill - stop) * d
    if risk <= 0:
        t.update(status="NO_ENTRY", note="the next candle opened beyond the stop")
        return t
    exit_px = reason = exit_t = None
    mfe = mae = 0.0
    for k, b in enumerate(seq):
        if b["start"].time() >= flat and k > 0:
            exit_px, reason, exit_t = b["o"], "flat", b["start"]
            break
        lo_r = ((b["l"] if d == 1 else b["h"]) - fill) * d / risk              # worst point of this candle in R
        hi_r = ((b["h"] if d == 1 else b["l"]) - fill) * d / risk              # best point of this candle in R
        stop_hit = (b["l"] <= stop) if d == 1 else (b["h"] >= stop)
        tgt_hit = (b["h"] >= t1) if d == 1 else (b["l"] <= t1)
        if stop_hit:
            exit_px = min(stop, b["o"]) if d == 1 and k > 0 else max(stop, b["o"]) if d == -1 and k > 0 else stop
            reason, exit_t = "stop", b["start"]
            mae = min(mae, lo_r)
            break
        mfe, mae = max(mfe, hi_r), min(mae, lo_r)
        if tgt_hit:
            exit_px = max(t1, b["o"]) if d == 1 and k > 0 else min(t1, b["o"]) if d == -1 and k > 0 else t1
            reason, exit_t = "target", b["start"]
            break
    if exit_px is None:                                                         # ran out of candles: close at the last close
        exit_px, reason, exit_t = seq[-1]["c"], "flat", seq[-1]["start"]
    R = (exit_px - fill) * d / risk
    t.update(status="CLOSED", entry=_round(fill), entry_date=str(day), exit=_round(exit_px), exit_date=str(day), reason=reason, days=0, R=round(R, 3),
             mfe_R=round(mfe, 2), mae_R=round(mae, 2), entry_time=seq[0]["start"].strftime("%H:%M"), exit_time=exit_t.strftime("%H:%M"))
    qty = t.get("qty")
    if t.get("fno_only") or not qty:
        t["R_net"] = None
    else:
        gross = (exit_px - fill) * d * qty
        charges = sc.estimate_charges(fill, exit_px, qty, ch) if d == 1 else sc.estimate_charges(exit_px, fill, qty, ch)
        slip = (fill + exit_px) * qty * slip_pct / 100.0
        t["R_net"] = round((gross - charges - slip) / (risk * qty), 3)
    return t


# ------------------------------------------------------------------ statistics
def _stats(rows):
    xs = [(r.get("R_net") if r.get("R_net") is not None else r.get("R")) for r in rows if r.get("status") == "CLOSED" and r.get("R") is not None]
    n = len(xs)
    out = {"n": n}
    if not n:
        return out
    mean = sum(xs) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in xs) / (n - 1)) if n > 1 else 0.0
    half = 1.96 * sd / math.sqrt(n) if n > 1 else None
    wins, losses = [x for x in xs if x > 0], [x for x in xs if x <= 0]
    order = sorted((r for r in rows if r.get("status") == "CLOSED" and r.get("R") is not None), key=lambda r: (r.get("exit_date") or "", r.get("exit_time") or ""))
    cum = peak = dd = 0.0
    for r in order:
        cum += r.get("R_net") if r.get("R_net") is not None else r["R"]
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    out.update(win_pct=round(100.0 * len(wins) / n, 1), avg_R=round(mean, 3), lo=None if half is None else round(mean - half, 3), hi=None if half is None else round(mean + half, 3),
               total_R=round(sum(xs), 2), max_dd_R=round(dd, 2), profit_factor=None if not losses or sum(losses) == 0 else round(sum(wins) / -sum(losses), 2),
               avg_days=round(sum((r.get("days") or 0) for r in rows if r.get("status") == "CLOSED") / n, 1))
    out["verdict"] = _verdict(out)
    return out


def _verdict(s):
    n = s["n"]
    if n < MIN_TRADES:
        return "TOO EARLY (%d of %d closed trades)" % (n, MIN_TRADES)
    if s["avg_R"] <= 0:
        return "LOSING after costs"
    if s["lo"] is not None and s["lo"] > 0:
        return "POSITIVE so far (95%% range above zero)"
    return "NOT PROVEN (positive but the range includes zero)"


GROUPS = [("intraday", "Intraday", lambda r: r["group"] == "intraday" and not r.get("fno_only")),
          ("swing", "Swing", lambda r: r["group"] == "swing" and not r.get("fno_only")),
          ("positional", "Positional (recommended)", lambda r: r["group"] == "positional" and not r.get("fno_only")),
          ("positional_watch", "Positional watchlist", lambda r: r["group"] == "positional_watch" and not r.get("fno_only")),
          ("swing_watch", "Swing watchlist (unproven setups)", lambda r: r["group"] == "swing_watch" and not r.get("fno_only")),
          ("best", "★ Best picks only", lambda r: bool(r.get("best_rank")) and not r.get("fno_only")),
          ("fno", "F&O-only ideas (gross R, costs not modelled)", lambda r: bool(r.get("fno_only")))]


def summary(j):
    rows = [r for r in j["trades"].values() if not r.get("altered")]            # a call changed after logging is not evidence
    out = []
    for key, label, fn in GROUPS:
        sub = [r for r in rows if fn(r)]
        s = _stats([r for r in sub if r["status"] == "CLOSED"])
        s.update(key=key, label=label, logged=len(sub), open=sum(1 for r in sub if r["status"] in ("PENDING", "OPEN")), no_entry=sum(1 for r in sub if r["status"] == "NO_ENTRY"))
        if s["n"] == 0:
            s["verdict"] = "TOO EARLY (0 of %d closed trades)" % MIN_TRADES
        out.append(s)
    return out


# ------------------------------------------------------------------ the one entry point
def update(data_dir, now_utc, settings, f, sc, swing_mod, ip_mod, pause, log):
    """Log new ideas, resolve open ones, rewrite journal.json and journal.csv. Returns a one-line summary."""
    j = load(data_dir, log)
    now_ist = now_utc + datetime.timedelta(hours=5, minutes=30)
    now_iso = now_ist.isoformat(timespec="minutes")
    j["created"] = j.get("created") or now_iso
    if j.pop("fresh_start", False):
        j["restarts"] = list(j.get("restarts") or []) + [now_iso]                      # a new journal is always disclosed on the page
        log("journal: STARTED A NEW JOURNAL (no saved copy was found). Earlier history, if any, is not in it.")
    n_before = len(j["trades"])
    altered, stamped = stamp_and_verify(j)                                              # check every old call against its fingerprint BEFORE anything is added
    if altered:
        log("journal: %d call(s) were ALTERED after logging and are excluded from the statistics: %s" % (len(altered), ", ".join(altered[:5])))

    def rd(name):
        try:
            return json.load(open(os.path.join(data_dir, name), encoding="utf-8"))
        except Exception:
            return None
    docs = {"swing": rd("swing.json"), "intraday": rd("intraday.json"), "fno_swing": rd("fno_swing.json"), "fno_intraday": rd("fno_intraday.json")}
    added = add_ideas(j, docs, now_iso)

    stamp_and_verify(j)                                                                      # stamp the rows just added
    compacted = compact_old(j, now_ist.date().isoformat())                                   # old finished rows are slimmed, never deleted

    resolved = fails = 0
    ch, slip = f["charges"], settings["risk"]["slippage_pct"]
    # swing: replay on daily bars
    open_sw = {}
    for t in j["trades"].values():
        if t["kind"] == "swing" and t["status"] in ("PENDING", "OPEN"):
            open_sw.setdefault(t["symbol"], []).append(t)
    for sym, ts in open_sw.items():
        try:
            time.sleep(pause)
            bars = swing_mod.daily_bars(sc.parse_chart(sc.yahoo_get(sc.chart_path(sym, "1y", "1d")), sym), now_utc)
            ind = swing_mod.indicators(bars)
            for t in ts:
                before = t["status"]
                if resolve_swing(t, bars, ind, f, swing_mod) and t["status"] == "CLOSED" and before != "CLOSED":
                    resolved += 1
        except Exception as e:
            fails += 1
            log("journal: could not update %s: %s" % (sym, e))
    # intraday: replay on 5-minute candles once the session is over
    open_in = {}
    for t in j["trades"].values():
        if t["kind"] == "intraday" and t["status"] in ("PENDING", "OPEN"):
            open_in.setdefault(t["symbol"], []).append(t)
    for sym, ts in open_in.items():
        age = (now_ist.date() - datetime.date.fromisoformat(ts[0]["signal_date"])).days
        try:
            if all(not (now_ist.date() > datetime.date.fromisoformat(t["signal_date"]) or now_ist.time() >= datetime.time(15, 35)) for t in ts):
                continue                                                                      # session still running
            time.sleep(pause)
            bars = ip_mod.bars_from_series(sc.parse_chart(sc.yahoo_get(sc.chart_path(sym, "5d", "5m")), sym))
            for t in ts:
                got = resolve_intraday(t, bars, now_ist, sc, ch, slip)
                if got is None and age > INTRADAY_DATA_DAYS:
                    t.update(status="NO_DATA", note="the 5-minute candles for that day were no longer available")
                elif got is not None and t["status"] == "CLOSED":
                    resolved += 1
        except Exception as e:
            fails += 1
            log("journal: could not update %s: %s" % (sym, e))

    if len(j["trades"]) < n_before:
        raise RuntimeError("journal lost trades (%d before, %d after): refusing to write it" % (n_before, len(j["trades"])))
    j["integrity"] = {"checked_at": now_iso, "trades": len(j["trades"]), "altered_count": sum(1 for r in j["trades"].values() if r.get("altered")),
                      "altered_ids": [k for k, r in j["trades"].items() if r.get("altered")][:20], "stamped_now": stamped, "compacted_now": compacted}
    j["updated"] = now_iso
    j["summary"] = summary(j)
    j["method"] = __doc__.strip().split("\n\n", 1)[1].strip()
    os.makedirs(data_dir, exist_ok=True)
    with open(os.path.join(data_dir, PATH), "w", encoding="utf-8") as fh:
        json.dump(j, fh, ensure_ascii=False, separators=(",", ":"))
    write_csv(j, os.path.join(data_dir, CSV))
    closed = sum(1 for r in j["trades"].values() if r["status"] == "CLOSED")
    return "journal: %d logged (+%d new), %d closed (+%d now)%s" % (len(j["trades"]), added, closed, resolved, ", %d lookups failed" % fails if fails else "")


COLS = ["id", "kind", "group", "symbol", "setup", "direction", "signal_date", "signal_time", "grade", "score", "best_rank", "fno", "fno_only", "qty", "entry_planned", "stop", "target",
        "status", "entry", "entry_date", "exit", "exit_date", "reason", "days", "R", "R_net", "mfe_R", "mae_R", "note"]


def write_csv(j, path):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLS, extrasaction="ignore")
    w.writeheader()
    for t in sorted(j["trades"].values(), key=lambda r: (r.get("signal_date", ""), r["id"])):
        w.writerow(t)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(buf.getvalue())
