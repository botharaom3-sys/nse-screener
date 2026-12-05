"""journal.py: the paper-trade journal of nse-day-scanner.

A paper trade is a note in trades.csv: what the scanner suggested, at what price.
Nothing here talks to a broker. `settle` replays the day's 5-minute bars to see
whether the stop, the target or the flat-by time came first, then subtracts an
estimate of charges, so the P&L you read is closer to what a real trade would net.
"""
import csv
import datetime
import os

import scanner as sc

COLS = ["id", "date", "symbol", "signal_time", "entry", "stop", "target", "shares", "cost", "max_loss",
        "status", "exit_price", "exit_time", "exit_reason", "gross_pnl", "charges", "net_pnl"]
NUM = {"entry", "stop", "target", "cost", "max_loss", "exit_price", "gross_pnl", "charges", "net_pnl"}


def load(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r["id"] = int(r["id"])
        r["shares"] = int(r["shares"])
        for k in NUM:
            r[k] = float(r[k]) if r.get(k, "") != "" else None
    return rows


def save(path, rows):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in COLS})


def risk_guard(rows, day, cfg):
    """(ok, reason). Today's limits: trades per day, and stop-for-the-day after the loss limit."""
    today = [r for r in rows if r["date"] == day]
    if len(today) >= cfg["max_trades_per_day"]:
        return False, "limit reached: %d trades already logged today (max_trades_per_day)" % len(today)
    net = sum(r["net_pnl"] for r in today if r["status"] == "CLOSED" and r["net_pnl"] is not None)
    if net <= -cfg["max_daily_loss"]:
        return False, "daily loss limit hit: net %s today (max_daily_loss %s). Stop for the day." % (
            sc.inr(net), sc.inr(cfg["max_daily_loss"]))
    still_open = sum(r["max_loss"] for r in today if r["status"] == "OPEN")
    if net - still_open <= -cfg["max_daily_loss"]:
        return False, "open trades could already take you past the daily loss limit"
    return True, ""


def add_trade(rows, hit, day, cfg):
    """Append an OPEN paper trade for a scanner hit. Returns (row, None) or (None, why)."""
    if not hit.get("shares"):
        return None, "%s cannot be sized: even 1 share risks more than your max loss, or costs more than your cash" % hit["symbol"]
    if any(r["date"] == day and r["symbol"] == hit["symbol"] for r in rows):
        return None, "%s is already logged today" % hit["symbol"]
    ok, why = risk_guard(rows, day, cfg)
    if not ok:
        return None, why
    row = {"id": max([r["id"] for r in rows] or [0]) + 1, "date": day, "symbol": hit["symbol"],
           "signal_time": hit["at"], "entry": hit["price"], "stop": hit["stop"], "target": hit["target_1R"],
           "shares": hit["shares"], "cost": hit["cost"], "max_loss": hit["max_loss"], "status": "OPEN"}
    rows.append(row)
    return row, None


def settle_trade(trade, bars, flat_by, ch):
    """Walk the bars after the signal. -> (update dict, None) or (None, why it cannot be settled yet).
    Stop and target in the SAME bar counts as the stop (the cautious reading). A stop fills at the
    stop price here; in a fast market or across a gap a real stop can fill worse."""
    day = datetime.date.fromisoformat(trade["date"])
    h, m = trade["signal_time"].split(":")
    start = datetime.datetime.combine(day, datetime.time(int(h), int(m)))
    flat = datetime.datetime.combine(day, flat_by)
    if flat_by.minute % sc.BAR_MIN:
        raise sc.ScanError("flat_by must be on a 5-minute mark, like 15:10")
    if start >= flat:
        return None, "signal came at or after the flat-by time"
    by = {b["start"]: b for b in bars}
    exit_price = exit_reason = exit_at = None
    t = start
    while t + datetime.timedelta(minutes=sc.BAR_MIN) <= flat:
        b = by.get(t)
        end = t + datetime.timedelta(minutes=sc.BAR_MIN)
        if b is None:
            return None, "no bar for %s yet (day not finished, or Yahoo is missing it)" % t.strftime("%H:%M")
        if b["l"] is None or b["h"] is None:
            return None, "bar %s has no high/low" % t.strftime("%H:%M")
        if b["l"] <= trade["stop"]:
            exit_price, exit_reason, exit_at = trade["stop"], "stop", end
            break
        if b["h"] >= trade["target"]:
            exit_price, exit_reason, exit_at = trade["target"], "target", end
            break
        if end == flat:
            exit_price, exit_reason, exit_at = round(b["c"], 2), "flat_by", end
            break
        t = end
    gross = round((exit_price - trade["entry"]) * trade["shares"], 2)
    charges = sc.estimate_charges(trade["entry"], exit_price, trade["shares"], ch)
    return {"status": "CLOSED", "exit_price": exit_price, "exit_time": exit_at.strftime("%H:%M"),
            "exit_reason": exit_reason, "gross_pnl": gross, "charges": charges,
            "net_pnl": round(gross - charges, 2)}, None


def summary(rows):
    closed = [r for r in rows if r["status"] == "CLOSED"]
    out = {"trades": len(rows), "open": len(rows) - len(closed), "closed": len(closed)}
    if not closed:
        return out
    wins = [r for r in closed if r["net_pnl"] > 0]
    losses = [r for r in closed if r["net_pnl"] <= 0]
    out.update({
        "wins": len(wins), "losses": len(losses),
        "win_rate": round(100.0 * len(wins) / len(closed), 1),
        "gross": round(sum(r["gross_pnl"] for r in closed), 2),
        "charges": round(sum(r["charges"] for r in closed), 2),
        "net": round(sum(r["net_pnl"] for r in closed), 2),
        "avg_win": round(sum(r["net_pnl"] for r in wins) / len(wins), 2) if wins else 0.0,
        "avg_loss": round(sum(r["net_pnl"] for r in losses) / len(losses), 2) if losses else 0.0,
        "by_exit": {k: sum(1 for r in closed if r["exit_reason"] == k) for k in ("target", "stop", "flat_by")},
    })
    return out
