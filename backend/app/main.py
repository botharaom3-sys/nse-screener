import datetime
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from typing import Dict, Optional

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import engine_bridge as eb
from . import intraday_plus as ip
from . import providers, security, settings_store as ss, ta
from .config import Config
from .db import Backtest, Paper, Rec, Run, User, init_db, session
from .services import jobs, m5cache, market, paper, reports

log = logging.getLogger("screener")
IST = datetime.timedelta(hours=5, minutes=30)
VERSION = "1.0.0"
throttle = security.Throttle()
_idx_cache: Dict = {"t": 0, "data": None, "asof": None}


# ---------------------------------------------------------------- startup
def bootstrap():
    problems = Config.validate()
    if problems and Config.DEMO_MODE:
        if not Config.SECRET_KEY:
            Config.SECRET_KEY = secrets.token_urlsafe(32)
        if not Config.ADMIN_PASSWORD:
            Config.ADMIN_PASSWORD = secrets.token_urlsafe(10)
            log.warning("DEMO MODE: generated admin login  %s / %s  (set ADMIN_PASSWORD to choose your own)", Config.ADMIN_USERNAME, Config.ADMIN_PASSWORD)
        Config.COOKIE_SECURE = Config.COOKIE_SECURE and os.environ.get("COOKIE_SECURE") is not None
    elif problems:
        raise RuntimeError("Unsafe configuration: " + "; ".join(problems))
    os.makedirs(Config.DATA_DIR, exist_ok=True)
    eb.configure(Config.DATA_DIR)
    init_db()
    with session() as s:
        if not s.query(User).filter(User.username == Config.ADMIN_USERNAME).first():
            s.add(User(username=Config.ADMIN_USERNAME, pw_hash=security.hash_password(Config.ADMIN_PASSWORD)))
            s.commit()
    jobs.mark_orphans()
    if Config.SCHEDULER_ENABLED:
        jobs.configure_schedule()


def create_app() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    bootstrap()
    @asynccontextmanager
    async def lifespan(_app):
        yield
        jobs.shutdown()

    app = FastAPI(title="NSE Intraday + Swing Screener", version=VERSION, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
        if request.url.path.startswith("/api/"):
            resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    if Config.CORS_ORIGINS:
        app.add_middleware(CORSMiddleware, allow_origins=Config.CORS_ORIGINS, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
    app.include_router(public)
    app.include_router(api)
    dist = Config.FRONTEND_DIR
    if os.path.isdir(os.path.join(dist, "assets")):
        app.mount("/assets", StaticFiles(directory=os.path.join(dist, "assets")), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            if path.startswith("api/"):
                raise HTTPException(404)
            f = os.path.join(dist, path)
            return FileResponse(f if path and os.path.isfile(f) and os.path.commonpath([dist, os.path.abspath(f)]) == dist else os.path.join(dist, "index.html"))
    return app


# ---------------------------------------------------------------- auth plumbing
public = APIRouter(prefix="/api")


def current_user(request: Request) -> str:
    user = security.read_session_token(request.cookies.get("session", ""))
    if not user:
        raise HTTPException(401, "Please log in.")
    return user


def csrf_guard(request: Request):
    if request.method in ("POST", "PUT", "DELETE") and request.headers.get("x-requested-with") != "screener":
        raise HTTPException(403, "Missing request header.")


api = APIRouter(prefix="/api", dependencies=[Depends(current_user), Depends(csrf_guard)])


class LoginBody(BaseModel):
    username: str
    password: str


@public.get("/health")
def health():
    return {"ok": True, "version": VERSION, "mode": "demo" if Config.DEMO_MODE else "live"}


@public.post("/auth/login")
def login(body: LoginBody, request: Request, response: Response):
    key = request.client.host if request.client else "?"
    if throttle.blocked(key):
        raise HTTPException(429, "Too many failed logins. Wait a few minutes.")
    with session() as s:
        u = s.query(User).filter(User.username == body.username).first()
    if not u or not security.verify_password(body.password, u.pw_hash):
        throttle.fail(key)
        raise HTTPException(401, "Wrong username or password.")
    throttle.clear(key)
    response.set_cookie("session", security.make_session_token(u.username), httponly=True, samesite="lax", secure=Config.COOKIE_SECURE,
                        max_age=Config.SESSION_HOURS * 3600, path="/")
    return {"user": u.username}


@public.post("/auth/logout")
def logout(response: Response):
    response.delete_cookie("session", path="/")
    return {"ok": True}


@api.get("/auth/me")
def me(user: str = Depends(current_user)):
    return {"user": user, "mode": "demo" if Config.DEMO_MODE else "live"}


class PasswordBody(BaseModel):
    current: str
    new: str


@api.post("/auth/password")
def change_password(body: PasswordBody, user: str = Depends(current_user)):
    if len(body.new) < 10:
        raise HTTPException(400, "The new password needs at least 10 characters.")
    with session() as s:
        u = s.query(User).filter(User.username == user).first()
        if not security.verify_password(body.current, u.pw_hash):
            raise HTTPException(400, "The current password is wrong.")
        u.pw_hash = security.hash_password(body.new)
        s.commit()
    return {"ok": True}


# ---------------------------------------------------------------- helpers: latest results and freshness
def _now():
    return providers.now_utc()


def latest_doc(kind: str) -> Optional[Dict]:
    with session() as s:
        run = s.query(Run).filter(Run.kind == kind, Run.status == "done").order_by(Run.id.desc()).first()
        if not run:
            return None
        recs = s.query(Rec).filter(Rec.run_id == run.id).order_by(Rec.score.desc()).all()
        doc = dict(run.summary or {})
        doc["recs"] = [dict(r.payload, rec_id=r.id) for r in recs]
        doc["run_id"] = run.id
        return doc


def freshness(kind: str, doc: Optional[Dict]) -> Dict:
    """Never present old data as live. LIVE only while the market is open and the data is recent; otherwise it is labelled for what it is."""
    if not doc:
        return {"state": "NONE", "label": "No result yet", "live": False}
    now = _now()
    now_ist = now + IST
    if kind == "intraday":
        asof = doc.get("data_as_of")
        if not asof:
            return {"state": "NONE", "label": "No data timestamp", "live": False}
        t = datetime.datetime.fromisoformat(asof)
        age = (now_ist - t).total_seconds() / 60
        st = market.market_status(now)["state"]
        every = jobs.load_settings()["intraday"]["refresh_minutes"]
        if st == "OPEN" and t.date() == now_ist.date() and age <= max(20, 2 * every + 8):
            return {"state": "LIVE", "label": "LIVE - data to %s IST (%d min old)" % (t.strftime("%H:%M"), age), "live": True, "age_min": round(age, 1)}
        if st == "OPEN" and t.date() == now_ist.date():
            return {"state": "STALE", "label": "STALE - last updated %s IST (%d min ago). Press Run to refresh." % (t.strftime("%H:%M"), age), "live": False, "age_min": round(age, 1)}
        if t.date() == now_ist.date():
            return {"state": "HISTORICAL", "label": "Market closed - these are today's last ideas (data to %s IST), not live" % t.strftime("%H:%M"), "live": False}
        return {"state": "OLD", "label": "OLD - from %s. Not valid today." % t.strftime("%d %b %Y %H:%M"), "live": False}
    sd = doc.get("signal_date") or doc.get("data_as_of")
    exp = eb.up.expected_session(now).isoformat()
    if doc.get("stale") or (sd and sd < exp):
        return {"state": "STALE", "label": "STALE - built on the close of %s; the latest session is %s. Run again." % (sd, exp), "live": False}
    return {"state": "CURRENT", "label": "As of the close of %s (daily data, not live prices)" % sd, "live": False}


def _indices_live() -> Optional[Dict]:
    """Nifty / Bank Nifty with a 45-second cache so a polling dashboard does not eat the request budget."""
    if time.time() - _idx_cache["t"] < 45:
        return _idx_cache["data"]
    try:
        source, client = providers.get_client()
        data = market.indices(client, _now())
        _idx_cache.update(t=time.time(), data=data, asof=(_now() + IST).isoformat(timespec="minutes"))
    except Exception as e:                                   # not connected / network: fall back to the last saved scan
        log.info("live indices unavailable: %s", e)
        _idx_cache.update(t=time.time() - 30, data=None)
    return _idx_cache["data"]


def _cached_count() -> int:
    d = os.path.join(eb.cache_dir(), "daily")
    return len(os.listdir(d)) if os.path.isdir(d) else 0


def _run_dict(r: Run, full=False) -> Dict:
    d = {"id": r.id, "kind": r.kind, "trigger": r.trigger, "status": r.status, "started": r.started.isoformat() + "Z", "finished": r.finished.isoformat() + "Z" if r.finished else None,
         "error": r.error, "data_as_of": r.data_as_of, "source": r.source}
    if full:
        d["progress"] = r.progress
        d["summary"] = {k: v for k, v in (r.summary or {}).items() if k in ("message", "status", "intraday", "swing", "intraday_status", "swing_error", "counts")}
    else:
        d["progress"] = "\n".join((r.progress or "").splitlines()[-6:])
    return d


# ---------------------------------------------------------------- dashboard
@api.get("/dashboard")
def dashboard():
    now = _now()
    st = jobs.load_settings()
    intra, swing_doc = latest_doc("intraday"), latest_doc("swing")
    fi, fs = freshness("intraday", intra), freshness("swing", swing_doc)
    live_idx = _indices_live()
    idx = live_idx or (intra or {}).get("indices")
    with session() as s:
        last = s.query(Run).filter(Run.kind.in_(list(jobs.JOBS))).order_by(Run.id.desc()).first()
        job = _run_dict(last) if last else None
    breadth = (intra or {}).get("breadth")
    n_i, n_s = len((intra or {}).get("recs") or []), len((swing_doc or {}).get("recs") or [])
    return {
        "now_ist": (now + IST).isoformat(timespec="seconds"), "mode": "demo" if Config.DEMO_MODE else "live",
        "demo_note": "DEMO MODE: every price here is synthetic. The clock is simulated whenever the real market is closed." if Config.DEMO_MODE else "",
        "market": market.market_status(now), "indices": idx, "indices_live": bool(live_idx), "indices_asof": _idx_cache.get("asof") if live_idx else (intra or {}).get("computed_at"),
        "breadth": breadth, "breadth_fresh": fi, "counts": {"bullish": (breadth or {}).get("bullish"), "bearish": (breadth or {}).get("bearish"), "matching": n_i + n_s, "intraday": n_i, "swing": n_s},
        "intraday": {"fresh": fi, "as_of": (intra or {}).get("data_as_of"), "computed_at": (intra or {}).get("computed_at"), "recs": (intra or {}).get("recs", []),
                     "skipped": (intra or {}).get("skipped", []), "counts": (intra or {}).get("counts"), "limits": paper.today_limits(st, now)},
        "swing": {"fresh": fs, "as_of": (swing_doc or {}).get("data_as_of"), "computed_at": (swing_doc or {}).get("computed_at"), "recs": (swing_doc or {}).get("recs", []),
                  "skipped": (swing_doc or {}).get("skipped", []), "regime": (swing_doc or {}).get("regime"), "regime_note": (swing_doc or {}).get("regime_note"),
                  "counts": (swing_doc or {}).get("counts")},
        "last_updated": max([x for x in [(intra or {}).get("computed_at"), (swing_doc or {}).get("computed_at")] if x] or [None]) if (intra or swing_doc) else None,
        "job": job, "running": jobs._current["run_id"], "upstox": providers.token_status(),
        "history": {"cached_stocks": _cached_count(), "ready": _cached_count() >= (40 if Config.DEMO_MODE else 200)},
        "schedule": jobs.schedule_info(), "auto_run": st["schedule"]["auto_run_on_open"], "risk": st["risk"], "effective_max_loss": ss.effective_max_loss(st),
    }


# ---------------------------------------------------------------- running screens
@api.post("/run/{kind}")
def run_kind(kind: str):
    if kind not in ("both", "intraday", "swing", "premarket", "postclose", "history"):
        raise HTTPException(404, "unknown run")
    ts = providers.token_status()
    if not ts["connected"]:
        raise HTTPException(409, {"code": "not_connected", "message": ts["message"]})
    out = jobs.start(kind)
    if not out["started"]:
        raise HTTPException(409, {"code": "busy", "message": out["message"], "run_id": out["run_id"]})
    return out


@api.get("/runs/{run_id}")
def run_status(run_id: int):
    with session() as s:
        r = s.get(Run, run_id)
        if not r:
            raise HTTPException(404)
        return _run_dict(r, full=True)


@api.get("/runs")
def runs(limit: int = 30):
    with session() as s:
        rows = s.query(Run).filter(Run.kind.in_(list(jobs.JOBS))).order_by(Run.id.desc()).limit(min(limit, 100)).all()
        return [_run_dict(r) for r in rows]


@api.get("/results/{kind}")
def results(kind: str):
    if kind not in ("intraday", "swing"):
        raise HTTPException(404)
    doc = latest_doc(kind)
    return {"doc": doc, "fresh": freshness(kind, doc)}


# ---------------------------------------------------------------- stock page and charts
@api.get("/stock/{symbol}")
def stock(symbol: str):
    symbol = symbol.upper()
    out = {"symbol": symbol, "intraday": None, "swing": None}
    for kind in ("intraday", "swing"):
        doc = latest_doc(kind)
        if doc:
            rec = next((r for r in doc["recs"] if r["symbol"] == symbol), None)
            if rec:
                out[kind] = {"rec": rec, "fresh": freshness(kind, doc), "as_of": doc.get("data_as_of")}
    return out


def _lw_time(epoch):
    return int(epoch) + 19800                                 # lightweight-charts draws UTC: shift so the axis shows IST


@api.get("/chart/{symbol}")
def chart(symbol: str, tf: str = "1d"):
    symbol = symbol.upper()
    now = _now()
    if tf == "1d":
        c = eb.up.cache_load(eb.cache_dir(), symbol)
        if not c or not c.get("rows"):
            raise HTTPException(404, "No daily history cached for %s yet." % symbol)
        rows = eb.up.bars_from_rows(c["rows"], now)
        closes = [b["c"] for b in rows]
        e20, s50, s200 = ta.ema(closes, 20), ta.sma(closes, 50), ta.sma(closes, 200)
        n = 300
        pick = lambda arr: [{"time": rows[i]["d"].isoformat(), "value": round(arr[i], 2)} for i in range(max(0, len(rows) - n), len(rows)) if arr[i] is not None]
        return {"tf": "1d", "candles": [{"time": b["d"].isoformat(), "open": b["o"], "high": b["h"], "low": b["l"], "close": b["c"]} for b in rows[-n:]],
                "volume": [{"time": b["d"].isoformat(), "value": b["v"], "color": "#26a69a55" if b["c"] >= b["o"] else "#ef535055"} for b in rows[-n:]],
                "lines": {"EMA 20": pick(e20), "SMA 50": pick(s50), "SMA 200": pick(s200)}, "as_of": rows[-1]["d"].isoformat() if rows else None}
    source, client = providers.get_client()
    inst = {i["symbol"]: i["key"] for i in eb.up.load_instruments(eb.cache_dir(), now)}
    if symbol not in inst:
        raise HTTPException(404, "%s is not in today's NSE instrument list." % symbol)
    t = now + IST
    series = m5cache.load(client, inst[symbol], symbol, t.date())
    cutoff = t.replace(second=0, microsecond=0, tzinfo=None)
    bars = ip.bars_from_series(series, cutoff)
    if not bars:
        raise HTTPException(404, "No 5-minute candles available.")
    days = [b["start"].date() for b in bars]
    keep = [i for i, d in enumerate(days) if d >= sorted(set(days))[-2:][0]]
    c_, h_, l_, v_ = [b["c"] for b in bars], [b["h"] for b in bars], [b["l"] for b in bars], [b["v"] for b in bars]
    vw, e9, e21 = ta.session_vwap(h_, l_, c_, v_, days), ta.ema(c_, 9), ta.ema(c_, 21)
    ts_ = lambda b: _lw_time((b["start"] - IST).replace(tzinfo=datetime.timezone.utc).timestamp())
    pick = lambda arr: [{"time": ts_(bars[i]), "value": round(arr[i], 2)} for i in keep if arr[i] is not None]
    return {"tf": "5m", "candles": [{"time": ts_(bars[i]), "open": bars[i]["o"], "high": bars[i]["h"], "low": bars[i]["l"], "close": bars[i]["c"]} for i in keep],
            "volume": [{"time": ts_(bars[i]), "value": bars[i]["v"], "color": "#26a69a55" if bars[i]["c"] >= bars[i]["o"] else "#ef535055"} for i in keep],
            "lines": {"VWAP": pick(vw), "EMA 9": pick(e9), "EMA 21": pick(e21)}, "as_of": (bars[-1]["start"] + datetime.timedelta(minutes=5)).isoformat(timespec="minutes")}


# ---------------------------------------------------------------- settings
class SettingsBody(BaseModel):
    settings: Dict


@api.get("/settings")
def get_settings():
    st = jobs.load_settings()
    return {"settings": st, "effective_max_loss": ss.effective_max_loss(st), "holidays": market.get_holidays(),
            "schema": {g: {k: {"type": v[0].__name__, "min": v[1], "max": v[2]} for k, v in d.items()} for g, d in ss.SCHEMA.items()}}


@api.put("/settings")
def put_settings(body: SettingsBody):
    try:
        new = ss.merge(jobs.load_settings(), body.settings)
    except ss.SettingsError as e:
        raise HTTPException(400, str(e))
    jobs.save_settings(new)
    if Config.SCHEDULER_ENABLED:
        jobs.configure_schedule()
    _idx_cache["t"] = 0
    return {"settings": new, "effective_max_loss": ss.effective_max_loss(new)}


class HolidayBody(BaseModel):
    dates: list


@api.put("/holidays")
def put_holidays(body: HolidayBody):
    try:
        return {"holidays": market.set_holidays([str(d) for d in body.dates])}
    except ValueError:
        raise HTTPException(400, "Dates must look like 2026-12-25.")


# ---------------------------------------------------------------- Upstox connection
@api.get("/upstox/status")
def upstox_status():
    return dict(providers.token_status(), oauth_configured=providers.oauth_configured(), redirect_uri=Config.UPSTOX_REDIRECT_URI if providers.oauth_configured() else "")


@api.get("/upstox/login")
def upstox_login(user: str = Depends(current_user)):
    try:
        return {"url": providers.oauth_login_url(security.make_state(user))}
    except providers.NotConnected as e:
        raise HTTPException(400, str(e))


class TokenBody(BaseModel):
    token: str


@api.post("/upstox/token")
def upstox_token(body: TokenBody):
    """Paste an access token (for example the long-lived read-only Analytics token). It is encrypted at rest and never sent back."""
    if Config.DEMO_MODE:
        raise HTTPException(400, "Demo mode does not use Upstox.")
    try:
        providers.save_token(body.token, "pasted")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return providers.token_status()


@public.get("/upstox/callback", include_in_schema=False)
def upstox_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    user = security.read_state(state)
    sess = security.read_session_token(request.cookies.get("session", ""))
    if not user or user != sess:
        return RedirectResponse("/settings?upstox=denied", status_code=303)
    if error or not code:
        return RedirectResponse("/settings?upstox=cancelled", status_code=303)
    try:
        providers.oauth_exchange(code)
    except Exception as e:
        log.warning("Upstox code exchange failed: %s", type(e).__name__)
        return RedirectResponse("/settings?upstox=failed", status_code=303)
    _idx_cache["t"] = 0
    return RedirectResponse("/settings?upstox=connected", status_code=303)


# ---------------------------------------------------------------- paper trading and journal
class PaperBody(BaseModel):
    kind: str
    symbol: str
    note: str = ""


@api.post("/paper")
def paper_log(body: PaperBody):
    if body.kind not in ("intraday", "swing"):
        raise HTTPException(400, "kind must be intraday or swing")
    doc = latest_doc(body.kind)
    f = freshness(body.kind, doc)
    if not doc or f["state"] not in ("LIVE", "CURRENT"):
        raise HTTPException(409, "Only a live (intraday) or current (swing) idea can be logged. %s" % f["label"])
    rec = next((r for r in doc["recs"] if r["symbol"] == body.symbol.upper()), None)
    if not rec:
        raise HTTPException(404, "That stock is not in the latest %s result." % body.kind)
    row, why = paper.log_recommendation(rec, body.kind, jobs.load_settings(), _now(), body.note)
    if why:
        raise HTTPException(409, why)
    return paper.to_dict(row)


@api.get("/paper")
def paper_list():
    with session() as s:
        rows = s.query(Paper).order_by(Paper.id.desc()).limit(500).all()
        return {"trades": [paper.to_dict(p) for p in rows], "summary": paper.summary(jobs.load_settings()), "limits": paper.today_limits(jobs.load_settings(), _now())}


class CloseBody(BaseModel):
    price: float


@api.post("/paper/{trade_id}/close")
def paper_close(trade_id: int, body: CloseBody):
    why = paper.close_manually(trade_id, body.price, _now(), jobs.load_settings())
    if why:
        raise HTTPException(404, why)
    return {"ok": True}


class NoteBody(BaseModel):
    note: str


@api.put("/paper/{trade_id}/note")
def paper_note(trade_id: int, body: NoteBody):
    with session() as s:
        p = s.get(Paper, trade_id)
        if not p:
            raise HTTPException(404)
        p.note = body.note[:2000]
        s.commit()
    return {"ok": True}


@api.delete("/paper/{trade_id}")
def paper_delete(trade_id: int):
    with session() as s:
        p = s.get(Paper, trade_id)
        if not p:
            raise HTTPException(404)
        s.delete(p)
        s.commit()
    return {"ok": True}


@api.post("/paper/settle")
def paper_settle():
    try:
        source, client = providers.get_client()
        now = _now()
        sym_key = {i["symbol"]: i["key"] for i in eb.up.load_instruments(eb.cache_dir(), now)}
        return paper.settle_all(client, now, jobs.load_settings(), sym_key)
    except providers.NotConnected as e:
        raise HTTPException(409, str(e))
    except eb.up.AuthError:
        providers.mark_expired()
        raise HTTPException(409, "Upstox rejected the token. Reconnect in Settings.")


# ---------------------------------------------------------------- back-tests
class BtBody(BaseModel):
    years: str = "5y"
    sessions: int = 20
    top: int = 40


def _bt_row(kind: str):
    with session() as s:
        row = s.query(Backtest).filter(Backtest.kind == kind, Backtest.status == "done").order_by(Backtest.id.desc()).first()
        return (row.id, row.finished.isoformat() + "Z", row.result) if row else None


@api.post("/backtest/{kind}")
def backtest_start(kind: str, body: BtBody):
    if kind not in ("swing", "intraday"):
        raise HTTPException(404)
    ts = providers.token_status()
    if not ts["connected"]:
        raise HTTPException(409, {"code": "not_connected", "message": ts["message"]})
    if kind == "swing":
        if body.years not in ("2y", "5y", "10y"):
            raise HTTPException(400, "years must be 2y, 5y or 10y")
        out = jobs.start("backtest_swing", years=body.years)
    else:
        if not (5 <= body.sessions <= 25) or not (10 <= body.top <= 100):
            raise HTTPException(400, "sessions 5-25 and top 10-100")
        out = jobs.start("backtest_intraday", sessions=body.sessions, top=body.top)
    if not out["started"]:
        raise HTTPException(409, {"code": "busy", "message": out["message"], "run_id": out["run_id"]})
    return out


@api.get("/backtest/{kind}")
def backtest_latest(kind: str):
    if kind not in ("swing", "intraday"):
        raise HTTPException(404)
    row = _bt_row(kind)
    return {"result": row[2] if row else None, "id": row[0] if row else None, "finished": row[1] if row else None}


# ---------------------------------------------------------------- reports
def _file(data: bytes, name: str, xlsx: bool):
    media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" if xlsx else "text/csv; charset=utf-8"
    return Response(content=data, media_type=media, headers={"Content-Disposition": 'attachment; filename="%s"' % name})


@api.get("/reports/{what}.{fmt}")
def report(what: str, fmt: str):
    if fmt not in ("csv", "xlsx"):
        raise HTTPException(404)
    stamp = (_now() + IST).strftime("%Y%m%d-%H%M")
    xlsx = fmt == "xlsx"
    if what in ("intraday", "swing", "both"):
        sheets = {}
        for kind, cols in (("intraday", reports.INTRADAY_COLS), ("swing", reports.SWING_COLS)):
            if what in (kind, "both"):
                doc = latest_doc(kind)
                if not doc:
                    continue
                f = freshness(kind, doc)
                rows = reports.table(doc["recs"], cols)
                rows.append([]), rows.append(["Status: " + f["label"]])
                sheets[kind.title()] = rows
        if not sheets:
            raise HTTPException(404, "Nothing to export yet. Run a screener first.")
        if not xlsx:
            if len(sheets) > 1:
                raise HTTPException(400, "CSV holds one sheet; ask for intraday or swing, or use xlsx for both.")
            return _file(reports.to_csv(list(sheets.values())[0]), "%s-%s.csv" % (what, stamp), False)
        return _file(reports.to_xlsx(sheets, reports.NOTES), "screener-%s-%s.xlsx" % (what, stamp), True)
    if what == "journal":
        with session() as s:
            rows = [paper.to_dict(p) for p in s.query(Paper).order_by(Paper.id).all()]
        t = reports.table(rows, reports.PAPER_COLS)
        return _file(reports.to_xlsx({"Journal": t}, reports.NOTES), "journal-%s.xlsx" % stamp, True) if xlsx else _file(reports.to_csv(t), "journal-%s.csv" % stamp, False)
    if what in ("backtest-swing", "backtest-intraday"):
        row = _bt_row(what.split("-")[1])
        if not row:
            raise HTTPException(404, "No back-test has been run yet.")
        res = row[2]
        head = [["Strategy", "Trades", "Win %", "Net Rs", "Avg win", "Avg loss", "Profit factor", "Max drawdown Rs", "Expectancy Rs", "Verdict"]]
        sheet = list(head)
        curves = {}
        for code, v in res["strategies"].items():
            st = v.get("curve_stats") or v.get("stats") or {}
            sheet.append([v["label"], st.get("n"), st.get("win_pct"), st.get("net"), st.get("avg_win"), st.get("avg_loss"), st.get("profit_factor"), st.get("max_drawdown"), st.get("expectancy"), v["verdict"]])
            if st.get("curve"):
                curves[code] = st["curve"]
        sheets = {"Strategies": sheet, "Assumptions": [[k, str(v)] for k, v in res["params"].items()] + [[n] for n in res["notes"]]}
        for code, cv in curves.items():
            sheets["Curve " + code] = [["Date", "Cumulative net Rs"]] + [list(x) for x in cv]
        if not xlsx:
            return _file(reports.to_csv(sheet), "%s-%s.csv" % (what, stamp), False)
        return _file(reports.to_xlsx(sheets, reports.NOTES), "%s-%s.xlsx" % (what, stamp), True)
    raise HTTPException(404)


app = None


def get_app() -> FastAPI:
    global app
    if app is None:
        app = create_app()
    return app
