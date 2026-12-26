"""Email alerts for the free screener. Standard library only; never raises, so an alert problem can never break a scan.

What is sent (each at most once, thanks to a small memory file next to the data):
  * swing      after the evening swing scan: the top ideas with entry zone, stop, targets, size and worst-case loss
  * intraday   each new intraday idea of today, while its data is fresh
  * warnings   once a day if the live Upstox feed was not used, or if the Upstox close check could not run (an expired token is the usual cause)
  * failure    when the scheduled run itself fails

Nothing is sent unless EMAIL_ADDRESS and EMAIL_APP_PASSWORD are set (EMAIL_TO, EMAIL_SMTP_HOST and EMAIL_SMTP_PORT are optional; the defaults suit Gmail).
The password is never printed.
These are research ideas, not advice, and each message says so.
"""
import argparse
import datetime
import json
import os
import sys
import smtplib
import ssl
from email.message import EmailMessage
from typing import Callable, Dict, List, Optional, Tuple

IST = datetime.timedelta(hours=5, minutes=30)
MAX_TEXT = 6000
MAX_SWING_IDEAS = 3
MAX_INTRADAY_PER_RUN = 5
SWING_MAX_AGE_DAYS = 4           # a swing scan older than this is stale: no alert is sent for it
INTRADAY_MAX_AGE_MIN = 60
KEEP_DAYS = 14
FOOTER = "Research idea, not advice. Confirm the live price in your broker before acting."


def _num(x) -> Optional[float]:
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def rs(x, d: int = 2) -> str:
    v = _num(x)
    return "-" if v is None else "₹{:,.{d}f}".format(v, d=d)


def _load(path: str) -> Optional[Dict]:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def evidence_fn(journal: Optional[Dict], backtest: Optional[Dict]) -> Optional[Callable[[str], Dict]]:
    """The same verdict the Market and proof tab shows, so an email never promotes a setup the page says not to trade:
    FAILED = back-test NOT PASSED on 100+ trades, or 50+ closed paper trades with an average of zero or less;
    PROVEN SO FAR = back-test PASSED and 30+ closed paper trades with a positive average; anything else is UNPROVEN."""
    if not journal and not backtest:
        return None
    raw = (journal or {}).get("trades") or []
    trades = list(raw.values()) if isinstance(raw, dict) else list(raw)
    setups = (backtest or {}).get("setups") or {}

    def ev(name: str) -> Dict:
        name = str(name or "").upper()
        rs = []
        for t in trades:
            if str(t.get("setup", "")).upper() == name and t.get("status") == "CLOSED":
                v = _num(t.get("R_net"))
                v = _num(t.get("R")) if v is None else v
                if v is not None:
                    rs.append(v)
        n = len(rs)
        avg = sum(rs) / n if n else None
        b = setups.get(name) or {}
        verdict, bn, bexp = b.get("verdict"), int((b.get("stats") or {}).get("n") or 0), _num((b.get("stats") or {}).get("exp_R"))
        if verdict == "PASSED" and n >= 30 and (avg or 0) > 0:
            label = "PROVEN SO FAR"
        elif (verdict == "NOT PASSED" and bn >= 100) or (n >= 50 and avg is not None and avg <= 0):
            label = "FAILED"
        else:
            label = "UNPROVEN"
        return {"label": label, "fN": n, "fAvg": avg, "verdict": verdict, "bn": bn, "bexp": bexp}
    return ev


def _evidence_text(e: Dict) -> str:
    bt = ("back-test %s (%d trades, %+.2fR)" % (e["verdict"], e["bn"], e["bexp"]) if e.get("verdict") and e.get("bexp") is not None else "no back-test")
    fw = ("paper forward test %d closed, %+.2fR average" % (e["fN"], e["fAvg"]) if e["fN"] else "no paper trades closed yet")
    return "%s | %s | %s" % (e["label"], bt, fw)


# ------------------------------------------------------------------ message builders: each returns [(dedup_key, text)]
def _event_line(r: Dict) -> str:
    if r.get("event_check") != "ok":
        return "Events: not checked (NSE data unavailable). Confirm the results date on NSE."
    evs = r.get("events") or []
    if not evs:
        return "Events: none found in NSE data (not a guarantee)."
    return "Events: " + "; ".join("in the F&O ban period" if e.get("kind") == "F&O BAN" else "%s %s (%sd)" % (str(e.get("kind", "")).lower(), e.get("date"), e.get("days")) for e in evs)


def swing_messages(doc: Optional[Dict], now_utc: datetime.datetime, ev: Optional[Callable] = None) -> List[Tuple[str, str]]:
    if not doc or not doc.get("signal_date"):
        return []
    try:
        sd = datetime.date.fromisoformat(str(doc["signal_date"])[:10])
    except ValueError:
        return []
    if ((now_utc + IST).date() - sd).days > SWING_MAX_AGE_DAYS:
        return []                                                   # an old scan is not news
    recs = [r for r in (doc.get("recs") or []) if (r.get("price_check") or {}).get("status") != "MISMATCH"]
    recs.sort(key=lambda r: (r.get("best_rank") or 99, -(_num(r.get("score")) or 0)))
    head = "NSE Screener | swing scan %s" % sd.strftime("%d %b %Y")
    hidden_note = ""
    if ev:
        failed = [r for r in recs if ev(r.get("setup"))["label"] == "FAILED"]
        recs = [r for r in recs if r not in failed]
        if failed:
            names = sorted({str(r.get("setup")) for r in failed})
            hidden_note = "Not shown: %d idea(s) from setup(s) the screener marks FAILED: do not trade (%s)." % (len(failed), ", ".join(names))
    held = [r for r in recs if any(e.get("kind") == "RESULTS" and e.get("in_window") for e in (r.get("events") or []))]
    if held:                                                       # the page makes these a SKIP, so the email does not promote them either
        recs = [r for r in recs if r not in held]
        hidden_note = " ".join(x for x in (hidden_note, "Not shown: %d idea(s) with results inside the holding window (%s)." % (len(held), ", ".join(str(r.get("symbol")) for r in held))) if x)
    if not recs:
        verdict = str(doc.get("today_verdict") or "No idea passed the checks on this close.")[:220]
        return [("%s|swing-none" % sd, "\n".join(x for x in (head, "NO TRADE: %s" % verdict, hidden_note, "Standing aside is a position.", FOOTER) if x))]
    lines = [head, "Top %d of %d idea(s). Take at most 2 new positions at once." % (min(len(recs), MAX_SWING_IDEAS), len(recs)), ""]
    for i, r in enumerate(recs[:MAX_SWING_IDEAS], 1):
        lo, hi, stop = _num(r.get("entry_low")), _num(r.get("entry_high")), _num(r.get("stop"))
        chase = (hi + 0.25 * (hi - stop)) if None not in (hi, stop) else None
        proven = "" if not r.get("watchlist") else " | PAPER ONLY (setup not back-test proven)"
        pc = (r.get("price_check") or {}).get("status")
        check = "close verified with Upstox" if pc == "VERIFIED" else "close not cross-checked"
        lines += ["#%d %s%s" % (i, r.get("symbol", "?"), proven),
                  "  Buy zone %s to %s | stop %s" % (rs(lo), rs(hi), rs(stop)),
                  "  Targets %s / %s | reward:risk 1:%s" % (rs(r.get("target1")), rs(r.get("target2")), "%.1f" % _num(r.get("reward_risk")) if _num(r.get("reward_risk")) else "-"),
                  "  %s share(s) | worst-case loss %s (filled at the top of the zone)" % (r.get("shares", "?"), rs(r.get("max_loss"), 0)),
                  "  Place nothing before 09:45. Skip if it opens above %s or below %s." % (rs(chase), rs(stop)),
                  "  %s" % check, "  %s" % _event_line(r)]
        if ev:
            lines.append("  Evidence: %s" % _evidence_text(ev(r.get("setup"))))
        lines.append("")
    if hidden_note:
        lines.append(hidden_note)
    lines.append(FOOTER)
    return [("%s|swing" % sd, "\n".join(lines)[:MAX_TEXT])]


def intraday_messages(doc: Optional[Dict], now_utc: datetime.datetime, ev: Optional[Callable] = None) -> List[Tuple[str, str]]:
    if not doc or doc.get("status") != "ok" or not doc.get("data_as_of"):
        return []
    now_ist = (now_utc + IST).replace(tzinfo=None)
    try:
        asof = datetime.datetime.fromisoformat(str(doc["data_as_of"])[:16])
    except ValueError:
        return []
    age_min = (now_ist - asof).total_seconds() / 60.0
    if asof.date() != now_ist.date() or age_min > INTRADAY_MAX_AGE_MIN or age_min < -10:
        return []                                                   # yesterday's calls, or data too old to act on
    mode = (doc.get("data_source") or {}).get("mode", "?")
    out = []
    for r in (doc.get("recs") or []):
        if r.get("status") not in (None, "OK") or r.get("strict") is False:
            continue
        e = ev(r.get("strategy")) if ev else None
        if e and e["label"] == "FAILED":
            continue                                                 # the page says do not trade this strategy
        key = "%s|intraday|%s|%s|%s" % (asof.date(), r.get("symbol"), r.get("direction"), r.get("signal_hhmm"))
        text = "\n".join([
            "NSE Screener | INTRADAY %s %s (%s, %s data)" % (r.get("direction", "?"), r.get("symbol", "?"), r.get("strategy", "?"), mode),
            "  Entry %s | stop %s" % (rs(r.get("entry")), rs(r.get("stop"))),
            "  Targets %s / %s | reward:risk 1:%s" % (rs(r.get("target1")), rs(r.get("target2")), "%.1f" % _num(r.get("rr1")) if _num(r.get("rr1")) else "-"),
            "  %s share(s) | max loss %s | signal %s | be flat by %s" % (r.get("shares", "?"), rs(r.get("max_loss"), 0), r.get("signal_hhmm", "?"), r.get("flat_by", "15:10")),
            "  Data: %s" % ("live from Upstox" if mode == "LIVE" else "NOT live (%s): check the price in your broker" % mode)]
            + (["  Evidence: %s" % _evidence_text(e)] if e else []) + [FOOTER])
        out.append((key, text[:MAX_TEXT]))
    return out[:MAX_INTRADAY_PER_RUN]


def warning_messages(swing: Optional[Dict], intraday: Optional[Dict], now_utc: datetime.datetime, mode: str) -> List[Tuple[str, str]]:
    today = (now_utc + IST).date()
    out = []
    if mode in ("swing", "both") and swing:
        pc = swing.get("price_check") or {}
        if pc.get("status") in ("unavailable", "no_token"):
            out.append(("%s|warn-swing-check" % today, "NSE Screener WARNING: the Upstox close check did not run (%s). The swing ideas rest on Yahoo data only. "
                        "If you use Upstox, the token may have expired: renew it and run the scan again." % (str(pc.get("reason") or pc.get("status"))[:160])))
    if mode in ("intraday", "both") and intraday and intraday.get("status") == "ok":
        ds = intraday.get("data_source") or {}
        if ds.get("mode") not in (None, "LIVE"):
            out.append(("%s|warn-intraday-feed" % today, "NSE Screener WARNING: intraday prices are %s, not live Upstox (%s). Prices can be about 15 minutes late. "
                        "If you use Upstox, the token may have expired: renew it." % (ds.get("mode"), str(ds.get("reason") or "no reason given")[:160])))
    return out


def failure_message(mode: str, env: Dict[str, str]) -> Tuple[str, str]:
    url = ""
    if env.get("GITHUB_REPOSITORY") and env.get("GITHUB_RUN_ID"):
        url = "\n%s/%s/actions/runs/%s" % (env.get("GITHUB_SERVER_URL", "https://github.com"), env["GITHUB_REPOSITORY"], env["GITHUB_RUN_ID"])
    return ("fail|%s" % env.get("GITHUB_RUN_ID", datetime.datetime.now(datetime.timezone.utc).isoformat()),
            "NSE Screener ALERT: the scheduled %s run FAILED. The site may be showing older data.%s" % (mode, url))


# ------------------------------------------------------------------ sending and memory
def send_email(cfg: Dict[str, str], subject: str, body: str, ssl_cls: Callable = smtplib.SMTP_SSL, plain_cls: Callable = smtplib.SMTP) -> bool:
    """True if the mail server accepted the message. The password is never printed, not even in an error."""
    msg = EmailMessage()
    msg["Subject"] = subject[:100]
    msg["From"] = cfg["address"]
    msg["To"] = cfg["to"]
    msg.set_content(body)
    try:
        if int(cfg["port"]) == 465:
            with ssl_cls(cfg["host"], 465, timeout=30, context=ssl.create_default_context()) as srv:
                srv.login(cfg["address"], cfg["password"])
                srv.send_message(msg)
        else:
            with plain_cls(cfg["host"], int(cfg["port"]), timeout=30) as srv:
                srv.starttls(context=ssl.create_default_context())
                srv.login(cfg["address"], cfg["password"])
                srv.send_message(msg)
        return True
    except smtplib.SMTPAuthenticationError:
        print("  The mail server refused the login. Check EMAIL_ADDRESS and that EMAIL_APP_PASSWORD is an app password, not your normal password.")
    except Exception as e:                                           # network trouble, timeout...
        print("  Email not sent (%s)." % type(e).__name__)
    return False


def _email_cfg(env: Dict[str, str]) -> Optional[Dict[str, str]]:
    addr, pw = (env.get("EMAIL_ADDRESS") or "").strip(), (env.get("EMAIL_APP_PASSWORD") or "").replace(" ", "")
    if not (addr and pw):
        return None
    return {"address": addr, "password": pw, "to": (env.get("EMAIL_TO") or "").strip() or addr,
            "host": (env.get("EMAIL_SMTP_HOST") or "").strip() or "smtp.gmail.com", "port": (env.get("EMAIL_SMTP_PORT") or "").strip() or "465"}


def _load_state(path: str) -> Dict:
    st = _load(path)
    return st if isinstance(st, dict) and isinstance(st.get("sent"), list) else {"sent": []}


def _prune(sent: List[str], today: datetime.date) -> List[str]:
    keep = []
    for k in sent:
        try:
            if (today - datetime.date.fromisoformat(k[:10])).days <= KEEP_DAYS:
                keep.append(k)
        except ValueError:
            keep.append(k)
    return keep[-400:]


def run(data_dir: str, mode: str, failed: bool = False, dry_run: bool = False, env: Optional[Dict[str, str]] = None,
        now_utc: Optional[datetime.datetime] = None, sender: Callable = send_email, out: Callable[[str], None] = print) -> Dict:
    env = os.environ if env is None else env
    now_utc = now_utc or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    cfg = _email_cfg(env)
    if not dry_run and not cfg:
        out("Alerts are off: EMAIL_ADDRESS / EMAIL_APP_PASSWORD are not set.")
        return {"sent": 0, "skipped": 0, "enabled": False}
    swing, intraday = _load(os.path.join(data_dir, "swing.json")), _load(os.path.join(data_dir, "intraday.json"))
    ev = evidence_fn(_load(os.path.join(data_dir, "journal.json")), _load(os.path.join(data_dir, "backtest.json")))
    msgs: List[Tuple[str, str]] = []
    if failed:
        msgs.append(failure_message(mode, env))
    else:
        if mode in ("swing", "both"):
            msgs += swing_messages(swing, now_utc, ev)
        if mode in ("intraday", "both"):
            msgs += intraday_messages(intraday, now_utc, ev)
        msgs += warning_messages(swing, intraday, now_utc, mode)
    state_path = os.path.join(data_dir, "alert_state.json")
    state = _load_state(state_path)
    sent_n = skipped = 0
    for key, text in msgs:
        if key in state["sent"]:
            skipped += 1
            continue
        if dry_run:
            out("--- (dry run) would send ---\n" + text)
            sent_n += 1
            continue
        if sender(cfg, text.split("\n", 1)[0], text):
            state["sent"].append(key)
            sent_n += 1
        else:
            skipped += 1                                             # not marked as sent: the next run tries again
    if not dry_run and sent_n:
        try:
            os.makedirs(data_dir, exist_ok=True)
            state["sent"] = _prune(state["sent"], (now_utc + IST).date())
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(state, f)
        except OSError as e:
            out("Could not save the alert memory (%s): the same alert may repeat." % type(e).__name__)
    out("Alerts: %d sent, %d skipped (already sent or failed)." % (sent_n, skipped))
    return {"sent": sent_n, "skipped": skipped, "enabled": True}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Send email alerts for the latest scan.")
    ap.add_argument("--data", default=os.path.join("site", "data"))
    ap.add_argument("--mode", default="both", choices=["both", "swing", "intraday", "backtest"])
    ap.add_argument("--fail", action="store_true", help="send a 'the run failed' alert instead")
    ap.add_argument("--dry-run", action="store_true", help="print what would be sent; send nothing")
    a = ap.parse_args(argv)
    try:
        run(a.data, a.mode, failed=a.fail, dry_run=a.dry_run)
    except Exception as e:                                           # alerts must never fail a scan
        print("Alerts skipped because of an unexpected problem (%s)." % type(e).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
