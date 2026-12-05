"""screener.py: the one front door. Run it, type  intraday  or  swing, get stocks with entry, stop and target.

    python screener.py              asks you
    python screener.py swing        no question
    python screener.py intraday

It uses the settings in config.json (capital, maximum loss per trade). Each stock gets its own stop and target
from its own price action (swing: ATR-based and chart levels; intraday: the opening range), so nothing is typed by hand.
It places no orders. Not financial advice.
"""
import sys

import run
import scanner as sc
import upstox as up

MODES = {"intraday": "intraday", "i": "intraday", "day": "intraday", "1": "intraday",
         "swing": "swing", "s": "swing", "2": "swing",
         "quit": "quit", "q": "quit", "exit": "quit", "0": "quit"}
YES = ("y", "yes", "ha", "haan")


def ask_mode(input_fn=input):
    while True:
        raw = input_fn("\nWhat do you want?  type  intraday  or  swing   (q to quit): ").strip().lower()
        if raw in MODES:
            return MODES[raw]
        print("Please type  intraday  or  swing  (or q).")


def yes(input_fn, question):
    return input_fn(question + " (y/n): ").strip().lower() in YES


def ist_now():
    return sc.to_ist(sc.utc_now())


def source_line():
    if up.load_token(run.BASE):
        return "Data: Upstox (a token was found)."
    return "Data: Yahoo (free). To use Upstox: python run.py upstox-login"


def run_with_recovery(argv, input_fn):
    """Runs one command; if the Upstox token is dead, offers to log in; if no history exists yet, downloads it."""
    rc = run.main(argv)
    for _ in range(3):
        if rc == 2:
            if yes(input_fn, "\nYour Upstox token is missing or expired. Log in now?"):
                if run.main(["upstox-login"]) != 0:
                    return 1
                rc = run.main(argv)
            elif yes(input_fn, "Use free Yahoo data for this run instead?"):
                return run.main(argv + ["--source", "yahoo"])
            else:
                return rc
        elif rc == 3:
            print("\nNo price history on this computer yet. Downloading it now: the first time takes about 35 minutes.")
            print("You can stop with Ctrl+C and start again later: it carries on where it stopped.\n")
            while True:
                rc = run.main(["upstox-sync"])
                if rc != 0 or not run.LAST_SYNC or not run.LAST_SYNC.get("remaining"):
                    break
                print("Still downloading (Upstox allows a limited number of requests per half hour; the tool waits as needed)...")
            if rc != 0:
                return rc
            rc = run.main(argv)
        else:
            break
    return rc


def after_results(mode, input_fn):
    raw = input_fn("\nPaper-log any of these? Type the numbers (like 1 2) or press Enter to skip: ").strip()
    nums = [t for t in raw.replace(",", " ").split() if t.isdigit()]
    if nums:
        run.main([("log" if mode == "intraday" else "swing-log")] + nums)


def do_mode(mode, input_fn, extra=()):
    t = ist_now()
    if mode == "intraday":
        open_now = t.weekday() < 5 and (9, 35) <= (t.hour, t.minute) < (15, 0)
        if not open_now:
            print("\nIntraday breakouts are only available 9:35 AM to 3:00 PM IST on trading days. It is %s IST on %s now."
                  % (sc.clock(t), t.strftime("%A")))
            if yes(input_fn, "Show swing ideas instead?"):
                return do_mode("swing", input_fn, extra)
            return 0
        argv = ["scan"]
    else:
        if t.weekday() < 5 and (t.hour, t.minute) < (15, 45):
            print("\nToday's daily candle is not final yet, so this uses the close of the last completed session.")
        argv = ["swing"]
    print(source_line())
    rc = run_with_recovery(argv + list(extra), input_fn)
    if rc == 0:
        after_results(mode, input_fn)
    return rc


def main(argv=None, input_fn=input):
    args = list(sys.argv[1:] if argv is None else argv)
    extra = []
    if "--show" in args:
        i = args.index("--show")
        extra, args = args[i:i + 2], args[:i] + args[i + 2:]
    print("NSE screener. Ideas with entry, stop, target and holding time. Not advice; paper-trade first.")
    if args:
        mode = MODES.get(args[0].lower())
        if mode in (None, "quit"):
            print("Use:  python screener.py intraday   or   python screener.py swing")
            return 1
        return do_mode(mode, input_fn, extra)
    while True:
        mode = ask_mode(input_fn)
        if mode == "quit":
            return 0
        do_mode(mode, input_fn, extra)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace")
    except AttributeError:
        pass
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.")
        sys.exit(130)
