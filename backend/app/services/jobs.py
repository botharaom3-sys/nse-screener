"""Background jobs (run in worker threads, one heavy job at a time) and the automatic daily schedule."""
import datetime
import logging
import threading
from typing import Callable, Dict, Optional

from .. import engine_bridge as eb
from .. import providers
from .. import settings_store as ss
from ..config import Config
from ..db import Backtest, KV, Rec, Run, session, utcnow
from . import backtest as bt
from . import intraday, market, paper, swing_screen

log = logging.getLogger("screener.jobs")
sc, up = eb.sc, eb.up
IST = datetime.timedelta(hours=5, minutes=30)
_busy = threading.Lock()
_current: Dict = {"run_id": None}


# ---------------------------------------------------------------- settings access
def load_settings() -> Dict:
    with session() as s:
        row = s.get(KV, "settings")
        return ss.with_defaults(row.value if row else {})


def save_settings(new: Dict):
    with session() as s:
        row = s.get(KV, "settings")
        if row:
            row.value = new
        else:
            s.add(KV(key="settings", value=new))
        s.commit()


# ---------------------------------------------------------------- run bookkeeping
def _progress_fn(run_id: int) -> Callable[[str], None]:
    def say(msg: str):
        log.info("[run %s] %s", run_id, msg)
        with session() as s:
            r = s.get(Run, run_id)
            if r:
                r.progress = (r.progress + "\n" + msg)[-3500:]
                s.commit()
    return say


def _finish(run_id: int, status: str, summary: Optional[Dict] = None, error: str = "", data_as_of: str = "", source: str = ""):
    with session() as s:
        r = s.get(Run, run_id)
        r.status, r.finished, r.error = status, utcnow(), error
        if summary is not None:
            r.summary = summary
        r.data_as_of, r.source = data_as_of or r.data_as_of, source or r.source
        s.commit()


def _store_doc(parent_id: int, kind: str, doc: Dict) -> int:
    """Save a screen result as its own finished Run (kind = intraday | swing) so 'latest result' queries are simple; returns its id."""
    recs = doc.get("recs") or []
    summary = {k: v for k, v in doc.items() if k != "recs"}
    with session() as s:
        parent = s.get(Run, parent_id)
        child = Run(kind=kind, trigger=parent.trigger if parent else "manual", status="done", started=utcnow(), finished=utcnow(),
                    summary=summary, data_as_of=str(doc.get("data_as_of") or ""), source=str(doc.get("source") or ""))
        s.add(child)
        s.flush()
        for rec in recs:
            s.add(Rec(run_id=child.id, kind=kind, symbol=rec["symbol"], direction=rec["direction"], score=float(rec.get("score") or 0), payload=rec))
        s.commit()
        return child.id


def friendly_error(e: Exception) -> str:
    if isinstance(e, providers.NotConnected):
        return str(e)
    if isinstance(e, up.AuthError):
        providers.mark_expired(str(e))
        return "Upstox rejected the access token (they expire daily). Open Settings and reconnect Upstox."
    if isinstance(e, sc.ScanError):
        msg = str(e)
        if "no price history is cached" in msg:
            return "Daily history has not been downloaded yet. Open Settings and press 'Download market history' (about 35 minutes the first time because of Upstox's rate limits; it can be stopped and resumed)."
        return msg.replace("Run: python run.py upstox-sync", "Press 'Download market history' in Settings")
    log.exception("job failed")
    return "Unexpected error: %s. The server log has the details." % type(e).__name__


# ---------------------------------------------------------------- the jobs
def _latest_intraday_evidence() -> Optional[Dict]:
    with session() as s:
        row = s.query(Backtest).filter(Backtest.kind == "intraday", Backtest.status == "done").order_by(Backtest.id.desc()).first()
    return bt.evidence_from(row.result) if row else None


def _do_intraday(run_id, say):
    source, client = providers.get_client()
    doc = intraday.run(client, providers.now_utc(), load_settings(), say, _latest_intraday_evidence())
    doc["source"] = "DEMO (synthetic data)" if source == "demo" else doc.get("source", "Upstox")
    if doc.get("status") == "ok":                       # 'market closed' / 'opening range not ready' are messages, not results
        doc["run_id"] = _store_doc(run_id, "intraday", doc)
    return doc


def _do_swing(run_id, say, sync=True):
    source, client = providers.get_client()
    doc = swing_screen.run_screen(client, providers.now_utc(), load_settings(), say, sync=sync)
    doc["source"] = "DEMO (synthetic data)" if source == "demo" else doc.get("source", "Upstox")
    doc["run_id"] = _store_doc(run_id, "swing", doc)
    return doc


def _sym_key(now):
    return {i["symbol"]: i["key"] for i in up.load_instruments(eb.cache_dir(), now)}


def _sync(say, client, now, settings, active_only=True, budget=None):
    f = ss.engine_config(settings, sc)
    inst = up.load_instruments(eb.cache_dir(), now)
    uc = f["upstox"]
    s = up.sync_daily(client, inst, eb.cache_dir(), now, years=uc["history_years"], max_requests=budget or uc["max_requests_per_run"],
                      active_only=active_only, min_value=f["swing"]["min_traded_value"] / 5.0, log=say)
    try:
        market.sync_bank_nifty(client, now)
    except sc.ScanError:
        pass
    return s


def _do_premarket(run_id, say):
    source, client = providers.get_client()
    now, st = providers.now_utc(), load_settings()
    say("Preparing the stock universe and previous-day data...")
    s = _sync(say, client, now, st, active_only=True)
    res = paper.settle_all(client, now, st, _sym_key(now), say)
    say("Daily data: %d stale, %d updated, %d failed. Settled %d paper trades." % (s["stale"], s["updated"], len(s["failed"]), res["settled"]))
    return {"sync": {k: v for k, v in s.items() if k != "failed"}, "failed": len(s["failed"]), "paper": res, "status": "ok"}


def _do_postclose(run_id, say):
    source, client = providers.get_client()
    now, st = providers.now_utc(), load_settings()
    say("Updating daily history after the close...")
    s = _sync(say, client, now, st, active_only=True)
    say("Generating swing signals...")
    doc = _do_swing(run_id, say, sync=False)
    res = paper.settle_all(client, now, st, _sym_key(now), say)
    doc["post_close"] = {"sync": {k: v for k, v in s.items() if k != "failed"}, "failed": len(s["failed"]), "paper": res}
    return doc


def _do_history(run_id, say):
    """First-time (or catch-up) download of daily history for the whole market. Resumable: it can be stopped and started again."""
    source, client = providers.get_client()
    now, st = providers.now_utc(), load_settings()
    say("Downloading daily history for every NSE stock. The first run takes about 35 minutes because of Upstox's rate limits; it is safe to stop and run again.")
    s = _sync(say, client, now, st, active_only=False, budget=100000)
    return {"status": "ok", "message": "History: %d stocks were out of date, %d updated, %d failed, %d remaining." % (s["stale"], s["updated"], len(s["failed"]), s["remaining"]),
            "failed_sample": dict(list(s["failed"].items())[:5])}


def _do_both(run_id, say):
    say("Step 1 of 2: intraday screen")
    try:
        intra = _do_intraday(run_id, say)
    except Exception as e:                                         # one screen failing must not hide the other
        if isinstance(e, (up.AuthError, providers.NotConnected)):
            raise
        say("Intraday screen failed: %s" % friendly_error(e))
        intra = {"status": "failed", "message": friendly_error(e), "recs": []}
    say("Step 2 of 2: swing screen")
    try:
        sw = _do_swing(run_id, say)
    except Exception as e:
        if isinstance(e, (up.AuthError, providers.NotConnected)):
            raise
        msg = friendly_error(e)
        say("Swing screen could not run: " + msg)
        return {"intraday_status": intra.get("status"), "intraday": len(intra.get("recs") or []), "swing": 0, "swing_error": msg,
                "message": "Intraday finished. Swing could not run: " + msg}
    return {"intraday_status": intra.get("status"), "intraday": len(intra.get("recs") or []), "swing": len(sw.get("recs") or [])}


def _do_backtest(run_id, say, kind="swing", **kw):
    source, client = providers.get_client()
    now, st = providers.now_utc(), load_settings()
    with session() as s:
        row = Backtest(kind=kind, params=kw)
        s.add(row)
        s.commit()
        bid = row.id
    try:
        res = bt.run_swing(client, now, st, say, **kw) if kind == "swing" else bt.run_intraday(client, now, st, say, **kw)
    except Exception as e:
        with session() as s:
            b = s.get(Backtest, bid)
            b.status, b.error, b.finished = "failed", friendly_error(e), utcnow()
            s.commit()
        raise
    with session() as s:
        b = s.get(Backtest, bid)
        b.status, b.result, b.finished = "done", res, utcnow()
        s.commit()
    return {"status": "ok", "backtest_id": bid}


JOBS = {"both": _do_both, "intraday": _do_intraday, "swing": _do_swing, "premarket": _do_premarket, "postclose": _do_postclose, "history": _do_history,
        "backtest_swing": lambda rid, say, **kw: _do_backtest(rid, say, "swing", **kw), "backtest_intraday": lambda rid, say, **kw: _do_backtest(rid, say, "intraday", **kw)}


def _worker(run_id: int, kind: str, kw: Dict):
    say = _progress_fn(run_id)
    with session() as s:
        r = s.get(Run, run_id)
        r.status = "running"
        s.commit()
    try:
        doc = JOBS[kind](run_id, say, **kw)
        msg = (doc or {}).get("message") or ""
        with session() as s:
            r = s.get(Run, run_id)
            if not r.summary:
                r.summary = {k: v for k, v in (doc or {}).items() if k != "recs"}
            s.commit()
        _finish(run_id, "done", None, "", "", "")
        say("Finished. %s" % msg)
    except Exception as e:
        msg = friendly_error(e)
        say("FAILED: " + msg)
        _finish(run_id, "failed", None, msg)
    finally:
        _current["run_id"] = None
        _busy.release()


def start(kind: str, trigger: str = "manual", **kw) -> Dict:
    """Start a job. Only one runs at a time (they share one Upstox request budget); a second request gets the running job's id."""
    if kind not in JOBS:
        raise ValueError("unknown job: %s" % kind)
    if not _busy.acquire(blocking=False):
        return {"started": False, "run_id": _current["run_id"], "message": "A job is already running; wait for it to finish."}
    try:
        with session() as s:
            r = Run(kind=kind, trigger=trigger, status="queued")
            s.add(r)
            s.commit()
            rid = r.id
    except Exception:
        _busy.release()
        raise
    _current["run_id"] = rid
    threading.Thread(target=_worker, args=(rid, kind, kw), daemon=True, name="job-%s-%s" % (kind, rid)).start()
    return {"started": True, "run_id": rid}


def mark_orphans():
    """A restart can leave runs stuck as 'running'; close them so the UI does not wait forever."""
    with session() as s:
        for r in s.query(Run).filter(Run.status.in_(["queued", "running"])).all():
            r.status, r.finished, r.error = "failed", utcnow(), "The server restarted while this was running."
        s.commit()


# ---------------------------------------------------------------- schedule
_scheduler = None


def _scheduled(kind):
    def go():
        now = providers.now_utc()
        st = market.market_status(now)
        if kind == "intraday" and st["state"] != "OPEN":
            return
        if kind in ("premarket", "postclose") and (now + IST).weekday() >= 5:
            return
        if kind in ("premarket", "postclose") and (now + IST).date().isoformat() in market.get_holidays():
            return
        if not providers.token_status().get("connected"):
            log.info("scheduled %s skipped: Upstox is not connected", kind)
            return
        out = start(kind, trigger="scheduled")
        if not out["started"]:
            log.info("scheduled %s skipped: another job is running", kind)
    return go


def configure_schedule():
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
    global _scheduler
    if _scheduler is None:
        _scheduler = BackgroundScheduler(timezone="Asia/Kolkata")
        _scheduler.start()
    for j in _scheduler.get_jobs():
        j.remove()
    st = load_settings()["schedule"]
    if not st["enabled"]:
        return
    h, m = st["premarket"].split(":")
    _scheduler.add_job(_scheduled("premarket"), CronTrigger(day_of_week="mon-fri", hour=int(h), minute=int(m)), id="premarket", misfire_grace_time=900)
    h, m = st["postclose"].split(":")
    _scheduler.add_job(_scheduled("postclose"), CronTrigger(day_of_week="mon-fri", hour=int(h), minute=int(m)), id="postclose", misfire_grace_time=1800)
    if st["intraday_updates"]:
        every = load_settings()["intraday"]["refresh_minutes"]
        mins = ",".join(str(1 + k * every) for k in range(0, 60 // every + 1) if 1 + k * every < 60)
        _scheduler.add_job(_scheduled("intraday"), CronTrigger(day_of_week="mon-fri", hour="9-15", minute=mins), id="intraday", misfire_grace_time=120)


def schedule_info():
    if _scheduler is None:
        return []
    return [{"id": j.id, "next_run": j.next_run_time.isoformat() if j.next_run_time else None} for j in _scheduler.get_jobs()]


def shutdown():
    if _scheduler:
        _scheduler.shutdown(wait=False)


def config_ok():
    return Config.SCHEDULER_ENABLED
