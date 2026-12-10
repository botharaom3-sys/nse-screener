"""Strategy-wise historical testing, with costs and slippage.

SWING: the notebook's own back-test (every setup on every day of every stock, matched control trades, no peeking) - unchanged - plus
       an equity curve, drawdown and profit factor built from its trades.
INTRADAY: the new multi-signal engine replayed bar by bar on up to ~a month of 5-minute candles (all Upstox allows per request):
       signal on a CLOSED bar, entry at the NEXT bar's open, ATR stop, partial profit at Target 1, flat by 15:10, charges and slippage deducted.
Every statistic is on past data. None of it is evidence that a strategy will be profitable.
"""
import datetime
import types
from typing import Callable, Dict, List

from .. import engine_bridge as eb
from .. import intraday_plus as ip
from .. import settings_store as ss
from .sizing import size_trade
from . import m5cache, sim

sc, swing, up, run = eb.sc, eb.swing, eb.up, eb.engine_run
IST = datetime.timedelta(hours=5, minutes=30)


def run_swing(client, now_utc, settings: Dict, progress: Callable[[str], None] = lambda m: None, years: str = "5y") -> Dict:
    f = ss.engine_config(settings, sc)
    sw = f["swing"]
    a = types.SimpleNamespace(symbols=None, limit=None, no_sync=False)
    liquid, _, idx_bars, info = run.swing_data_upstox(a, f, client, now_utc, swing.WARMUP + 50)
    order = sorted(liquid, key=lambda s: -run.avg_value20(liquid[s]))[:sw["backtest_top"]]
    bars_by = {s: run.trim_years(liquid[s], now_utc, years) for s in order}
    bars_by = {s: b for s, b in bars_by.items() if len(b) >= swing.WARMUP + 50}
    if len(bars_by) < 20:
        raise sc.ScanError("only %d stocks have enough cached history; the relative-strength rank needs at least 20. Run the history download first." % len(bars_by))
    regime = swing.regime_series(idx_bars) if idx_bars else None
    progress("Replaying every setup on every day for %d stocks..." % len(bars_by))
    ctl: Dict = {}
    res = swing.backtest(bars_by, f, regime=regime, progress=progress, controls=ctl, range_regime=swing.range_series(idx_bars) if idx_bars else None)
    eff = ss.effective_max_loss(settings)
    doc = {"as_of": (now_utc + IST).strftime("%Y-%m-%d %H:%M"), "stocks": len(bars_by), "range": years, "regime_filter_used": regime is not None, "setups": {}}
    out = {}
    for name, trades in res.items():
        st = swing.stats(trades, ctl.get(name))
        v = swing.verdict(st, f)
        doc["setups"][name] = {"stats": st, "verdict": v}
        rows = [{"net": t["R_net"] * eff, "R": t["R_net"], "date": t["exit_date"]} for t in trades]
        out[name] = {"label": swing.SETUP_LABEL[name], "engine": st, "verdict": v, "curve_stats": sim.trade_stats(rows, settings["risk"]["capital"])}
    sc.write_json(doc, eb.engine_run.SWING_STATS)           # the swing screen reads this file as its 'evidence'
    return {"kind": "swing", "as_of": doc["as_of"], "params": {"stocks": len(bars_by), "range": years, "cost_roundtrip_pct": sw["cost_roundtrip_pct"],
            "slippage_pct_per_side": sw["slippage_pct_per_side"], "rupees_per_R": eff, "regime_filter": regime is not None}, "strategies": out,
            "notes": ["Long-only, delivery (CNC) trades, daily bars, one open trade per stock per setup.",
                      "Rupee curve = result in R x your max loss per trade (%.0f). Trades are treated one at a time, not as a portfolio with position limits." % eff,
                      "Today's NSE list only: stocks that later vanished are missing, which flatters results.",
                      "PASSED means: 100+ trades, positive in both halves of history, and an edge over matched control trades. It means 'did not fail', not 'will work'."]}


def _verdict(st: Dict) -> str:
    if st.get("n", 0) < 100:
        return "TOO FEW TRADES"
    if st["net"] <= 0:
        return "LOSING IN THIS TEST"
    if st["net"] > 0 and (st.get("profit_factor") or 0) >= 1.2 and (st.get("t_stat") or 0) >= 2.0:
        return "POSITIVE - NOT PROVEN"
    return "NOT PROVEN"


def run_intraday(client, now_utc, settings: Dict, progress: Callable[[str], None] = lambda m: None, sessions: int = 20, top: int = 40) -> Dict:
    f = ss.engine_config(settings, sc)
    cfg = ss.intraday_cfg(settings)
    slip = settings["risk"]["slippage_pct"]
    flat = ip.hhmm(cfg["flat_by"])
    today = (now_utc + IST).date()
    inst = up.load_instruments(eb.cache_dir(), now_utc)
    ranked = []
    for i in inst:
        c = up.cache_load(eb.cache_dir(), i["symbol"])
        if c and c.get("rows") and f["min_price"] <= c["rows"][-1][4] <= f["max_price"]:
            ranked.append((up.avg_traded_value(c["rows"]), i))
    ranked.sort(key=lambda x: -x[0])
    chosen = [i for tv, i in ranked if tv >= f["min_value"] * 4][:top] or [i for _, i in ranked[:top]]
    if not chosen:
        raise sc.ScanError("no cached daily history to rank stocks by liquidity: run the history download first")
    days_back = min(30, int(sessions * 7 / 5) + 3)
    trades: List[Dict] = []
    stats_skip = {"sizing": 0, "no_next_bar": 0}
    stocks_used = 0
    for n, ins in enumerate(chosen):
        try:
            series = m5cache.load_history(client, ins["key"], today, days_back)
        except up.AuthError:
            raise
        except sc.ScanError:
            continue
        bars = ip.bars_from_series(series, (now_utc + IST).replace(second=0, microsecond=0))
        if len(bars) < 200:
            continue
        stocks_used += 1
        ind = ip.prepare(bars, cfg)
        day_list = ind["day_list"][-sessions:]
        n_range = cfg["or_minutes"] // ip.BAR_MIN
        for day in day_list:
            if day == today and (now_utc + IST).time() < flat:
                continue                                          # today is not finished
            f0 = ind["first"][day]
            end = ind["first"][day_list[day_list.index(day) + 1]] if day != day_list[-1] else len(bars)
            for k in range(f0 + n_range, end - 1):
                sig, _ = ip.evaluate(bars, ind, k, cfg, None)
                if not sig:
                    continue
                nxt = bars[k + 1]
                if nxt["start"].date() != day or nxt["start"].time() >= flat:
                    stats_skip["no_next_bar"] += 1
                    break
                d = sig["d"]
                entry = round(nxt["o"], 2)
                risk = sig["risk_per_share"]
                stop = round(entry - d * risk, 2)
                t1 = round(entry + d * sig["rr1"] * risk, 2)
                t2 = round(entry + d * sig["rr2"] * risk, 2)
                z = size_trade(entry, stop, f["capital"], f["max_loss_per_trade"], f["max_position_pct"])
                if not z or z["shares"] < 1:
                    stats_skip["sizing"] += 1
                    break
                res = sim.simulate_trade(bars, k + 1, d, entry, stop, t1, t2, flat)
                if not res:
                    break
                pnl = sim.trade_pnl(res, d, entry, z["shares"], f["charges"], slip, sc.estimate_charges)
                trades.append({"date": day.isoformat(), "time": nxt["start"].strftime("%H:%M"), "symbol": ins["symbol"], "code": sig["strategy_code"],
                               "strategy": sig["strategy"], "side": sig["direction"], "net": pnl["net"], "R": round(pnl["net"] / max(z["max_loss"], 0.01), 3),
                               "reason": res["reason"]})
                break                                             # one trade per stock per day
        if (n + 1) % 10 == 0:
            progress("  %d of %d stocks replayed" % (n + 1, len(chosen)))
    cap = settings["risk"]["capital"]
    by = {}
    for code, name in ip.STRATEGY_NAMES.items():
        sub = [t for t in trades if t["code"] == code]
        st = sim.trade_stats(sub, cap)
        by[code] = {"label": name, "stats": st, "verdict": _verdict(st) if st.get("n") else "NO TRADES"}
    allst = sim.trade_stats(trades, cap)
    sides = {s: sim.trade_stats([t for t in trades if t["side"] == s], cap) for s in ("BUY", "SELL")}
    exits: Dict[str, int] = {}
    for t in trades:
        exits[t["reason"]] = exits.get(t["reason"], 0) + 1
    return {"kind": "intraday", "as_of": (now_utc + IST).strftime("%Y-%m-%d %H:%M"),
            "params": {"sessions": sessions, "stocks_tested": stocks_used, "stocks_requested": len(chosen), "capital": cap, "max_loss_per_trade": f["max_loss_per_trade"],
                       "slippage_pct_per_side": slip, "entry": "next bar open after a closed-bar signal", "exit": "ATR stop, 50%% at Target 1 then stop to entry, rest at Target 2 or flat by %s" % cfg["flat_by"]},
            "strategies": by, "all": dict(allst, verdict=_verdict(allst) if allst.get("n") else "NO TRADES"), "sides": sides, "exits": exits, "skipped": stats_skip,
            "notes": ["Only the last ~%d sessions are tested: Upstox serves about a month of 5-minute candles per request. That is a SMALL sample." % sessions,
                      "Each stock-day is tested alone (first signal only); daily loss limits and position limits are not applied across stocks.",
                      "Charges use the intraday rates in the engine's config plus %.2f%% slippage per side. Real fills in fast markets can be worse." % slip,
                      "The liquid stocks tested are today's list: survivorship bias flatters results."]}


def evidence_from(result: Dict) -> Dict:
    """Compact per-strategy evidence to print next to live ideas."""
    out = {}
    for code, v in (result.get("strategies") or {}).items():
        st = v["stats"]
        if st.get("n"):
            out[code] = {"n": st["n"], "win_pct": st["win_pct"], "exp_R": st.get("exp_R"), "profit_factor": st.get("profit_factor"), "verdict": v["verdict"], "as_of": result["as_of"]}
    return out
