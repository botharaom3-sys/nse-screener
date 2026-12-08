"""Paper trading and trade journal. Nothing here ever contacts a broker or places an order."""
import datetime
from typing import Dict, Optional, Tuple

from .. import engine_bridge as eb
from .. import intraday_plus as ip
from .. import settings_store as ss
from ..db import Paper, session
from . import sim

sc, swing, up = eb.sc, eb.swing, eb.up
IST = datetime.timedelta(hours=5, minutes=30)


def ist_day(now_utc) -> str:
    return (now_utc + IST).date().isoformat()


def today_limits(settings: Dict, now_utc) -> Dict:
    """Risk already used today (paper trades): closed P&L, risk still open, and what is left before max_daily_loss."""
    day = ist_day(now_utc)
    r = settings["risk"]
    with session() as s:
        rows = s.query(Paper).filter(Paper.kind == "intraday", Paper.trade_day == day).all()
    closed_net = sum(p.net or 0.0 for p in rows if p.status == "CLOSED")
    open_risk = sum(p.max_loss for p in rows if p.status == "OPEN")
    remaining = r["max_daily_loss"] + min(0.0, closed_net) - open_risk
    return {"day": day, "trades_today": len(rows), "closed_net": round(closed_net, 2), "open_risk": round(open_risk, 2),
            "remaining_risk": round(max(0.0, remaining), 2), "max_daily_loss": r["max_daily_loss"],
            "limit_hit": remaining <= 0 or (closed_net <= -r["max_daily_loss"]),
            "trades_left": max(0, r["max_trades_per_day"] - len(rows))}


def log_recommendation(rec: Dict, kind: str, settings: Dict, now_utc, note: str = "") -> Tuple[Optional[Paper], Optional[str]]:
    """Add a recommendation to the paper journal, refusing anything that would break the configured limits."""
    if rec.get("status", "OK") != "OK" or not rec.get("shares"):
        return None, "this idea cannot be sized within your limits"
    day = ist_day(now_utc)
    with session() as s:
        if kind == "intraday":
            lim = today_limits(settings, now_utc)
            if lim["trades_left"] <= 0:
                return None, "limit reached: %d paper trades already logged today (max_trades_per_day)" % lim["trades_today"]
            if lim["limit_hit"]:
                return None, "daily loss limit reached: no new trades today"
            if rec["max_loss"] > lim["remaining_risk"] + 1e-9:
                return None, "this trade risks Rs %.0f but only Rs %.0f of today's loss budget is left" % (rec["max_loss"], lim["remaining_risk"])
            if s.query(Paper).filter(Paper.kind == "intraday", Paper.trade_day == day, Paper.symbol == rec["symbol"]).count():
                return None, "%s is already logged today" % rec["symbol"]
            row = Paper(kind="intraday", symbol=rec["symbol"], direction=rec["direction"], strategy=rec.get("strategy", ""), entry=rec["entry"],
                        stop=rec["stop"], target1=rec.get("target1"), target2=rec.get("target2"), shares=rec["shares"], max_loss=rec["max_loss"],
                        trade_day=day, signal_time=rec.get("signal_hhmm", ""), status="OPEN", note=note,
                        meta={"score": rec.get("score"), "rec_strategy": rec.get("strategy")})
        else:
            live = s.query(Paper).filter(Paper.kind == "swing", Paper.status.in_(["PENDING", "OPEN"])).all()
            if any(p.symbol == rec["symbol"] for p in live):
                return None, "%s already has a live paper idea" % rec["symbol"]
            if len(live) >= settings["swing"]["max_open_positions"]:
                return None, "already %d live swing paper ideas (max_open_positions)" % len(live)
            row = Paper(kind="swing", symbol=rec["symbol"], direction="BUY", strategy=rec.get("setup_label", rec.get("strategy", "")),
                        entry=rec["entry_ref"], stop=rec["stop"], target1=rec.get("target1"), target2=rec.get("target"), shares=rec["shares"],
                        max_loss=rec["max_loss"], trade_day=rec["signal_date"], status="PENDING", note=note,
                        meta={"setup": rec["setup"], "entry_type": rec["entry_type"], "trigger": rec["trigger"], "valid_days": rec["valid_days"],
                              "max_days": rec["max_days"], "atr": rec["atr"], "exit_rule": rec.get("exit_rule") or "",
                              "use_target": not rec.get("target_is_guide"), "signal_date": rec["signal_date"], "score": rec.get("score")})
        s.add(row)
        s.commit()
        return row, None


def close_manually(trade_id: int, price: float, now_utc, settings: Dict) -> Optional[str]:
    with session() as s:
        p = s.get(Paper, trade_id)
        if not p or p.status not in ("OPEN", "PENDING"):
            return "no such open paper trade"
        if p.status == "PENDING":
            p.status, p.exit_reason = "EXPIRED", "cancelled by you"
            s.commit()
            return None
        d = 1 if p.direction == "BUY" else -1
        f = ss.engine_config(settings, sc)
        gross = (price - p.entry) * p.shares * d
        ch = (sc.estimate_charges(p.entry, price, p.shares, f["charges"]) if d == 1 else sc.estimate_charges(price, p.entry, p.shares, f["charges"])) if p.kind == "intraday" \
            else swing.delivery_charges(p.entry, price, p.shares, f["delivery_charges"])
        slip = (p.entry + price) * p.shares * settings["risk"]["slippage_pct"] / 100.0
        p.exit_price, p.exit_reason, p.exit_time = price, "closed by you", (now_utc + IST).isoformat(timespec="minutes")
        p.gross, p.charges, p.net, p.status = round(gross, 2), round(ch + slip, 2), round(gross - ch - slip, 2), "CLOSED"
        s.commit()
    return None


def settle_all(client, now_utc, settings: Dict, sym_key: Dict[str, str], progress=lambda m: None) -> Dict:
    """Replay open paper trades on real candles. Intraday ones settle once flat-by has passed (or the day is over)."""
    f = ss.engine_config(settings, sc)
    flat = ip.hhmm(settings["intraday"]["flat_by"])
    today = ist_day(now_utc)
    t_now = (now_utc + IST).time()
    done, notes = 0, []
    with session() as s:
        rows = s.query(Paper).filter(Paper.status.in_(["OPEN", "PENDING"])).all()
        for p in rows:
            try:
                if p.kind == "intraday":
                    if p.trade_day == today and t_now < flat:
                        continue
                    key = sym_key.get(p.symbol)
                    if not key:
                        notes.append("%s: not in today's instrument list" % p.symbol)
                        continue
                    day = datetime.date.fromisoformat(p.trade_day)
                    series = up.fetch_5m_days(client, key, day - datetime.timedelta(days=3), day)
                    bars = ip.bars_from_series(series, (now_utc + IST).replace(second=0, microsecond=0))
                    h, m = p.signal_time.split(":")
                    start = datetime.datetime.combine(day, datetime.time(int(h), int(m)))
                    i0 = next((i for i, b in enumerate(bars) if b["start"] == start), None)
                    if i0 is None:
                        notes.append("%s: no candle at %s yet" % (p.symbol, p.signal_time))
                        continue
                    d = 1 if p.direction == "BUY" else -1
                    res = sim.simulate_trade(bars, i0, d, p.entry, p.stop, p.target1 or (p.entry + d * 1e9), p.target2 or (p.entry + d * 1e9), flat)
                    if not res or res["reason"] == "data_end" and p.trade_day == today:
                        continue
                    pnl = sim.trade_pnl(res, d, p.entry, p.shares, f["charges"], settings["risk"]["slippage_pct"], sc.estimate_charges)
                    avg = sum(fr * px for fr, px, _ in res["legs"]) / sum(fr for fr, _, _ in res["legs"])
                    p.exit_price, p.exit_reason = round(avg, 2), "+".join(r for _, _, r in res["legs"])
                    p.exit_time = bars[res["exit_index"]]["start"].isoformat(timespec="minutes")
                    p.gross, p.charges, p.net, p.status = pnl["gross"], round(pnl["charges"] + pnl["slippage"], 2), pnl["net"], "CLOSED"
                    done += 1
                else:
                    c = up.cache_load(eb.cache_dir(), p.symbol)
                    if not c or not c.get("rows"):
                        continue
                    bars = up.bars_from_rows(c["rows"], now_utc)
                    mt = p.meta
                    row = {"signal_date": mt["signal_date"], "setup": mt["setup"], "entry_type": mt["entry_type"], "trigger": mt["trigger"], "stop": p.stop,
                           "target": p.target2, "use_target": mt["use_target"], "exit_rule": mt["exit_rule"] or None,
                           "valid_days": mt["valid_days"], "max_days": mt["max_days"], "atr": mt["atr"], "shares": p.shares}
                    upd, why = swing.jsettle(row, bars, f)
                    if why:
                        notes.append("%s: %s" % (p.symbol, why))
                    st = upd.get("status")
                    if st == "CLOSED":
                        p.status, p.entry, p.exit_price = "CLOSED", upd["entry"], upd["exit"]
                        p.exit_reason, p.exit_time = upd["exit_reason"], upd["exit_date"]
                        p.gross, p.charges, p.net = upd["gross_pnl"], upd["charges"], upd["net_pnl"]
                        done += 1
                    elif st == "OPEN":
                        p.status, p.entry = "OPEN", upd["entry"]
                    elif st == "EXPIRED":
                        p.status, p.exit_reason = "EXPIRED", upd.get("exit_reason", "never triggered")
            except up.AuthError:
                raise
            except sc.ScanError as e:
                notes.append("%s: %s" % (p.symbol, e))
        s.commit()
    return {"settled": done, "notes": notes[:10]}


def to_dict(p: Paper) -> Dict:
    return {"id": p.id, "created": p.created.isoformat(), "kind": p.kind, "symbol": p.symbol, "direction": p.direction, "strategy": p.strategy,
            "entry": p.entry, "stop": p.stop, "target1": p.target1, "target2": p.target2, "shares": p.shares, "max_loss": p.max_loss,
            "trade_day": p.trade_day, "signal_time": p.signal_time, "status": p.status, "exit_price": p.exit_price, "exit_reason": p.exit_reason,
            "exit_time": p.exit_time, "gross": p.gross, "charges": p.charges, "net": p.net, "note": p.note}


def summary(settings: Dict) -> Dict:
    with session() as s:
        rows = s.query(Paper).all()
    closed = [p for p in rows if p.status == "CLOSED"]
    trades = [{"net": p.net, "date": (p.exit_time or p.trade_day)[:10], "time": p.exit_time[11:16] if p.exit_time and len(p.exit_time) > 10 else "",
               "R": (p.net / p.max_loss) if p.max_loss else None} for p in closed]
    st = sim.trade_stats(trades, settings["risk"]["capital"])
    by: Dict[str, Dict] = {}
    for p in closed:
        b = by.setdefault(p.strategy or "-", {"n": 0, "net": 0.0, "wins": 0})
        b["n"] += 1
        b["net"] = round(b["net"] + (p.net or 0), 2)
        b["wins"] += 1 if (p.net or 0) > 0 else 0
    return {"total": len(rows), "open": sum(1 for p in rows if p.status in ("OPEN", "PENDING")), "closed": len(closed), "stats": st,
            "by_strategy": by, "note": "Fewer than 30 closed trades says almost nothing. Paper results also skip real-world slippage and missed fills." if len(closed) < 30 else ""}
