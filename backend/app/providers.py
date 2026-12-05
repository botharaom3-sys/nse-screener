"""Where market data comes from: the real Upstox API (token stored encrypted in the database) or the synthetic DEMO market."""
import logging
import threading

from . import security
from .config import Config
from .db import Secret, session, utcnow
from . import engine_bridge as eb

log = logging.getLogger("screener.providers")
TOKEN_NAME = "upstox_token"
_limiter = None
_lock = threading.Lock()
_world = None


class NotConnected(Exception):
    """No usable Upstox token: the user must connect (or reconnect) Upstox. The message is safe to show."""


# ---------------------------------------------------------------- token store (encrypted, never returned to the browser)
def save_token(token: str, via: str):
    token = (token or "").strip().strip('"').strip("'")
    if len(token) < 20:
        raise ValueError("that does not look like an Upstox access token")
    with session() as s:
        row = s.get(Secret, TOKEN_NAME)
        meta = {"saved_at": utcnow().isoformat(), "via": via, "expired": False, "last_error": ""}
        if row:
            row.value_enc, row.meta = security.encrypt(token), meta
        else:
            s.add(Secret(name=TOKEN_NAME, value_enc=security.encrypt(token), meta=meta))
        s.commit()


def load_token():
    with session() as s:
        row = s.get(Secret, TOKEN_NAME)
        if not row or (row.meta or {}).get("expired"):
            return None
        return security.decrypt(row.value_enc)


def mark_expired(why="Upstox rejected the token"):
    with session() as s:
        row = s.get(Secret, TOKEN_NAME)
        if row:
            row.meta = dict(row.meta or {}, expired=True, last_error=why, expired_at=utcnow().isoformat())
            s.commit()


def token_status():
    """Safe-to-show status: never contains the token itself."""
    if Config.DEMO_MODE:
        return {"mode": "demo", "connected": True, "state": "demo", "message": "DEMO MODE: synthetic data, no Upstox connection used."}
    with session() as s:
        row = s.get(Secret, TOKEN_NAME)
    if not row:
        return {"mode": "live", "connected": False, "state": "missing", "message": "Upstox is not connected yet."}
    meta = row.meta or {}
    if meta.get("expired"):
        return {"mode": "live", "connected": False, "state": "expired", "saved_at": meta.get("saved_at"),
                "message": "The Upstox token has expired (they last about a day). Reconnect to continue."}
    if security.decrypt(row.value_enc) is None:
        return {"mode": "live", "connected": False, "state": "unreadable", "message": "The stored token cannot be decrypted (SECRET_KEY changed?). Reconnect."}
    return {"mode": "live", "connected": True, "state": "connected", "saved_at": meta.get("saved_at"), "via": meta.get("via"),
            "message": "Upstox connected."}


# ---------------------------------------------------------------- OAuth (server side: the API secret never leaves this process)
def oauth_configured():
    return bool(Config.UPSTOX_API_KEY and Config.UPSTOX_API_SECRET and Config.UPSTOX_REDIRECT_URI)


def oauth_login_url(state: str):
    if not oauth_configured():
        raise NotConnected("UPSTOX_API_KEY, UPSTOX_API_SECRET and UPSTOX_REDIRECT_URI are not set on the server")
    import urllib.parse
    q = urllib.parse.urlencode({"response_type": "code", "client_id": Config.UPSTOX_API_KEY, "redirect_uri": Config.UPSTOX_REDIRECT_URI, "state": state})
    return eb.up.API + "/v2/login/authorization/dialog?" + q


def oauth_exchange(code: str):
    app = {"api_key": Config.UPSTOX_API_KEY, "api_secret": Config.UPSTOX_API_SECRET, "redirect_uri": Config.UPSTOX_REDIRECT_URI}
    token = eb.up.exchange_code(app, code)                    # engine function, unchanged
    save_token(token, "oauth")


# ---------------------------------------------------------------- clients
def shared_limiter():
    global _limiter
    with _lock:
        if _limiter is None:
            _limiter = eb.SharedLimiter(persist=eb.up.PERSIST_PATH)
        return _limiter


def world():
    """The demo world is rebuilt whenever the simulated day changes."""
    global _world
    from . import demo_market as dm
    sim = dm.sim_now_ist()
    with _lock:
        if _world is None or _world.today != sim.date():
            _world = dm.World(sim)
            dm.write_instruments(eb.cache_dir(), _world)
        _world.sim_now = sim
        return _world


def now_utc():
    """The clock the screener uses. In demo mode it is the simulated market clock (shown in the UI)."""
    if Config.DEMO_MODE:
        from . import demo_market as dm
        return dm.sim_now_ist() - dm.IST
    return eb.sc.utc_now()


def get_client():
    """-> (source, client). Raises NotConnected when live mode has no valid token."""
    if Config.DEMO_MODE:
        from . import demo_market as dm
        return "demo", dm.DemoClient(world())
    tok = load_token()
    if not tok:
        raise NotConnected(token_status()["message"])
    return "upstox", eb.up.Client(tok, limiter=shared_limiter())
