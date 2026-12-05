"""Small, dependency-free technical indicators on plain Python lists.

Every function returns a list the same length as its input, with None where there is not enough data yet.
They only look backwards (value at index i uses bars 0..i), so they can be used for live screening and for
bar-by-bar back-tests without look-ahead.
"""
from typing import List, Optional, Sequence, Tuple

Num = Optional[float]


def sma(a: Sequence[Num], n: int) -> List[Num]:
    out: List[Num] = [None] * len(a)
    s, cnt = 0.0, 0
    win: List[Num] = []
    for i, x in enumerate(a):
        win.append(x)
        if x is not None:
            s += x
            cnt += 1
        if len(win) > n:
            y = win.pop(0)
            if y is not None:
                s -= y
                cnt -= 1
        if len(win) == n and cnt == n:
            out[i] = s / n
    return out


def ema(a: Sequence[Num], n: int) -> List[Num]:
    out: List[Num] = [None] * len(a)
    k = 2.0 / (n + 1)
    prev: Num = None
    seed: List[float] = []
    for i, x in enumerate(a):
        if x is None:
            continue
        if prev is None:
            seed.append(x)
            if len(seed) == n:
                prev = sum(seed) / n
                out[i] = prev
        else:
            prev = x * k + prev * (1 - k)
            out[i] = prev
    return out


def rsi(c: Sequence[float], n: int = 14) -> List[Num]:
    out: List[Num] = [None] * len(c)
    if len(c) <= n:
        return out
    gains = [max(0.0, c[i] - c[i - 1]) for i in range(1, len(c))]
    losses = [max(0.0, c[i - 1] - c[i]) for i in range(1, len(c))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
        out[i + 1] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def true_range(h: Sequence[float], l: Sequence[float], c: Sequence[float]) -> List[float]:
    tr = [h[0] - l[0]]
    for i in range(1, len(c)):
        tr.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    return tr


def atr(h: Sequence[float], l: Sequence[float], c: Sequence[float], n: int = 14) -> List[Num]:
    """Wilder's ATR."""
    out: List[Num] = [None] * len(c)
    if len(c) < n:
        return out
    tr = true_range(h, l, c)
    prev = sum(tr[:n]) / n
    out[n - 1] = prev
    for i in range(n, len(c)):
        prev = (prev * (n - 1) + tr[i]) / n
        out[i] = prev
    return out


def macd(c: Sequence[float], fast: int = 12, slow: int = 26, sig: int = 9) -> Tuple[List[Num], List[Num], List[Num]]:
    ef, es = ema(c, fast), ema(c, slow)
    line: List[Num] = [None if (a is None or b is None) else a - b for a, b in zip(ef, es)]
    signal = ema(line, sig)
    hist: List[Num] = [None if (a is None or b is None) else a - b for a, b in zip(line, signal)]
    return line, signal, hist


def adx(h: Sequence[float], l: Sequence[float], c: Sequence[float], n: int = 14) -> Tuple[List[Num], List[Num], List[Num]]:
    """Wilder's ADX with +DI and -DI."""
    m = len(c)
    adx_o: List[Num] = [None] * m
    pdi_o: List[Num] = [None] * m
    mdi_o: List[Num] = [None] * m
    if m < 2 * n + 1:
        return adx_o, pdi_o, mdi_o
    tr = true_range(h, l, c)
    pdm, mdm = [0.0] * m, [0.0] * m
    for i in range(1, m):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0
    str_, sp, sm = sum(tr[1:n + 1]), sum(pdm[1:n + 1]), sum(mdm[1:n + 1])
    dx: List[float] = []
    for i in range(n, m):
        if i > n:
            str_ = str_ - str_ / n + tr[i]
            sp = sp - sp / n + pdm[i]
            sm = sm - sm / n + mdm[i]
        pdi = 100 * sp / str_ if str_ else 0.0
        mdi = 100 * sm / str_ if str_ else 0.0
        pdi_o[i], mdi_o[i] = pdi, mdi
        dx.append(100 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) else 0.0)
        if len(dx) == n:
            adx_o[i] = sum(dx) / n
        elif len(dx) > n:
            adx_o[i] = (adx_o[i - 1] * (n - 1) + dx[-1]) / n
    return adx_o, pdi_o, mdi_o


def supertrend(h: Sequence[float], l: Sequence[float], c: Sequence[float], n: int = 10, mult: float = 3.0) -> Tuple[List[Num], List[int]]:
    """Returns (line, direction); direction +1 = up-trend (line below price), -1 = down-trend, 0 = not ready."""
    m = len(c)
    a = atr(h, l, c, n)
    line: List[Num] = [None] * m
    d = [0] * m
    fub = flb = None
    for i in range(m):
        if a[i] is None:
            continue
        mid = (h[i] + l[i]) / 2.0
        ub, lb = mid + mult * a[i], mid - mult * a[i]
        if fub is None:
            fub, flb, d[i] = ub, lb, 1 if c[i] >= mid else -1
        else:
            fub = ub if (ub < fub or c[i - 1] > fub) else fub
            flb = lb if (lb > flb or c[i - 1] < flb) else flb
            if d[i - 1] == -1 and c[i] > fub:
                d[i] = 1
            elif d[i - 1] == 1 and c[i] < flb:
                d[i] = -1
            else:
                d[i] = d[i - 1] or 1
        line[i] = flb if d[i] == 1 else fub
    return line, d


def session_vwap(h: Sequence[float], l: Sequence[float], c: Sequence[float], v: Sequence[float], day_keys: Sequence) -> List[Num]:
    """VWAP of typical price that restarts whenever day_keys changes."""
    out: List[Num] = []
    pv = vv = 0.0
    last = object()
    for i in range(len(c)):
        if day_keys[i] != last:
            pv = vv = 0.0
            last = day_keys[i]
        tp = (h[i] + l[i] + c[i]) / 3.0
        pv += tp * v[i]
        vv += v[i]
        out.append(pv / vv if vv > 0 else None)
    return out
