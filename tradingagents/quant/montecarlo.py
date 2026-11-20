"""Monte Carlo projections of a savings plan: estimates with their assumptions, never forecasts.

Paths are made of simple period returns. The bootstrap resamples the history
in blocks (so volatility clusters and short-term autocorrelation survive),
``project`` turns the paths into money with monthly contributions and a
yearly fee, and the result always lists the assumptions it rests on.
Text meant for the reader is in Italian.
"""

from __future__ import annotations

import math
from collections.abc import Mapping

import numpy as np
import pandas as pd

from tradingagents.quant.util import periods_per_year, to_jsonable

_MIN_OBSERVATIONS = 30
_HIGH_MEAN = 0.15
_SHORT_SAMPLE_YEARS = 3.0
_FAN_LEVELS = (5, 25, 50, 75, 95)
_METHODS = ("bootstrap", "gbm")


def _pct(x: float, digits: int = 1) -> str:
    if x is None or not math.isfinite(x):
        return "n/d"
    return f"{x * 100:.{digits}f}".replace(".", ",") + "%"


def _clean_array(returns: pd.Series | pd.DataFrame) -> np.ndarray:
    if isinstance(returns, pd.DataFrame):
        arr = returns.astype(float).to_numpy()
        return arr[np.isfinite(arr).all(axis=1)]
    arr = pd.Series(returns).astype(float).to_numpy()
    return arr[np.isfinite(arr)]


def _check_count(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or value < 1:
        raise ValueError(f"{name} deve essere un numero intero maggiore di zero "
                         f"(ricevuto {value!r}).")
    return int(value)


def _block_indices(n: int, horizon: int, n_paths: int, block: int, seed: int) -> np.ndarray:
    """Row positions of a circular block bootstrap, shape ``(n_paths, horizon)``."""
    horizon = _check_count(horizon, "L'orizzonte")
    n_paths = _check_count(n_paths, "Il numero di percorsi")
    block = min(_check_count(block, "La lunghezza del blocco"), n)
    rng = np.random.default_rng(seed)
    n_blocks = -(-horizon // block)
    starts = rng.integers(0, n, size=(n_paths, n_blocks))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]) % n
    return idx.reshape(n_paths, n_blocks * block)[:, :horizon]


def bootstrap_paths(returns: pd.Series | pd.DataFrame, horizon: int, *, n_paths: int = 2000,
                    block: int = 21, seed: int = 0) -> np.ndarray:
    """Circular block bootstrap of historical returns.

    Each path is a chain of blocks of ``block`` consecutive returns starting at
    random positions (wrapping around the end of the sample). Shape
    ``(n_paths, horizon)`` for a Series, ``(n_paths, horizon, n_assets)`` for a
    DataFrame, where the same rows are drawn for every column so that the
    correlation between assets is kept. Rows with missing values are dropped.
    """
    arr = _clean_array(returns)
    if len(arr) == 0:
        raise ValueError("Non ci sono rendimenti da ricampionare.")
    return arr[_block_indices(len(arr), horizon, n_paths, block, seed)]


def gbm_paths(mu: float, sigma: float, horizon: int, *, n_paths: int = 2000, ppy: float = 252,
              seed: int = 0) -> np.ndarray:
    """Simple period returns of a geometric Brownian motion, shape ``(n_paths, horizon)``.

    ``mu`` is the expected annual return (the expected growth factor of a
    period is ``exp(mu / ppy)``) and ``sigma`` the annual volatility.
    """
    horizon = _check_count(horizon, "L'orizzonte")
    n_paths = _check_count(n_paths, "Il numero di percorsi")
    if not (sigma >= 0 and ppy > 0):
        raise ValueError("La volatilità non può essere negativa e i periodi annui devono essere "
                         "positivi.")
    dt = 1.0 / ppy
    z = np.random.default_rng(seed).standard_normal((n_paths, horizon))
    return np.exp((mu - 0.5 * sigma**2) * dt + sigma * math.sqrt(dt) * z) - 1.0


def _month_grid(ppy: float, horizon: int) -> tuple[np.ndarray, np.ndarray]:
    """Month starts and month ends on the grid of simulated periods.

    A month is ``ppy / 12`` periods long, counted from the first simulated
    period, so ``years`` years always hold exactly ``12 * years`` month starts
    whatever the calendar. Returns the number of month starts that fall inside
    each period and the (unique) positions of the periods that close a month,
    the last period included.
    """
    eps = 1e-9
    t = np.arange(horizon + 1, dtype=float)
    starts_before = np.ceil(t * 12.0 / ppy - eps)
    per_period = np.diff(starts_before)
    n_months = int(starts_before[-1])
    ends = np.ceil(np.arange(1, n_months + 1) * ppy / 12.0 - eps).astype(int) - 1
    ends = np.unique(np.clip(np.append(ends, horizon - 1), 0, horizon - 1))
    return per_period, ends


def _assumptions(*, method: str, block: int, hist: pd.Series, ppy: float, mean_used: float,
                 annual_mean: float | None, annual_fee: float, initial: float,
                 monthly_contribution: float, years: float, n_paths: int,
                 extra: list[str]) -> list[str]:
    first, last = hist.index[0], hist.index[-1]
    sample_years = (last - first).days / 365.25
    hist_mean = float(hist.mean()) * ppy
    hist_vol = float(hist.std(ddof=1)) * math.sqrt(ppy)
    out = list(extra)
    if method == "bootstrap":
        out.append(
            f"Metodo: {n_paths} percorsi simulati ricampionando a blocchi di {block} periodi "
            f"consecutivi i rendimenti storici, così da mantenere periodi calmi e agitati; "
            f"i rendimenti futuri sono pescati a caso da quelli passati.")
    else:
        out.append(
            f"Metodo: {n_paths} percorsi simulati con un moto browniano geometrico, cioè "
            f"rendimenti casuali con distribuzione normale e volatilità costante: sottostima "
            f"i crolli improvvisi.")
    out.append(
        f"Periodo campione: dal {first.strftime('%d/%m/%Y')} al {last.strftime('%d/%m/%Y')} "
        f"({len(hist)} osservazioni, circa {str(round(sample_years, 1)).replace('.', ',')} anni).")
    if annual_mean is None:
        out.append(f"Rendimento medio annuo usato: {_pct(mean_used)}, la media storica del "
                   f"campione (volatilità annua del campione {_pct(hist_vol)}).")
    else:
        out.append(f"Rendimento medio annuo usato: {_pct(mean_used)}, scelto da te al posto della "
                   f"media storica del campione ({_pct(hist_mean)}); la volatilità è quella del "
                   f"campione ({_pct(hist_vol)}).")
    typical = math.exp(mean_used - annual_fee - 0.5 * hist_vol**2) - 1.0
    move = (f"cresce di circa {_pct(typical)}" if typical >= 0
            else f"perde circa {_pct(-typical)}")
    out.append(f"Quella media è aritmetica: con questa volatilità un percorso tipico (la mediana) "
               f"{move} all'anno al netto dei costi, meno della media, perché una perdita pesa "
               f"più di un guadagno della stessa misura.")
    plan =f"Si parte da {initial:,.0f}".replace(",", ".")
    if monthly_contribution:
        plan += f" e si versano {monthly_contribution:,.0f} all'inizio di ogni mese".replace(
            ",", ".")
    plan += f", per {str(round(years, 1)).replace('.', ',')} anni."
    out.append(plan)
    out.append(f"Costi annui del prodotto: {_pct(annual_fee, 2)}, sottratti in parti uguali a "
               f"ogni periodo. Non sono considerati tasse, costi di compravendita e inflazione.")
    out.append("Il futuro può essere diverso dal campione: questa è una stima costruita su ipotesi, "
               "non una previsione. Crisi più gravi di quelle già viste sono possibili.")
    return out


def _project(hist: pd.Series, *, years: float,
             initial: float, monthly_contribution: float, n_paths: int, method: str,
             block: int, seed: int, annual_mean: float | None, annual_fee: float,
             target: float | None, extra_assumptions: list[str]) -> dict:
    """Shared engine: ``hist`` is the return series that sets the mean, volatility and dates."""
    if method not in _METHODS:
        raise ValueError(f"Metodo sconosciuto: {method!r}. Metodi disponibili: "
                         f"{', '.join(_METHODS)}.")
    if initial < 0 or monthly_contribution < 0:
        raise ValueError("Il capitale iniziale e il versamento mensile non possono essere "
                         "negativi.")
    if not years > 0:
        raise ValueError("Gli anni di proiezione devono essere maggiori di zero.")
    r = pd.Series(hist).astype(float)
    r = r[np.isfinite(r.to_numpy())]
    if len(r) < _MIN_OBSERVATIONS:
        raise ValueError(f"Servono almeno {_MIN_OBSERVATIONS} rendimenti storici per proiettare "
                         f"il futuro (ne ho {len(r)}).")
    ppy = periods_per_year(r.index)
    if not math.isfinite(ppy):
        raise ValueError("Non riesco a capire la frequenza dei dati storici.")
    horizon = max(int(round(years * ppy)), 1)
    hist_mean_period = float(r.mean())
    hist_mean = hist_mean_period * ppy
    sigma = float(r.std(ddof=1)) * math.sqrt(ppy)
    mean_used = hist_mean if annual_mean is None else float(annual_mean)

    if method == "gbm":
        raw = gbm_paths(mean_used, sigma, horizon, n_paths=n_paths, ppy=ppy, seed=seed)
    else:
        arr = r.to_numpy()
        raw = arr[_block_indices(len(arr), horizon, n_paths, block, seed)]
        if annual_mean is not None:
            raw = raw + (mean_used / ppy - hist_mean_period)
    paths = np.maximum(raw - annual_fee / ppy, -1.0)

    starts_in_period, sample_at = _month_grid(ppy, horizon)
    contribution = starts_in_period * float(monthly_contribution)

    growth = np.ascontiguousarray((1.0 + paths).T)
    value = np.full(paths.shape[0], float(initial))
    unit = np.ones(paths.shape[0])
    peak = np.ones(paths.shape[0])
    worst = np.zeros(paths.shape[0])
    sampled = np.empty((len(sample_at), paths.shape[0]))
    nxt = 0
    for t in range(horizon):
        g = growth[t]
        value = (value + contribution[t]) * g
        unit = unit * g
        np.maximum(peak, unit, out=peak)
        np.minimum(worst, unit / peak - 1.0, out=worst)
        if nxt < len(sample_at) and t == sample_at[nxt]:
            sampled[nxt] = value
            nxt += 1

    paid_in = float(initial) + np.cumsum(contribution)
    levels = np.percentile(sampled, _FAN_LEVELS, axis=1)
    origin = r.index[-1]
    elapsed_days = np.round((sample_at + 1) * 365.25 / ppy).astype(int)
    fan = {"dates": [origin, *(origin + pd.to_timedelta(elapsed_days, unit="D"))]}
    for level, row in zip(_FAN_LEVELS, levels, strict=True):
        fan[f"p{level}"] = [float(initial), *row.tolist()]
    invested = [float(initial), *paid_in[sample_at].tolist()]

    final = sampled[-1]
    invested_total = float(paid_in[-1])
    terminal_pct = np.percentile(final, _FAN_LEVELS)
    out: dict = {
        "label": "Stima basata su ipotesi, non una previsione",
        "method": method, "years": float(years), "periods": horizon,
        "periods_per_year": float(ppy), "n_paths": int(n_paths), "seed": int(seed),
        "initial": float(initial), "monthly_contribution": float(monthly_contribution),
        "annual_fee": float(annual_fee),
        "annual_mean_used": mean_used, "historical_mean": hist_mean,
        "historical_volatility": sigma,
        "fan": fan, "invested": invested, "invested_total": invested_total,
        "terminal": {"mean": float(final.mean()),
                     "percentiles": {f"p{lv}": float(v)
                                     for lv, v in zip(_FAN_LEVELS, terminal_pct, strict=True)}},
        "prob_loss": float(np.mean(final < invested_total - 1e-9 * max(1.0, invested_total))),
        "max_drawdown": {"median": float(np.median(worst)),
                         "p95": float(np.percentile(worst, 5)),
                         "mean": float(worst.mean()),
                         "note": "Calo massimo dal picco, sul valore senza versamenti; p95 = "
                                 "solo il 5% dei percorsi ha avuto un calo peggiore."},
    }
    if target is not None:
        out["prob_target"] = float(np.mean(final >= float(target)))

    warnings: list[str] = []
    sample_years = (r.index[-1] - r.index[0]).days / 365.25
    if mean_used > _HIGH_MEAN:
        source_text = ("storico del campione" if annual_mean is None else "ipotizzato")
        warnings.append(
            f"Il rendimento medio annuo {source_text} è {_pct(mean_used)}: è un valore molto "
            f"alto, difficile da ripetere per anni. Prova anche uno scenario prudente "
            f"(per esempio 5-6% all'anno) prima di fidarti di questi numeri.")
    if sample_years < _SHORT_SAMPLE_YEARS:
        warnings.append("Il campione storico copre meno di tre anni: la stima è molto incerta.")
    out["warnings"] = warnings
    out["assumptions"] = _assumptions(
        method=method, block=block, hist=r, ppy=ppy, mean_used=mean_used,
        annual_mean=annual_mean, annual_fee=annual_fee, initial=initial,
        monthly_contribution=monthly_contribution, years=years, n_paths=n_paths,
        extra=extra_assumptions)
    return to_jsonable(out)


def project(returns: pd.Series, *, years: float = 10, initial: float = 10_000.0,
            monthly_contribution: float = 0.0, n_paths: int = 2000, method: str = "bootstrap",
            block: int = 21, seed: int = 0, annual_mean: float | None = None,
            annual_fee: float = 0.0, target: float | None = None) -> dict:
    """Simulate a savings plan over ``years`` and describe the spread of outcomes.

    The contribution is paid at the start of each calendar month of the
    simulation (the first one on day one), the fee is taken pro rata every
    period, and the fan chart is sampled at month ends. With ``annual_mean``
    the sampled returns are shifted so that their arithmetic annualised mean
    equals it; without it the historical mean is kept and flagged when it
    exceeds 15% a year. Drawdowns are measured per path on a unit-value index,
    so contributions cannot hide them. ``prob_loss`` is the share of paths that
    end below the money paid in; ``prob_target`` appears only with ``target``.
    """
    return _project(returns, years=years, initial=initial,
                    monthly_contribution=monthly_contribution, n_paths=n_paths, method=method,
                    block=block, seed=seed, annual_mean=annual_mean, annual_fee=annual_fee,
                    target=target, extra_assumptions=[])


def project_portfolio(returns: pd.DataFrame, weights: Mapping[str, float], **kwargs) -> dict:
    """Like ``project`` for a mix of assets with fixed weights rebalanced every period.

    The history is bootstrapped jointly (same rows for every asset, so the
    correlations are kept) and each period's portfolio return is the weighted
    sum. Weights above a total of 1 are scaled down to 1; what is missing stays
    in cash at zero return. Accepts the keyword arguments of ``project``.
    """
    missing = [t for t in weights if t not in returns.columns]
    if missing:
        raise ValueError(f"Mancano i rendimenti di: {', '.join(missing)}.")
    cols = [t for t, w in weights.items() if w]
    if not cols or any(not math.isfinite(float(weights[t])) or weights[t] < 0 for t in cols):
        raise ValueError("I pesi devono essere positivi e almeno uno diverso da zero.")
    w = np.array([float(weights[t]) for t in cols])
    if w.sum() > 1.0 + 1e-9:
        w = w / w.sum()
    data = returns[cols].astype(float)
    data = data[np.isfinite(data.to_numpy()).all(axis=1)]
    port = pd.Series(data.to_numpy() @ w, index=data.index)
    mix = ", ".join(f"{t} {_pct(x, 0)}" for t, x in zip(cols, w, strict=True))
    extra = [f"Composizione: {mix}"
             + (f", il resto ({_pct(1.0 - w.sum(), 0)}) in liquidità senza rendimento"
                if w.sum() < 1.0 - 1e-9 else "")
             + ". I pesi restano fissi: si assume di ribilanciare a ogni periodo, senza costi."]
    params = {"years": 10, "initial": 10_000.0, "monthly_contribution": 0.0, "n_paths": 2000,
              "method": "bootstrap", "block": 21, "seed": 0, "annual_mean": None,
              "annual_fee": 0.0, "target": None}
    unknown = set(kwargs) - set(params)
    if unknown:
        raise TypeError(f"Argomenti non riconosciuti: {', '.join(sorted(unknown))}.")
    params.update(kwargs)
    return _project(port, extra_assumptions=extra, **params)
