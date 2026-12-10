"""Sector rotation: which NSE sectors are beating the Nifty, and is that getting better or worse?

For each sector index: return over 1 month (21 sessions) and 3 months (63 sessions), minus the Nifty's return over the same days.
  LEADING     beating the Nifty over 1 and 3 months          -> favour ideas from here
  IMPROVING   still behind over 3 months, ahead over 1 month -> early, watch
  WEAKENING   ahead over 3 months, behind over 1 month        -> be careful, leadership is fading
  LAGGING     behind over both                                -> avoid long ideas from here
Free Yahoo index data. A sector that fails to load is listed as failed, never guessed.
"""
from typing import Callable, Dict, List, Optional

SECTORS = (("Bank", "^NSEBANK"), ("IT", "^CNXIT"), ("Auto", "^CNXAUTO"), ("Pharma", "^CNXPHARMA"), ("FMCG", "^CNXFMCG"), ("Metal", "^CNXMETAL"),
           ("Energy", "^CNXENERGY"), ("Realty", "^CNXREALTY"), ("Infra", "^CNXINFRA"), ("PSU Bank", "^CNXPSUBANK"), ("Media", "^CNXMEDIA"))
NIFTY = "^NSEI"


def _ret(closes: List[float], n: int) -> Optional[float]:
    if len(closes) <= n or closes[-1 - n] <= 0:
        return None
    return (closes[-1] / closes[-1 - n] - 1.0) * 100.0


def classify(rs1: float, rs3: float) -> str:
    if rs1 > 0 and rs3 > 0:
        return "LEADING"
    if rs1 > 0:
        return "IMPROVING"
    if rs3 > 0:
        return "WEAKENING"
    return "LAGGING"


def compute(closes_by_sector: Dict[str, List[float]], nifty: List[float]) -> Dict:
    n1, n3 = _ret(nifty, 21), _ret(nifty, 63)
    rows = []
    for name, c in closes_by_sector.items():
        r1, r3 = _ret(c, 21), _ret(c, 63)
        if None in (r1, r3, n1, n3):
            continue
        rs1, rs3 = r1 - n1, r3 - n3
        rows.append({"sector": name, "ret_1m": round(r1, 1), "ret_3m": round(r3, 1), "rs_1m": round(rs1, 1), "rs_3m": round(rs3, 1),
                     "score": round(0.5 * rs1 + 0.5 * rs3, 1), "state": classify(rs1, rs3)})
    rows.sort(key=lambda r: -r["score"])
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return {"nifty_1m": None if n1 is None else round(n1, 1), "nifty_3m": None if n3 is None else round(n3, 1), "rows": rows}


def build(load: Callable[[str], List[float]], log: Callable[[str], None] = lambda m: None) -> Dict:
    """load(yahoo_symbol) -> list of daily closes, oldest first. Raises on failure."""
    nifty = load(NIFTY)
    closes, failed = {}, []
    for name, sym in SECTORS:
        try:
            c = load(sym)
            if len(c) < 70:
                raise ValueError("only %d days of data" % len(c))
            closes[name] = c
        except Exception as e:
            failed.append(name)
            log("  sector %s failed: %s" % (name, e))
    doc = compute(closes, nifty)
    doc["failed"] = failed
    doc["loaded"] = len(doc["rows"])
    doc["total"] = len(SECTORS)
    doc["note"] = ("Return over the last 21 and 63 trading days, minus the Nifty's. Sector tags are not attached to individual stocks here: "
                   "check which sector an idea belongs to and prefer LEADING sectors for long ideas.")
    return doc
