"""Loads the ORIGINAL notebook engine (backend/engine/*.py, unchanged) and points its storage at DATA_DIR.

scanner.py  - intraday opening-range logic, sizing, charges, config defaults
swing.py    - four daily setups, relative strength, backtest with control trades, swing journal helpers
upstox.py   - Upstox client, rate limiter, instrument list, candle parsing, resumable daily cache
run.py      - command layer; only its data-loading helpers are reused here
"""
import os
import sys
import threading

ENGINE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine")
if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

import scanner as sc          # noqa: E402
import swing                  # noqa: E402
import dataquality            # noqa: E402
import upstox as up           # noqa: E402
import journal as engine_journal   # noqa: E402
import run as engine_run      # noqa: E402

__all__ = ["sc", "swing", "up", "engine_journal", "engine_run", "configure", "SharedLimiter", "cache_dir", "output_dir"]

_data_dir = None


def configure(data_dir):
    global _data_dir
    _data_dir = data_dir
    cache = os.path.join(data_dir, "cache")
    out = os.path.join(data_dir, "output")
    os.makedirs(cache, exist_ok=True)
    os.makedirs(out, exist_ok=True)
    engine_run.CACHE_DIR = cache
    engine_run.SWING_STATS = os.path.join(out, "swing_stats.json")
    up.PERSIST_PATH = os.path.join(cache, "ratelimit.json")


def cache_dir():
    return os.path.join(_data_dir, "cache")


def output_dir():
    return os.path.join(_data_dir, "output")


class SharedLimiter(up.RateLimiter):
    """One rate limiter for the whole server process: every job shares the same Upstox request budget."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._lock = threading.Lock()

    def wait(self):
        with self._lock:
            super().wait()
