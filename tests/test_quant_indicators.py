"""Quant indicators against plain-loop references, warm-up, registry and causality."""

import json
import math

import numpy as np
import pandas as pd
import pytest

from tradingagents.quant import indicators as ind


def _ohlcv(n=260, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2022-01-03", periods=n)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.012, n)))
    open_ = close * np.exp(rng.normal(0, 0.004, n))
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.01, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.01, n))
    volume = rng.integers(1_000, 50_000, n).astype(float)
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close,
                         "volume": volume}, index=idx)


def _nan_prefix(arr, k):
    return all(math.isnan(x) for x in arr[:k]) and not any(math.isnan(x) for x in arr[k:])


def _wilder_loop(values, n):
    """Wilder's textbook average: mean of the first n finite values, then prev + (v - prev) / n."""
    out, prev, first = [], None, []
    for v in values:
        if math.isnan(v):
            out.append(float("nan") if prev is None else prev)
            continue
        if prev is None:
            first.append(v)
            if len(first) == n:
                prev = sum(first) / n
            out.append(float("nan") if prev is None else prev)
            continue
        prev = prev + (v - prev) / n
        out.append(prev)
    return out


def _close_arr(a, b, tol=1e-9):
    a, b = list(a), list(b)
    assert len(a) == len(b)
    for x, y in zip(a, b, strict=True):
        if math.isnan(y):
            assert math.isnan(x)
        else:
            assert x == pytest.approx(y, rel=tol, abs=tol)


@pytest.mark.unit
def test_sma_and_ema_match_loops():
    c = _ohlcv()["close"]
    xs = c.tolist()
    n = 10
    ref = [float("nan")] * (n - 1) + [sum(xs[i - n + 1:i + 1]) / n for i in range(n - 1, len(xs))]
    _close_arr(ind.sma(c, n), ref)
    alpha = 2 / (n + 1)
    e, prev = [], None
    for i, x in enumerate(xs):
        prev = x if prev is None else alpha * x + (1 - alpha) * prev
        e.append(prev if i >= n - 1 else float("nan"))
    _close_arr(ind.ema(c, n), e)


@pytest.mark.unit
def test_rsi_matches_wilder_loop():
    c = _ohlcv(seed=1)["close"]
    n = 14
    xs = c.tolist()
    ups = [float("nan")] + [max(xs[i] - xs[i - 1], 0.0) for i in range(1, len(xs))]
    downs = [float("nan")] + [max(xs[i - 1] - xs[i], 0.0) for i in range(1, len(xs))]
    au, ad = _wilder_loop(ups, n), _wilder_loop(downs, n)
    ref = [float("nan") if math.isnan(u) else 100 - 100 / (1 + u / d) for u, d in zip(au, ad, strict=True)]
    out = ind.rsi(c, n)
    _close_arr(out, ref)
    assert out.iloc[:n].isna().all() and out.iloc[n:].between(0, 100).all()


# The worked example of Wilder's RSI published by StockCharts (14 periods): the first value is
# 70.53 on the 15th close, from the simple averages of the first 14 gains and losses. Seeding
# the average with the first change instead gives 50.66 there.
WORKED_CLOSES = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03,
                 45.61, 46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64, 46.21, 46.25, 45.71, 46.45,
                 45.78, 45.35, 44.03, 44.18, 44.22, 44.57, 43.42, 42.66, 43.13]
WORKED_RSI = [70.53, 66.32, 66.55, 69.41, 66.36, 57.97, 62.93, 63.26, 56.06, 62.38, 54.71, 50.42,
              39.99, 41.46, 41.87, 45.46, 37.30, 33.08, 37.77]


@pytest.mark.unit
def test_rsi_matches_the_textbook_worked_example():
    out = ind.rsi(pd.Series(WORKED_CLOSES), 14)
    assert out.iloc[:14].isna().all()
    # The published table computes from closes with more decimals than it prints, hence 0.1.
    assert out.iloc[14:].tolist() == pytest.approx(WORKED_RSI, abs=0.1)


@pytest.mark.unit
def test_rsi_converges_to_the_dashboard_snapshot_and_handles_one_way_and_flat_prices():
    c = _ohlcv(seed=2)["close"]
    try:
        from tradingagents.dashboard.snapshot import rsi as snapshot_rsi
    except Exception:  # pragma: no cover - dashboard package may be mid-edit
        pytest.skip("dashboard snapshot not importable")
    # The snapshot seeds Wilder's average with the first value instead of the first n-bar mean;
    # the two differ only during the first few dozen bars.
    ours, theirs = ind.rsi(c, 14), snapshot_rsi(c, 14)
    assert ours.iloc[-60:].to_numpy() == pytest.approx(theirs.iloc[-60:].to_numpy(), abs=1e-4)
    flat = pd.Series(10.0, index=c.index)
    assert ind.rsi(flat, 14).iloc[20] == 50.0
    rising = pd.Series(np.arange(1.0, 51.0), index=c.index[:50])
    assert ind.rsi(rising, 14).iloc[-1] == 100.0
    assert ind.rsi(-rising, 14).iloc[-1] == 0.0


@pytest.mark.unit
def test_macd_matches_loop_and_warm_up():
    c = _ohlcv(seed=3)["close"]
    fast, slow, sig = 12, 26, 9

    def ema_loop(values, n):
        out, prev, seen = [], None, 0
        for v in values:
            if math.isnan(v):
                out.append(float("nan"))
                continue
            a = 2 / (n + 1)
            prev = v if prev is None else a * v + (1 - a) * prev
            seen += 1
            out.append(prev if seen >= n else float("nan"))
        return out

    xs = c.tolist()
    line = [a - b for a, b in zip(ema_loop(xs, fast), ema_loop(xs, slow), strict=True)]
    signal = ema_loop(line, sig)
    out = ind.macd(c, fast, slow, sig)
    assert list(out.columns) == ["macd", "signal", "hist"]
    _close_arr(out["macd"], line)
    _close_arr(out["signal"], signal)
    _close_arr(out["hist"], [a - b for a, b in zip(line, signal, strict=True)])
    assert out["macd"].iloc[: slow - 1].isna().all() and out["macd"].iloc[slow - 1:].notna().all()
    assert out["signal"].iloc[: slow + sig - 2].isna().all()


@pytest.mark.unit
def test_bollinger_matches_loop():
    c = _ohlcv(seed=4)["close"]
    n, k = 20, 2.0
    xs = c.tolist()
    out = ind.bollinger(c, n, k)
    assert list(out.columns) == ["mid", "upper", "lower", "pct_b", "bandwidth"]
    for i in (n - 1, 100, len(xs) - 1):
        w = xs[i - n + 1:i + 1]
        mid = sum(w) / n
        sd = math.sqrt(sum((x - mid) ** 2 for x in w) / n)
        assert out["mid"].iloc[i] == pytest.approx(mid)
        assert out["upper"].iloc[i] == pytest.approx(mid + k * sd)
        assert out["lower"].iloc[i] == pytest.approx(mid - k * sd)
        assert out["pct_b"].iloc[i] == pytest.approx((xs[i] - (mid - k * sd)) / (2 * k * sd))
        assert out["bandwidth"].iloc[i] == pytest.approx(2 * k * sd / mid)
    assert out.iloc[: n - 1].isna().all().all()


@pytest.mark.unit
def test_true_range_and_atr_match_loops():
    df = _ohlcv(seed=5)
    h, lo, c = df["high"].tolist(), df["low"].tolist(), df["close"].tolist()
    tr = [h[0] - lo[0]] + [max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1]))
                           for i in range(1, len(c))]
    _close_arr(ind.true_range(df["high"], df["low"], df["close"]), tr)
    out = ind.atr(df["high"], df["low"], df["close"], 14)
    _close_arr(out, _wilder_loop(tr, 14))
    assert out.iloc[:13].isna().all() and out.iloc[13:].notna().all()


@pytest.mark.unit
def test_stochastic_matches_loop():
    df = _ohlcv(seed=6)
    n, d = 14, 3
    h, lo, c = df["high"].tolist(), df["low"].tolist(), df["close"].tolist()
    k = [float("nan")] * len(c)
    for i in range(n - 1, len(c)):
        hh, ll = max(h[i - n + 1:i + 1]), min(lo[i - n + 1:i + 1])
        k[i] = 100 * (c[i] - ll) / (hh - ll)
    dd = [float("nan")] * len(c)
    for i in range(n - 1 + d - 1, len(c)):
        dd[i] = sum(k[i - d + 1:i + 1]) / d
    out = ind.stochastic(df["high"], df["low"], df["close"], n, d)
    assert list(out.columns) == ["k", "d"]
    _close_arr(out["k"], k)
    _close_arr(out["d"], dd)
    assert out["k"].dropna().between(0, 100).all()


@pytest.mark.unit
def test_donchian_matches_loop():
    df = _ohlcv(seed=7)
    n = 20
    h, lo = df["high"].tolist(), df["low"].tolist()
    up = [float("nan")] * (n - 1) + [max(h[i - n + 1:i + 1]) for i in range(n - 1, len(h))]
    dn = [float("nan")] * (n - 1) + [min(lo[i - n + 1:i + 1]) for i in range(n - 1, len(h))]
    out = ind.donchian(df["high"], df["low"], n)
    assert list(out.columns) == ["upper", "lower", "mid"]
    _close_arr(out["upper"], up)
    _close_arr(out["lower"], dn)
    _close_arr(out["mid"], [(a + b) / 2 for a, b in zip(up, dn, strict=True)])


@pytest.mark.unit
def test_adx_matches_loop():
    df = _ohlcv(seed=8)
    n = 14
    h, lo, c = df["high"].tolist(), df["low"].tolist(), df["close"].tolist()
    nan = float("nan")
    tr, pdm, mdm = [nan], [nan], [nan]
    for i in range(1, len(c)):
        tr.append(max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])))
        up, down = h[i] - h[i - 1], lo[i - 1] - lo[i]
        pdm.append(up if up > down and up > 0 else 0.0)
        mdm.append(down if down > up and down > 0 else 0.0)
    s_tr, s_p, s_m = _wilder_loop(tr, n), _wilder_loop(pdm, n), _wilder_loop(mdm, n)
    pdi = [100 * p / t for p, t in zip(s_p, s_tr, strict=True)]
    mdi = [100 * p / t for p, t in zip(s_m, s_tr, strict=True)]
    dx = [100 * abs(a - b) / (a + b) if not math.isnan(a) else nan for a, b in zip(pdi, mdi, strict=True)]
    out = ind.adx(df["high"], df["low"], df["close"], n)
    assert list(out.columns) == ["adx", "plus_di", "minus_di"]
    _close_arr(out["plus_di"], pdi)
    _close_arr(out["minus_di"], mdi)
    _close_arr(out["adx"], _wilder_loop(dx, n))
    assert out["adx"].iloc[: 2 * n - 1].isna().all() and out["adx"].iloc[2 * n - 1:].notna().all()
    assert out["adx"].dropna().between(0, 100).all()


@pytest.mark.unit
def test_roc_momentum_obv_zscore_rolling_extremes():
    df = _ohlcv(seed=9)
    c, v = df["close"], df["volume"]
    xs = c.tolist()
    n = 12
    _close_arr(ind.roc(c, n), [float("nan")] * n + [xs[i] / xs[i - n] - 1 for i in range(n, len(xs))])
    mom = ind.momentum(c, lookback=100, skip=10)
    assert mom.iloc[:100].isna().all()
    assert mom.iloc[150] == pytest.approx(xs[140] / xs[50] - 1)
    obv, acc = [], 0.0
    vs = v.tolist()
    for i in range(len(xs)):
        if i > 0:
            acc += vs[i] * ((xs[i] > xs[i - 1]) - (xs[i] < xs[i - 1]))
        obv.append(acc)
    _close_arr(ind.obv(c, v), obv)
    z = ind.zscore(c, 20)
    w = xs[100 - 19:101]
    mu = sum(w) / 20
    sd = math.sqrt(sum((x - mu) ** 2 for x in w) / 19)
    assert z.iloc[100] == pytest.approx((xs[100] - mu) / sd)
    assert z.iloc[:19].isna().all()
    assert ind.rolling_high(c, 5).iloc[10] == max(xs[6:11])
    assert ind.rolling_low(c, 5).iloc[10] == min(xs[6:11])


@pytest.mark.unit
def test_crossover_and_crossunder():
    idx = pd.date_range("2024-01-01", periods=6)
    a = pd.Series([1.0, 2.0, 3.0, 3.0, 2.0, 1.0], index=idx)
    b = pd.Series(2.5, index=idx)
    up, down = ind.crossover(a, b), ind.crossunder(a, b)
    assert up.dtype == bool and down.dtype == bool
    assert up.tolist() == [False, False, True, False, False, False]
    assert down.tolist() == [False, False, False, False, True, False]
    assert ind.crossover(a, 2.5).tolist() == up.tolist()
    touch = pd.Series([1.0, 2.0, 2.0, 3.0], index=idx[:4])
    assert ind.crossover(touch, pd.Series(2.0, index=idx[:4])).tolist() == [False, False, False, True]


@pytest.mark.unit
def test_realized_volatility_matches_loop():
    c = _ohlcv(seed=10)["close"]
    n = 21
    xs = c.tolist()
    lr = [math.log(xs[i] / xs[i - 1]) for i in range(1, len(xs))]
    out = ind.realized_volatility(c, n)
    w = lr[-n:]
    mu = sum(w) / n
    sd = math.sqrt(sum((x - mu) ** 2 for x in w) / (n - 1))
    assert out.iloc[-1] == pytest.approx(sd * math.sqrt(252))
    assert out.iloc[:n].isna().all() and out.iloc[n:].notna().all()
    assert ind.realized_volatility(c, n, ppy=365).iloc[-1] == pytest.approx(sd * math.sqrt(365))


REQUIRED_KEYS = {"sma", "ema", "bollinger", "donchian", "rsi", "macd", "stochastic", "atr", "adx",
                 "roc", "obv", "realized_volatility"}


@pytest.mark.unit
def test_registry_is_complete_and_well_formed():
    assert set(ind.INDICATORS) >= REQUIRED_KEYS
    for key in ("sma", "ema", "bollinger", "donchian"):
        assert ind.INDICATORS[key].pane == "price"
    for key in REQUIRED_KEYS - {"sma", "ema", "bollinger", "donchian"}:
        assert ind.INDICATORS[key].pane == "own"
    for key, spec in ind.INDICATORS.items():
        assert spec.key == key and spec.label and spec.description and spec.outputs
        for p in spec.params:
            assert p.min <= p.default <= p.max and p.step > 0


@pytest.mark.unit
def test_compute_returns_spec_outputs_for_every_indicator():
    df = _ohlcv(seed=11)
    for key, spec in ind.INDICATORS.items():
        out = ind.compute(key, df)
        assert list(out.columns) == list(spec.outputs), key
        assert out.index.equals(df.index)
        assert out.notna().any().any(), key


@pytest.mark.unit
def test_compute_uses_parameters_and_warm_up_is_nan():
    df = _ohlcv(seed=12)
    out = ind.compute("sma", df, n=5)
    assert out["sma"].iloc[:4].isna().all() and out["sma"].iloc[4:].notna().all()
    _close_arr(out["sma"], ind.sma(df["close"], 5))
    r = ind.compute("rsi", df, n=7)
    assert r["rsi"].iloc[:7].isna().all() and r["rsi"].iloc[7:].notna().all()
    b = ind.compute("bollinger", df, n=10, k=1.5)
    _close_arr(b["upper"], ind.bollinger(df["close"], 10, 1.5)["upper"])
    for key in REQUIRED_KEYS - {"obv"}:
        assert ind.compute(key, df).iloc[0].isna().all(), key


@pytest.mark.unit
def test_compute_validates_names_and_bounds_in_italian():
    df = _ohlcv(n=60)
    with pytest.raises(ValueError, match="Indicatore sconosciuto"):
        ind.compute("nope", df)
    with pytest.raises(ValueError, match="Parametro non valido"):
        ind.compute("sma", df, window=5)
    with pytest.raises(ValueError, match="deve essere tra"):
        ind.compute("sma", df, n=1)
    with pytest.raises(ValueError, match="deve essere tra"):
        ind.compute("rsi", df, n=10_000)
    with pytest.raises(ValueError, match="intero"):
        ind.compute("sma", df, n=5.5)
    with pytest.raises(ValueError, match="numero"):
        ind.compute("sma", df, n="5")
    with pytest.raises(ValueError, match="più corta"):
        ind.compute("macd", df, fast=30, slow=20)
    with pytest.raises(ValueError, match="Mancano le colonne"):
        ind.compute("obv", df.drop(columns=["volume"]))
    assert ind.compute("sma", df, n=5.0)["sma"].notna().any()


@pytest.mark.unit
@pytest.mark.parametrize("key", sorted(REQUIRED_KEYS))
def test_no_look_ahead(key):
    df = _ohlcv(n=300, seed=13)
    cut = 200
    full = ind.compute(key, df)
    part = ind.compute(key, df.iloc[:cut])
    pd.testing.assert_frame_equal(full.iloc[:cut], part, check_exact=False, rtol=1e-12, atol=1e-12)
    changed = df.copy()
    changed.loc[changed.index[cut:], ["open", "high", "low", "close", "volume"]] *= 1.7
    again = ind.compute(key, changed)
    pd.testing.assert_frame_equal(full.iloc[:cut], again.iloc[:cut], check_exact=False,
                                  rtol=1e-12, atol=1e-12)


@pytest.mark.unit
@pytest.mark.parametrize("name", ["momentum", "zscore", "crossover", "crossunder", "rolling_high"])
def test_helper_functions_are_causal(name):
    c = _ohlcv(n=300, seed=14)["close"]
    funcs = {
        "momentum": lambda s: ind.momentum(s, 100, 10),
        "zscore": lambda s: ind.zscore(s, 20),
        "crossover": lambda s: ind.crossover(s, s.rolling(10).mean()),
        "crossunder": lambda s: ind.crossunder(s, s.rolling(10).mean()),
        "rolling_high": lambda s: ind.rolling_high(s, 20),
    }
    full, part = funcs[name](c), funcs[name](c.iloc[:200])
    pd.testing.assert_series_equal(full.iloc[:200], part, check_exact=False, rtol=1e-12)


@pytest.mark.unit
def test_direct_calls_reject_lengths_that_would_look_ahead_or_crash():
    df = _ohlcv(n=60, seed=15)
    c, h, lo = df["close"], df["high"], df["low"]
    calls = [
        lambda: ind.roc(c, -1),
        lambda: ind.roc(c, 0),
        lambda: ind.momentum(c, 20, -1),
        lambda: ind.momentum(c, 10, 10),
        lambda: ind.rsi(c, 0),
        lambda: ind.ema(c, 0),
        lambda: ind.sma(c, 2.5),
        lambda: ind.atr(h, lo, c, -3),
        lambda: ind.adx(h, lo, c, 0),
        lambda: ind.stochastic(h, lo, c, 14, 0),
        lambda: ind.donchian(h, lo, True),
        lambda: ind.zscore(c, 1),
        lambda: ind.rolling_high(c, "5"),
        lambda: ind.realized_volatility(c, 1),
        lambda: ind.macd(c, 26, 12),
        lambda: ind.bollinger(c, 20, -2.0),
        lambda: ind.bollinger(c, 20, float("nan")),
    ]
    for call in calls:
        with pytest.raises(ValueError):
            call()
    assert ind.sma(c, 5.0).equals(ind.sma(c, 5))
    assert ind.momentum(c, 20, 0).iloc[-1] == pytest.approx(c.iloc[-1] / c.iloc[-21] - 1)


@pytest.mark.unit
def test_wilder_indicators_on_short_and_gappy_input_do_not_raise():
    short = _ohlcv(n=5, seed=16)
    assert ind.compute("adx", short).isna().all().all()
    assert ind.compute("atr", short).isna().all().all()
    empty = short.iloc[:0]
    for key in REQUIRED_KEYS:
        assert ind.compute(key, empty).empty
    gappy = _ohlcv(n=80, seed=17)
    gappy.loc[gappy.index[30], "close"] = np.nan
    out = ind.rsi(gappy["close"], 14)
    assert out.iloc[14:].notna().sum() >= 60
    assert out.dropna().between(0, 100).all()


@pytest.mark.unit
def test_describe_is_json_safe_and_complete():
    data = ind.describe()
    assert {d["key"] for d in data} >= REQUIRED_KEYS
    text = json.dumps(data, allow_nan=False)
    macd = next(d for d in data if d["key"] == "macd")
    assert [p["name"] for p in macd["params"]] == ["fast", "slow", "signal"]
    assert macd["outputs"] == ["macd", "signal", "hist"]
    assert {"name", "default", "min", "max", "step"} <= set(macd["params"][0])
    assert "fn" not in text
