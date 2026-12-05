#!/usr/bin/env python3
"""Builds the free website (site/) from free Yahoo Finance data. Needs no keys and no account. Runs on GitHub Actions.

    python free/build_site.py --mode swing|intraday|both [--out site] [--pause 0.4]
Each part is independent: if one fails, the previous result stays on the site and the page shows what went wrong.
"""
import argparse
import datetime
import json
import os
import shutil
import sys
import traceback
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.join(ROOT, "free")
sys.path.insert(0, os.path.join(ROOT, "backend"))
sys.path.insert(0, HERE)

from app import engine_bridge as eb                         # noqa: E402
from app import settings_store as ss                        # noqa: E402
from app.services import market, swing_screen               # noqa: E402
import yahoo_intraday                                       # noqa: E402

sc, run = eb.sc, eb.engine_run
IST = datetime.timedelta(hours=5, minutes=30)


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def load_settings(path):
    patch = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    return ss.merge(ss.with_defaults({}), patch)


def read_holidays(path):
    if not os.path.exists(path):
        return []
    out = []
    for line in open(path, encoding="utf-8"):
        line = line.split("#")[0].strip()
        if line:
            out.append(datetime.date.fromisoformat(line).isoformat())
    return out


def write_json(doc, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    os.replace(path + ".tmp", path)


def build_swing(settings, now, pause, symbols):
    f = ss.engine_config(settings, sc)
    a = types.SimpleNamespace(symbols=",".join(symbols) if symbols else None, limit=None, pause=pause, top=None)
    bars_by, like, idx, info = run.swing_data_yahoo(a, f, now)
    names = dict(sc.load_universe(run.UNIVERSE))
    doc = swing_screen.screen_loaded(bars_by, like, idx, info, now, settings, names, log, evidence={})
    doc["source"] = "Yahoo Finance (free, unofficial)"
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["swing", "intraday", "both"], default="both")
    ap.add_argument("--out", default=os.path.join(ROOT, "site"))
    ap.add_argument("--pause", type=float, default=0.4)
    ap.add_argument("--now", help="pretend it is this IST time (tests), e.g. 2026-11-26 10:30; add Z for UTC")
    ap.add_argument("--symbols", help="comma-separated symbols instead of the whole market (tests)")
    ap.add_argument("--settings", default=os.path.join(HERE, "my_settings.json"))
    ap.add_argument("--holidays", default=os.path.join(HERE, "holidays.txt"))
    args = ap.parse_args(argv)

    eb.configure(os.path.join(args.out, "_work"))            # engine scratch space, not published
    data_dir = os.path.join(args.out, "data")
    os.makedirs(data_dir, exist_ok=True)
    now = sc.parse_now(args.now) if args.now else sc.utc_now()
    meta_path = os.path.join(data_dir, "meta.json")
    meta = json.load(open(meta_path)) if os.path.exists(meta_path) else {}
    meta.update(built_at=(now + IST).isoformat(timespec="seconds"), source="Yahoo Finance (free, delayed, unofficial)")
    errors = meta.setdefault("errors", {})
    symbols = [s.strip().upper() for s in args.symbols.split(",")] if args.symbols else None

    try:
        settings = load_settings(args.settings)
        holidays = read_holidays(args.holidays)
    except (ss.SettingsError, ValueError, OSError) as e:
        errors["settings"] = "Your settings file has a problem and was not used: %s" % e
        meta["last_ok"] = False
        write_json(meta, meta_path)
        log(errors["settings"])
        shutil.copy(os.path.join(HERE, "site", "index.html"), os.path.join(args.out, "index.html"))
        return 0
    errors.pop("settings", None)
    market.get_holidays = lambda: holidays                   # the free build has no database; holidays come from free/holidays.txt
    meta["settings"] = {"capital": settings["risk"]["capital"], "max_loss_per_trade": ss.effective_max_loss(settings), "max_daily_loss": settings["risk"]["max_daily_loss"],
                        "min_rr": settings["risk"]["min_rr"]}
    meta["market"] = market.market_status(now)
    meta["holidays"] = holidays

    parts = ("swing", "intraday") if args.mode == "both" else (args.mode,)
    for part in parts:
        try:
            if part == "swing":
                doc = build_swing(settings, now, args.pause, symbols)
                write_json(doc, os.path.join(data_dir, "swing.json"))
                meta["swing_ran_at"] = (now + IST).isoformat(timespec="minutes")
            else:
                doc = yahoo_intraday.run_intraday(settings, now, args.pause, log, symbols)
                if doc.get("status") == "ok":
                    write_json(doc, os.path.join(data_dir, "intraday.json"))
                    meta["intraday_ran_at"] = (now + IST).isoformat(timespec="minutes")
                else:
                    meta["intraday_note"] = doc.get("message")
                    meta["intraday_checked_at"] = (now + IST).isoformat(timespec="minutes")
            errors.pop(part, None)
            log("%s: %s" % (part, doc.get("message", "done")))
        except Exception as e:                               # keep the old result, tell the page, never crash the deploy
            text = str(e).replace("Run: python run.py check", "Yahoo may be down or blocking this server; the next scheduled run will try again.")
            errors[part] = "%s scan failed: %s" % (part, text if isinstance(e, sc.ScanError) else "%s: %s" % (type(e).__name__, text))
            log(traceback.format_exc())
    meta["last_ok"] = not errors
    write_json(meta, meta_path)
    shutil.copy(os.path.join(HERE, "site", "index.html"), os.path.join(args.out, "index.html"))
    shutil.rmtree(os.path.join(args.out, "_work"), ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
