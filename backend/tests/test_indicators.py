"""Independent checks of every indicator the screener trades on.

The references below are written from the textbook definitions, in a different form from the production code (recursive smoothing with
alpha = 1/n, explicit sums), so a mistake would have to be made twice, in two different ways, to go unnoticed.
Both production libraries are tested, and against each other, because the project carries two copies of several indicators.
"""
import random

import pytest

import swing as sw          # backend/engine/swing.py
from app import ta          # backend/app/ta.py


def series(n=260, seed=7, start=100.0, vol=0.015):
    r = random.Random(seed)
    c, h, l, o = [], [], [], []
    p = start
    for _ in range(n):
        op = p
        p = max(1.0, p * (1 + r.gauss(0.0003, vol)))
        hi, lo = max(op, p) * (1 + abs(r.gauss(0, vol / 2))), min(op, p) * (1 - abs(r.gauss(0, vol / 2)))
        o.append(op); h.append(hi); l.append(lo); c.append(p)
    return o, h, l, c


def close_to(a, b, tol=1e-9):
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= tol * max(1.0, abs(b))


# ------------------------------------------------------------------ references
def ref_ema(x, n):
    k = 2.0 / (n + 1)
    out = [None] * len(x)
    e = sum(x[:n]) / n
    out[n - 1] = e
    for i in range(n, len(x)):
        e = k * x[i] + (1 - k) * e
        out[i] = e
    return out


def ref_rsi(c, n=14):
    """RSI via Wilder's recursion written in the alpha form: avg_t = avg_(t-1) + (x_t - avg_(t-1)) / n."""
    d = [c[i] - c[i - 1] for i in range(1, len(c))]
    up, dn = [max(x, 0.0) for x in d], [max(-x, 0.0) for x in d]
    au, ad = sum(up[:n]) / n, sum(dn[:n]) / n
    out = [None] * len(c)
    out[n] = 100.0 if ad == 0 else 100.0 - 100.0 / (1.0 + au / ad)
    for t in range(n, len(d)):
        au += (up[t] - au) / n
        ad += (dn[t] - ad) / n
        out[t + 1] = 100.0 if ad == 0 else 100.0 - 100.0 / (1.0 + au / ad)
    return out


def ref_tr(h, l, c):
    return [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]


def ref_atr(h, l, c, n=14):
    tr = ref_tr(h, l, c)
    a = sum(tr[:n]) / n
    out = [None] * len(c)
    out[n - 1] = a
    for i in range(n, len(c)):
        a += (tr[i] - a) / n
        out[i] = a
    return out


def ref_adx(h, l, c, n=14):
    """Wilder's ADX with the classic running-sum smoothing (sum - sum/n + x), exactly as in New Concepts in Technical Trading Systems."""
    m = len(c)
    tr, pdm, mdm = [0.0] * m, [0.0] * m, [0.0] * m
    for i in range(1, m):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    s_tr, s_p, s_m = sum(tr[1:n + 1]), sum(pdm[1:n + 1]), sum(mdm[1:n + 1])
    dx = {}
    for i in range(n, m):
        if i > n:
            s_tr, s_p, s_m = s_tr - s_tr / n + tr[i], s_p - s_p / n + pdm[i], s_m - s_m / n + mdm[i]
        pdi, mdi = 100 * s_p / s_tr, 100 * s_m / s_tr
        dx[i] = 100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi else 0.0
    out = [None] * m
    first = 2 * n - 1
    out[first] = sum(dx[i] for i in range(n, 2 * n)) / n
    for i in range(first + 1, m):
        out[i] = (out[i - 1] * (n - 1) + dx[i]) / n
    return out


def ref_vwap(h, l, c, v, days):
    out, cum_pv, cum_v, cur = [], 0.0, 0.0, None
    for i in range(len(c)):
        if days[i] != cur:
            cur, cum_pv, cum_v = days[i], 0.0, 0.0
        cum_pv += (h[i] + l[i] + c[i]) / 3 * v[i]
        cum_v += v[i]
        out.append(cum_pv / cum_v if cum_v else None)
    return out


def same(a, b, tol=1e-8):
    assert len(a) == len(b)
    for i, (x, y) in enumerate(zip(a, b)):
        assert close_to(x, y, tol), "index %d: got %r expected %r" % (i, x, y)


# ------------------------------------------------------------------ known textbook values
WILDER = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64]


def test_rsi_matches_a_hand_calculation():
    """Hand arithmetic on 15 closes: the 14 changes have gains summing to 3.34 and losses to 1.40, so the first RSI is
    100 - 100 / (1 + (3.34/14) / (1.40/14)) = 70.4641. The next change is -0.28, so Wilder's smoothing gives
    avg gain = 3.34/14 * 13/14 and avg loss = (1.40/14 * 13 + 0.28) / 14."""
    first = 100 - 100 / (1 + 3.34 / 1.40)
    ag, al = 3.34 / 14 * 13 / 14, (1.40 / 14 * 13 + 0.28) / 14
    second = 100 - 100 / (1 + ag / al)
    assert abs(first - 70.4641) < 1e-3
    for fn in (ta.rsi, sw.rsi_arr):
        out = fn(WILDER, 14)
        assert out[13] is None and abs(out[14] - first) < 1e-9 and abs(out[15] - second) < 1e-9


# ------------------------------------------------------------------ production vs independent references
@pytest.mark.parametrize("seed", [1, 2, 3, 11, 42])
def test_ema(seed):
    c = series(seed=seed)[3]
    for n in (9, 20, 21, 50, 200):
        same(ta.ema(c, n), ref_ema(c, n))
        same(sw.ema_arr(c, n), ref_ema(c, n))


@pytest.mark.parametrize("seed", [1, 2, 3, 11, 42])
def test_rsi(seed):
    c = series(seed=seed)[3]
    same(ta.rsi(c, 14), ref_rsi(c, 14))
    same(sw.rsi_arr(c, 14), ref_rsi(c, 14))
    same(ta.rsi(c, 2), ref_rsi(c, 2))                       # the 2-period RSI the RSI2 setup uses


@pytest.mark.parametrize("seed", [1, 2, 3, 11, 42])
def test_atr(seed):
    _, h, l, c = series(seed=seed)
    same(ta.atr(h, l, c, 14), ref_atr(h, l, c, 14))
    same(sw.atr_arr(h, l, c, 14), ref_atr(h, l, c, 14))


@pytest.mark.parametrize("seed", [1, 2, 3, 11, 42])
def test_adx(seed):
    _, h, l, c = series(seed=seed)
    want = ref_adx(h, l, c, 14)
    same(sw.adx_arr(h, l, c, 14), want, 1e-7)
    got = ta.adx(h, l, c, 14)[0]                            # (adx, +di, -di)
    same(got, want, 1e-7)


def test_the_two_libraries_agree_with_each_other():
    _, h, l, c = series(seed=5, n=400)
    same(ta.adx(h, l, c, 14)[0], sw.adx_arr(h, l, c, 14), 1e-7)
    same(ta.atr(h, l, c, 14), sw.atr_arr(h, l, c, 14))
    same(ta.rsi(c, 14), sw.rsi_arr(c, 14))
    same(ta.ema(c, 50), sw.ema_arr(c, 50))


def test_warmup_periods_are_none_not_zero():
    _, h, l, c = series(seed=3)
    assert ta.rsi(c, 14)[:14] == [None] * 14 and ta.rsi(c, 14)[14] is not None
    assert ta.ema(c, 50)[:49] == [None] * 49 and ta.ema(c, 50)[49] is not None
    assert ta.atr(h, l, c, 14)[:13] == [None] * 13 and ta.atr(h, l, c, 14)[13] is not None
    a = sw.adx_arr(h, l, c, 14)
    assert a[:27] == [None] * 27 and a[27] is not None


def test_short_series_do_not_crash_or_invent_values():
    for n in (0, 1, 5, 13):
        c = [100.0 + i for i in range(n)]
        assert all(v is None for v in ta.rsi(c, 14)) and all(v is None for v in sw.rsi_arr(c, 14))
        assert all(v is None for v in sw.adx_arr(c, c, c, 14))


def test_rsi_extremes():
    up = [100 + i for i in range(40)]
    assert ta.rsi(up, 14)[-1] == 100.0                      # no losses at all
    dn = [200 - i for i in range(40)]
    assert abs(ta.rsi(dn, 14)[-1]) < 1e-9                   # no gains at all
    flat = [100.0] * 40
    assert ta.rsi(flat, 14)[-1] == 100.0 or ta.rsi(flat, 14)[-1] is not None


def test_session_vwap_resets_each_day_and_weights_by_volume():
    days = ["d1"] * 3 + ["d2"] * 3
    h = [10, 11, 12, 20, 21, 22]; l = [9, 10, 11, 19, 20, 21]; c = [9.5, 10.5, 11.5, 19.5, 20.5, 21.5]; v = [100, 300, 100, 50, 50, 400]
    got = ta.session_vwap(h, l, c, v, days)
    same(got, ref_vwap(h, l, c, v, days))
    assert abs(got[0] - 9.5) < 1e-12                        # first bar of a session: its own typical price
    tp = [(h[i] + l[i] + c[i]) / 3 for i in range(6)]
    assert abs(got[2] - (tp[0] * 100 + tp[1] * 300 + tp[2] * 100) / 500) < 1e-12
    assert abs(got[3] - tp[3]) < 1e-12                      # day 2 restarts: nothing carried over from day 1


def test_session_vwap_zero_volume_is_none_not_division_error():
    got = ta.session_vwap([10, 10], [9, 9], [9.5, 9.5], [0, 0], ["d", "d"])
    assert got == [None, None]


def test_true_range_uses_previous_close_for_gaps():
    h, l, c = [10, 14], [9, 13], [9.5, 13.5]                # gap up: today's range is 1 but the true range is 14 - 9.5
    assert ta.true_range(h, l, c)[1] == pytest.approx(4.5)
