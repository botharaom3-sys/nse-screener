"""Marks the best 1 to 3 ideas among those that already passed every filter.

Steps (same as agreed with the user):
 1. Only grade A swing ideas (intraday: every idea that passed) that are practical: not an unproven watchlist idea, and a quantity of at least MIN_QTY shares.
 2. Rank the rest by: research points % (high), fewest 'warn' checks, reward-to-risk (high), relative strength (high), nearer stop (small), then rank score.
 3. Mark the top N: N = your max open swing positions (swing) or max trades per day (intraday).
This only orders ideas that the scan already approved. It never makes a rejected idea acceptable and it is NOT a prediction.
"""
MIN_QTY = 3


def _warns(r):
    return sum(1 for c in (r.get("research") or {}).get("checks", []) if c.get("status") == "warn")


def _stop_pct(r):
    ref = r.get("entry_ref") or r.get("entry") or 0
    rps = r.get("risk_per_share") or 0
    return (rps / ref * 100.0) if ref else 99.0


def _why(r, kind, pos, total):
    bits = []
    R = r.get("research")
    if kind == "swing" and R:
        bits.append("research %s%%, %d warning%s" % (R.get("points_pct"), _warns(r), "" if _warns(r) == 1 else "s"))
        if r.get("reward_risk") is not None:
            bits.append("reward 1:%.1f" % r["reward_risk"])
        if r.get("rs") is not None:
            bits.append("strength %s" % r["rs"])
    elif r.get("rr1") is not None:
        bits.append("reward 1:%.1f to target 1" % r["rr1"])
    bits.append("stop %.1f%% away" % _stop_pct(r))
    if kind == "intraday" and r.get("score") is not None:
        bits.append("rank score %s" % r["score"])
    return "BEST PICK #%d of %d eligible: %s." % (pos, total, ", ".join(bits))


def mark(recs, kind, top_n):
    """kind: 'swing' or 'intraday'. Adds best_rank (1..N or None) and best_note to every idea, in place."""
    elig = []
    for r in recs:
        r["best_rank"], r["best_note"] = None, None
        if r.get("watchlist"):
            r["best_note"] = "Watchlist idea: never a best pick."
            continue
        if kind == "swing" and (r.get("research") or {}).get("grade") != "A":
            r["best_note"] = "Not grade A, so not considered for best pick."
            continue
        if r.get("lot_view"):
            if not r.get("shares"):
                r["best_note"] = "Lot size unknown, so it cannot be ranked."
                continue
        elif (r.get("shares") or 0) < MIN_QTY:
            r["best_note"] = "Quantity only %s share(s) within your limits: too small to be worth trading." % (r.get("shares") or 0)
            continue
        elig.append(r)
    if kind == "swing":
        elig.sort(key=lambda r: (-(r["research"].get("points_pct") or 0), _warns(r), -(r.get("reward_risk") or 0), -(r.get("rs") or 0), _stop_pct(r)))
    else:
        elig.sort(key=lambda r: (-(r.get("rr1") or 0), _stop_pct(r), -(r.get("score") or 0)))
    for k, r in enumerate(elig):
        if k < top_n:
            r["best_rank"] = k + 1
            r["best_note"] = _why(r, kind, k + 1, len(elig))
        else:
            r["best_note"] = "Eligible, but ranked #%d of %d. Only your top %d are marked." % (k + 1, len(elig), top_n)
    return recs
