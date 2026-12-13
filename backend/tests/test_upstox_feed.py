"""Live-data module: instruments, batch quotes, candles, merge with delayed history, error handling. Responses are shaped like the official Upstox docs."""


def _check(cond, msg):
    assert cond, msg


def test_upstox_feed_module():
    import gzip, json, datetime
    import upstox_data as U
    from app import intraday_plus as ip
    ok = _check
    # 1) instruments: keep NSE_EQ + EQ only; BE series, BSE rows, F&O rows excluded
    rows = [{"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "RELIANCE", "instrument_key": "NSE_EQ|INE002A01018"},
            {"segment": "NSE_EQ", "instrument_type": "BE", "trading_symbol": "JOCIL", "instrument_key": "NSE_EQ|INE839G01010"},
            {"segment": "BSE_EQ", "instrument_type": "A", "trading_symbol": "RELIANCE", "instrument_key": "BSE_EQ|INE002A01018"},
            {"segment": "NSE_FO", "instrument_type": "FUT", "trading_symbol": "RELIANCE FUT", "instrument_key": "NSE_FO|52023"}]
    rows += [{"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "S%d" % i, "instrument_key": "NSE_EQ|INE%05d" % i} for i in range(700)]
    m = U.parse_instruments(rows); ok(m["RELIANCE"] == "NSE_EQ|INE002A01018" and "JOCIL" not in m and len(m) == 701, "instrument filter keeps only plain NSE equities (%d)" % len(m))
    gz = gzip.compress(json.dumps(rows).encode()); calls = []
    def fake_fetch(u): calls.append(u); return gz
    U._INSTR_CACHE.clear(); mm = U.load_instruments(fetch=fake_fetch); ok(len(mm) == 701 and calls[0].endswith("NSE.json.gz"), "loads NSE.json.gz first")
    bad = lambda u: (_ for _ in ()).throw(U.UpstoxError("down")) if u.endswith("NSE.json.gz") else gz
    U._INSTR_CACHE.clear(); ok(len(U.load_instruments(fetch=bad)) == 701, "falls back to complete.json.gz when NSE.json.gz fails")
    try: U.load_instruments(fetch=lambda u: gzip.compress(b"[]")); ok(False, "empty file must raise")
    except U.UpstoxError as e: ok("could not read" in str(e), "an empty instrument file raises a clear error")
    # 2) LTP: batching at 500, keyed by token or by 'NSE_EQ:SYM' name
    s2k = {"S%d" % i: "NSE_EQ|INE%05d" % i for i in range(1203)}; seen = []
    def fake_get(url, tok):
        seen.append(url); assert tok == "T"
        import urllib.parse as _p
        keys = _p.unquote(url.split("instrument_key=")[1]).split(",")
        data = {}
        for j, k in enumerate(keys):
            sym = [s for s, kk in s2k.items() if kk == k][0]
            if j % 2: data["NSE_EQ:" + sym] = {"last_price": 100 + j, "volume": 1000 * j, "cp": 99.5, "instrument_token": k}      # keyed by name, with token
            else: data["NSE_EQ:" + sym] = {"last_price": 100 + j, "volume": 1000 * j, "cp": 99.5}                               # keyed by name only
        return {"status": "success", "data": data}
    live = U.fetch_ltp(s2k, "T", get=fake_get, pause=0)
    ok(len(seen) == 3 and max(len(u.split("instrument_key=")[1].split(",")) for u in seen) <= 500, "1,203 stocks -> %d requests, none over 500 keys" % len(seen))
    ok(len(live) == 1203 and live["S0"]["cp"] == 99.5 and live["S1"]["volume"] == 1000, "all rows parsed (%d)" % len(live))
    ok(all("%2C" not in u and "%7C" in u for u in seen), "commas stay as commas, pipes are sent as %7C (the form in the docs)")
    bads = U.parse_ltp({"NSE_EQ:X": {"last_price": 0}, "NSE_EQ:Y": {"last_price": "n/a"}, "NSE_EQ:Z": {"last_price": 50, "volume": -5, "cp": 0}, "junk": 3}, {})
    ok(list(bads) == ["Z"] and bads["Z"]["volume"] is None and bads["Z"]["cp"] is None, "zero, text and negative values are rejected, not trusted")
    try: U.fetch_ltp({"A": "NSE_EQ|INE1"}, "T", get=lambda u, t: (_ for _ in ()).throw(U.UpstoxAuthError("expired"))); ok(False, "auth error must propagate")
    except U.UpstoxAuthError: ok(True, "a rejected token stops the whole live feed (no silent partial data)")
    try: U.fetch_ltp({"A": "NSE_EQ|INE1"}, "T", get=lambda u, t: {"data": {}}); ok(False, "empty must raise")
    except U.UpstoxError as e: ok("no quotes" in str(e), "an empty reply raises a clear error")
    # 3) candles: newest-first ISO strings and epoch-ms both parse; bad rows skipped; merged over Yahoo history
    doc = {"status": "success", "data": {"candles": [["2026-12-11T09:25:00+05:30", 101, 102, 100.5, 101.5, 4000, 0], ["2026-12-11T09:20:00+05:30", 100, 101.2, 99.8, 101, 5000, 0],
            ["2026-12-11T09:15:00+05:30", 99.5, 100.4, 99, 100, 9000, 0], ["bad"], ["2026-12-11T09:30:00+05:30", None, 1, 1, 1, 1, 0], ["2026-12-11T09:35:00+05:30", 0, 0, 0, 0, 0, 0]]}}
    s = U.parse_candles(doc); ok(len(s["t"]) == 3 and s["t"] == sorted(s["t"]) and s["v"] == [9000.0, 5000.0, 4000.0], "3 good candles, oldest first, bad rows dropped")
    msd = U.parse_candles({"data": {"candles": [[1796962500000, 10, 11, 9, 10.5, 100, 0]]}}); ok(len(msd["t"]) == 1 and msd["t"][0] == 1796962500.0, "epoch milliseconds are converted to seconds")
    now = datetime.datetime(2026, 12, 11, 4, 0)            # 09:30 IST
    t0 = datetime.datetime(2026, 12, 10, 9, 15, tzinfo=datetime.timezone(datetime.timedelta(hours=5, minutes=30))).timestamp()
    yahoo = {"t": [t0 + 300 * i for i in range(3)] + [datetime.datetime(2026, 12, 11, 9, 15, tzinfo=datetime.timezone(datetime.timedelta(hours=5, minutes=30))).timestamp()],
             "o": [1, 2, 3, 4], "h": [2, 3, 4, 5], "l": [0.5, 1, 2, 3], "c": [1.5, 2.5, 3.5, 4.5], "v": [10, 20, 30, 40], "meta": {"previousClose": 99.0}}
    mg = U.merge_today(yahoo, s, now)
    ok(len(mg["t"]) == 6 and mg["c"][:3] == [1.5, 2.5, 3.5] and mg["c"][3:] == [100.0, 101.0, 101.5], "yesterday from Yahoo + today from Upstox; Yahoo's delayed copy of today is replaced")
    ok(mg["meta"]["previousClose"] == 99.0, "meta (previous close) is kept")
    bars = ip.bars_from_series(mg, datetime.datetime(2026, 12, 11, 9, 30)); today = [b for b in bars if b["start"].date() == datetime.date(2026, 12, 11)]
    ok([b["start"].strftime("%H:%M") for b in today] == ["09:15", "09:20", "09:25"] and today[-1]["c"] == 101.5, "the engine reads the merged series as 3 complete bars today, last close 101.5")
    fm = U.freshness_minutes(s, datetime.datetime(2026, 12, 11, 4, 2)); ok(fm is not None and abs(fm - 2.0) < 0.05, "freshness: last candle ended at 09:30, now 09:32 -> %.1f min" % fm)
    # 4) http errors: a 401 must not leak the token
    import urllib.error
    def raise401(url, tok, timeout): raise urllib.error.HTTPError(url, 401, "no", {}, None)
    _orig_open = U._open
    U._open = raise401
    try: U.http_get("https://x", "SECRET-TOKEN-123"); ok(False, "401 must raise")
    except U.UpstoxAuthError as e: ok("SECRET-TOKEN-123" not in str(e) and "expired or was revoked" in str(e), "401 -> clear 'create a new token' message, token not in the message")
    U._open = _orig_open
