"""Environment configuration. Secrets live ONLY here (server environment), never in the frontend or in API responses."""
import os
import secrets

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _bool(name, default):
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


class Config:
    ENV = os.environ.get("APP_ENV", "production")
    DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))
    DATABASE_URL = os.environ.get("DATABASE_URL", "")            # empty = SQLite file inside DATA_DIR
    SECRET_KEY = os.environ.get("SECRET_KEY", "")
    ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
    ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
    UPSTOX_API_KEY = os.environ.get("UPSTOX_API_KEY", "")
    UPSTOX_API_SECRET = os.environ.get("UPSTOX_API_SECRET", "")
    UPSTOX_REDIRECT_URI = os.environ.get("UPSTOX_REDIRECT_URI", "")
    DEMO_MODE = _bool("DEMO_MODE", False)                        # synthetic data, clearly labelled, for trying the app without Upstox
    SCHEDULER_ENABLED = _bool("SCHEDULER_ENABLED", True)
    COOKIE_SECURE = _bool("COOKIE_SECURE", True)                 # set false only for plain-http local testing
    CORS_ORIGINS = [o for o in os.environ.get("CORS_ORIGINS", "").split(",") if o]
    SESSION_HOURS = int(os.environ.get("SESSION_HOURS", "12"))
    FRONTEND_DIR = os.environ.get("FRONTEND_DIR", os.path.join(os.path.dirname(BASE_DIR), "frontend", "dist"))

    @classmethod
    def database_url(cls):
        if cls.DATABASE_URL:
            return cls.DATABASE_URL
        os.makedirs(cls.DATA_DIR, exist_ok=True)
        return "sqlite:///" + os.path.join(cls.DATA_DIR, "screener.db")

    @classmethod
    def validate(cls):
        """Refuse to start with an unsafe production configuration."""
        problems = []
        if not cls.SECRET_KEY or len(cls.SECRET_KEY) < 24:
            problems.append("SECRET_KEY must be set to a random string of at least 24 characters")
        if not cls.ADMIN_PASSWORD or len(cls.ADMIN_PASSWORD) < 10:
            problems.append("ADMIN_PASSWORD must be set (at least 10 characters) to create the first login")
        return problems


def random_secret():
    return secrets.token_urlsafe(32)
