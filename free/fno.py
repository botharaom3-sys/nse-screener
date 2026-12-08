"""F&O (futures and options) stock list and lot sizes.

Primary source: NSE's own file fo_mktlots.csv, downloaded each time the scan runs.
Fallback: free/fno_backup.csv (a snapshot from late 2026; it can be out of date, and the site says so when it is used).
Nothing here places an order. Lot sizes change: always confirm the contract in your broker.
"""
import csv
import io
import os
import re
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BACKUP = os.path.join(HERE, "fno_backup.csv")
NSE_URLS = ["https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"]
INDICES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "NIFTYIT", "SENSEX", "BANKEX"}
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
           "Accept": "text/csv,*/*", "Accept-Language": "en-US,en;q=0.9", "Referer": "https://www.nseindia.com/"}


def parse_nse_csv(text):
    """NSE file: header row with UNDERLYING, SYMBOL, then one column per expiry month (current month first).
    Returns {SYMBOL: lot_size} for stocks only (indices skipped). Raises ValueError if it does not look right."""
    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
    hdr_i = next((k for k, r in enumerate(rows) if any(c.strip().upper() == "SYMBOL" for c in r)), None)
    if hdr_i is None:
        raise ValueError("no SYMBOL column")
    hdr = [c.strip().upper() for c in rows[hdr_i]]
    si = hdr.index("SYMBOL")
    lot_cols = [k for k in range(si + 1, len(hdr)) if hdr[k]]
    if not lot_cols:
        raise ValueError("no lot-size columns")
    out = {}
    for r in rows[hdr_i + 1:]:
        if len(r) <= si:
            continue
        sym = r[si].strip().upper()
        if not sym or sym in INDICES:
            continue
        lot = None
        for k in lot_cols:                                  # first month column that holds a number = nearest contract
            if k < len(r) and re.fullmatch(r"\d+", r[k].strip().replace(",", "")):
                lot = int(r[k].strip().replace(",", ""))
                break
        if lot and lot > 0:
            out[sym] = lot
    if len(out) < 100:                                      # NSE lists 200+ stocks: fewer means a wrong or partial file
        raise ValueError("only %d stocks parsed" % len(out))
    return out


def load_backup():
    out = {}
    with open(BACKUP, encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            lot = (r.get("lot_size") or "").strip()
            out[r["symbol"].strip().upper()] = int(lot) if lot.isdigit() else None
    return out


def load(log=lambda m: None, fetch=None):
    """-> {"symbols": {SYM: lot or None}, "source": "NSE" | "backup", "note": str}"""
    fetch = fetch or (lambda url: urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=25).read().decode("utf-8", "replace"))
    for url in NSE_URLS:
        try:
            got = parse_nse_csv(fetch(url))
            log("F&O list: %d stocks from NSE" % len(got))
            return {"symbols": got, "source": "NSE", "note": "Official NSE list, downloaded during this scan."}
        except Exception as e:                              # blocked, changed format, offline: use the backup, say so
            log("F&O list: NSE download failed (%s); using the backup list" % e)
    got = load_backup()
    return {"symbols": got, "source": "backup",
            "note": "NSE's list could not be downloaded, so a saved copy from late 2026 was used. Stocks may have joined or left F&O and lot sizes may have changed. Confirm in your broker."}


def tag(recs, fno, risk_cap, kind):
    """Adds F&O facts to each idea in place. kind 'intraday' | 'swing'. Never changes whether an idea is recommended."""
    syms = fno["symbols"]
    for r in recs:
        sym = str(r.get("symbol", "")).upper()
        r["fno"] = sym in syms
        if not r["fno"]:
            continue
        lot = syms[sym]
        r["lot_size"] = lot
        risk = r.get("risk_per_share")
        if lot and risk:
            lot_risk = round(lot * float(risk), 2)
            r["fno_lot_risk"] = lot_risk
            r["fno_lot_fits"] = lot_risk <= risk_cap
            r["fno_note"] = ("One F&O lot is %d shares: if stopped out it loses about Rs %s, %s your limit of Rs %s per idea. "
                             "Futures also need margin and options need premium; neither is checked here." % (
                                 lot, format(lot_risk, ",.0f"), "within" if lot_risk <= risk_cap else "ABOVE", format(risk_cap, ",.0f")))
        else:
            r["fno_note"] = "In the F&O list, but its lot size is not known here. Check the contract in your broker."
    return recs


def as_lot(recs, fno):
    """F&O view: show every idea for ONE lot, whatever your capital. Quality rules were already applied by the scan; only the
    capital and per-trade loss limits are ignored. Rewrites the money fields (and the money sentences in the research card) for one lot."""
    syms = fno["symbols"]
    for r in recs:
        sym = str(r.get("symbol", "")).upper()
        lot = syms.get(sym)
        ref = r.get("entry_ref") or r.get("entry")
        rps = r.get("risk_per_share")
        old = r.get("shares") or 0
        r["fno"], r["lot_size"], r["lot_view"], r["fno_lot_fits"] = True, lot, True, None
        if not (lot and ref and rps):
            r["shares"], r["cost"], r["max_loss"] = None, None, None          # never show a size that was computed for a different account
            r["fno_note"] = "In the F&O list, but its lot size is not known here, so the quantity and money at risk are not shown. Check the contract in your broker."
            if r.get("research"):
                R = r["research"]
                R["planned_loss"], R["stress_loss"], R["size_note"] = None, None, ""
                R["checks"] = [c for c in R.get("checks", []) if c.get("id") not in ("gap_size", "liquidity")]
            continue
        r["shares"], r["cost"], r["max_loss"] = lot, round(lot * ref, 2), round(lot * rps, 2)
        r["fno_lot_risk"] = r["max_loss"]
        r["fno_note"] = ("Shown for ONE lot: %d shares, contract value about Rs %s. If stopped out, one lot loses about Rs %s. "
                         "Your capital and per-trade loss limits are NOT applied in this F&O view. Margin, option premium and bid-ask spreads are not checked, "
                         "so confirm them in your broker." % (lot, format(r["cost"], ",.0f"), format(r["max_loss"], ",.0f")))
        R = r.get("research")
        if R and old:
            R["stress_loss"] = round(R.get("stress_loss", 0) * lot / old, 2)
            R["planned_loss"], R["size_note"] = r["max_loss"], ""
            for c in R.get("checks", []):
                if c.get("id") == "gap_size":
                    c["detail"] = "For one lot (%d shares) the planned loss is about Rs %s; in a bad 1-in-100 overnight gap it would be about Rs %s." % (
                        lot, format(r["max_loss"], ",.0f"), format(R["stress_loss"], ",.0f"))
                elif c.get("id") == "liquidity":
                    m = re.search(r"Rs ([\d,]+)\)", c.get("detail", ""))
                    if m:
                        avg = float(m.group(1).replace(",", ""))
                        c["detail"] = "One lot is %.3f%% of the stock's average daily traded value (Rs %s)." % (r["cost"] / avg * 100 if avg else 0, m.group(1))
    return recs
