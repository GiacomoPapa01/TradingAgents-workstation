"""Rule-based strategies: a registry of target builders, a backtest and a parameter sweep.

A builder turns prices (total-return closes, one column per asset) into the
``targets`` table of ``engine.simulate``. A decision dated ``t`` uses prices up
to and including ``t``; ``backtest`` and ``sweep`` always execute it one row
later (``lag=1``). Rows are written only on the dates where the target changes
(plus the first decision, which is always the first date), weights are in
``[0, 1]`` and every row sums to at most 1; what is left is cash.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from tradingagents.quant import indicators as ind, metrics as qm
from tradingagents.quant.costs import TradingCosts
from tradingagents.quant.engine import SimResult, simulate
from tradingagents.quant.util import downsample, to_jsonable

_TOL = 1e-12
_MIN_ROWS = 30
_REBALANCE = ("monthly", "quarterly", "yearly")
_SWEEP_METRICS = ("sharpe", "sortino", "cagr", "calmar", "total_return", "max_drawdown")
_METRIC_LABELS = {
    "sharpe": "indice di Sharpe",
    "sortino": "indice di Sortino",
    "cagr": "rendimento annuo",
    "calmar": "indice di Calmar",
    "total_return": "rendimento totale",
    "max_drawdown": "calo massimo",
}
_MAX_TRADES_IN_PAYLOAD = 2000


@dataclass(frozen=True)
class Param:
    """One tunable parameter of a strategy (numbers carry bounds, texts carry choices)."""

    name: str
    label: str
    default: float | int | str
    min: float | None = None
    max: float | None = None
    step: float | None = None
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class Strategy:
    """Registry entry: the rule in plain Italian, its parameters and the target builder."""

    key: str
    label: str
    description: str
    scope: str
    params: tuple[Param, ...]
    build: Callable[..., pd.DataFrame] = field(repr=False, compare=False)
    source: str = ""          # "" for the built-in rules, the file name for a user's own strategy


STRATEGIES: dict[str, Strategy] = {}
_LOADING: list[str] = []      # file being imported by ``load_user_strategies`` (a stack)


# --------------------------------------------------------------------------- validation


def _validate_prices(prices: pd.DataFrame) -> pd.DataFrame:
    if not isinstance(prices, pd.DataFrame) or prices.empty:
        raise ValueError("Prezzi mancanti: serve almeno una riga e una colonna.")
    if not isinstance(prices.index, pd.DatetimeIndex):
        raise ValueError("L'indice dei prezzi deve essere composto da date.")
    if not prices.index.is_unique or not prices.index.is_monotonic_increasing:
        raise ValueError("Le date dei prezzi devono essere in ordine crescente e senza duplicati.")
    if not prices.columns.is_unique:
        raise ValueError("I prezzi contengono colonne duplicate.")
    try:
        values = prices.to_numpy(dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("I prezzi devono essere numerici.") from exc
    if not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError("I prezzi devono essere tutti positivi e senza valori mancanti.")
    return prices


def _check_value(label: str, p: Param, value: Any) -> Any:
    if p.choices:
        if not isinstance(value, str) or value not in p.choices:
            raise ValueError(f"Il parametro {p.name} di «{label}» deve essere uno tra: "
                             f"{', '.join(p.choices)} (ricevuto {value!r}).")
        return value
    if isinstance(p.default, str):
        if not isinstance(value, str):
            raise ValueError(f"Il parametro {p.name} di «{label}» deve essere un testo.")
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise ValueError(f"Il parametro {p.name} di «{label}» deve essere un numero "
                         f"(ricevuto {value!r}).")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"Il parametro {p.name} di «{label}» deve essere un numero finito.")
    if (p.min is not None and num < p.min) or (p.max is not None and num > p.max):
        lo = "-inf" if p.min is None else f"{p.min:g}"
        hi = "+inf" if p.max is None else f"{p.max:g}"
        raise ValueError(f"Il parametro {p.name} di «{label}» deve essere tra {lo} e {hi} "
                         f"(ricevuto {num:g}).")
    if isinstance(p.default, int):
        if num != int(num):
            raise ValueError(f"Il parametro {p.name} di «{label}» deve essere un numero intero "
                             f"(ricevuto {num:g}).")
        return int(num)
    return num


def _resolve(spec: Strategy, params: Mapping | None) -> dict:
    """Defaults filled in, names and values checked."""
    given = dict(params or {})
    known = {p.name: p for p in spec.params}
    unknown = sorted(str(k) for k in given if k not in known)
    if unknown:
        valid = ", ".join(known) or "nessuno"
        raise ValueError(f"Parametro sconosciuto per «{spec.label}»: {', '.join(unknown)} "
                         f"(validi: {valid}).")
    return {name: _check_value(spec.label, p, given.get(name, p.default))
            for name, p in known.items()}


def _get(key: str) -> Strategy:
    spec = STRATEGIES.get(key)
    if spec is None:
        raise ValueError(f"Strategia sconosciuta: {key}. Disponibili: {', '.join(STRATEGIES)}.")
    return spec


_CROSS: dict[str, Callable[[dict, pd.DataFrame], None]] = {}


def _register(key: str, label: str, description: str, scope: str, params: tuple[Param, ...],
              cross: Callable[[dict, pd.DataFrame], None] | None = None):
    def deco(fn: Callable[..., pd.DataFrame]):
        def build(prices: pd.DataFrame, **kwargs) -> pd.DataFrame:
            prices = _validate_prices(prices)
            resolved = _resolve(spec, kwargs)
            _cross_check(spec.key, resolved, prices)
            return fn(prices, **resolved)

        build.__name__ = f"build_{key}"
        if scope not in ("single", "multi"):
            raise ValueError(f"Strategia «{key}»: scope deve essere 'single' o 'multi'.")
        source = _LOADING[-1] if _LOADING else ""
        if key in STRATEGIES:
            raise ValueError(f"Strategia «{key}»: esiste già una regola con questo nome interno; "
                             "scegline un altro.")
        spec = Strategy(key, label, description, scope, params, build, source)
        STRATEGIES[key] = spec
        if cross is not None:
            _CROSS[key] = cross
        return fn

    return deco


def _cross_check(key: str, resolved: dict, prices: pd.DataFrame) -> None:
    check = _CROSS.get(key)
    if check is not None:
        check(resolved, prices)


def strategy(key: str, label: str, description: str, scope: str = "multi",
             params: tuple[Param, ...] = (),
             cross: Callable[[dict, pd.DataFrame], None] | None = None):
    """Decorator for your own strategy file: register ``fn(prices, **params)`` under ``key``.

    ``fn`` receives a table of adjusted closes (one row per day, one column per ticker) and
    returns the target weights: a table with the same columns whose rows are the decision
    days, weights between 0 and 1 and every row summing to at most 1 (the rest stays in
    cash). A decision on day ``t`` may only use prices up to ``t``; the backtest executes it
    one day later. Write a row only when the target changes (see ``decisions``).
    """
    if not isinstance(key, str) or not key.replace("_", "").isalnum() or not key[:1].isalpha():
        raise ValueError(f"Il nome interno «{key}» deve essere fatto di lettere, numeri e _.")
    return _register(key, label, description, scope, tuple(params), cross)


def load_user_strategies(folder: Any) -> dict[str, Any]:
    """Import every ``*.py`` in ``folder`` (files starting with ``_`` are skipped) and report.

    Calling it again re-reads the files, so an edited strategy is picked up without
    restarting. One broken file never stops the others: its error is returned in ``errors``.
    """
    import importlib.util
    from pathlib import Path

    folder = Path(folder)
    for key in [k for k, v in STRATEGIES.items() if v.source]:
        del STRATEGIES[key]
    loaded: list[str] = []
    errors: list[dict] = []
    if not folder.is_dir():
        return {"folder": str(folder), "loaded": loaded, "errors": errors}
    for path in sorted(folder.glob("*.py")):
        if path.name.startswith("_"):
            continue
        before = set(STRATEGIES)
        _LOADING.append(path.name)
        try:
            spec = importlib.util.spec_from_file_location(f"ta_user_strategy_{path.stem}", path)
            if spec is None or spec.loader is None:
                raise ImportError("file non importabile")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            added = sorted(set(STRATEGIES) - before)
            if not added:
                raise ValueError("il file non registra nessuna strategia (manca @strategy(...))")
            loaded.extend(added)
        except Exception as exc:                 # a broken file must not stop the dashboard
            for key in set(STRATEGIES) - before:
                del STRATEGIES[key]
            errors.append({"file": path.name, "error": f"{type(exc).__name__}: {exc}"})
        finally:
            _LOADING.pop()
    return {"folder": str(folder), "loaded": loaded, "errors": errors}


# --------------------------------------------------------------------------- target helpers


def _emit(weights: pd.DataFrame, *, keep_all: bool = False) -> pd.DataFrame:
    """The first row plus every row that differs from the previous one (all rows if ``keep_all``)."""
    w = weights.to_numpy(dtype=float)
    keep = np.ones(len(w), dtype=bool)
    if len(w) > 1 and not keep_all:
        keep[1:] = (np.abs(np.diff(w, axis=0)) > _TOL).any(axis=1)
    out = weights.loc[keep].copy()
    out.index.name = None
    return out.clip(lower=0.0, upper=1.0)


def _sleeves(prices: pd.DataFrame, signal: Callable[..., pd.Series], **kwargs) -> pd.DataFrame:
    """Single-asset rule on every asset: each gets a sleeve of 1/n times its own exposure."""
    n = prices.shape[1]
    cols = {c: signal(prices[c], **kwargs) for c in prices.columns}
    exposure = pd.DataFrame(cols, index=prices.index).fillna(0.0)
    return _emit(exposure / n)


def _period_ends(index: pd.DatetimeIndex, freq: str) -> np.ndarray:
    """Row positions of the last trading day of each month, quarter or year (final row excluded)."""
    if len(index) < 2:
        return np.array([], dtype=int)
    year, month = index.year.to_numpy(), index.month.to_numpy()
    if freq == "monthly":
        key = year * 100 + month
    elif freq == "quarterly":
        key = year * 10 + (month - 1) // 3
    elif freq == "yearly":
        key = year
    else:
        raise ValueError(f"Frequenza di ribilanciamento sconosciuta: {freq}.")
    positions = np.flatnonzero(key[:-1] != key[1:])
    return positions[positions > 0]


def _decisions(prices: pd.DataFrame, positions: np.ndarray,
               choose: Callable[[int], np.ndarray | None], *, keep_all: bool) -> pd.DataFrame:
    """First row in cash, then the weights ``choose`` returns at each decision row."""
    m = prices.shape[1]
    rows = [(prices.index[0], np.zeros(m))]
    for i in positions:
        vec = choose(int(i))
        if vec is not None:
            rows.append((prices.index[int(i)], vec))
    frame = pd.DataFrame(np.vstack([r[1] for r in rows]), index=pd.DatetimeIndex([r[0] for r in rows]),
                         columns=prices.columns)
    return _emit(frame, keep_all=keep_all)


decisions = _decisions            # public names for strategy files
period_ends = _period_ends


# --------------------------------------------------------------------------- single-asset rules


@_register(
    "buy_hold", "Compra e tieni",
    "Compra all'inizio con tutto il capitale e non vende mai. Con più titoli li compra in parti "
    "uguali. È il punto di riferimento con cui confrontare ogni altra regola.",
    "single", (),
)
def _build_buy_hold(prices: pd.DataFrame) -> pd.DataFrame:
    n = prices.shape[1]
    return pd.DataFrame(np.full((1, n), 1.0 / n), index=prices.index[:1], columns=prices.columns)


def _signal_sma_trend(close: pd.Series, n: int) -> pd.Series:
    return (close > ind.sma(close, n)).astype(float)


@_register(
    "sma_trend", "Trend con media mobile",
    "Resta investito finché il prezzo di chiusura è sopra la sua media mobile semplice degli ultimi "
    "n giorni; quando scende sotto la media vende e aspetta in liquidità.",
    "single",
    (Param("n", "Giorni della media", 200, 2, 400, 1),),
)
def _build_sma_trend(prices: pd.DataFrame, n: int) -> pd.DataFrame:
    return _sleeves(prices, _signal_sma_trend, n=n)


def _signal_sma_cross(close: pd.Series, fast: int, slow: int) -> pd.Series:
    return (ind.sma(close, fast) > ind.sma(close, slow)).astype(float)


def _check_sma_cross(p: dict, prices: pd.DataFrame) -> None:
    if p["fast"] >= p["slow"]:
        raise ValueError("Nell'incrocio di medie la media veloce (fast) deve essere più corta di "
                         f"quella lenta (slow): ricevuti fast={p['fast']} e slow={p['slow']}.")


@_register(
    "sma_cross", "Incrocio di medie mobili",
    "Resta investito mentre la media mobile veloce è sopra quella lenta, cioè quando il trend "
    "recente è più forte di quello di fondo; altrimenti sta in liquidità.",
    "single",
    (Param("fast", "Giorni media veloce", 50, 2, 200, 1),
     Param("slow", "Giorni media lenta", 200, 3, 400, 1)),
    _check_sma_cross,
)
def _build_sma_cross(prices: pd.DataFrame, fast: int, slow: int) -> pd.DataFrame:
    return _sleeves(prices, _signal_sma_cross, fast=fast, slow=slow)


def _hold_state(enter: np.ndarray, leave: np.ndarray) -> np.ndarray:
    """1 from an entry signal until an exit signal, 0 otherwise (exit wins on the same day)."""
    out = np.zeros(len(enter))
    on = False
    for i in range(len(enter)):
        if on and leave[i]:
            on = False
        elif not on and enter[i]:
            on = True
        out[i] = 1.0 if on else 0.0
    return out


def _signal_rsi(close: pd.Series, n: int, buy_below: float, sell_above: float) -> pd.Series:
    r = ind.rsi(close, n).to_numpy()
    with np.errstate(invalid="ignore"):
        state = _hold_state(r < buy_below, r > sell_above)
    return pd.Series(state, index=close.index)


def _check_rsi(p: dict, prices: pd.DataFrame) -> None:
    if p["buy_below"] >= p["sell_above"]:
        raise ValueError("La soglia di acquisto (buy_below) deve essere più bassa di quella di "
                         f"vendita (sell_above): ricevuti {p['buy_below']:g} e {p['sell_above']:g}.")


@_register(
    "rsi_reversion", "Rimbalzo con RSI",
    "Compra quando l'indicatore RSI scende sotto la soglia di acquisto (il prezzo è sceso molto "
    "e in fretta) e vende quando sale sopra la soglia di vendita. Tra le due soglie mantiene la "
    "posizione che ha.",
    "single",
    (Param("n", "Giorni dell'RSI", 14, 2, 100, 1),
     Param("buy_below", "Compra sotto", 30, 5, 50, 1),
     Param("sell_above", "Vendi sopra", 55, 40, 95, 1)),
    _check_rsi,
)
def _build_rsi(prices: pd.DataFrame, n: int, buy_below: float, sell_above: float) -> pd.DataFrame:
    return _sleeves(prices, _signal_rsi, n=n, buy_below=buy_below, sell_above=sell_above)


def _signal_donchian(close: pd.Series, entry: int, exit: int) -> pd.Series:
    upper = ind.rolling_high(close, entry).shift(1)
    lower = ind.rolling_low(close, exit).shift(1)
    with np.errstate(invalid="ignore"):
        state = _hold_state((close > upper).to_numpy(), (close < lower).to_numpy())
    return pd.Series(state, index=close.index)


@_register(
    "donchian", "Rottura di massimi e minimi",
    "Compra quando il prezzo chiude sopra il massimo degli ultimi giorni di ingresso e vende quando "
    "chiude sotto il minimo degli ultimi giorni di uscita: segue i movimenti forti e li lascia "
    "andare finché non si invertono.",
    "single",
    (Param("entry", "Giorni per l'ingresso", 55, 2, 300, 1),
     Param("exit", "Giorni per l'uscita", 20, 2, 200, 1)),
)
def _build_donchian(prices: pd.DataFrame, entry: int, exit: int) -> pd.DataFrame:
    return _sleeves(prices, _signal_donchian, entry=entry, exit=exit)


def _signal_bollinger_bounce(close: pd.Series, bb_period: int, bb_width: float,
                             trend_period: int, exit_period: int, max_hold: int) -> pd.Series:
    """Buy when the close drops below the lower Bollinger band while the trend is up.

    Exit when the close returns above the mid-band (SMA of *exit_period*), or after
    *max_hold* bars.  The trend filter requires the close to be above the SMA of
    *trend_period* days.  This is rule C from the strategy research document.
    """
    bb = ind.bollinger(close, bb_period, bb_width)
    trend_up = close > ind.sma(close, trend_period)
    enter = ((close < bb["lower"]) & trend_up).to_numpy()
    mid = ind.sma(close, exit_period).to_numpy()
    c = close.to_numpy()
    out = np.zeros(len(enter))
    on = False
    bars = 0
    for i in range(len(enter)):
        if on:
            bars += 1
            if (np.isfinite(mid[i]) and c[i] > mid[i]) or bars >= max_hold:
                on = False
            else:
                out[i] = 1.0
        elif enter[i]:
            on = True
            bars = 0
            out[i] = 1.0
    return pd.Series(out, index=close.index)


def _check_bollinger_bounce(p: dict, prices: pd.DataFrame) -> None:
    if p["exit_period"] > p["trend_period"]:
        raise ValueError("Il periodo della media di uscita (exit_period) deve essere minore o uguale "
                         f"al periodo del trend: ricevuti exit_period={p['exit_period']} e "
                         f"trend_period={p['trend_period']}.")


@_register(
    "bollinger_bounce", "Rimbalzo di Bollinger nel trend",
    "Compra quando il prezzo scende sotto la banda di Bollinger inferiore, purché il trend sia "
    "positivo (prezzo sopra la media lunga). Vende quando il prezzo torna sopra la media di uscita "
    "o dopo un numero massimo di giorni. È la regola che nella ricerca ha mostrato i risultati "
    "più stabili sugli ETF UCITS europei: 69% di trade vincenti, +0,33% oltre il mercato, "
    "positiva in entrambi i periodi 2012-2020 e 2021-2026.",
    "single",
    (Param("bb_period", "Giorni delle bande di Bollinger", 20, 5, 100, 1),
     Param("bb_width", "Ampiezza delle bande (deviazioni standard)", 2.0, 1.0, 4.0, 0.1),
     Param("trend_period", "Giorni della media di trend", 200, 50, 400, 1),
     Param("exit_period", "Giorni della media di uscita", 20, 5, 200, 1),
     Param("max_hold", "Giorni massimi in posizione", 15, 3, 60, 1)),
    _check_bollinger_bounce,
)
def _build_bollinger_bounce(prices: pd.DataFrame, bb_period: int, bb_width: float,
                            trend_period: int, exit_period: int, max_hold: int) -> pd.DataFrame:
    return _sleeves(prices, _signal_bollinger_bounce, bb_period=bb_period, bb_width=bb_width,
                    trend_period=trend_period, exit_period=exit_period, max_hold=max_hold)


def _signal_vol_target(close: pd.Series, target: float, window: int, band: float) -> pd.Series:
    vol = ind.realized_volatility(close, n=window).to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        wanted = np.minimum(1.0, target / vol)
    out = np.zeros(len(wanted))
    last, have = 0.0, False
    for i, x in enumerate(wanted):
        if np.isfinite(x) and (not have or abs(x - last) >= band):
            last, have = float(x), True
        out[i] = last
    return pd.Series(out, index=close.index)


@_register(
    "vol_target", "Rischio costante (volatilità obiettivo)",
    "Investe una quota che dipende dalla volatilità recente: quando il mercato è agitato riduce "
    "l'esposizione, quando è calmo la porta fino al 100%. Cambia la quota solo quando si discosta "
    "dall'ultima di almeno la soglia, per non pagare costi ogni giorno.",
    "single",
    (Param("target", "Volatilità obiettivo annua", 0.10, 0.02, 0.60, 0.01),
     Param("window", "Giorni per misurare la volatilità", 21, 2, 252, 1),
     Param("band", "Soglia per cambiare la quota", 0.10, 0.01, 0.50, 0.01)),
)
def _build_vol_target(prices: pd.DataFrame, target: float, window: int, band: float) -> pd.DataFrame:
    return _sleeves(prices, _signal_vol_target, target=target, window=window, band=band)


# --------------------------------------------------------------------------- multi-asset rules


@_register(
    "fixed_mix", "Mix fisso in parti uguali",
    "Divide il capitale in parti uguali tra i titoli e, a ogni scadenza scelta, riporta i pesi a "
    "quelli iniziali vendendo ciò che è salito e comprando ciò che è rimasto indietro.",
    "multi",
    (Param("rebalance", "Ribilanciamento", "yearly", choices=("none", *_REBALANCE)),),
)
def _build_fixed_mix(prices: pd.DataFrame, rebalance: str) -> pd.DataFrame:
    n = prices.shape[1]
    equal = np.full(n, 1.0 / n)
    rows = [prices.index[0]]
    if rebalance != "none":
        rows += list(prices.index[_period_ends(prices.index, rebalance)])
    return pd.DataFrame(np.tile(equal, (len(rows), 1)), index=pd.DatetimeIndex(rows),
                        columns=prices.columns)


def _check_momentum(p: dict, prices: pd.DataFrame) -> None:
    if p["skip"] >= p["lookback"]:
        raise ValueError("I giorni da saltare (skip) devono essere meno dei giorni di osservazione "
                         f"(lookback): ricevuti skip={p['skip']} e lookback={p['lookback']}.")
    if p["top_n"] > prices.shape[1]:
        raise ValueError(f"top_n ({p['top_n']}) è maggiore del numero di titoli "
                         f"({prices.shape[1]}): non si possono scegliere più titoli di quelli che ci sono.")


@_register(
    "momentum_rotation", "Rotazione sui più forti",
    "A ogni scadenza classifica i titoli in base al rendimento degli ultimi giorni di osservazione "
    "(saltando gli ultimissimi) e tiene in parti uguali i primi della classifica. Scommette che "
    "chi è salito di più continui ancora per un po': in passato a volte è successo, a volte no.",
    "multi",
    (Param("top_n", "Quanti titoli tenere", 2, 1, 50, 1),
     Param("lookback", "Giorni di osservazione", 126, 2, 504, 1),
     Param("skip", "Ultimi giorni da saltare", 5, 0, 60, 1),
     Param("rebalance", "Riclassifica ogni", "monthly", choices=_REBALANCE)),
    _check_momentum,
)
def _build_momentum(prices: pd.DataFrame, top_n: int, lookback: int, skip: int,
                    rebalance: str) -> pd.DataFrame:
    score = pd.DataFrame({c: ind.momentum(prices[c], lookback, skip) for c in prices.columns})
    values = score.to_numpy(dtype=float)
    m = prices.shape[1]

    def choose(i: int) -> np.ndarray | None:
        row = values[i]
        if np.isnan(row).any():
            return None
        order = np.argsort(-row, kind="stable")[:top_n]
        w = np.zeros(m)
        w[order] = 1.0 / top_n
        return w

    return _decisions(prices, _period_ends(prices.index, rebalance), choose, keep_all=False)


def _check_dual(p: dict, prices: pd.DataFrame) -> None:
    safe = p["safe_asset"]
    if safe and safe not in prices.columns:
        raise ValueError(f"Il titolo rifugio «{safe}» non è tra i prezzi forniti "
                         f"({', '.join(map(str, prices.columns))}).")
    if safe and prices.shape[1] < 2:
        raise ValueError("Serve almeno un titolo oltre al rifugio per scegliere il più forte.")


@_register(
    "dual_momentum", "Momentum doppio",
    "A ogni scadenza prende il titolo con il rendimento migliore negli ultimi giorni di osservazione, "
    "ma solo se quel rendimento è positivo; altrimenti passa al titolo rifugio (per esempio "
    "un'obbligazione) o, se non ne indichi uno, resta in liquidità.",
    "multi",
    (Param("lookback", "Giorni di osservazione", 252, 2, 504, 1),
     Param("rebalance", "Riclassifica ogni", "monthly", choices=_REBALANCE),
     Param("safe_asset", "Titolo rifugio (vuoto = liquidità)", "")),
    _check_dual,
)
def _build_dual_momentum(prices: pd.DataFrame, lookback: int, rebalance: str,
                         safe_asset: str) -> pd.DataFrame:
    cols = list(prices.columns)
    m = len(cols)
    risky = [j for j, c in enumerate(cols) if c != safe_asset]
    safe_j = cols.index(safe_asset) if safe_asset else None
    ret = np.column_stack([ind.roc(prices[c], lookback).to_numpy() for c in cols])

    def choose(i: int) -> np.ndarray | None:
        row = ret[i, risky]
        if np.isnan(row).any():
            return None
        w = np.zeros(m)
        best = int(np.argmax(row))
        if row[best] > 0:
            w[risky[best]] = 1.0
        elif safe_j is not None:
            w[safe_j] = 1.0
        return w

    return _decisions(prices, _period_ends(prices.index, rebalance), choose, keep_all=False)


@_register(
    "inverse_vol", "Pesi inversi alla volatilità",
    "Divide il capitale dando più peso ai titoli meno volatili e meno a quelli più instabili "
    "(il peso è proporzionale a 1 diviso la volatilità recente). A ogni scadenza ricalcola i pesi.",
    "multi",
    (Param("window", "Giorni per misurare la volatilità", 126, 2, 504, 1),
     Param("rebalance", "Ribilancia ogni", "quarterly", choices=_REBALANCE)),
)
def _build_inverse_vol(prices: pd.DataFrame, window: int, rebalance: str) -> pd.DataFrame:
    vol = prices.pct_change(fill_method=None).rolling(window).std().to_numpy()

    def choose(i: int) -> np.ndarray | None:
        row = vol[i]
        if np.isnan(row).any():
            return None
        inv = 1.0 / np.maximum(row, 1e-6)
        return inv / inv.sum()

    return _decisions(prices, _period_ends(prices.index, rebalance), choose, keep_all=True)


def _check_min_var(p: dict, prices: pd.DataFrame) -> None:
    if p["max_weight"] * prices.shape[1] < 1.0 - 1e-9:
        raise ValueError(f"Con {prices.shape[1]} titoli il peso massimo (max_weight) non può essere "
                         f"sotto {1.0 / prices.shape[1]:.2f}: i pesi non arriverebbero al 100%.")


@_register(
    "min_variance_roll", "Minima varianza a finestra mobile",
    "A ogni scadenza cerca la combinazione di titoli che avrebbe oscillato di meno negli ultimi "
    "giorni di osservazione (stimando le correlazioni con un metodo prudente) e la compra. Non "
    "guarda i rendimenti attesi, solo il rischio passato.",
    "multi",
    (Param("lookback", "Giorni di osservazione", 252, 10, 756, 1),
     Param("rebalance", "Ribilancia ogni", "quarterly", choices=_REBALANCE),
     Param("max_weight", "Peso massimo per titolo", 1.0, 0.1, 1.0, 0.05)),
    _check_min_var,
)
def _build_min_variance(prices: pd.DataFrame, lookback: int, rebalance: str,
                        max_weight: float) -> pd.DataFrame:
    from tradingagents.quant.optimize import covariance, min_variance

    rets = prices.pct_change(fill_method=None)
    cols = list(prices.columns)

    def choose(i: int) -> np.ndarray | None:
        if i < lookback:
            return None
        cov = covariance(rets.iloc[i - lookback + 1: i + 1], method="ledoit_wolf")
        w = min_variance(cov, max_weight=max_weight)
        return w.reindex(cols).fillna(0.0).to_numpy(dtype=float)

    return _decisions(prices, _period_ends(prices.index, rebalance), choose, keep_all=True)


# --------------------------------------------------------------------------- public helpers


def describe() -> list[dict]:
    """The registry as JSON-safe data for the dashboard."""
    return [
        to_jsonable({
            "key": s.key,
            "label": s.label,
            "description": s.description,
            "scope": s.scope,
            "source": s.source,
            "params": [
                {"name": p.name, "label": p.label, "default": p.default, "min": p.min,
                 "max": p.max, "step": p.step, "choices": list(p.choices)}
                for p in s.params
            ],
        })
        for s in STRATEGIES.values()
    ]


def resolve_params(key: str, params: Mapping | None = None) -> dict:
    """The parameters of strategy ``key`` with defaults filled in and every value checked."""
    return _resolve(_get(key), params)


def build_targets(key: str, prices: pd.DataFrame, **params) -> pd.DataFrame:
    """Targets for ``engine.simulate`` of strategy ``key`` (defaults for missing parameters)."""
    return _get(key).build(prices, **params)


def _window_targets(targets: pd.DataFrame, window: pd.DataFrame) -> pd.DataFrame:
    """Targets restricted to a price window, carrying in the position held at its first date."""
    start, end = window.index[0], window.index[-1]
    before = targets.loc[targets.index <= start]
    inside = targets.loc[(targets.index > start) & (targets.index <= end)]
    if len(before):
        carry = before.iloc[[-1]].copy()
        carry.index = pd.DatetimeIndex([start])
        return pd.concat([carry, inside]) if len(inside) else carry
    return inside


# --------------------------------------------------------------------------- formatting


def _finite(x: Any) -> bool:
    return isinstance(x, (int, float, np.integer, np.floating)) and math.isfinite(float(x))


def _num(x: Any, digits: int = 2) -> str:
    return f"{float(x):.{digits}f}".replace(".", ",") if _finite(x) else "n.d."


def _pct(x: Any, digits: int = 1, *, sign: bool = False) -> str:
    if not _finite(x):
        return "n.d."
    text = f"{float(x) * 100:{'+' if sign else ''}.{digits}f}%"
    return text.replace(".", ",")


def _money(x: Any) -> str:
    if not _finite(x):
        return "n.d."
    return f"{float(x):,.2f}".replace(",", "§").replace(".", ",").replace("§", ".")


def _metric_text(metric: str, x: Any) -> str:
    """A sweep metric as the reader expects it: returns and drawdowns in percent, ratios as numbers."""
    if metric in ("cagr", "total_return"):
        return _pct(x, sign=True)
    if metric == "max_drawdown":
        return _pct(x)
    return _num(x)


def _params_text(params: Mapping) -> str:
    return ", ".join(f"{k}={v:g}" if isinstance(v, float) else f"{k}={v}"
                     for k, v in params.items()) or "nessun parametro"


# --------------------------------------------------------------------------- backtest


@dataclass
class StrategyReport:
    """A strategy run next to its baselines; every figure is after costs."""

    key: str
    params: dict
    result: SimResult
    metrics: dict
    baseline_metrics: dict
    benchmark_metrics: dict | None
    exposure: float
    signals: pd.DataFrame
    notes: list[str]
    baseline: SimResult | None = None
    benchmark: SimResult | None = None
    beat_baseline: bool | None = None

    def to_dict(self, *, max_points: int = 1500) -> dict:
        """JSON-safe payload for the dashboard (curves are thinned to ``max_points``)."""
        res = self.result
        thin = lambda s: downsample(s, max_points)  # noqa: E731
        trades = res.trades
        shown = trades.tail(_MAX_TRADES_IN_PAYLOAD)
        out = {
            "key": self.key,
            "label": STRATEGIES[self.key].label if self.key in STRATEGIES else self.key,
            "params": self.params,
            "metrics": self.metrics,
            "baseline_metrics": self.baseline_metrics,
            "benchmark_metrics": self.benchmark_metrics,
            "exposure": self.exposure,
            "beat_baseline": self.beat_baseline,
            "notes": list(self.notes),
            "equity": thin(res.equity),
            "twr": thin(res.twr),
            "drawdown": thin(qm.drawdown_series(res.twr)),
            "weights": thin(res.weights),
            "baseline_twr": thin(self.baseline.twr) if self.baseline is not None else None,
            "baseline_drawdown": (thin(qm.drawdown_series(self.baseline.twr))
                                  if self.baseline is not None else None),
            "benchmark_twr": thin(self.benchmark.twr) if self.benchmark is not None else None,
            "signals": self.signals,
            "trades": shown,
            "trades_total": int(len(trades)),
            "trades_truncated": bool(len(trades) > len(shown)),
        }
        return to_jsonable(out)


def _equal_weight_hold(prices: pd.DataFrame, **sim_kwargs) -> SimResult:
    n = prices.shape[1]
    targets = pd.DataFrame(np.full((1, n), 1.0 / n), index=prices.index[:1], columns=prices.columns)
    return simulate(prices, targets, lag=1, **sim_kwargs)


def _benchmark_sim(benchmark: pd.Series, prices: pd.DataFrame, kinds: Mapping | None,
                   **sim_kwargs) -> SimResult | None:
    b = benchmark.dropna()
    b = b[~b.index.duplicated(keep="last")].sort_index()
    b = b[b > 0]
    b = b.reindex(prices.index, method="ffill").dropna()
    if len(b) < 3:
        return None
    name = str(benchmark.name) if benchmark.name is not None else "benchmark"
    frame = b.to_frame(name)
    targets = pd.DataFrame([[1.0]], index=frame.index[:1], columns=[name])
    return simulate(frame, targets, lag=1, kinds={name: (kinds or {}).get(name, "etf")}, **sim_kwargs)


def _notes(key: str, m: dict, bm: dict, exposure: float, beat: bool | None,
           initial: float) -> list[str]:
    notes = [
        "Ogni decisione usa solo i prezzi fino alla chiusura di un giorno e viene eseguita alla "
        "chiusura del giorno dopo.",
    ]
    trades = int(m.get("trades", 0))
    fees = float(m.get("fees", 0.0))
    share = fees / initial if initial > 0 else float("nan")
    notes.append(f"Ordini eseguiti: {trades}. Costi di negoziazione totali (commissioni e spread "
                 f"compresi): {_money(fees)} (in percentuale del capitale iniziale: {_pct(share)}).")
    if trades == 0:
        notes.append("In questo periodo la regola non ha mai comprato nulla: lo storico è troppo "
                     "corto per il periodo di avvio oppure il segnale non si è mai attivato.")
    ret, ret_b = m.get("total_return"), bm.get("total_return")
    if key == "buy_hold":
        notes.append("Questa è la regola di riferimento: comprare e tenere. Le altre strategie si "
                     "giudicano rispetto a lei, dopo i costi.")
    elif beat is None and _finite(ret) and _finite(ret_b):
        notes.append(f"Dopo i costi il risultato coincide con quello del comprare e tenere "
                     f"({_pct(ret, sign=True)}).")
    elif beat is False:
        notes.append(
            f"Dopo i costi la strategia non ha battuto il semplice comprare e tenere degli stessi "
            f"titoli: rendimento totale {_pct(ret, sign=True)} contro {_pct(ret_b, sign=True)} "
            f"(annuo {_pct(m.get('cagr'), sign=True)} contro {_pct(bm.get('cagr'), sign=True)}).")
    elif beat is True:
        notes.append(
            f"Dopo i costi la strategia ha battuto il comprare e tenere: rendimento totale "
            f"{_pct(ret, sign=True)} contro {_pct(ret_b, sign=True)}. È un risultato sul passato: "
            f"non garantisce nulla sul futuro.")
    dd, dd_b = m.get("max_drawdown"), bm.get("max_drawdown")
    if _finite(dd) and _finite(dd_b) and key != "buy_hold":
        notes.append(f"Il calo massimo dal picco è stato {_pct(dd)} per la strategia contro "
                     f"{_pct(dd_b)} per il comprare e tenere.")
    if exposure < 0.95:
        notes.append(f"In media ha tenuto investito il {_pct(exposure, 0)} del capitale; il resto "
                     f"è rimasto in liquidità, che in questa simulazione non rende interessi: con "
                     f"un conto che li paga il risultato sarebbe un po' migliore.")
    years = m.get("years")
    if _finite(years) and years < 3:
        notes.append(f"Lo storico copre solo {_num(years, 1)} anni: troppo poco per fidarsi del "
                     f"confronto.")
    if key != "buy_hold":
        notes.append("Se hai scelto i parametri guardando questo stesso storico, il risultato è "
                     "più bello di quanto sarebbe stato davvero: per una verifica onesta usa la "
                     "ricerca dei parametri con il periodo di prova fuori campione.")
    return notes


def _report(key: str, params: dict, prices: pd.DataFrame, targets: pd.DataFrame, *,
            costs: TradingCosts | None, kinds: Mapping | None, initial: float,
            benchmark: pd.Series | None, rf: float, tax_rate: float,
            baseline: SimResult | None = None) -> StrategyReport:
    costs = TradingCosts() if costs is None else costs
    sim = {"initial": initial, "costs": costs, "tax_rate": tax_rate}
    res = simulate(prices, targets, kinds=kinds, lag=1, **sim)
    base = baseline if baseline is not None else _equal_weight_hold(prices, kinds=kinds, **sim)
    bench = _benchmark_sim(benchmark, prices, kinds, **sim) if benchmark is not None else None
    bench_twr = bench.twr if bench is not None else None
    m = res.metrics(bench_twr, rf)
    bm = base.metrics(bench_twr, rf)
    ret, ret_b = m.get("total_return"), bm.get("total_return")
    tie = _finite(ret) and _finite(ret_b) and abs(ret - ret_b) < 1e-9
    beat = bool(ret > ret_b) if _finite(ret) and _finite(ret_b) and not tie else None
    exposure = float(res.weights.sum(axis=1).mean())
    executed = (prices.index.searchsorted(targets.index, side="left") + 1) < len(prices)
    signals = targets.loc[executed]
    notes = _notes(key, m, bm, exposure, beat, initial)
    if benchmark is not None and bench is None:
        notes.append("Il benchmark indicato non copre abbastanza date del periodo: non è stato usato.")
    return StrategyReport(
        key=key, params=params, result=res, metrics=m, baseline_metrics=bm,
        benchmark_metrics=bench.metrics(rf=rf) if bench is not None else None,
        exposure=exposure, signals=signals, notes=notes, baseline=base, benchmark=bench,
        beat_baseline=beat)


def backtest(key: str, prices: pd.DataFrame, *, params: Mapping | None = None,
             costs: TradingCosts | None = None, kinds: Mapping[str, str] | None = None,
             initial: float = 10_000.0, benchmark: pd.Series | None = None, rf: float = 0.0,
             tax_rate: float = 0.0) -> StrategyReport:
    """Run strategy ``key`` through the engine (fees on, one-row execution lag) next to its baseline.

    The baseline buys the same assets in equal weights at the first date and holds, with the
    same costs and the same lag; ``benchmark`` is an optional price series bought and held.
    """
    spec = _get(key)
    prices = _validate_prices(prices)
    resolved = _resolve(spec, params)
    targets = spec.build(prices, **resolved)
    return _report(key, resolved, prices, targets, costs=costs, kinds=kinds, initial=initial,
                   benchmark=benchmark, rf=rf, tax_rate=tax_rate)


# --------------------------------------------------------------------------- sweep


def _light_metrics(res: SimResult, rf: float = 0.0) -> dict:
    """The few figures a sweep ranks and shows, from the time-weighted curve."""
    twr = res.twr
    returns = qm.simple_returns(twr)
    return {
        "total_return": qm.total_return(twr),
        "cagr": qm.cagr(twr),
        "volatility": qm.ann_volatility(returns),
        "sharpe": qm.sharpe(returns, rf),
        "sortino": qm.sortino(returns, rf),
        "max_drawdown": qm.max_drawdown(twr),
        "calmar": qm.calmar(twr),
        "final_value": float(res.equity.iloc[-1]),
        "trades": int(len(res.trades)),
        "fees": float(res.fees),
    }


def _spearman(a: Sequence[float], b: Sequence[float]) -> float:
    x, y = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    ok = np.isfinite(x) & np.isfinite(y)
    if ok.sum() < 3:
        return float("nan")
    rx = pd.Series(x[ok]).rank().to_numpy()
    ry = pd.Series(y[ok]).rank().to_numpy()
    if rx.std() == 0 or ry.std() == 0:
        return float("nan")
    return float(np.corrcoef(rx, ry)[0, 1])


def _ranks(values: Sequence[float]) -> list[int]:
    s = pd.Series(np.asarray(values, dtype=float))
    return [int(r) for r in s.rank(ascending=False, method="min", na_option="bottom")]


def _verdict(n: int, metric: str, best: dict | None, rho: float, beat_test: bool | None,
             test_ret: float, base_ret: float) -> str:
    label = _METRIC_LABELS[metric]
    if best is None:
        return ("Nessuna combinazione ha dato un risultato misurabile nel periodo di addestramento "
                "(storico troppo corto o strategia mai investita): non c'è niente da confrontare.")
    params = _params_text(best["params"])
    parts: list[str] = []
    if n == 1:
        parts.append(f"È stata provata una sola combinazione ({params}), quindi non c'è stata alcuna "
                     f"scelta tra alternative: il periodo di prova misura la regola così com'è.")
    else:
        rank = best["rank_test"]
        share = rank / n
        if rank == 1:
            outcome = "è rimasta la prima anche fuori campione"
        elif share <= 0.25:
            outcome = "ha mantenuto buona parte del suo vantaggio"
        elif share <= 0.5:
            outcome = "ha mantenuto il suo vantaggio solo in parte"
        else:
            outcome = "non ha mantenuto il suo vantaggio: è finita nella metà peggiore"
        parts.append(
            f"La combinazione migliore nel periodo di addestramento ({params}, {label} "
            f"{_metric_text(metric, best['train'][metric])}) nel periodo di prova si è piazzata "
            f"{rank}ª su {n} ({label} {_metric_text(metric, best['test'][metric])}): {outcome}.")
        if not math.isfinite(rho):
            parts.append("La correlazione tra le due classifiche non è calcolabile.")
        elif rho >= 0.5:
            parts.append(f"La correlazione tra le classifiche è {_num(rho)}: l'ordine ha retto "
                         f"abbastanza bene fuori campione.")
        elif rho >= 0.2:
            parts.append(f"La correlazione tra le classifiche è {_num(rho)}: debole, la scelta fatta "
                         f"sul passato ha poco potere di prevedere il periodo di prova.")
        else:
            parts.append(f"La correlazione tra le classifiche è {_num(rho)}: praticamente nulla "
                         f"(o negativa), cioè la scelta sul passato non ha aiutato fuori campione.")
    if beat_test is True:
        parts.append(f"Nel periodo di prova ha battuto il comprare e tenere dopo i costi "
                     f"({_pct(test_ret, sign=True)} contro {_pct(base_ret, sign=True)}).")
    elif beat_test is False:
        parts.append(f"Nel periodo di prova non ha battuto il comprare e tenere dopo i costi "
                     f"({_pct(test_ret, sign=True)} contro {_pct(base_ret, sign=True)}).")
    parts.append(f"Ricorda: la migliore tra {n} prove è gonfiata verso l'alto dalla sola scelta, "
                 f"perché con molti tentativi qualcuno va bene per fortuna; più combinazioni provi, "
                 f"più succede. Un risultato fuori campione è una stima del passato, non una "
                 f"previsione.")
    return " ".join(parts)


def sweep(key: str, prices: pd.DataFrame, grid: Mapping[str, Sequence], *, split: float = 0.7,
          metric: str = "sharpe", costs: TradingCosts | None = None,
          kinds: Mapping[str, str] | None = None, max_runs: int = 200,
          progress: Callable[[int, int], None] | None = None) -> dict:
    """Backtest every parameter combination on the first ``split`` of the window and on the rest.

    Training runs see only the training prices. Test runs use targets built on the full history
    (so indicators are warmed up) and cut at the split date, starting from the position held there.
    """
    spec = _get(key)
    prices = _validate_prices(prices)
    if metric not in _SWEEP_METRICS:
        raise ValueError(f"Metrica sconosciuta: {metric}. Ammesse: {', '.join(_SWEEP_METRICS)}.")
    if not 0.1 <= split <= 0.9:
        raise ValueError("La quota di addestramento (split) deve essere tra 0,1 e 0,9.")
    if isinstance(max_runs, bool) or int(max_runs) < 1:
        raise ValueError("Il numero massimo di prove (max_runs) deve essere almeno 1.")
    cut = int(round(len(prices) * split))
    if cut < _MIN_ROWS or len(prices) - cut < _MIN_ROWS:
        raise ValueError(f"Storico troppo corto per dividerlo in addestramento e prova: servono "
                         f"almeno {_MIN_ROWS} giorni per parte.")
    train_px, test_px = prices.iloc[:cut], prices.iloc[cut:]

    known = {p.name: p for p in spec.params}
    unknown = sorted(str(k) for k in grid if k not in known)
    if unknown:
        raise ValueError(f"Parametro sconosciuto per «{spec.label}»: {', '.join(unknown)} "
                         f"(validi: {', '.join(known) or 'nessuno'}).")
    names = list(grid)
    axes = []
    for name in names:
        values = list(grid[name])
        if not values:
            raise ValueError(f"La griglia del parametro {name} è vuota.")
        axes.append([_check_value(spec.label, known[name], v) for v in values])

    combos: list[dict] = []
    skipped = 0
    for values in itertools.product(*axes):
        resolved = _resolve(spec, dict(zip(names, values, strict=True)))
        try:
            _cross_check(key, resolved, prices)
        except ValueError:
            skipped += 1
            continue
        combos.append(resolved)
    if not combos:
        raise ValueError("Nessuna combinazione della griglia è valida (per esempio la media veloce "
                         "è sempre più lunga di quella lenta).")
    total_valid = len(combos)
    if total_valid > int(max_runs):
        pick = np.unique(np.round(np.linspace(0, total_valid - 1, int(max_runs))).astype(int))
        combos = [combos[i] for i in pick]

    costs = TradingCosts() if costs is None else costs
    sim = {"initial": 10_000.0, "costs": costs, "kinds": kinds, "lag": 1}
    base_train = _light_metrics(_equal_weight_hold(train_px, **{k: v for k, v in sim.items() if k != "lag"}))
    base_test = _light_metrics(_equal_weight_hold(test_px, **{k: v for k, v in sim.items() if k != "lag"}))

    rows: list[dict] = []
    for done, resolved in enumerate(combos, start=1):
        train_t = spec.build(train_px, **resolved)
        full_t = spec.build(prices, **resolved)
        test_t = _window_targets(full_t, test_px)
        train_m = _light_metrics(simulate(train_px, train_t, **sim))
        test_m = _light_metrics(simulate(test_px, test_t, **sim))
        rows.append({"params": resolved, "train": train_m, "test": test_m})
        if progress is not None:
            progress(done, len(combos))

    train_vals = [r["train"][metric] for r in rows]
    test_vals = [r["test"][metric] for r in rows]
    for r, rt, rs in zip(rows, _ranks(train_vals), _ranks(test_vals), strict=True):
        r["rank_train"], r["rank_test"] = rt, rs
    rho = _spearman(train_vals, test_vals)

    finite_train = [i for i, v in enumerate(train_vals) if _finite(v)]
    best_row = None
    if finite_train:
        best_i = max(finite_train, key=lambda i: train_vals[i])
        r = rows[best_i]
        t_ret, b_ret = r["test"]["total_return"], base_test["total_return"]
        beat = bool(t_ret > b_ret) if _finite(t_ret) and _finite(b_ret) else None
        best_row = {"params": r["params"], "train": r["train"], "test": r["test"],
                    "rank_train": r["rank_train"], "rank_test": r["rank_test"],
                    "beat_baseline_test": beat}
    verdict = _verdict(
        len(rows), metric, best_row, rho,
        best_row["beat_baseline_test"] if best_row else None,
        best_row["test"]["total_return"] if best_row else float("nan"),
        base_test["total_return"])
    return to_jsonable({
        "key": key,
        "metric": metric,
        "split": split,
        "windows": {
            "train_start": train_px.index[0], "train_end": train_px.index[-1],
            "test_start": test_px.index[0], "test_end": test_px.index[-1],
        },
        "rows": rows,
        "best_train": best_row,
        "rank_correlation": rho,
        "baseline": {"train": base_train, "test": base_test},
        "n_trials": len(rows),
        "n_combinations": total_valid,
        "skipped_invalid": skipped,
        "truncated": total_valid > len(rows),
        "verdict": verdict,
    })
