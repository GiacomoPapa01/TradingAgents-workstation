"""Performance and risk metrics on prices, equity curves and return series.

All functions are pure. Returns are fractions (``0.05`` is 5%), drawdowns are
negative, ``rf`` and ``mar`` are annual rates, and a series that is too short
to measure gives ``nan`` instead of an exception. ``ppy=None`` means "measure
the sampling frequency from the index".
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from tradingagents.quant.util import periods_per_year

NAN = float("nan")
_ZERO = 1e-12


def _clean(s: pd.Series) -> pd.Series:
    """Finite values only, one per label, in index order."""
    out = pd.Series(s).astype(float)
    out = out[np.isfinite(out.to_numpy())]
    if out.index.has_duplicates:
        out = out[~out.index.duplicated(keep="last")]
    if not out.index.is_monotonic_increasing:
        out = out.sort_index()
    return out


def _ppy(index: pd.Index, ppy: float | None) -> float:
    return periods_per_year(index) if ppy is None else float(ppy)


def _per_period(rate: float, p: float) -> float:
    """An annual rate spread over ``p`` periods; zero stays zero even when ``p`` is unknown."""
    return 0.0 if rate == 0 else rate / p


def _check_window(window: int) -> int:
    if isinstance(window, bool) or not isinstance(window, (int, np.integer)) or window < 1:
        raise ValueError(f"La finestra deve essere un numero intero di periodi maggiore di zero "
                         f"(ricevuto {window!r}).")
    return int(window)


def _iso(ts) -> str | None:
    return None if ts is None or ts is pd.NaT else pd.Timestamp(ts).date().isoformat()


def simple_returns(prices: pd.Series | pd.DataFrame) -> pd.Series | pd.DataFrame:
    """Period returns ``p[t] / p[t-1] - 1``; the first row is dropped and gaps are not padded."""
    return (prices / prices.shift(1) - 1.0).iloc[1:]


def log_returns(prices: pd.Series | pd.DataFrame) -> pd.Series | pd.DataFrame:
    """Logarithmic period returns; the first row is dropped and gaps are not padded."""
    return np.log(prices / prices.shift(1)).iloc[1:]


def equity_from_returns(returns: pd.Series, start: float = 1.0) -> pd.Series:
    """Compound ``returns`` from ``start``: the value after each return, on the same index."""
    return float(start) * (1.0 + returns.astype(float)).cumprod()


def total_return(equity: pd.Series) -> float:
    """Final value over first value minus one."""
    e = _clean(equity)
    if len(e) < 2 or e.iloc[0] <= 0:
        return NAN
    return float(e.iloc[-1] / e.iloc[0] - 1.0)


def _years(e: pd.Series) -> float:
    return (e.index[-1] - e.index[0]).total_seconds() / 86400.0 / 365.25


def cagr(equity: pd.Series) -> float:
    """Compound annual growth rate measured over calendar time."""
    e = _clean(equity)
    if len(e) < 2:
        return NAN
    years = _years(e)
    start, end = float(e.iloc[0]), float(e.iloc[-1])
    if years <= 0 or start <= 0 or end < 0:
        return NAN
    if end == 0:
        return -1.0
    try:
        growth = math.exp(math.log(end / start) / years)
    except OverflowError:
        return NAN
    return float(growth - 1.0) if math.isfinite(growth) else NAN


def _std(r: pd.Series) -> float:
    return float(r.std(ddof=1)) if len(r) >= 2 else NAN


def ann_volatility(returns: pd.Series, ppy: float | None = None) -> float:
    """Annualised sample standard deviation of the returns."""
    r = _clean(returns)
    if len(r) < 2:
        return NAN
    return _std(r) * math.sqrt(_ppy(r.index, ppy))


def downside_deviation(returns: pd.Series, mar: float = 0.0, ppy: float | None = None) -> float:
    """Annualised root-mean-square of the shortfall below the minimum acceptable annual return."""
    r = _clean(returns)
    if len(r) < 2:
        return NAN
    p = _ppy(r.index, ppy)
    shortfall = np.minimum(r.to_numpy() - _per_period(mar, p), 0.0)
    return float(math.sqrt(np.mean(shortfall**2)) * math.sqrt(p))


def sharpe(returns: pd.Series, rf: float = 0.0, ppy: float | None = None) -> float:
    """Annualised mean excess return over its standard deviation."""
    r = _clean(returns)
    if len(r) < 3:
        return NAN
    p = _ppy(r.index, ppy)
    sd = _std(r)
    if not sd > _ZERO:
        return NAN
    return float((r - _per_period(rf, p)).mean() / sd * math.sqrt(p))


def sortino(returns: pd.Series, rf: float = 0.0, ppy: float | None = None) -> float:
    """Annualised mean excess return over the downside deviation below ``rf``."""
    r = _clean(returns)
    if len(r) < 3:
        return NAN
    p = _ppy(r.index, ppy)
    dd = downside_deviation(r, mar=rf, ppy=p)
    if not dd > _ZERO:
        return NAN
    return float((r - _per_period(rf, p)).mean() * p / dd)


def drawdown_series(equity: pd.Series) -> pd.Series:
    """Distance from the running peak, always ``<= 0``."""
    e = _clean(equity)
    return e / e.cummax() - 1.0


def max_drawdown(equity: pd.Series) -> float:
    """The deepest drawdown (a negative number)."""
    dd = drawdown_series(equity)
    return float(dd.min()) if len(dd) else NAN


def calmar(equity: pd.Series) -> float:
    """CAGR divided by the size of the maximum drawdown."""
    mdd = max_drawdown(equity)
    if not abs(mdd) > _ZERO:
        return NAN
    return float(cagr(equity) / abs(mdd))


_TABLE_COLUMNS = ["peak", "trough", "recovery", "depth", "days_to_trough", "days_to_recover"]


def drawdown_table(equity: pd.Series, top: int = 5) -> pd.DataFrame:
    """The deepest drawdown episodes, deepest first.

    ``peak`` is the last high before the fall, ``trough`` the lowest point,
    ``recovery`` the first date back at the peak (``NaT`` if still open).
    ``days_to_trough`` counts calendar days from the peak, ``days_to_recover``
    from the trough to the recovery (``nan`` while open).
    """
    e = _clean(equity)
    rows: list[dict] = []
    if len(e) >= 2:
        dd = (e / e.cummax() - 1.0).to_numpy()
        idx = e.index
        start = trough = None
        for i in range(len(dd)):
            if dd[i] < 0:
                if start is None:
                    start, trough = i - 1, i
                elif dd[i] < dd[trough]:
                    trough = i
            elif start is not None:
                rows.append(_episode(idx, dd, start, trough, i))
                start = trough = None
        if start is not None:
            rows.append(_episode(idx, dd, start, trough, None))
    rows.sort(key=lambda r: r["depth"])
    df = pd.DataFrame(rows[: max(int(top), 0)], columns=_TABLE_COLUMNS)
    for col in ("peak", "trough", "recovery"):
        df[col] = pd.to_datetime(df[col])
    df["depth"] = df["depth"].astype(float)
    df["days_to_trough"] = df["days_to_trough"].astype(float)
    df["days_to_recover"] = df["days_to_recover"].astype(float)
    return df.reset_index(drop=True)


def _episode(idx: pd.DatetimeIndex, dd: np.ndarray, start: int, trough: int,
             end: int | None) -> dict:
    return {
        "peak": idx[start],
        "trough": idx[trough],
        "recovery": idx[end] if end is not None else pd.NaT,
        "depth": float(dd[trough]),
        "days_to_trough": float((idx[trough] - idx[start]).days),
        "days_to_recover": float((idx[end] - idx[trough]).days) if end is not None else NAN,
    }


def time_under_water(equity: pd.Series) -> float:
    """Share of observations that sit below the previous peak."""
    dd = drawdown_series(equity)
    return float((dd < 0).mean()) if len(dd) else NAN


def ulcer_index(equity: pd.Series) -> float:
    """Root-mean-square of the drawdowns, as a fraction (0.05 is 5%)."""
    dd = drawdown_series(equity)
    return float(math.sqrt(np.mean(dd.to_numpy() ** 2))) if len(dd) else NAN


def var_historical(returns: pd.Series, level: float = 0.95) -> float:
    """Historical value at risk: the ``1 - level`` quantile of the returns (a negative return)."""
    r = _clean(returns)
    if len(r) < 2:
        return NAN
    return float(np.quantile(r.to_numpy(), 1.0 - level))


def cvar_historical(returns: pd.Series, level: float = 0.95) -> float:
    """Expected shortfall: the mean of the returns at or below the VaR."""
    r = _clean(returns)
    if len(r) < 2:
        return NAN
    var = var_historical(r, level)
    return float(r[r <= var].mean())


def _align(returns: pd.Series, benchmark: pd.Series) -> tuple[pd.Series, pd.Series]:
    joined = pd.concat([_clean(returns).rename("r"), _clean(benchmark).rename("b")],
                       axis=1, join="inner").dropna()
    return joined["r"], joined["b"]


def beta_alpha(returns: pd.Series, benchmark: pd.Series, rf: float = 0.0,
               ppy: float | None = None) -> dict:
    """Market model on excess returns: ``beta``, annual ``alpha``, ``r2``, ``correlation``, ``n``."""
    r, b = _align(returns, benchmark)
    out = {"beta": NAN, "alpha": NAN, "r2": NAN, "correlation": NAN, "n": int(len(r))}
    if len(r) < 3:
        return out
    y, x = r.to_numpy(), b.to_numpy()
    var_x = float(np.var(x, ddof=1))
    if not var_x > 0:
        return out
    cov = float(np.cov(x, y, ddof=1)[0, 1])
    beta = cov / var_x
    out["beta"] = beta
    p = _ppy(r.index, ppy)
    rf_p = _per_period(rf, p)
    out["alpha"] = float(((y.mean() - rf_p) - beta * (x.mean() - rf_p)) * p)
    var_y = float(np.var(y, ddof=1))
    if var_y > 0:
        corr = cov / math.sqrt(var_x * var_y)
        out["correlation"] = corr
        out["r2"] = corr * corr
    return out


def tracking_error(returns: pd.Series, benchmark: pd.Series, ppy: float | None = None) -> float:
    """Annualised standard deviation of the active return."""
    r, b = _align(returns, benchmark)
    if len(r) < 2:
        return NAN
    return _std(r - b) * math.sqrt(_ppy(r.index, ppy))


def information_ratio(returns: pd.Series, benchmark: pd.Series, ppy: float | None = None) -> float:
    """Annualised mean active return over the tracking error."""
    r, b = _align(returns, benchmark)
    if len(r) < 3:
        return NAN
    p = _ppy(r.index, ppy)
    te = _std(r - b) * math.sqrt(p)
    if not te > _ZERO:
        return NAN
    return float((r - b).mean() * p / te)


def capture(returns: pd.Series, benchmark: pd.Series) -> dict:
    """Up and down capture: the portfolio's mean return over the benchmark's, in up/down periods."""
    r, b = _align(returns, benchmark)
    out = {"up": NAN, "down": NAN}
    for key, mask in (("up", b > 0), ("down", b < 0)):
        if mask.any():
            out[key] = float(r[mask].mean() / b[mask].mean())
    return out


def _period_returns(e: pd.Series, keys: list[pd.Index]) -> pd.Series:
    """Returns between period-end values, the first period measured from the first value."""
    ends = e.groupby(keys).last()
    prev = pd.concat([pd.Series([e.iloc[0]]), ends.iloc[:-1].reset_index(drop=True)],
                     ignore_index=True)
    return pd.Series(ends.to_numpy() / prev.to_numpy() - 1.0, index=ends.index)


def annual_returns(equity: pd.Series) -> pd.Series:
    """Calendar-year returns from year-end values, indexed by the year (int)."""
    e = _clean(equity)
    if len(e) < 2:
        return pd.Series(dtype=float)
    out = _period_returns(e, [e.index.year])
    out.index = out.index.astype(int)
    out.index.name = "year"
    return out


def monthly_returns_table(equity: pd.Series) -> pd.DataFrame:
    """Calendar-month returns as a table: index = year, columns = 1..12."""
    e = _clean(equity)
    cols = list(range(1, 13))
    if len(e) < 2:
        return pd.DataFrame(columns=cols, dtype=float)
    out = _period_returns(e, [e.index.year, e.index.month])
    table = out.unstack(level=1).reindex(columns=cols)
    table.index = table.index.astype(int)
    table.index.name = "year"
    table.columns.name = None
    return table.astype(float)


def rolling_return(equity: pd.Series, window: int) -> pd.Series:
    """Return over the last ``window`` observations."""
    window = _check_window(window)
    e = _clean(equity)
    return e / e.shift(window) - 1.0


def rolling_volatility(returns: pd.Series, window: int, ppy: float | None = None) -> pd.Series:
    """Annualised volatility over a trailing window."""
    window = _check_window(window)
    r = _clean(returns)
    return r.rolling(window).std() * math.sqrt(_ppy(r.index, ppy))


def rolling_sharpe(returns: pd.Series, window: int, rf: float = 0.0,
                   ppy: float | None = None) -> pd.Series:
    """Annualised Sharpe ratio over a trailing window."""
    window = _check_window(window)
    r = _clean(returns)
    p = _ppy(r.index, ppy)
    sd = r.rolling(window).std()
    mean_excess = (r - _per_period(rf, p)).rolling(window).mean()
    return (mean_excess / sd.where(sd > _ZERO)) * math.sqrt(p)


def rolling_beta(returns: pd.Series, benchmark: pd.Series, window: int) -> pd.Series:
    """Beta against the benchmark over a trailing window."""
    window = _check_window(window)
    r, b = _align(returns, benchmark)
    var = b.rolling(window).var()
    return r.rolling(window).cov(b) / var.where(var > 0)


def skewness(returns: pd.Series) -> float:
    """Sample skewness (adjusted Fisher-Pearson)."""
    r = _clean(returns)
    return float(r.skew()) if len(r) >= 3 else NAN


def excess_kurtosis(returns: pd.Series) -> float:
    """Sample excess kurtosis (0 for a normal distribution)."""
    r = _clean(returns)
    return float(r.kurt()) if len(r) >= 4 else NAN


def correlation_matrix(returns_df: pd.DataFrame) -> pd.DataFrame:
    """Pairwise correlation of the columns."""
    return returns_df.astype(float).corr()


def xirr(cashflows: pd.Series) -> float:
    """Money-weighted annual return of dated cash flows (negative = paid in).

    Solved by bisection between a loss of almost 100% a year and a gain of
    10000% a year; ``nan`` when the flows do not change sign, all fall on the
    same day, or no rate in that range solves it.
    """
    cf = pd.Series(cashflows).astype(float)
    try:
        dates = pd.DatetimeIndex(pd.to_datetime(cf.index, format="ISO8601"))
    except (TypeError, ValueError, OverflowError):
        return NAN
    cf = pd.Series(cf.to_numpy(), index=dates)
    cf = cf[np.isfinite(cf.to_numpy()) & cf.index.notna() & (cf.to_numpy() != 0)]
    if len(cf) < 2 or not ((cf > 0).any() and (cf < 0).any()):
        return NAN
    cf = cf.sort_index()
    t = np.asarray((cf.index - cf.index[0]).days, dtype=float) / 365.25
    if not t[-1] > 0:
        return NAN
    amounts = cf.to_numpy()

    def npv(rate: float) -> float:
        with np.errstate(all="ignore"):
            return float(np.sum(amounts * np.exp(-t * math.log1p(rate))))

    hi = 100.0
    f_hi = npv(hi)
    for lo in (-1.0 + 1e-9, -0.9999, -0.99, -0.9, -0.5):
        f_lo = npv(lo)
        if math.isfinite(f_lo):
            break
    if not (math.isfinite(f_lo) and math.isfinite(f_hi)) or f_lo * f_hi > 0:
        return NAN
    if f_lo == 0:
        return lo
    for _ in range(300):
        mid = (lo + hi) / 2.0
        f_mid = npv(mid)
        if f_mid == 0 or (hi - lo) < 1e-14:
            return mid
        if f_lo * f_mid < 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2.0


_NUMERIC_KEYS = [
    "years", "total_return", "cagr", "volatility", "sharpe", "sortino", "max_drawdown", "calmar",
    "ulcer", "time_under_water", "var_95", "cvar_95", "best_day", "worst_day", "best_month",
    "worst_month", "best_year", "worst_year", "positive_months", "skew", "kurtosis",
]
_BENCH_KEYS = [
    "beta", "alpha", "r2", "correlation", "tracking_error", "information_ratio", "up_capture",
    "down_capture", "excess_cagr", "benchmark_cagr", "benchmark_max_drawdown",
]


def _best_worst(s: pd.Series) -> tuple[float, float]:
    s = _clean(s)
    return (float(s.max()), float(s.min())) if len(s) else (NAN, NAN)


def summary(equity: pd.Series, benchmark: pd.Series | None = None, rf: float = 0.0) -> dict:
    """The headline figures of an equity curve, optionally against a benchmark curve.

    ``benchmark`` is a price or equity level series; the comparison runs on
    the dates both series share. Every numeric key is ``nan`` when the curve
    has fewer than 3 points.
    """
    e = _clean(equity)
    out: dict = {"start": _iso(e.index[0]) if len(e) else None,
                 "end": _iso(e.index[-1]) if len(e) else None}
    out.update(dict.fromkeys(_NUMERIC_KEYS, NAN))
    out.update({"max_drawdown_peak": None, "max_drawdown_trough": None,
                "max_drawdown_recovery": None})
    if benchmark is not None:
        out.update(dict.fromkeys(_BENCH_KEYS, NAN))
    if len(e) < 3:
        return out

    r = _clean(simple_returns(e))
    out["years"] = float(_years(e))
    out["total_return"] = total_return(e)
    out["cagr"] = cagr(e)
    out["volatility"] = ann_volatility(r)
    out["sharpe"] = sharpe(r, rf)
    out["sortino"] = sortino(r, rf)
    out["max_drawdown"] = max_drawdown(e)
    out["calmar"] = calmar(e)
    out["ulcer"] = ulcer_index(e)
    out["time_under_water"] = time_under_water(e)
    out["var_95"] = var_historical(r, 0.95)
    out["cvar_95"] = cvar_historical(r, 0.95)
    out["best_day"], out["worst_day"] = _best_worst(r)
    monthly = _period_returns(e, [e.index.year, e.index.month])
    out["best_month"], out["worst_month"] = _best_worst(monthly)
    out["positive_months"] = float((monthly > 0).mean()) if len(monthly) else NAN
    out["best_year"], out["worst_year"] = _best_worst(annual_returns(e))
    out["skew"] = skewness(r)
    out["kurtosis"] = excess_kurtosis(r)

    episodes = drawdown_table(e, top=1)
    if len(episodes):
        row = episodes.iloc[0]
        out["max_drawdown_peak"] = _iso(row["peak"])
        out["max_drawdown_trough"] = _iso(row["trough"])
        out["max_drawdown_recovery"] = _iso(row["recovery"])

    if benchmark is not None:
        _benchmark_block(out, e, _clean(benchmark), rf)
    return out


def _benchmark_block(out: dict, e: pd.Series, bench: pd.Series, rf: float) -> None:
    common = e.index.intersection(bench.index)
    if len(common) < 3:
        return
    eq, bm = e.loc[common], bench.loc[common]
    r, br = simple_returns(eq), simple_returns(bm)
    ba = beta_alpha(r, br, rf)
    out["beta"], out["alpha"], out["r2"], out["correlation"] = (
        ba["beta"], ba["alpha"], ba["r2"], ba["correlation"])
    out["tracking_error"] = tracking_error(r, br)
    out["information_ratio"] = information_ratio(r, br)
    cap = capture(r, br)
    out["up_capture"], out["down_capture"] = cap["up"], cap["down"]
    out["benchmark_cagr"] = cagr(bm)
    out["excess_cagr"] = cagr(eq) - out["benchmark_cagr"]
    out["benchmark_max_drawdown"] = max_drawdown(bm)
