import base64
import hashlib
import hmac
import os
import time
import datetime
from collections import defaultdict, deque

import jwt
from cryptography.fernet import Fernet, InvalidToken

from .config import Config


# ---- passwords: scrypt from the standard library, per-user random salt ----
def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$%s$%s" % (base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, s, d = stored.split("$")
        dk = hashlib.scrypt(pw.encode(), salt=base64.b64decode(s), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk, base64.b64decode(d))
    except Exception:
        return False


# ---- sessions ----
def make_session_token(username: str) -> str:
    now = datetime.datetime.now(datetime.timezone.utc)
    return jwt.encode({"sub": username, "iat": now, "exp": now + datetime.timedelta(hours=Config.SESSION_HOURS), "typ": "session"},
                      Config.SECRET_KEY, algorithm="HS256")


def read_session_token(token: str):
    try:
        doc = jwt.decode(token, Config.SECRET_KEY, algorithms=["HS256"])
        return doc["sub"] if doc.get("typ") == "session" else None
    except Exception:
        return None


# ---- short-lived signed state for the Upstox OAuth round trip (CSRF protection) ----
def make_state(username: str) -> str:
    now = datetime.datetime.now(datetime.timezone.utc)
    return jwt.encode({"sub": username, "exp": now + datetime.timedelta(minutes=10), "typ": "oauth"}, Config.SECRET_KEY, algorithm="HS256")


def read_state(token: str):
    try:
        doc = jwt.decode(token, Config.SECRET_KEY, algorithms=["HS256"])
        return doc["sub"] if doc.get("typ") == "oauth" else None
    except Exception:
        return None


# ---- encryption at rest for the Upstox token ----
def _fernet() -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(("upstox-token|" + Config.SECRET_KEY).encode()).digest())
    return Fernet(key)


def encrypt(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode()


def decrypt(blob: str):
    try:
        return _fernet().decrypt(blob.encode()).decode()
    except (InvalidToken, ValueError):
        return None


# ---- login throttle (in memory, per client address) ----
class Throttle:
    def __init__(self, limit=6, window=300):
        self.limit, self.window = limit, window
        self.hits = defaultdict(deque)

    def blocked(self, key: str) -> bool:
        q, now = self.hits[key], time.time()
        while q and now - q[0] > self.window:
            q.popleft()
        return len(q) >= self.limit

    def fail(self, key: str):
        self.hits[key].append(time.time())

    def clear(self, key: str):
        self.hits.pop(key, None)
