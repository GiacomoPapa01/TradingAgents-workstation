"""Statistical description of one instrument: what it did, never what it will do.

Every function takes plain pandas series (returns, prices or an equity curve
with a ``DatetimeIndex``) and returns a dictionary or a table. A series that
is too short to measure gives ``nan`` / ``None`` instead of an exception.
Text meant for the reader is in Italian.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
import pandas as pd

from tradingagents.quant import indicators, metrics
from tradingagents.quant.util import downsample, periods_per_year, to_jsonable

NAN = float("nan")

_PERCENTILES = (0.5, 1, 5, 25, 50, 75, 95, 99, 99.5)
_TAIL_SIGMAS = (2, 3)
_EWMA_MIN_HISTORY = 30
_EWMA_BURN_IN = 30
_REGIME_CALM_BELOW = 33.0
_REGIME_AGITATED_ABOVE = 67.0
_BETA_WINDOW = 126
_SMA_FAST = 50
_SMA_SLOW = 200
_EXTREME_DAYS = 5
_EPISODES_SHOWN = 10
_HOLDING_COLUMNS = ["best", "worst", "median", "share_positive", "n_windows"]


def _finite(s: pd.Series) -> pd.Series:
    """Finite values only, one per label, in index order."""
    out = pd.Series(s).astype(float)
    out = out[np.isfinite(out.to_numpy())]
    if out.index.has_duplicates:
        out = out[~out.index.duplicated(keep="last")]
    if not out.index.is_monotonic_increasing:
        out = out.sort_index()
    return out


def _levels(s: pd.Series) -> pd.Series:
    """Strictly positive finite levels (prices, equity curves)."""
    out = _finite(s)
    return out[out > 0]


def _ppy(index: pd.Index) -> float:
    p = periods_per_year(index)
    return 252.0 if not math.isfinite(p) else float(p)


def _ok(x: float) -> bool:
    return x is not None and math.isfinite(x)


def _pct(x: float, digits: int = 1) -> str:
    if not _ok(x):
        return "n/d"
    return f"{x * 100:.{digits}f}".replace(".", ",") + "%"


def _num(x: float, digits: int = 2) -> str:
    if not _ok(x):
        return "n/d"
    return f"{x:.{digits}f}".replace(".", ",")


def _iso(ts) -> str | None:
    return None if ts is None or ts is pd.NaT else pd.Timestamp(ts).date().isoformat()


def _normal_cdf(z: float) -> float:
    return 0.5 * math.erfc(-z / math.sqrt(2.0))


def distribution(returns: pd.Series, bins: int = 41) -> dict:
    """How the period returns are spread, compared with a normal distribution.

    The histogram has ``bins`` equal bins, symmetric around zero and wide
    enough for the 0.5 and 99.5 percentiles; rarer outliers fall into the two
    edge bins, so ``counts`` always sums to the number of observations.
    ``normal_counts`` is what a normal distribution with the same mean and
    standard deviation would put in each bin. ``tail_days`` counts the
    periods further than 2 and 3 standard deviations from the mean and sets
    them against the normal expectation.
    """
    r = _finite(returns)
    n = len(r)
    out: dict = {
        "n": n, "mean": NAN, "volatility": NAN, "skew": NAN, "kurtosis": NAN,
        "percentiles": dict.fromkeys((f"p{p:g}" for p in _PERCENTILES), NAN),
        "histogram": {"edges": [], "counts": [], "normal_counts": []},
        "tail_days": {}, "best_days": [], "worst_days": [], "text": "",
    }
    if n < 4:
        out["text"] = "Servono almeno quattro osservazioni per descrivere la distribuzione."
        return out
    x = r.to_numpy()
    mean = float(x.mean())
    sd = float(x.std(ddof=1))
    out["mean"], out["volatility"] = mean, sd
    out["skew"], out["kurtosis"] = metrics.skewness(r), metrics.excess_kurtosis(r)
    pct = np.percentile(x, _PERCENTILES)
    out["percentiles"] = {f"p{p:g}": float(v) for p, v in zip(_PERCENTILES, pct, strict=True)}

    bins = max(int(bins), 3)
    half = max(abs(float(pct[0])), abs(float(pct[-1])), 1e-9)
    edges = np.linspace(-half, half, bins + 1)
    counts = np.histogram(np.clip(x, -half, half), bins=edges)[0]
    if sd > 0:
        cdf = [0.0] + [_normal_cdf((e - mean) / sd) for e in edges[1:-1]] + [1.0]
        normal_counts = (np.diff(cdf) * n).tolist()
    else:
        normal_counts = counts.astype(float).tolist()
    out["histogram"] = {"edges": edges.tolist(), "counts": counts.astype(int).tolist(),
                        "normal_counts": normal_counts}

    if sd > 0:
        tails = {}
        for k in _TAIL_SIGMAS:
            observed = int(np.sum(np.abs(x - mean) > k * sd))
            expected = n * math.erfc(k / math.sqrt(2.0))
            tails[f"sigma{k}"] = {"observed": observed, "expected_normal": expected,
                                  "ratio": observed / expected if expected > 0 else NAN}
        out["tail_days"] = tails
        t3 = tails["sigma3"]
        out["text"] = (
            f"Giorni oltre 3 deviazioni standard dalla media: {t3['observed']} osservati contro "
            f"{_num(t3['expected_normal'], 1)} attesi se i rendimenti fossero perfettamente "
            f"normali. Quando gli eventi estremi sono più numerosi del previsto, la normale "
            f"sottostima il rischio.")

    def _extremes(series: pd.Series) -> list[dict]:
        return [{"date": _iso(d), "return": float(v)} for d, v in series.items()]

    out["best_days"] = _extremes(r.nlargest(_EXTREME_DAYS))
    out["worst_days"] = _extremes(r.nsmallest(_EXTREME_DAYS))
    return out


def volatility_model(returns: pd.Series, lam: float = 0.94) -> dict:
    """Recent volatility from an exponentially weighted average of squared returns.

    ``variance[t] = lam * variance[t-1] + (1 - lam) * return[t]**2`` seeded with
    the first squared return; the first observations (a short warm-up) are
    left out of the output. ``ewma`` is the annualised volatility series,
    ``percentile`` places the current value in its own history (0 to 100) and
    ``regime`` is "calma" below the 33rd percentile, "agitata" above the 67th,
    "normale" in between.
    """
    if not (isinstance(lam, (int, float)) and 0.0 < float(lam) < 1.0):
        raise ValueError(f"Il fattore di decadimento deve stare tra 0 e 1 (ricevuto {lam!r}).")
    r = _finite(returns)
    n = len(r)
    out: dict = {"lam": float(lam), "n": n, "ewma": pd.Series(dtype=float), "current": NAN,
                 "long_run": NAN, "percentile": NAN, "regime": None, "text": ""}
    if n < 2:
        out["text"] = "Servono più osservazioni per stimare la volatilità recente."
        return out
    ppy = _ppy(r.index)
    variance = (r**2).ewm(alpha=1.0 - float(lam), adjust=False).mean()
    burn = min(_EWMA_BURN_IN, n // 5)
    ewma = (variance * ppy).pow(0.5).iloc[burn:]
    current = float(ewma.iloc[-1])
    out["ewma"], out["current"] = ewma, current
    out["long_run"] = metrics.ann_volatility(r)
    if len(ewma) < _EWMA_MIN_HISTORY:
        out["text"] = (f"La volatilità recente è circa {_pct(current)} annuo, ma lo storico è "
                       f"troppo corto per dire se è alta o bassa rispetto al solito.")
        return out
    percentile = float((ewma.to_numpy() <= current).mean() * 100.0)
    if percentile < _REGIME_CALM_BELOW:
        regime = "calma"
    elif percentile > _REGIME_AGITATED_ABOVE:
        regime = "agitata"
    else:
        regime = "normale"
    out["percentile"], out["regime"] = percentile, regime
    out["text"] = (f"La volatilità recente è circa {_pct(current)} annuo: più alta del "
                   f"{_num(percentile, 0)}% dei giorni passati. Fase {regime}. "
                   f"È una misura del passato recente, non una previsione.")
    return out


def trend_state(close: pd.Series) -> dict:
    """Where the price stands against its 50 and 200 period averages.

    ``slope_200`` is the annualised change of the 200 period average over the
    last quarter, ``share_of_time_in_uptrend`` the share of days with the
    close above that average and ``current_streak_days`` how many days in a
    row the close has been on the same side of it now (the side is
    ``above_sma200``).
    """
    c = _levels(close)
    n = len(c)
    out: dict = {"n": n, "last_close": float(c.iloc[-1]) if n else NAN, "sma50": NAN,
                 "sma200": NAN, "above_sma200": None, "sma50_above_sma200": None,
                 "slope_200": NAN, "share_of_time_in_uptrend": NAN,
                 "current_streak_days": 0, "text": ""}
    if n < _SMA_SLOW:
        out["text"] = "Servono almeno 200 giorni di prezzi per valutare il trend."
        return out
    fast, slow = indicators.sma(c, _SMA_FAST), indicators.sma(c, _SMA_SLOW)
    out["sma50"], out["sma200"] = float(fast.iloc[-1]), float(slow.iloc[-1])
    out["above_sma200"] = bool(c.iloc[-1] > slow.iloc[-1])
    out["sma50_above_sma200"] = bool(fast.iloc[-1] > slow.iloc[-1])

    ppy = _ppy(c.index)
    k = max(int(round(ppy / 4.0)), 1)
    valid_slow = slow.dropna()
    if len(valid_slow) > k:
        ratio = float(valid_slow.iloc[-1] / valid_slow.iloc[-1 - k])
        out["slope_200"] = ratio ** (ppy / k) - 1.0

    side = (c > slow)[slow.notna()].to_numpy()
    out["share_of_time_in_uptrend"] = float(side.mean())
    flips = np.flatnonzero(side[:-1] != side[1:])
    out["current_streak_days"] = int(len(side) - (flips[-1] + 1 if len(flips) else 0))

    where = "sopra" if out["above_sma200"] else "sotto"
    cross = "sopra" if out["sma50_above_sma200"] else "sotto"
    out["text"] = (
        f"Il prezzo è {where} la media a 200 giorni da {out['current_streak_days']} giorni "
        f"consecutivi; la media a 50 giorni è {cross} quella a 200. Negli anni osservati il "
        f"prezzo è stato sopra la media a 200 giorni il {_pct(out['share_of_time_in_uptrend'], 0)} "
        f"del tempo. Descrive la situazione attuale, non dice cosa succederà.")
    return out


def drawdown_profile(equity: pd.Series) -> dict:
    """The falls from a previous high: how deep, how long, and where we are now.

    ``episodes`` lists the deepest ones (see ``metrics.drawdown_table``);
    ``average_depth`` and ``average_recovery_days`` cover every episode,
    recovery counted in calendar days from the trough for the episodes that
    recovered; ``longest_under_water_days`` is the longest calendar span from a
    peak to its recovery (or to the last date while still open).
    """
    e = _levels(equity)
    out: dict = {"episodes": metrics.drawdown_table(e, top=0), "n_episodes": 0,
                 "current": {"depth": NAN, "in_drawdown": False, "peak_date": None,
                             "days_since_peak": 0},
                 "average_depth": NAN, "average_recovery_days": NAN,
                 "longest_under_water_days": 0, "text": ""}
    if len(e) < 2:
        out["text"] = "Servono più dati per misurare i ribassi."
        return out
    table = metrics.drawdown_table(e, top=len(e))
    out["episodes"] = table.head(_EPISODES_SHOWN).reset_index(drop=True)
    out["n_episodes"] = int(len(table))

    running_max = e.cummax()
    depth_now = float(e.iloc[-1] / running_max.iloc[-1] - 1.0)
    peak_date = e.index[(e == running_max).to_numpy()][-1]
    out["current"] = {"depth": depth_now, "in_drawdown": depth_now < 0,
                      "peak_date": _iso(peak_date),
                      "days_since_peak": int((e.index[-1] - peak_date).days)}
    if len(table):
        out["average_depth"] = float(table["depth"].mean())
        recovered = table["days_to_recover"].dropna()
        out["average_recovery_days"] = float(recovered.mean()) if len(recovered) else NAN
        ends = table["recovery"].fillna(e.index[-1])
        out["longest_under_water_days"] = int((ends - table["peak"]).dt.days.max())
    worst = float(table["depth"].min()) if len(table) else 0.0
    out["text"] = (
        f"Il ribasso peggiore dal massimo precedente è stato {_pct(worst)}. "
        f"Oggi il prezzo è {_pct(depth_now)} rispetto al suo massimo storico. "
        f"Il periodo più lungo senza tornare al massimo è durato "
        f"{out['longest_under_water_days']} giorni.")
    return out


def seasonality(equity: pd.Series) -> pd.DataFrame:
    """Average return of each calendar month (index 1..12): descriptive only.

    Columns: ``mean``, ``median``, ``hit_rate`` (share of positive months),
    ``n`` and ``t_stat = mean / (std / sqrt(n))``. The first calendar month of
    the series is skipped because its return is measured from the first price,
    not from the previous month end; so is the last one when the data stops
    before its last trading day (a month still under way).
    """
    cols = list(range(1, 13))
    e = _levels(equity)
    table = metrics.monthly_returns_table(e) if len(e) >= 2 else pd.DataFrame(columns=cols,
                                                                              dtype=float)
    if len(table):
        table.loc[e.index[0].year, e.index[0].month] = np.nan
        last = e.index[-1]
        if _ppy(e.index) > 12:
            step = pd.Timedelta(days=1) if _ppy(e.index) >= 300 else pd.offsets.BDay(1)
            if (last + step).month == last.month:
                table.loc[last.year, last.month] = np.nan
    n = table.count().astype(int)
    mean, std = table.mean(), table.std(ddof=1)
    hit = (table > 0).sum() / n.where(n > 0)
    se = std / np.sqrt(n.where(n > 0))
    t_stat = mean / se.where(se > 0)
    out = pd.DataFrame({"mean": mean, "median": table.median(), "hit_rate": hit,
                        "n": n, "t_stat": t_stat}).reindex(cols)
    out["n"] = out["n"].fillna(0).astype(int)
    out.index.name = "month"
    return out


def holding_period_returns(equity: pd.Series, years: Sequence[int] = (1, 3, 5, 10)) -> pd.DataFrame:
    """What an investor would have earned holding for N years, whenever they started.

    Windows start at every month end and last ``12 * N`` months; the result is
    annualised. Columns: ``best``, ``worst``, ``median``, ``share_positive``
    (fraction of windows with a positive return) and ``n_windows``. Only the
    horizons the history covers get a row. The windows overlap, so they are
    far fewer independent experiences than ``n_windows`` suggests.
    """
    out = pd.DataFrame(columns=_HOLDING_COLUMNS, dtype=float)
    e = _levels(equity)
    out.index.name = "years"
    if len(e) < 2:
        return out
    month_end = e.groupby([e.index.year, e.index.month]).tail(1).to_numpy()
    rows: dict[int, dict] = {}
    for horizon in years:
        horizon = int(horizon)
        window = 12 * horizon
        if horizon < 1 or len(month_end) <= window:
            continue
        annual = (month_end[window:] / month_end[:-window]) ** (1.0 / horizon) - 1.0
        rows[horizon] = {"best": float(annual.max()), "worst": float(annual.min()),
                         "median": float(np.median(annual)),
                         "share_positive": float((annual > 0).mean()),
                         "n_windows": float(len(annual))}
    if not rows:
        return out
    out = pd.DataFrame.from_dict(rows, orient="index", columns=_HOLDING_COLUMNS)
    out["n_windows"] = out["n_windows"].astype(int)
    out.index = out.index.astype(int)
    out.index.name = "years"
    return out


def market_model(returns: pd.Series, benchmark: pd.Series, rf: float = 0.0) -> dict:
    """How an instrument moves with a benchmark (both given as period returns).

    ``beta`` is the average move per 1% move of the benchmark, ``alpha`` the
    annual excess return not explained by it, ``r2`` the share of variance
    the benchmark explains, ``idiosyncratic_vol`` the annual volatility of
    the part it does not explain, ``up_capture`` / ``down_capture`` the average
    move in rising / falling benchmark periods and ``rolling_beta`` the beta
    over a trailing window of 126 periods.
    """
    joined = pd.concat([_finite(returns).rename("r"), _finite(benchmark).rename("b")],
                       axis=1, join="inner").dropna()
    out: dict = {"n": int(len(joined)), "beta": NAN, "alpha": NAN, "r2": NAN,
                 "correlation": NAN, "idiosyncratic_vol": NAN, "up_capture": NAN,
                 "down_capture": NAN, "rolling_beta": pd.Series(dtype=float),
                 "rolling_window": _BETA_WINDOW, "text": ""}
    if len(joined) < 3:
        out["text"] = "Servono più osservazioni in comune con il benchmark."
        return out
    r, b = joined["r"], joined["b"]
    fit = metrics.beta_alpha(r, b, rf)
    out.update({k: fit[k] for k in ("beta", "alpha", "r2", "correlation")})
    if _ok(fit["beta"]):
        resid = r - fit["beta"] * b
        out["idiosyncratic_vol"] = float(resid.std(ddof=1) * math.sqrt(_ppy(joined.index)))
    cap = metrics.capture(r, b)
    out["up_capture"], out["down_capture"] = cap["up"], cap["down"]
    out["rolling_beta"] = metrics.rolling_beta(r, b, _BETA_WINDOW).dropna()
    if _ok(fit["beta"]):
        beta = float(fit["beta"])
        direction = "nella stessa direzione" if beta >= 0 else "in direzione opposta"
        out["text"] = (
            f"Beta {_num(beta)}: in passato, quando il benchmark si è mosso dell'1%, lo strumento "
            f"si è mosso in media di circa {_num(abs(beta))}% {direction}. Il benchmark spiega "
            f"il {_pct(fit['r2'], 0)} dei suoi movimenti; il resto ha cause proprie. "
            f"Valori calcolati sul passato.")
    return out


def _thin(obj, max_points: int):
    return downsample(obj, max_points) if len(obj) else obj


def profile(prices: pd.DataFrame, *, benchmark: pd.Series | None = None, rf: float = 0.0,
            max_points: int = 1500) -> dict:
    """Everything above for one instrument, JSON-safe.

    ``prices`` is one ticker's frame from the market store: ``adj_close`` feeds
    returns and the equity curve (dividends reinvested), ``close`` feeds the
    trend. ``benchmark`` is a price level series; with it the profile also
    holds the market model and the benchmark comparison of ``metrics.summary``.
    It describes the past and is not a forecast.
    """
    frame = pd.DataFrame(prices)
    adj_source = frame["adj_close"] if "adj_close" in frame else frame["close"]
    close_source = frame.get("close", adj_source)
    adj, close = _levels(adj_source), _levels(close_source)
    equity = adj / adj.iloc[0] * 100.0 if len(adj) else adj
    returns = metrics.simple_returns(adj) if len(adj) > 1 else pd.Series(dtype=float)
    bench_levels = _levels(benchmark) if benchmark is not None else None

    vol = volatility_model(returns)
    vol["ewma"] = _thin(vol["ewma"], max_points)
    dd = drawdown_profile(equity)
    drawdown_curve = metrics.drawdown_series(equity) if len(equity) else equity
    n_years = (equity.index[-1] - equity.index[0]).days / 365.25 if len(equity) > 1 else 0.0

    seasonal = seasonality(equity)
    holding = holding_period_returns(equity)
    trend_frame = pd.DataFrame({"close": close, "sma50": indicators.sma(close, _SMA_FAST),
                                "sma200": indicators.sma(close, _SMA_SLOW)})

    out: dict = {
        "start": _iso(adj.index[0]) if len(adj) else None,
        "end": _iso(adj.index[-1]) if len(adj) else None,
        "n_obs": int(len(adj)),
        "years": n_years,
        "periods_per_year": _ppy(adj.index) if len(adj) > 2 else NAN,
        "summary": metrics.summary(equity, bench_levels, rf),
        "distribution": distribution(returns),
        "volatility": vol,
        "trend": trend_state(close),
        "drawdowns": dd,
        "seasonality": {
            "table": seasonal,
            "note": (f"Descrizione del passato su circa {int(seasonal['n'].max())} osservazioni "
                     f"per mese: con così poche osservazioni queste medie sono per lo più "
                     f"rumore statistico. Un mese che in passato è andato bene non è una "
                     f"ragione per aspettarsi che vada bene ancora."),
        },
        "holding_periods": {
            "table": holding,
            "note": ("Rendimento annuo di chi avesse tenuto lo strumento per N anni, partendo da "
                     "ogni fine mese. Le finestre si sovrappongono: sono meno esperienze "
                     "indipendenti di quante sembrino. Il passato non garantisce il futuro."),
        },
        "series": {
            "equity": _thin(equity, max_points),
            "drawdown": _thin(drawdown_curve, max_points),
            "trend": _thin(trend_frame, max_points),
        },
        "notes": ["Questa è una descrizione statistica del passato di questo strumento, "
                  "non una previsione di ciò che accadrà."],
    }
    if len(adj) < 252:
        out["notes"].append("Lo storico è inferiore a un anno: molti numeri sono poco affidabili.")
    if bench_levels is not None:
        # Returns over the same spans: a 7-day asset against a business-day benchmark (or two
        # exchanges with different holidays) must be compared on the dates both have.
        common = adj.index.intersection(bench_levels.index)
        if len(common) > 1:
            mm = market_model(metrics.simple_returns(adj.loc[common]),
                              metrics.simple_returns(bench_levels.loc[common]), rf)
        else:
            mm = market_model(pd.Series(dtype=float), pd.Series(dtype=float), rf)
        mm["rolling_beta"] = _thin(mm["rolling_beta"], max_points)
        out["market_model"] = mm
    return to_jsonable(out)
