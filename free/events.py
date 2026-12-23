"""Company event risk for swing ideas: results dates, ex-dividend/split/bonus dates and the F&O ban list, read from NSE's own files.

Why it matters: a swing trade is held for days, and a results announcement can gap a stock 5-10% straight through a stop, so the loss is larger than the
planned one. A professional does not hold through results without sizing for it.

Honesty rules (the data is free and NSE can block automated requests, so this can fail):
  * A source that cannot be read, or whose format is not recognised, is reported as UNAVAILABLE. It is never treated as "no events".
  * "Nothing found" is worded as "nothing found in NSE data", never as "safe".
  * Nothing here raises: an event problem can never break a scan.
Formats were written from NSE's published files and have not been verified against a live download from the build machine; the first run's
Market and proof tab shows exactly which sources worked.
"""
import csv
import datetime
import gzip
import http.cookiejar
import io
import json
import re
import urllib.error
import urllib.request
from typing import Callable, Dict, List, Optional

IST = datetime.timedelta(hours=5, minutes=30)
HOME = "https://www.nseindia.com"
BAN_URL = "https://nsearchives.nseindia.com/content/fo/fo_secban.csv"
MEETINGS_URL = "https://www.nseindia.com/api/corporate-board-meetings?index=equities"
ACTIONS_URL = "https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date=%s&to_date=%s"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
           "Accept": "application/json,text/csv,text/plain,*/*", "Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip", "Referer": HOME + "/"}
EVENT_WINDOW_DAYS = 21          # a results date this close can fall inside a swing holding period (up to 15 trading days)
HORIZON_DAYS = 45               # events further away are not listed
MONTHS = "%d-%b-%Y"


def parse_date(x) -> Optional[datetime.date]:
    if x is None:
        return None
    s = str(x).strip()
    if not s:
        return None
    s = re.split(r"\s+|(?<=\d)T", s)[0]                   # drop a time part; a letter T inside a month name (AUGUST) must survive
    for fmt in (MONTHS, "%d-%B-%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.datetime.strptime(s.title() if "%b" in fmt or "%B" in fmt else s, fmt).date()
        except ValueError:
            continue
    return None


def _pick(row: Dict, keys) -> str:
    low = {str(k).lower(): v for k, v in row.items()}
    for k in keys:
        v = low.get(k.lower())
        if v not in (None, ""):
            return str(v).strip()
    return ""


def _rows(obj) -> List[Dict]:
    if isinstance(obj, list):
        return [r for r in obj if isinstance(r, dict)]
    if isinstance(obj, dict):
        for k in ("data", "Data", "Table", "rows"):
            if isinstance(obj.get(k), list):
                return [r for r in obj[k] if isinstance(r, dict)]
    return []


# ------------------------------------------------------------------ parsers (pure, tested)
def parse_ban_list(text: str) -> Dict:
    """fo_secban.csv: a header such as 'Securities in Ban For Trade Date 19-DEC-2026:' then rows like '1,SYMBOL'. Raises ValueError if unrecognised."""
    m = re.search(r"trade\s+date\s+(\d{1,2}-[A-Za-z]{3}-\d{4})", text or "", re.I)
    none_listed = bool(re.search(r"no\s+securities", text or "", re.I))
    if not m and not none_listed:
        raise ValueError("ban list format not recognised")
    syms = []
    for line in (text or "").splitlines():
        mm = re.match(r"^\s*\d+\s*,\s*([A-Za-z0-9&\-]+)\s*,?\s*$", line)
        if mm:
            syms.append(mm.group(1).upper())
    return {"as_of": parse_date(m.group(1)) if m else None, "symbols": sorted(set(syms))}


def parse_meetings(obj, today: datetime.date, horizon: int = HORIZON_DAYS) -> Dict[str, List[Dict]]:
    """NSE board meetings. Keeps results meetings, and meetings about dividend, bonus, split, buyback or rights. Raises ValueError when the response
    is empty or none of its rows can be read, so a changed format is reported instead of being mistaken for 'no events'."""
    rows = _rows(obj)
    if not rows:
        raise ValueError("empty board-meeting response")
    out, read = {}, 0
    for r in rows:
        sym = _pick(r, ("bm_symbol", "symbol")).upper()
        d = parse_date(_pick(r, ("bm_date", "date", "meetingdate", "bm_timestamp")))
        if not sym or d is None:
            continue
        read += 1
        text = " ".join(_pick(r, (k,)) for k in ("bm_purpose", "purpose", "bm_desc", "desc", "subject"))
        days = (d - today).days
        if days < 0 or days > horizon:
            continue
        if re.search(r"result", text, re.I):
            kind = "RESULTS"
        elif re.search(r"dividend|bonus|split|buy\s*-?back|rights", text, re.I):
            kind = "BOARD MEETING"
        else:
            continue
        out.setdefault(sym, []).append({"kind": kind, "date": d.isoformat(), "days": days, "note": re.sub(r"\s+", " ", text).strip()[:60]})
    if read == 0:
        raise ValueError("board-meeting rows not recognised")
    return out


def parse_actions(obj, today: datetime.date, horizon: int = HORIZON_DAYS) -> Dict[str, List[Dict]]:
    """NSE corporate actions: ex-dates for dividends, splits and bonus issues (a split or bonus changes the price, so a stop in the broker app is affected)."""
    rows = _rows(obj)
    if not rows:
        raise ValueError("empty corporate-action response")
    out, read = {}, 0
    for r in rows:
        sym = _pick(r, ("symbol",)).upper()
        d = parse_date(_pick(r, ("exdate", "ex_date", "exDate")))
        if not sym or d is None:
            continue
        read += 1
        text = " ".join(_pick(r, (k,)) for k in ("subject", "purpose", "series"))
        days = (d - today).days
        if days < 0 or days > horizon:
            continue
        if re.search(r"split|sub-?division", text, re.I):
            kind = "EX-SPLIT"
        elif re.search(r"bonus", text, re.I):
            kind = "EX-BONUS"
        elif re.search(r"dividend", text, re.I):
            kind = "EX-DIVIDEND"
        else:
            continue
        out.setdefault(sym, []).append({"kind": kind, "date": d.isoformat(), "days": days, "note": re.sub(r"\s+", " ", text).strip()[:60]})
    if read == 0:
        raise ValueError("corporate-action rows not recognised")
    return out


# ------------------------------------------------------------------ fetching
def make_fetcher(timeout: int = 20) -> Callable[[str, bool], str]:
    """Returns fetch(url, api). NSE's API endpoints need the cookies set by its home page, so the first API call visits the home page."""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    state = {"home": False}

    def get(url: str) -> str:
        req = urllib.request.Request(url, headers=HEADERS)
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                raw = gzip.decompress(raw)
            return raw.decode("utf-8-sig", "replace")

    def fetch(url: str, api: bool = False) -> str:
        if api and not state["home"]:
            try:
                get(HOME)
            except Exception:
                pass                                         # the API call below will fail on its own if the cookies were needed
            state["home"] = True
        return get(url)
    return fetch


def _source(status: str, **kw) -> Dict:
    return dict({"status": status}, **kw)


def load_events(now_utc: datetime.datetime, fetch: Optional[Callable[[str, bool], str]] = None) -> Dict:
    """Read all three sources. Each one succeeds or fails on its own, and a failure is recorded with a short reason (never the URL or any secret)."""
    today = (now_utc + IST).date()
    fetch = fetch or make_fetcher()
    ev: Dict[str, List[Dict]] = {}
    sources, ban = {}, []

    def attempt(name, work):
        try:
            return work()
        except Exception as e:                               # network block, timeout, changed format...
            reason = "HTTP %s" % e.code if isinstance(e, urllib.error.HTTPError) else ("%s: %s" % (type(e).__name__, str(e)[:80])) if isinstance(e, ValueError) else type(e).__name__
            sources[name] = _source("unavailable", reason=reason)
            return None

    b = attempt("ban", lambda: parse_ban_list(fetch(BAN_URL, False)))
    if b is not None:
        ban = b["symbols"]
        fresh = b["as_of"] is not None and -4 <= (today - b["as_of"]).days <= 4
        sources["ban"] = _source("ok" if fresh else "stale", count=len(ban), as_of=b["as_of"].isoformat() if b["as_of"] else None)
        if not fresh:
            ban = []                                         # an old or undated list must not be shown as today's
    m = attempt("meetings", lambda: parse_meetings(json.loads(fetch(MEETINGS_URL, True)), today))
    if m is not None:
        sources["meetings"] = _source("ok", count=sum(len(v) for v in m.values()))
        for k, v in m.items():
            ev.setdefault(k, []).extend(v)
    a = attempt("actions", lambda: parse_actions(json.loads(fetch(ACTIONS_URL % (today.strftime("%d-%m-%Y"), (today + datetime.timedelta(days=HORIZON_DAYS)).strftime("%d-%m-%Y")), True)), today))
    if a is not None:
        sources["actions"] = _source("ok", count=sum(len(v) for v in a.values()))
        for k, v in a.items():
            ev.setdefault(k, []).extend(v)
    return {"as_of": (now_utc + IST).strftime("%Y-%m-%d %H:%M"), "today": today.isoformat(), "sources": sources, "ban": ban, "events": ev}


# ------------------------------------------------------------------ attach to ideas
def annotate(recs: List[Dict], ev: Dict, window_days: int = EVENT_WINDOW_DAYS) -> None:
    """Writes rec['events'] and rec['event_check'] ('ok' only when results dates were really read; otherwise 'unavailable' so the page says so)."""
    sources = ev.get("sources") or {}
    checked = (sources.get("meetings") or {}).get("status") == "ok"
    ban = set(ev.get("ban") or [])
    for r in recs:
        sym = str(r.get("symbol") or "").upper()
        items = [dict(e, in_window=(e["kind"] == "RESULTS" and e["days"] <= window_days)) for e in (ev.get("events") or {}).get(sym, [])]
        if sym in ban:
            items.append({"kind": "F&O BAN", "date": ev.get("today"), "days": 0, "note": "in the F&O ban period", "in_window": False})
        r["events"] = sorted(items, key=lambda e: (e["days"], e["kind"]))
        r["event_check"] = "ok" if checked else "unavailable"


_CACHE: Dict = {}


def annotate_doc(doc: Dict, now_utc: datetime.datetime, log: Callable[[str], None] = lambda m: None, fetch=None) -> None:
    """Called once per swing document. Reads NSE once per run (equity and F&O swing share it). Never raises."""
    try:
        key = (now_utc + IST).date().isoformat()
        if _CACHE.get("key") != key or fetch is not None:
            _CACHE.clear()
            _CACHE.update(key=key, ev=load_events(now_utc, fetch))
            s = _CACHE["ev"]["sources"]
            log("Company events: " + ", ".join("%s %s" % (k, v["status"]) for k, v in sorted(s.items())))
        ev = _CACHE["ev"]
        annotate(doc.get("recs") or [], ev)
        doc["event_sources"] = dict(ev["sources"], as_of=ev["as_of"])
    except Exception as e:
        doc["event_sources"] = {"error": type(e).__name__}
        for r in doc.get("recs") or []:
            r["events"], r["event_check"] = [], "unavailable"
