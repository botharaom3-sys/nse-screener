## Quick start: just type what you want

```
python screener.py
```
It asks: **intraday or swing?** Type one word.

- `intraday` shows opening-range breakouts right now (9:35 AM to 3:00 PM IST, trading days).
- `swing` shows daily-chart ideas for the coming sessions (best after 3:45 PM IST; before that it uses the last completed close).

Each stock comes with its own entry, stop, target, how long to hold, how many shares fit your limits, and why it was picked. Stops and
targets are worked out per stock from its own chart, never typed by hand. Your capital and maximum loss per trade come from `config.json`.
It updates the data for you, offers to log in to Upstox if the token has expired, and downloads the history the first time (about 35 minutes).
Afterwards it asks whether to paper-log any pick: type the numbers, or press Enter.

Shortcuts: `python screener.py swing`, `python screener.py intraday`, or double-click `screener.bat` (Windows) / run `./screener.sh` (Mac).
On a Mac use `python3` instead of `python`.

# nse-day-scanner

A day-trading scanner for **NSE stocks only**, in rupees and Indian time, built for a
**Rs 15,000 account**. It finds opening-range breakouts, sizes each one to your money,
and keeps a **paper-trading journal** so you can see, with charges counted, whether the
method makes money *before* you risk any.

It never places an order and never asks for a password or broker key. You trade by hand.

**Not financial advice.** SEBI's FY26 study found about 88% of individual F&O traders lost
money. That study covers derivatives, and cash-market numbers are thinner, but small
accounts and frequent trading lose most often. Treat this as a way to test an idea cheaply.

## Quick start

You need Python 3.8 or newer (python.org). Nothing else to install.

- **Windows:** double-click `start_windows.bat`
- **Mac / Linux:** `./start_mac_linux.sh`
- or in a terminal in this folder: `python run.py check` (on Mac/Linux `python3`)

Do `check` first. It confirms this computer can reach Yahoo's chart data. Your stock list
is already built from your NSE file (`data/universe_nse.txt`, 2,420 EQ stocks).

## The daily routine (all times IST)

| time | do |
| --- | --- |
| before 9:15 | `python run.py daily` for a watchlist of daily-chart setups (ideas, not entries) |
| 9:35 to 15:00 | `python run.py scan`. The first scan is valid at 9:35, when the 15-minute range (9:15 to 9:30) and one breakout bar have closed |
| when you like one | `python run.py log 1` paper-logs hit number 1. Refused if you hit the day's limits |
| by 15:10 | be flat. Brokers auto-close intraday positions about 15:15 to 15:25 and may charge for it |
| after 15:10 | `python run.py settle` replays the day's 5-minute bars and closes your paper trades |
| any time | `python run.py report` your record, net of estimated charges |

A scan with no hits is a normal result. Do not force a trade.

## What a hit means

```
#1  SBIN  09:35  entry Rs 503.00  stop Rs 500.50  target Rs 505.50  buy 29 sh = Rs 14,587.00  max loss Rs 72.50
```

- **Entry** is the close of the bar that broke above the opening range. Your real fill will differ.
- **Stop** is the middle of the opening range. **Target** is 1R: as far above entry as the stop is below.
- **Shares** are whole shares, limited by whichever is smaller: your max loss at the stop, or
  the cash you allow in one trade. `max loss` is the loss *if the stop fills at its price*. A fast
  market or a gap can fill worse.
- A hit marked **SKIP** cannot be sized inside your limits. Leave it.

## Charges matter more than you think

On a small account, brokerage, STT, GST, stamp duty and exchange fees take a big bite.
Try: `python run.py charges --buy 503 --sell 505.5 --qty 29`. With default rates that winning
1R trade grosses Rs 72.50 and nets about Rs 57: charges take roughly a fifth of the profit,
and a loser costs its loss *plus* charges. The rates in `config.json` are **approximate**:
replace them with your broker's own charge calculator numbers.

## Settings (`config.json`)

| key | default | meaning |
| --- | --- | --- |
| `capital` | 15000 | cash for trading |
| `max_loss_per_trade` | 150 | 1% of capital. Above 5% the program warns you |
| `max_position_pct` | 100 | most of capital in one trade. Cash only, no margin |
| `min_price` / `max_price` | 20 / 3000 | skips penny stocks and shares too dear to size |
| `min_value` | 2,500,000 | rupees traded so far today. Skips thin stocks |
| `no_entries_after` / `flat_by` | 15:00 / 15:10 | last entry, and out-by time (5-minute marks) |
| `max_trades_per_day` | 2 | `log` refuses more |
| `max_daily_loss` | 300 | 2%. After this net loss `log` refuses: stop for the day |
| `charges` | see file | rates for the estimate |

## Before real money

1. Paper trade every day until you have **30 or more closed trades**. Fewer says nothing.
2. Read `python run.py report`. If **net is not positive after charges, do not trade it live.**
3. If you ever do, start with an amount you can lose completely. No margin, no options, no F&O.

## How `settle` decides (so you can judge its honesty)

It walks 5-minute bars after the signal. If the stop and target are both touched inside one bar,
it counts the **stop**. A stop fills at its price (real stops can slip). At 15:10 it exits at the
close of the 15:05 bar. If Yahoo is missing a bar it leaves the trade OPEN rather than guess.

## Limits

- Data is Yahoo Finance's unofficial chart feed: it can lag, rate-limit, or change. Confirm
  prices in your broker before acting.
- NSE holidays are not built in. On a holiday there are no bars and the scan says so.
- BE/BZ (trade-for-trade) and SME stocks are excluded: they have no normal intraday trading.
- It uses 5-minute bars from a free feed, not live ticks. A breakout can already be old by the time you act.
- If a scan reports many failed requests, you are probably rate-limited. Wait a few minutes or add `--pause 1`.

## Using Upstox as the data source (all ~2,400 NSE stocks)

With an Upstox token the tool uses Upstox instead of Yahoo for everything: intraday scan, swing screen, swing backtest and settling.
Without a token it falls back to Yahoo and says so. Force one with `--source upstox` or `--source yahoo`, or set `"data_source"` in `config.json`.
The tool only READS market data. It never places an order.

**One-time setup (about 15 minutes)**

1. Log in at https://account.upstox.com/developer/apps and create an app. Note the API key and API secret. Set a redirect URL
   (for example `https://127.0.0.1`: the page may show an error after login, that is fine, you only need the address).
2. Copy `upstox_app.example.json` to `upstox_app.json` and fill in the three values. Keep this file private.
3. `python run.py upstox-login`: it prints a login address. Open it, log in, copy the whole address you land on and paste it back.
   Shortcut: if your app page in the dashboard can generate a token for you, run `python run.py upstox-login --token <token>`.
4. `python run.py upstox-check`: confirms the quote and candle calls work.
5. `python run.py upstox-sync`: downloads daily history for every NSE stock. **The first run takes about 35 minutes** because Upstox allows
   2,000 candle requests per 30 minutes and the tool stays under it. You can stop it (Ctrl+C) and run it again: it carries on where it stopped.

**Every day:** tokens are short-lived, so run `python run.py upstox-login` once in the morning (the tool tells you when it has expired).
After 3:45 PM IST, `python run.py swing` updates only the liquid stocks that are out of date (a few minutes), then screens the whole market from
the saved history. During the day, `python run.py scan` reads live quotes for all stocks in a few calls, shortlists the strong ones, and fetches
5-minute candles for the shortlist only (default 150, `--shortlist N`), then applies the same opening-range rules as before.

**Where the data lives:** `data/cache/` (a small compressed file per stock). Delete the folder to start over.

**Things I could not confirm:** Upstox's rate limits and endpoints are taken from its public documentation, but I could not test against the live
service, so run `upstox-check` first. If Upstox changes an endpoint, the error message names it. Replaying an earlier day (`--at`, or `--now` on another day)
needs Yahoo data, because Upstox's intraday endpoint only returns the current day.

**Data terms:** Upstox staff have said on their community forum that API data may be used for analysis, and that derived signals and reports
can be shared if the raw market data is not redistributed. That is a forum answer, not the formal terms. If you will send these ideas to clients,
read Upstox's API terms and ask Upstox support for written confirmation.

## Swing screener (daily chart): entry, stop, target and how long to hold

Everything above is intraday. The swing part is separate: it reads **daily** candles, runs after the close, and gives
each idea a full plan. Long only, delivery (CNC) trades, held for days, not minutes.

**Routine**

1. `python run.py swing-backtest` once, then again every month or two. About 3 to 5 minutes. It replays every setup on
   about 5 years of history for your 150 most liquid stocks and saves a verdict per setup.
2. After 3:30 PM IST: `python run.py swing`. Open `output/swing.html` in a browser (or read the console).
3. Paper-log what you would take: `python run.py swing-log 1 2`. Check it on later days with `python run.py swing-settle`,
   and read `python run.py swing-report`. Use `--only-passed` on the screen to hide setups that failed their backtest.

**What each idea shows:** the entry rule (a buy-stop trigger, or the next open), the stop, the target, the maximum days to
hold and the date to review by, how many shares fit your Rs risk limit, the charges at target and at stop, the
reasons it was picked (the actual numbers), and the backtest evidence for its setup.

**The four setups** (each is a published idea, tested on its own, none is tuned to fit):

| Setup | What it looks for | Stop | Target | Max hold |
|---|---|---|---|---|
| BREAKOUT | Leader (trend template) closes above its prior 55-day high on 1.5x volume, near its 52-week high | below the breakout level / day low, at least 1.5 ATR | 3R | 15 days |
| PULLBACK | Leader pulls back 3%+ to its 20-day average, RSI 35-60, then turns up | below the 5-day low, at least 1.5 ATR | 2R | 10 days |
| NR7 | Leader prints its narrowest range in 7 days as an inside day (squeeze) | below that day's low, at least 1.5 ATR | 2.5R | 8 days |
| RSI2 | Stock above its 200-day average drops hard for 1-3 days (RSI-2 under 10) | 2.5 ATR below | sell at a close above the 5-day average (shown target is a guide) | 6 days |

"Leader" = the Minervini trend template: price above the 150 and 200-day averages, 50 > 150 > 200, the 200-day rising for a
month, price 30% above its 52-week low and within 25% of its high, and relative strength in the top 30% of the stocks in the run.
R = the distance from entry to stop, so 2R means the target is twice as far as the stop.

**Market filter:** if the Nifty 50 closes below its 200-day average, BREAKOUT, PULLBACK and NR7 switch off (RSI2 still runs).

**Why a backtest is part of the screener.** Any long setup looks good in a rising market. So the backtest compares each setup
with a *control*: the same stock, a random day in the same kind of up-trend, with the same stop distance, reward-to-risk and time limit.
A setup is `PASSED` only with 100+ trades, a positive result after costs in **both halves** of the history, and an
edge over the control with t of 2 or more. `PASSED` means "did not fail these checks on past data". It does not mean it will work.
`UNTESTED` and `NOT PASSED` setups still print, clearly labelled, so you can see what the screen found.

**Honest limits of the numbers**

- The stock list is today's NSE list, so companies that were delisted or collapsed are missing. This flatters every result.
- Free data, split-adjusted but not checked against NSE's own files. Each trade is tested alone, with no portfolio limit.
  Trades on the same days are not independent, so t-statistics are generous.
- The daily bar cannot show the order of events inside a day. When stop and target are both inside one bar, the stop is counted.
  A gap through the stop fills at the open, worse than the stop. Real fills can be worse still (circuit limits, thin stocks).
- Costs: the config assumes 0.25% round trip plus 0.10% slippage per side. The flat depository charge (about Rs 16 per sell) is
  large on a Rs 15,000 account: an idea is marked SKIP if charges would take more than 30% of the profit at target.
- Holidays are not built in; "days" are weekdays. Charges are approximate: use your broker's calculator.
- A screen is a list of rule matches. Many will lose. The expected result per trade is small and the losing streaks are real.

**If you give any of these to clients:** a stock with a target and stop is a research recommendation under SEBI's research
analyst rules. Keep the rationale (the "why" lines), the date and data used (each screen is saved as `output/swing_<date>.json`),
required disclosures and risk profiling. This tool does not do that for you. Check with your compliance adviser.

**Swing settings** (`config.json`, block `"swing"`): `max_position_pct` (share of capital in one idea), `max_open_positions`,
`min_traded_value`, `rs_min`, `regime_filter`, `max_charge_share`, `cost_roundtrip_pct`, `slippage_pct_per_side`.
Less common ones (min/max stop in ATR, RSI-2 level, minimum trades to pass) have defaults in `scanner.py`.

## Files

```
run.py            the program (all commands)       scanner.py   the engine (intraday)       upstox.py   Upstox data source
journal.py        intraday paper journal           swing.py     the swing screener, backtest and swing journal
config.json       your settings                    data/EQUITY_L.csv NSE's list (your file)   data/universe_nse.txt  built from it
tests/            offline tests: python -m unittest discover -s tests
output/           swing.html, swing.json, dated copies of every screen, swing_stats.json (backtest verdicts)
journal/          trades.csv (intraday), swing_trades.csv (swing)
```

To refresh the stock list: download a new `EQUITY_L.csv` from NSE (Market Data, Securities
available for Trading), put it in `data/`, run `python run.py setup`.
