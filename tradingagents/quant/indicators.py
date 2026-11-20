"""Technical indicators: causal, vectorised, NaN during warm-up.

Every value at time ``t`` depends only on data up to ``t``. Wilder smoothing
(RSI, ATR, ADX) follows the textbook: the first value is the simple mean of
the first ``n`` inputs, then ``avg = avg + (x - avg) / n``. ``INDICATORS`` is
the registry the dashboard draws from.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from tradingagents.quant.util import periods_per_year, to_jsonable


def _length(value: Any, name: str = "n", minimum: int = 1) -> int:
    """A whole number of bars, at least ``minimum``; anything else is a ``ValueError``."""
    ok = (not isinstance(value, bool) and isinstance(value, (int, float, np.integer, np.floating))
          and math.isfinite(float(value)) and float(value).is_integer() and value >= minimum)
    if not ok:
        raise ValueError(f"Il parametro {name} deve essere un numero intero di sedute "
                         f"non inferiore a {minimum} (ricevuto {value!r}).")
    return int(value)


def sma(s: pd.Series, n: int) -> pd.Series:
    """Simple moving average of the last ``n`` values."""
    return s.rolling(_length(n)).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    """Exponential moving average with span ``n``, NaN until ``n`` values exist."""
    n = _length(n)
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def _wilder(s: pd.Series, n: int) -> pd.Series:
    """Wilder's running average: seeded with the mean of the first ``n`` values."""
    values = s.astype(float)
    valid = np.flatnonzero(values.notna().to_numpy())
    if len(valid) < n:
        return pd.Series(np.nan, index=s.index, dtype=float)
    seed_at = valid[n - 1]
    seeded = values.copy()
    seeded.iloc[:seed_at] = np.nan
    seeded.iloc[seed_at] = float(values.iloc[valid[:n]].mean())
    return seeded.ewm(alpha=1.0 / n, adjust=False).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    """Wilder's relative strength index, 0 to 100 (50 when the price has not moved)."""
    n = _length(n)
    delta = close.diff()
    avg_up = _wilder(delta.clip(lower=0.0), n)
    avg_down = _wilder(-delta.clip(upper=0.0), n)
    total = avg_up + avg_down
    out = 100.0 * avg_up / total.where(total > 0)
    return out.mask(total == 0, 50.0)


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    """MACD line (fast EMA minus slow EMA), its signal line and the histogram."""
    fast, slow, signal = _length(fast, "fast"), _length(slow, "slow"), _length(signal, "signal")
    if fast >= slow:
        raise ValueError("Nel MACD la media veloce deve essere più corta di quella lenta.")
    line = ema(close, fast) - ema(close, slow)
    sig = ema(line, signal)
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig})


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    """Bollinger bands (population standard deviation), %B and relative bandwidth."""
    n = _length(n)
    if isinstance(k, bool) or not isinstance(k, (int, float, np.integer, np.floating)) \
            or not math.isfinite(float(k)) or k <= 0:
        raise ValueError(f"L'ampiezza k delle bande deve essere un numero positivo (ricevuto {k!r}).")
    mid = sma(close, n)
    sd = close.rolling(n).std(ddof=0)
    upper, lower = mid + k * sd, mid - k * sd
    width = upper - lower
    return pd.DataFrame({
        "mid": mid,
        "upper": upper,
        "lower": lower,
        "pct_b": (close - lower) / width.where(width > 0),
        "bandwidth": width / mid.where(mid != 0),
    })


def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """Largest of the day's range and the gaps from the previous close."""
    prev = close.shift(1)
    parts = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1)
    return parts.max(axis=1)


def atr(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    """Average true range with Wilder smoothing."""
    return _wilder(true_range(high, low, close), _length(n))


def stochastic(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14,
               d: int = 3) -> pd.DataFrame:
    """Stochastic oscillator: %K position in the last ``n`` bars' range and its ``d``-bar mean."""
    n, d = _length(n), _length(d, "d")
    hh, ll = high.rolling(n).max(), low.rolling(n).min()
    width = hh - ll
    k = 100.0 * (close - ll) / width.where(width > 0)
    return pd.DataFrame({"k": k, "d": k.rolling(d).mean()})


def donchian(high: pd.Series, low: pd.Series, n: int = 20) -> pd.DataFrame:
    """Donchian channel: highest high, lowest low and their midpoint over ``n`` bars.

    The current bar is included, so a breakout test must compare today's
    close with yesterday's channel (``upper.shift(1)``).
    """
    n = _length(n)
    upper, lower = high.rolling(n).max(), low.rolling(n).min()
    return pd.DataFrame({"upper": upper, "lower": lower, "mid": (upper + lower) / 2.0})


def adx(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.DataFrame:
    """Average directional index with the +DI and -DI lines (Wilder smoothing)."""
    n = _length(n)
    up, down = high.diff(), -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0).where(up.notna() & down.notna())
    minus_dm = down.where((down > up) & (down > 0), 0.0).where(up.notna() & down.notna())
    tr = true_range(high, low, close).where(close.shift(1).notna())
    smooth_tr = _wilder(tr, n)
    safe_tr = smooth_tr.where(smooth_tr > 0)
    plus_di = 100.0 * _wilder(plus_dm, n) / safe_tr
    minus_di = 100.0 * _wilder(minus_dm, n) / safe_tr
    total = plus_di + minus_di
    dx = 100.0 * (plus_di - minus_di).abs() / total.where(total > 0)
    return pd.DataFrame({"adx": _wilder(dx, n), "plus_di": plus_di, "minus_di": minus_di})


def roc(close: pd.Series, n: int) -> pd.Series:
    """Rate of change over ``n`` bars, as a fraction."""
    n = _length(n)
    return close / close.shift(n) - 1.0


def momentum(close: pd.Series, lookback: int = 252, skip: int = 21) -> pd.Series:
    """Return from ``t - lookback`` to ``t - skip`` (the classic 12-1 momentum by default)."""
    skip = _length(skip, "skip", minimum=0)
    lookback = _length(lookback, "lookback", minimum=skip + 1)
    return close.shift(skip) / close.shift(lookback) - 1.0


def obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    """On-balance volume: cumulative volume signed by the direction of the close."""
    direction = np.sign(close.diff()).fillna(0.0)
    return (direction * volume).cumsum()


def zscore(s: pd.Series, n: int) -> pd.Series:
    """How many rolling standard deviations ``s`` sits from its rolling mean."""
    n = _length(n, minimum=2)
    sd = s.rolling(n).std()
    return (s - s.rolling(n).mean()) / sd.where(sd > 0)


def rolling_high(s: pd.Series, n: int) -> pd.Series:
    """Highest value of the last ``n`` bars, current bar included."""
    return s.rolling(_length(n)).max()


def rolling_low(s: pd.Series, n: int) -> pd.Series:
    """Lowest value of the last ``n`` bars, current bar included."""
    return s.rolling(_length(n)).min()


def crossover(a: pd.Series, b: pd.Series | float) -> pd.Series:
    """True on the bar where ``a`` moves from at-or-below ``b`` to above it."""
    b = b if isinstance(b, pd.Series) else pd.Series(float(b), index=a.index)
    return ((a > b) & (a.shift(1) <= b.shift(1))).astype(bool)


def crossunder(a: pd.Series, b: pd.Series | float) -> pd.Series:
    """True on the bar where ``a`` moves from at-or-above ``b`` to below it."""
    b = b if isinstance(b, pd.Series) else pd.Series(float(b), index=a.index)
    return ((a < b) & (a.shift(1) >= b.shift(1))).astype(bool)


def realized_volatility(close: pd.Series, n: int = 21, ppy: float | None = None) -> pd.Series:
    """Annualised standard deviation of the last ``n`` log returns."""
    n = _length(n, minimum=2)
    p = periods_per_year(close.index) if ppy is None else float(ppy)
    log_ret = np.log(close / close.shift(1))
    return log_ret.rolling(n).std() * math.sqrt(p)


@dataclass(frozen=True)
class ParamSpec:
    """One tunable parameter of an indicator."""

    name: str
    default: float
    min: float
    max: float
    step: float
    label: str = ""


@dataclass(frozen=True)
class IndicatorSpec:
    """Registry entry: what the indicator is, how to tune it and where to draw it."""

    key: str
    label: str
    description: str
    params: tuple[ParamSpec, ...]
    pane: str
    outputs: tuple[str, ...]
    fn: Callable[..., pd.DataFrame] = field(repr=False, compare=False, default=None)


def _frame(**cols: pd.Series) -> pd.DataFrame:
    return pd.DataFrame(cols)


def _f_sma(df, n):
    return _frame(sma=sma(df["close"], n))


def _f_ema(df, n):
    return _frame(ema=ema(df["close"], n))


def _f_bollinger(df, n, k):
    return bollinger(df["close"], n, k)


def _f_donchian(df, n):
    return donchian(df["high"], df["low"], n)


def _f_rsi(df, n):
    return _frame(rsi=rsi(df["close"], n))


def _f_macd(df, fast, slow, signal):
    return macd(df["close"], fast, slow, signal)


def _f_stochastic(df, n, d):
    return stochastic(df["high"], df["low"], df["close"], n, d)


def _f_atr(df, n):
    return _frame(atr=atr(df["high"], df["low"], df["close"], n))


def _f_adx(df, n):
    return adx(df["high"], df["low"], df["close"], n)


def _f_roc(df, n):
    return _frame(roc=roc(df["close"], n))


def _f_obv(df):
    return _frame(obv=obv(df["close"], df["volume"]))


def _f_realized_volatility(df, n):
    return _frame(realized_volatility=realized_volatility(df["close"], n))


def _p(name, default, lo, hi, step, label):
    return ParamSpec(name, default, lo, hi, step, label)


_SPECS = [
    IndicatorSpec(
        "sma", "Media mobile semplice",
        "Il prezzo medio delle ultime N sedute: leviga il grafico e mostra la direzione di fondo.",
        (_p("n", 50, 2, 400, 1, "Sedute"),), "price", ("sma",), _f_sma),
    IndicatorSpec(
        "ema", "Media mobile esponenziale",
        "Una media che dà più peso alle sedute recenti e reagisce prima ai cambi di direzione.",
        (_p("n", 20, 2, 400, 1, "Sedute"),), "price", ("ema",), _f_ema),
    IndicatorSpec(
        "bollinger", "Bande di Bollinger",
        "Una fascia attorno alla media che si allarga quando il prezzo è agitato e si stringe "
        "quando è calmo.",
        (_p("n", 20, 2, 200, 1, "Sedute"), _p("k", 2.0, 0.5, 4.0, 0.1, "Ampiezza (dev. standard)")),
        "price", ("mid", "upper", "lower", "pct_b", "bandwidth"), _f_bollinger),
    IndicatorSpec(
        "donchian", "Canale di Donchian",
        "Il massimo e il minimo delle ultime N sedute: un prezzo che li supera sta rompendo "
        "il proprio intervallo.",
        (_p("n", 20, 2, 400, 1, "Sedute"),), "price", ("upper", "lower", "mid"), _f_donchian),
    IndicatorSpec(
        "rsi", "RSI (forza relativa)",
        "Un numero da 0 a 100 che dice quanto i rialzi recenti hanno prevalso sui ribassi: "
        "sopra 70 il rialzo è stato intenso, sotto 30 il ribasso.",
        (_p("n", 14, 2, 100, 1, "Sedute"),), "own", ("rsi",), _f_rsi),
    IndicatorSpec(
        "macd", "MACD",
        "Confronta una media veloce con una lenta: quando la differenza cresce il rialzo "
        "prende slancio, quando cala lo perde.",
        (_p("fast", 12, 2, 100, 1, "Media veloce"), _p("slow", 26, 3, 300, 1, "Media lenta"),
         _p("signal", 9, 2, 100, 1, "Segnale")),
        "own", ("macd", "signal", "hist"), _f_macd),
    IndicatorSpec(
        "stochastic", "Oscillatore stocastico",
        "Mostra dove chiude il prezzo rispetto all'intervallo delle ultime N sedute, "
        "da 0 (sul minimo) a 100 (sul massimo).",
        (_p("n", 14, 2, 100, 1, "Sedute"), _p("d", 3, 1, 50, 1, "Media del segnale")),
        "own", ("k", "d"), _f_stochastic),
    IndicatorSpec(
        "atr", "ATR (escursione media)",
        "Quanto si muove in media il prezzo in una seduta, in unità di prezzo: misura la "
        "volatilità.",
        (_p("n", 14, 2, 100, 1, "Sedute"),), "own", ("atr",), _f_atr),
    IndicatorSpec(
        "adx", "ADX (forza del trend)",
        "Misura quanto è forte il trend, qualunque sia la direzione: sotto 20 il mercato "
        "è laterale, sopra 25 c'è un trend.",
        (_p("n", 14, 2, 100, 1, "Sedute"),), "own", ("adx", "plus_di", "minus_di"), _f_adx),
    IndicatorSpec(
        "roc", "Variazione percentuale (ROC)",
        "Di quanto è salito o sceso il prezzo rispetto a N sedute fa, come frazione "
        "(0.05 vale 5%).",
        (_p("n", 12, 1, 400, 1, "Sedute"),), "own", ("roc",), _f_roc),
    IndicatorSpec(
        "obv", "OBV (volumi cumulati)",
        "Somma i volumi dei giorni di rialzo e sottrae quelli dei giorni di ribasso: "
        "mostra se i volumi accompagnano il prezzo.",
        (), "own", ("obv",), _f_obv),
    IndicatorSpec(
        "realized_volatility", "Volatilità realizzata",
        "Quanto sono ballati i prezzi nelle ultime N sedute, espresso su base annua.",
        (_p("n", 21, 2, 400, 1, "Sedute"),), "own", ("realized_volatility",),
        _f_realized_volatility),
]

INDICATORS: dict[str, IndicatorSpec] = {spec.key: spec for spec in _SPECS}

_REQUIRED = {
    "sma": ("close",), "ema": ("close",), "bollinger": ("close",), "donchian": ("high", "low"),
    "rsi": ("close",), "macd": ("close",), "stochastic": ("high", "low", "close"),
    "atr": ("high", "low", "close"), "adx": ("high", "low", "close"), "roc": ("close",),
    "obv": ("close", "volume"), "realized_volatility": ("close",),
}


def _check_params(spec: IndicatorSpec, params: dict[str, Any]) -> dict[str, Any]:
    known = {p.name: p for p in spec.params}
    unknown = sorted(set(params) - set(known))
    if unknown:
        valid = ", ".join(known) or "nessuno"
        raise ValueError(
            f"Parametro non valido per {spec.label}: {', '.join(unknown)} (validi: {valid}).")
    values: dict[str, Any] = {}
    for name, p in known.items():
        raw = params.get(name, p.default)
        if isinstance(raw, bool) or not isinstance(raw, (int, float, np.integer, np.floating)):
            raise ValueError(f"Il parametro {name} di {spec.label} deve essere un numero.")
        value = float(raw)
        if not math.isfinite(value):
            raise ValueError(f"Il parametro {name} di {spec.label} deve essere un numero finito.")
        if not p.min <= value <= p.max:
            raise ValueError(
                f"Il parametro {name} di {spec.label} deve essere tra {p.min:g} e {p.max:g} "
                f"(ricevuto {value:g}).")
        if isinstance(p.default, int):
            if value != int(value):
                raise ValueError(f"Il parametro {name} di {spec.label} deve essere un intero.")
            values[name] = int(value)
        else:
            values[name] = value
    return values


def compute(key: str, ohlcv: pd.DataFrame, **params: Any) -> pd.DataFrame:
    """Run indicator ``key`` on a frame with lower-case open/high/low/close/volume columns.

    Unknown parameter names or out-of-range values raise ``ValueError``
    (message in Italian). The result has one column per spec output.
    """
    spec = INDICATORS.get(key)
    if spec is None:
        raise ValueError(f"Indicatore sconosciuto: {key}. Disponibili: {', '.join(INDICATORS)}.")
    values = _check_params(spec, params)
    if spec.key == "macd" and values["fast"] >= values["slow"]:
        raise ValueError("Nel MACD la media veloce deve essere più corta di quella lenta.")
    missing = [c for c in _REQUIRED[key] if c not in ohlcv.columns]
    if missing:
        raise ValueError(f"Mancano le colonne necessarie per {spec.label}: {', '.join(missing)}.")
    result = spec.fn(ohlcv, **values)
    return result.reindex(columns=list(spec.outputs)).set_axis(ohlcv.index, axis=0)


def describe() -> list[dict]:
    """The registry as JSON-safe data for the dashboard."""
    return [
        to_jsonable({
            "key": s.key,
            "label": s.label,
            "description": s.description,
            "pane": s.pane,
            "outputs": list(s.outputs),
            "params": [
                {"name": p.name, "label": p.label, "default": p.default, "min": p.min,
                 "max": p.max, "step": p.step}
                for p in s.params
            ],
        })
        for s in INDICATORS.values()
    ]
