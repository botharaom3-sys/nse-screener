"""Paper journal for the hedged option-selling ideas: every suggested spread is saved at real bid/ask and followed until an exit rule fires.

Exit rules (starting points to be tested, not proven): TARGET when buying the position back costs 50% of the premium or less, STOP when it costs
double, TIME when 7 days or fewer remain. They are checked only when a scan runs, so real fills can be worse than a stop level. Nothing places an order."""
import datetime
import json
import os
import time
from typing import Callable, Dict, Optional

import option_strats as st
import options_calls as oc
import upstox_data as upx

IST = datetime.timedelta(hours=5, minutes=30)
FILE = "strategy_journal.json"
SELLS = ("bull_put_spread", "bear_call_spread", "iron_condor", "iron_butterfly")
TARGET_AT, STOP_AT, EXIT_DTE = 0.5, 2.0, 7
TIGHT_AT = 1.5                      # shadow record: the same trades with a tighter stop, for comparison only


def market_open(now_utc: datetime.datetime, holidays=()) -> bool:
    t = now_utc + IST
    return t.weekday() < 5 and t.date().isoformat() not in holidays and datetime.time(9, 20) <= t.time() <= datetime.time(15, 30)


def close_cost(legs, rows) -> Optional[float]:
    """Per share cost to close now: buy back sold legs at the ask, sell bought legs at the bid. None if any needed quote is missing."""
    by = {r["strike"]: r for r in rows}
    cost = 0.0
    for l in legs:
        q = (by.get(l["strike"]) or {}).get(l["side"].lower())
        if not q:
            return None
        bid, ask = q.get("bid") or 0.0, q.get("ask") or 0.0
        if ask <= 0 or ask < bid:
            return None
        cost += -l["qty"] * (ask if l["qty"] < 0 else bid)
    return cost


def add_new(j: Dict, doc: Dict, keys: Dict, now_utc: datetime.datetime) -> None:
    open_now = {(t["name"], t["strategy"]) for t in j["trades"].values() if t["status"] == "OPEN"}
    today = (now_utc + IST).date().isoformat()
    for u in doc.get("underlyings", []):
        for c in u.get("strategies", []):
            tid = "%s|%s|%s" % (today, u["name"], c["strategy"])
            if (c["strategy"] not in SELLS or not c.get("view_match") or c.get("flags") or c["net"] <= 0 or u["dte"] <= EXIT_DTE
                    or (u["name"], c["strategy"]) in open_now or tid in j["trades"] or u["name"] not in keys):
                continue
            j["trades"][tid] = {"name": u["name"], "key": keys[u["name"]], "strategy": c["strategy"], "label": c["label"], "opened": today,
                                "expiry": u["expiry"], "lot": u["lot"], "legs": c["legs"], "credit": c["net"], "max_loss": c["max_loss"],
                                "charges": c["costs"], "fits": c["fits"], "tight": {"status": "OPEN", "pnl": None}, "status": "OPEN", "cost": None, "pnl": None}


def track(j: Dict, get_json: Callable, tok: str, now_utc: datetime.datetime, log=lambda m: None, pause: float = 0.15) -> None:
    today = (now_utc + IST).date()
    chains: Dict = {}
    for t in j["trades"].values():
        if t["status"] != "OPEN":
            continue
        dte = (datetime.date.fromisoformat(t["expiry"]) - today).days
        if dte < 0:
            t["status"], t["closed"], t["pnl"] = "UNRESOLVED", today.isoformat(), None      # never invent an exit price
            if t.get("tight", {}).get("status") == "OPEN":
                t["tight"]["status"] = "UNRESOLVED"
            continue
        k = (t["key"], t["expiry"])
        try:
            if k not in chains:
                url = upx.API + "/v2/option/chain?" + upx.urllib.parse.urlencode({"instrument_key": k[0], "expiry_date": k[1]}, safe="|")
                chains[k] = oc.parse_chain(get_json(url, tok))["rows"]
                time.sleep(pause)
        except upx.UpstoxError as e:
            log("  selling journal %s: %s" % (t["name"], e))
            continue
        cost = close_cost(t["legs"], chains[k])
        if cost is None:
            continue
        t["cost"] = round(cost, 2)
        t["pnl"] = round((t["credit"] - cost) * t["lot"] - t["charges"])
        why = "TARGET" if cost <= t["credit"] * TARGET_AT else "STOP" if cost >= t["credit"] * STOP_AT else "TIME" if dte <= EXIT_DTE else None
        if why:
            t["status"], t["closed"] = why, today.isoformat()
        s = t.get("tight")
        if s and s["status"] == "OPEN":
            w = "STOP" if cost >= t["credit"] * TIGHT_AT else why
            if w:
                s["status"], s["pnl"] = w, t["pnl"]


def summary(j: Dict) -> Dict:
    done = [t["pnl"] for t in j["trades"].values() if t["status"] in ("TARGET", "STOP", "TIME")]
    wins, losses = [p for p in done if p > 0], [p for p in done if p <= 0]
    return {"closed": len(done), "wins": len(wins), "net": sum(done), "avg_win": round(sum(wins) / len(wins)) if wins else None,
            "avg_loss": round(sum(losses) / len(losses)) if losses else None,
            "open": sum(1 for t in j["trades"].values() if t["status"] == "OPEN"),
            "unresolved": sum(1 for t in j["trades"].values() if t["status"] == "UNRESOLVED")}


def compare(j: Dict) -> Dict:
    """Both stops on exactly the same trades: only those where both records have closed."""
    ex = ("TARGET", "STOP", "TIME")
    both = [t for t in j["trades"].values() if t["status"] in ex and t.get("tight", {}).get("status") in ex]
    res = lambda v: {"wins": sum(1 for p in v if p > 0), "net": sum(v)}
    return {"n": len(both), "wide": res([t["pnl"] for t in both]), "tight": res([t["tight"]["pnl"] for t in both])}


def update(data_dir: str, doc: Dict, keys: Dict, get_json: Callable, tok: str, now_utc: datetime.datetime, holidays=(), log=lambda m: None) -> Dict:
    """Returns {'summary', 'trades'} for the page. An unreadable journal file is never overwritten."""
    path = os.path.join(data_dir, FILE)
    j = {"trades": {}}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                j = json.load(f)
            assert isinstance(j["trades"], dict)
        except (OSError, ValueError, KeyError, TypeError, AssertionError):
            return {"error": "the selling journal file is damaged; it was left untouched"}
    if market_open(now_utc, holidays):                        # quotes outside market hours are not tradable prices
        track(j, get_json, tok, now_utc, log)
        add_new(j, doc, keys, now_utc)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(j, f)
        os.replace(path + ".tmp", path)
    return {"summary": summary(j), "compare": compare(j), "trades": sorted(j["trades"].values(), key=lambda t: (t["status"] != "OPEN", t["opened"]))[:40]}
