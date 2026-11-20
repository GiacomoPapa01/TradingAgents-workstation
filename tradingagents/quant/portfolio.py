"""Portfolio simulation and description: fixed mixes, contributions, risk split, exposures, stress.

Every simulation runs through :func:`tradingagents.quant.engine.simulate`, so
fees, taxes and cash flows follow one set of rules. Weights are fractions of
the portfolio; what is missing to 1 stays in cash. Nothing here predicts a
price: the numbers describe what a rule would have done on past data.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from tradingagents.quant import metrics as qm
from tradingagents.quant.costs import TradingCosts
from tradingagents.quant.engine import SimResult, simulate
from tradingagents.quant.util import downsample, to_jsonable

if TYPE_CHECKING:
    from tradingagents.market.store import MarketStore

REBALANCE = ("none", "monthly", "quarterly", "yearly", "threshold")
CALENDAR = ("monthly", "quarterly", "yearly")

REBALANCE_LABELS = {
    "none": "mai (compra e tieni)",
    "monthly": "ogni mese",
    "quarterly": "ogni trimestre",
    "yearly": "ogni anno",
    "threshold": "quando un peso si allontana troppo dal suo obiettivo",
}

# Peak-to-trough windows of the main market falls (S&P 500 closes); start and end inclusive.
CRISES: dict[str, tuple[str, str, str]] = {
    "dotcom_2000": ("2000: bolla dot-com", "2000-03-24", "2002-10-09"),
    "crisi_2008": ("2008: crisi finanziaria", "2007-10-09", "2009-03-09"),
    "debito_2011": ("2011: crisi del debito europeo", "2011-04-29", "2011-10-03"),
    "q4_2018": ("2018: ultimo trimestre", "2018-09-20", "2018-12-24"),
    "covid_2020": ("2020: Covid", "2020-02-19", "2020-03-23"),
    "inflazione_2022": ("2022: inflazione e tassi", "2022-01-03", "2022-10-12"),
}

_WEIGHT_EPS = 1e-12


# --------------------------------------------------------------------------- small helpers


def _pct(x: float, digits: int = 1) -> str:
    if x is None or not math.isfinite(x):
        return "n/d"
    return f"{x * 100:.{digits}f}%".replace(".", ",")


def _num(x: float, digits: int = 1) -> str:
    return f"{x:.{digits}f}".replace(".", ",")


def _normalise_weights(weights: Mapping[str, float], columns: Sequence | None = None) -> pd.Series:
    """Positive weights as a Series; scaled down to sum 1 when they exceed it."""
    if isinstance(weights, pd.Series):
        weights = weights.to_dict()
    if not isinstance(weights, Mapping) or not weights:
        raise ValueError("Pesi mancanti: indica almeno un titolo con il suo peso.")
    out: dict[str, float] = {}
    for key, value in weights.items():
        try:
            w = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Il peso di {key} non è un numero.") from exc
        if not math.isfinite(w):
            raise ValueError(f"Il peso di {key} non è un numero valido.")
        if w < 0:
            raise ValueError(f"Il peso di {key} è negativo: le vendite allo scoperto non sono "
                             "previste.")
        if w > 0:
            out[key] = out.get(key, 0.0) + w
    if not out:
        raise ValueError("Tutti i pesi sono zero: indica almeno un titolo con un peso positivo.")
    if columns is not None:
        cols = set(columns)
        missing = [str(k) for k in out if k not in cols]
        if missing:
            raise ValueError(f"Mancano i prezzi di: {', '.join(missing)}.")
    s = pd.Series(out, dtype=float)
    total = float(s.sum())
    if total > 1.0 + 1e-9:
        s = s / total
    return s


def _common_window(prices: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Prices from the first to the last date every column has a value, gaps inside filled forward.

    The window ends where the shortest series ends: a price that stopped
    updating is never carried forward as if it had stayed flat.
    """
    if not isinstance(prices, pd.DataFrame) or prices.empty or prices.shape[1] == 0:
        raise ValueError("Prezzi mancanti: serve almeno una riga e una colonna.")
    if not isinstance(prices.index, pd.DatetimeIndex):
        raise ValueError("L'indice dei prezzi deve essere composto da date.")
    px = prices.sort_index().astype(float)
    px = px[~px.index.duplicated(keep="last")]
    firsts: dict[str, pd.Timestamp] = {}
    lasts: dict[str, pd.Timestamp] = {}
    for col in px.columns:
        first = px[col].first_valid_index()
        if first is None:
            raise ValueError(f"Nessun prezzo disponibile per {col}.")
        firsts[col] = first
        lasts[col] = px[col].last_valid_index()
    limiting = max(firsts, key=lambda c: firsts[c])
    start = firsts[limiting]
    ending = min(lasts, key=lambda c: lasts[c])
    end = lasts[ending]
    if end < start:
        raise ValueError(f"Le storie di {limiting} e {ending} non si sovrappongono.")
    px = px.loc[start:end].ffill().dropna(how="any")
    if len(px) < 3:
        raise ValueError("Storia comune troppo corta: servono almeno tre giorni con tutti i prezzi.")
    years = (px.index[-1] - px.index[0]).days / 365.25
    window = {
        "start": px.index[0].date().isoformat(),
        "end": px.index[-1].date().isoformat(),
        "years": float(years),
        "rows": int(len(px)),
        "limiting_asset": str(limiting),
        "first_dates": {str(c): firsts[c].date().isoformat() for c in px.columns},
        "ending_asset": str(ending) if end < max(lasts.values()) else None,
    }
    return px, window


def _monthly_contributions(index: pd.DatetimeIndex, amount: float) -> pd.Series | None:
    """``amount`` on the first trading day of every month after the first one."""
    if not amount:
        return None
    if not math.isfinite(amount):
        raise ValueError("Il versamento mensile non è un numero valido.")
    if amount < 0:
        raise ValueError("Il versamento mensile non può essere negativo: i prelievi periodici non "
                         "sono simulati (le posizioni non vengono vendute per pagarli).")
    key = np.asarray(index.year * 12 + index.month)
    first = np.r_[False, key[1:] != key[:-1]]
    dates = index[first]
    if not len(dates):
        return None
    return pd.Series(float(amount), index=dates, dtype=float)


# --------------------------------------------------------------------------- calendar


def cost_kinds(store: MarketStore, tickers: Sequence[str], *, offline: bool = False) -> dict[str, str]:
    """The fee class of each ticker: ``etf`` for ETFs and funds, ``crypto``, otherwise ``stock``."""
    out: dict[str, str] = {}
    for t in tickers:
        try:
            kind = store.kind(t, offline=offline)
        except Exception:  # noqa: BLE001 - an unknown kind falls back to the stock schedule
            kind = "stock"
        out[t] = "etf" if kind in ("etf", "fund") else "crypto" if kind == "crypto" else "stock"
    return out


def rebalance_dates(index: pd.DatetimeIndex, freq: str) -> pd.DatetimeIndex:
    """The last trading day of each month, quarter or year in ``index``.

    The period that runs to the end of the data is left out: its last row is
    only the last day available, not a period end.
    """
    idx = pd.DatetimeIndex(index)
    if freq in ("none", "threshold"):
        return idx[:0]
    if freq == "monthly":
        key = idx.year * 12 + idx.month
    elif freq == "quarterly":
        key = idx.year * 4 + (idx.month - 1) // 3
    elif freq == "yearly":
        key = idx.year
    else:
        raise ValueError(f"Frequenza di ribilanciamento sconosciuta: {freq!r} "
                         f"(ammesse: {', '.join(REBALANCE)}).")
    key = np.asarray(key)
    if len(key) < 2:
        return idx[:0]
    last = np.r_[key[1:] != key[:-1], False]
    return idx[last]


def mix_targets(prices: pd.DataFrame, weights: Mapping[str, float], *, rebalance: str = "yearly",
                contribution_dates: Sequence | None = None) -> pd.DataFrame:
    """Target rows for ``engine.simulate``: the first day, each calendar rebalance, each contribution.

    Every row holds the full target mix, so on a contribution date the whole
    portfolio is brought back to target (that is how a table of weights
    invests new cash). ``threshold`` gives only the first row: the drift rule
    needs the path and lives in :func:`simulate_mix`.
    """
    if rebalance not in REBALANCE:
        raise ValueError(f"Ribilanciamento sconosciuto: {rebalance!r} "
                         f"(ammessi: {', '.join(REBALANCE)}).")
    if not isinstance(prices, pd.DataFrame) or prices.empty:
        raise ValueError("Prezzi mancanti: serve almeno una riga e una colonna.")
    w = _normalise_weights(weights, prices.columns)
    idx = pd.DatetimeIndex(prices.index)
    dates = [idx[0]]
    if rebalance in CALENDAR:
        dates.extend(rebalance_dates(idx, rebalance))
    if contribution_dates is not None:
        when = pd.DatetimeIndex(pd.to_datetime(list(contribution_dates)))
        pos = idx.searchsorted(when, side="left")
        dates.extend(idx[p] for p in pos if p < len(idx))
    rows = pd.DatetimeIndex(sorted(set(dates)))
    data = np.tile(w.to_numpy(), (len(rows), 1))
    return pd.DataFrame(data, index=rows, columns=list(w.index), dtype=float)


def _mix_rule(assets: list, target: np.ndarray, *, rebalance: str, threshold: float,
              index: pd.DatetimeIndex, contributions: pd.Series | None) -> Callable:
    """A target callable for ``engine.simulate`` with ``lag=0``.

    First day and calendar dates: back to target. Contribution days: the cash
    above the target cash share is spread over the assets at target weights,
    nothing is sold. Threshold: the drift is measured on the close after that
    day's trades and acted on at the next close (one day of delay, as a
    decision that depends on prices must have).
    """
    calendar = set(rebalance_dates(index, rebalance)) if rebalance in CALENDAR else set()
    contrib = set(contributions.index) if contributions is not None else set()
    t_sum = float(target.sum())
    target_cash = 1.0 - t_sum
    shares = target / t_sum
    state = {"first": True, "drifted": False}

    def rule(date, w_now: pd.Series, _hist: pd.DataFrame):
        now = w_now.to_numpy(dtype=float)
        row = None
        if state["first"]:
            state["first"] = False
            row = target.copy()
        elif date in calendar or (rebalance == "threshold" and state["drifted"]):
            row = target.copy()
        elif date in contrib:
            spare = (1.0 - float(now.sum())) - target_cash
            if spare > 1e-9:
                row = now + spare * shares
        if rebalance == "threshold":
            after = row if row is not None else now
            state["drifted"] = bool(np.max(np.abs(after - target)) > threshold + 1e-12)
        if row is None:
            return None
        return pd.Series(row, index=assets, dtype=float)

    return rule


# --------------------------------------------------------------------------- report


@dataclass
class PortfolioReport:
    """A simulated mix with its metrics, the like-for-like benchmark and the split by asset."""

    weights: dict[str, float]
    rebalance: str
    result: SimResult
    metrics: dict
    benchmark_metrics: dict | None
    by_asset: pd.DataFrame
    annual: pd.DataFrame
    window: dict
    notes: list[str]
    benchmark_result: SimResult | None = None
    benchmark_name: str | None = None
    extra: dict = field(default_factory=dict)

    def to_dict(self, *, max_points: int = 1500) -> dict:
        """JSON-safe payload; long series are thinned to ``max_points`` for charts."""
        res = self.result
        dd = qm.drawdown_series(res.twr)
        out: dict[str, Any] = {
            "weights": self.weights,
            "rebalance": self.rebalance,
            "rebalance_label": REBALANCE_LABELS.get(self.rebalance, self.rebalance),
            "metrics": self.metrics,
            "benchmark_metrics": self.benchmark_metrics,
            "benchmark": self.benchmark_name,
            "by_asset": [
                {"ticker": str(t), **{k: row[k] for k in self.by_asset.columns}}
                for t, row in self.by_asset.iterrows()
            ],
            "annual": [
                {"year": int(y), "portfolio": row.get("portfolio"), "benchmark": row.get("benchmark")}
                for y, row in self.annual.iterrows()
            ],
            "window": self.window,
            "notes": list(self.notes),
            "equity": downsample(res.twr, max_points),
            "value": downsample(pd.DataFrame({"equity": res.equity, "invested": res.invested}),
                                max_points),
            "drawdown": downsample(dd, max_points),
            "weights_history": downsample(res.weights, max_points),
            "trades": {
                "count": int(len(res.trades)),
                "fees": float(res.fees),
                "taxes": float(res.taxes),
                "last": [
                    {k: r[k] for k in res.trades.columns}
                    for _, r in res.trades.tail(200).iterrows()
                ],
            },
        }
        if self.benchmark_result is not None:
            b = self.benchmark_result
            out["benchmark_equity"] = downsample(b.twr, max_points)
            out["benchmark_value"] = downsample(b.equity, max_points)
            out["benchmark_drawdown"] = downsample(qm.drawdown_series(b.twr), max_points)
        out.update(self.extra)
        return to_jsonable(out)


def _run_benchmark(bench: pd.Series, name: str, *, initial: float, contributions: pd.Series | None,
                   costs: TradingCosts | None, tax_rate: float, deposit_fee_pct: float,
                   cash_rate: float, min_trade: float) -> SimResult:
    px = bench.to_frame(name)
    dates = [px.index[0]]
    if contributions is not None:
        dates.extend(contributions.index)
    targets = pd.DataFrame({name: 1.0}, index=pd.DatetimeIndex(sorted(set(dates))))
    return simulate(px, targets, initial=initial, costs=costs, kinds={name: "etf"}, lag=0,
                    contributions=contributions, deposit_fee_pct=deposit_fee_pct,
                    cash_rate=cash_rate, tax_rate=tax_rate, min_trade=min_trade)


def _by_asset(px: pd.DataFrame, w: pd.Series, res: SimResult, denom: float) -> pd.DataFrame:
    units_prev = res.units.shift(1).fillna(0.0)
    pnl = (units_prev * px.diff().fillna(0.0)).sum(axis=0)
    rows = {}
    for col in px.columns:
        s = px[col]
        rows[col] = {
            "weight_target": float(w.get(col, 0.0)),
            "weight_final": float(res.weights[col].iloc[-1]),
            "return": float(s.iloc[-1] / s.iloc[0] - 1.0),
            "contribution": float(pnl[col] / denom) if denom > 0 else float("nan"),
            "volatility": qm.ann_volatility(qm.simple_returns(s)),
            "max_drawdown": qm.max_drawdown(s),
        }
    return pd.DataFrame.from_dict(rows, orient="index")


def simulate_mix(prices: pd.DataFrame, weights: Mapping[str, float], *, rebalance: str = "yearly",
                 threshold: float = 0.05, initial: float = 10_000.0, monthly_contribution: float = 0.0,
                 costs: TradingCosts | None = None, kinds: Mapping[str, str] | None = None,
                 tax_rate: float = 0.0, deposit_fee_pct: float = 0.0, cash_rate: float = 0.0,
                 benchmark: pd.Series | None = None, rf: float = 0.0,
                 min_trade: float = 0.0) -> PortfolioReport:
    """Simulate a fixed mix with its rebalancing rule, contributions, fees and an optional benchmark.

    ``prices`` are total-return closes (``adj_close``), one column per asset.
    The benchmark is bought and held with the same capital, contributions and
    fee schedule (as an ETF), so the comparison is like for like.
    """
    if rebalance not in REBALANCE:
        raise ValueError(f"Ribilanciamento sconosciuto: {rebalance!r} "
                         f"(ammessi: {', '.join(REBALANCE)}).")
    if rebalance == "threshold" and not 0.0 < float(threshold) < 1.0:
        raise ValueError("La soglia di ribilanciamento deve essere tra 0 e 1 (per esempio 0.05 = 5 "
                         "punti percentuali).")
    if not isinstance(prices, pd.DataFrame) or prices.empty:
        raise ValueError("Prezzi mancanti: serve almeno una riga e una colonna.")
    w = _normalise_weights(weights, prices.columns)
    px, window = _common_window(prices[list(w.index)])
    notes: list[str] = []

    bench = None
    bench_name = None
    if benchmark is not None:
        if not isinstance(benchmark, pd.Series):
            raise ValueError("Il benchmark deve essere una serie di prezzi indicizzata per data.")
        bench_name = str(benchmark.name) if benchmark.name is not None else "benchmark"
        b = benchmark.astype(float).sort_index()
        b = b[~b.index.duplicated(keep="last")]
        b = b.reindex(b.index.union(px.index)).ffill(limit=5).reindex(px.index)
        if b.isna().all():
            raise ValueError("Il benchmark non ha prezzi nel periodo del portafoglio.")
        first = b.first_valid_index()
        if first > px.index[0]:
            notes.append(f"La simulazione parte dal {first.date().isoformat()} perché il benchmark "
                         f"{bench_name} ha prezzi solo da quella data.")
            px = px.loc[first:]
            b = b.loc[first:]
            window = {**window, "start": first.date().isoformat(),
                      "years": float((px.index[-1] - first).days / 365.25), "rows": int(len(px)),
                      "limiting_asset": bench_name}
        last = b.last_valid_index()
        if last < px.index[-1]:
            notes.append(f"La simulazione finisce il {last.date().isoformat()} perché il "
                         f"benchmark {bench_name} ha prezzi solo fino a quella data.")
            px, b = px.loc[:last], b.loc[:last]
        if b.isna().any():
            keep = b.notna()
            px, b = px.loc[keep], b.loc[keep]
        if len(px) < 3:
            raise ValueError("Storia comune con il benchmark troppo corta.")
        window = {**window, "end": px.index[-1].date().isoformat(),
                  "years": float((px.index[-1] - px.index[0]).days / 365.25),
                  "rows": int(len(px))}
        bench = b

    contributions = _monthly_contributions(px.index, float(monthly_contribution))
    assets = list(px.columns)
    target = w.reindex(assets).to_numpy(dtype=float)
    if rebalance == "threshold" or contributions is not None:
        targets = _mix_rule(assets, target, rebalance=rebalance, threshold=float(threshold),
                            index=px.index, contributions=contributions)
    else:
        targets = mix_targets(px, w, rebalance=rebalance)
    res = simulate(px, targets, initial=initial, costs=costs, kinds=kinds, lag=0,
                   contributions=contributions, deposit_fee_pct=deposit_fee_pct,
                   cash_rate=cash_rate, tax_rate=tax_rate, min_trade=min_trade)

    bench_res = None
    if bench is not None:
        bench_res = _run_benchmark(bench, bench_name, initial=initial, contributions=contributions,
                                   costs=costs, tax_rate=tax_rate, deposit_fee_pct=deposit_fee_pct,
                                   cash_rate=cash_rate, min_trade=min_trade)
    metrics = res.metrics(benchmark=bench_res.twr if bench_res is not None else None, rf=rf)
    bench_metrics = bench_res.metrics(rf=rf) if bench_res is not None else None

    denom = float(initial) if contributions is None else float(res.invested.iloc[-1])
    by_asset = _by_asset(px, w, res, denom)

    annual = pd.DataFrame({"portfolio": qm.annual_returns(res.twr)})
    if bench_res is not None:
        annual["benchmark"] = qm.annual_returns(bench_res.twr)
    else:
        annual["benchmark"] = np.nan
    annual.index.name = "year"

    notes.extend(_mix_notes(w, rebalance, threshold, costs, contributions, monthly_contribution,
                            tax_rate, window, bench_name))
    return PortfolioReport(
        weights={str(k): float(v) for k, v in w.items()}, rebalance=rebalance, result=res,
        metrics=metrics, benchmark_metrics=bench_metrics, by_asset=by_asset, annual=annual,
        window=window, notes=notes, benchmark_result=bench_res, benchmark_name=bench_name,
    )


def _mix_notes(w: pd.Series, rebalance: str, threshold: float, costs: TradingCosts | None,
               contributions: pd.Series | None, monthly: float, tax_rate: float, window: dict,
               bench_name: str | None) -> list[str]:
    notes = ["Simulazione sul passato: descrive cosa avrebbe fatto questa regola, non è una "
             "previsione dei rendimenti futuri."]
    cash = 1.0 - float(w.sum())
    if cash > 1e-6:
        notes.append(f"Il {_pct(cash)} del capitale resta in liquidità (i pesi sommano a meno di 1).")
    if rebalance == "threshold":
        notes.append(f"Ribilanciamento a soglia: quando un peso si allontana di più di "
                     f"{_num(threshold * 100, 1)} punti percentuali dal suo obiettivo, il "
                     "portafoglio torna "
                     "ai pesi obiettivo alla chiusura del giorno dopo.")
    elif rebalance in CALENDAR:
        notes.append(f"Ribilanciamento {REBALANCE_LABELS[rebalance]}, all'ultimo giorno di borsa "
                     "del periodo.")
    else:
        notes.append("Nessun ribilanciamento: i pesi cambiano liberamente con i prezzi.")
    if costs is None:
        notes.append("Commissioni incluse con il listino eToro predefinito (1 dollaro per ordine "
                     "sulle azioni, 0 sugli ETF, 1% sulle cripto, più lo spread stimato); gli "
                     "importi fissi sono applicati nella valuta del calcolo.")
    elif costs == TradingCosts.none():
        notes.append("Simulazione senza commissioni: i risultati reali sarebbero più bassi.")
    else:
        notes.append("Commissioni incluse con il listino indicato.")
    notes.append("I prezzi rettificati includono i dividendi reinvestiti senza tasse.")
    if tax_rate > 0:
        notes.append(f"Tasse sulle plusvalenze al {_pct(tax_rate, 0)} a ogni vendita in guadagno; le "
                     "minusvalenze non vengono recuperate (semplificazione prudente). È una stima, "
                     "non un calcolo fiscale.")
    if contributions is not None:
        amount = f"{monthly:,.2f}".replace(",", " ").replace(".", ",").replace(" ", ".")
        notes.append(f"Versamento di {amount} il primo giorno di borsa di ogni mese (dal secondo "
                     "mese), investito ai pesi obiettivo senza vendere nulla. Il contributo di ogni "
                     "titolo è il suo guadagno diviso per il totale versato.")
        notes.append("Con i versamenti il rendimento mostrato è quello ponderato nel tempo, che "
                     "non dipende da quando arrivano i soldi; il rendimento ponderato per il "
                     "denaro è indicato a parte.")
    else:
        notes.append("Il contributo di ogni titolo è il suo guadagno sommato giorno per giorno e "
                     "diviso per il capitale iniziale: la somma dei contributi è il rendimento "
                     "totale prima dei costi.")
    first_dates = window.get("first_dates") or {}
    lim = window.get("limiting_asset")
    if lim and len(first_dates) > 1 and lim in first_dates:
        others = [d for k, d in first_dates.items() if k != lim]
        if others and first_dates[lim] > min(others):
            notes.append(f"La finestra comincia il {window['start']} perché {lim} ha la storia "
                         "più corta.")
    if window.get("ending_asset"):
        notes.append(f"La finestra finisce il {window['end']} perché i prezzi di "
                     f"{window['ending_asset']} si fermano a quella data.")
    if bench_name:
        notes.append(f"Il benchmark {bench_name} è comprato e tenuto con lo stesso capitale, gli "
                     "stessi versamenti e lo stesso listino commissioni (come ETF).")
    return notes


def compare_mixes(prices: pd.DataFrame, mixes: Mapping[str, Mapping[str, float]],
                  **kwargs) -> dict[str, PortfolioReport]:
    """Several mixes simulated on the same common window of all their assets."""
    if not mixes:
        raise ValueError("Nessun portafoglio da confrontare.")
    used: list[str] = []
    for mix in mixes.values():
        for t in _normalise_weights(mix, prices.columns).index:
            if t not in used:
                used.append(t)
    px, _ = _common_window(prices[used])
    return {name: simulate_mix(px, mix, **kwargs) for name, mix in mixes.items()}


# --------------------------------------------------------------------------- risk split


def _aligned(weights: pd.Series, cov: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    if not isinstance(cov, pd.DataFrame) or cov.shape[0] != cov.shape[1]:
        raise ValueError("La matrice di covarianza deve essere quadrata.")
    w = pd.Series(weights, dtype=float).reindex(cov.index).fillna(0.0).to_numpy(dtype=float)
    c = cov.loc[cov.index, cov.index].to_numpy(dtype=float)
    return w, c


def risk_contributions(weights: pd.Series, cov: pd.DataFrame) -> pd.Series:
    """Share of the portfolio variance due to each asset; the shares sum to 1."""
    w, c = _aligned(weights, cov)
    marginal = c @ w
    var = float(w @ marginal)
    if not var > 0 or not math.isfinite(var):
        return pd.Series(np.nan, index=cov.index, dtype=float)
    return pd.Series(w * marginal / var, index=cov.index, dtype=float)


def diversification_ratio(weights: pd.Series, cov: pd.DataFrame) -> float:
    """Weighted average volatility over portfolio volatility (1 = no diversification benefit)."""
    w, c = _aligned(weights, cov)
    var = float(w @ c @ w)
    if not var > 0 or not math.isfinite(var):
        return float("nan")
    sd = np.sqrt(np.clip(np.diag(c), 0.0, None))
    return float(w @ sd / math.sqrt(var))


def effective_bets(weights: pd.Series, cov: pd.DataFrame | None = None) -> float:
    """How many equal, independent positions the mix is worth.

    ``1 / sum(w^2)`` on the weights, or on the risk contributions when ``cov`` is given.
    """
    if cov is None:
        w = pd.Series(weights, dtype=float).to_numpy()
        total = float(w.sum())
        if not total > 0:
            return float("nan")
        shares = w / total
    else:
        shares = risk_contributions(weights, cov).to_numpy()
        if not np.isfinite(shares).all():
            return float("nan")
    denom = float(np.sum(shares ** 2))
    return 1.0 / denom if denom > 0 else float("nan")


def correlation_clusters(corr: pd.DataFrame, threshold: float = 0.8) -> list[list[str]]:
    """Groups of assets linked by correlations at or above ``threshold`` (two or more members).

    Single linkage: two assets fall in the same group when a chain of pairs
    above the threshold joins them. Largest groups first.
    """
    if not isinstance(corr, pd.DataFrame) or corr.shape[0] != corr.shape[1]:
        raise ValueError("La matrice di correlazione deve essere quadrata.")
    names = [str(c) for c in corr.index]
    vals = corr.to_numpy(dtype=float)
    parent = list(range(len(names)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            if np.isfinite(vals[i, j]) and vals[i, j] >= threshold:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri
    groups: dict[int, list[str]] = {}
    for i, name in enumerate(names):
        groups.setdefault(find(i), []).append(name)
    out = [g for g in groups.values() if len(g) >= 2]
    out.sort(key=lambda g: (-len(g), names.index(g[0])))
    return out


# --------------------------------------------------------------------------- stress


def stress(prices: pd.DataFrame, weights: Mapping[str, float]) -> pd.DataFrame:
    """Return and maximum drawdown of the monthly-rebalanced mix in each crisis the data covers.

    Only windows fully inside the data are measured; no costs.
    """
    w = _normalise_weights(weights, prices.columns)
    px, _ = _common_window(prices[list(w.index)])
    rows = []
    for key, (label, start, end) in CRISES.items():
        s, e = pd.Timestamp(start), pd.Timestamp(end)
        if px.index[0] > s or px.index[-1] < e:
            continue
        first = px.index[px.index <= s][-1]
        window = px.loc[first:e]
        if len(window) < 3:
            continue
        targets = mix_targets(window, w, rebalance="monthly")
        res = simulate(window, targets, initial=1.0, costs=TradingCosts.none(), lag=0)
        rows.append({
            "key": key, "label": label, "start": start, "end": end,
            "return": float(res.twr.iloc[-1] / res.twr.iloc[0] - 1.0),
            "max_drawdown": qm.max_drawdown(res.twr),
        })
    cols = ["key", "label", "start", "end", "return", "max_drawdown"]
    out = pd.DataFrame(rows, columns=cols)
    return out.set_index("key")


# --------------------------------------------------------------------------- exposures

_SECTOR_LABELS = {
    "technology": "Tecnologia",
    "financial_services": "Servizi finanziari",
    "healthcare": "Salute",
    "consumer_cyclical": "Beni di consumo ciclici",
    "consumer_defensive": "Beni di consumo difensivi",
    "communication_services": "Comunicazioni",
    "industrials": "Industria",
    "basic_materials": "Materie prime",
    "energy": "Energia",
    "utilities": "Servizi di pubblica utilità",
    "realestate": "Immobiliare",
}
# Yahoo spells sectors differently in info ("Financial Services") and fund data ("financial_services").
_SECTOR_ALIASES = {re.sub(r"[^a-z]", "", k): k for k in _SECTOR_LABELS}
_SECTOR_ALIASES.update({"financial": "financial_services", "realestate": "realestate",
                        "consumerdiscretionary": "consumer_cyclical",
                        "consumerstaples": "consumer_defensive", "materials": "basic_materials",
                        "informationtechnology": "technology", "healthcare": "healthcare",
                        "communication": "communication_services"})

_KIND_LABELS = {"stock": "Azioni singole", "etf": "ETF", "fund": "Fondi",
                "crypto": "Cripto-valute", "index": "Indici", "fx": "Valute", "future": "Futures"}

_ASSET_CLASS_LABELS = {"equity": "Azioni", "bond": "Obbligazioni", "cash": "Liquidità",
                       "crypto": "Cripto-valute", "other": "Altro (materie prime, misti, ...)"}
_FUND_CLASSES = {"stockPosition": "equity", "bondPosition": "bond", "cashPosition": "cash",
                 "preferredPosition": "other", "convertiblePosition": "other",
                 "otherPosition": "other"}

_COUNTRY_LABELS = {
    "United States": "Stati Uniti", "Italy": "Italia", "Germany": "Germania", "France": "Francia",
    "Netherlands": "Paesi Bassi", "United Kingdom": "Regno Unito", "Switzerland": "Svizzera",
    "Spain": "Spagna", "Japan": "Giappone", "China": "Cina", "Taiwan": "Taiwan",
    "Canada": "Canada", "Ireland": "Irlanda", "Belgium": "Belgio", "Denmark": "Danimarca",
    "Sweden": "Svezia", "Norway": "Norvegia", "Finland": "Finlandia", "Austria": "Austria",
    "Portugal": "Portogallo", "Luxembourg": "Lussemburgo", "Australia": "Australia",
    "South Korea": "Corea del Sud", "India": "India", "Brazil": "Brasile", "Israel": "Israele",
    "Hong Kong": "Hong Kong", "Singapore": "Singapore", "Mexico": "Messico",
}

UNKNOWN_LABEL = "Non classificato"

_NAME_DROP = {"inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "plc",
              "nv", "sa", "spa", "ag", "se", "the", "holding", "holdings", "group", "adr", "reg",
              "registered", "shs", "ordinary", "shares", "class"}


def _sector_key(text: Any) -> str | None:
    if not isinstance(text, str) or not text.strip():
        return None
    return _SECTOR_ALIASES.get(re.sub(r"[^a-z]", "", text.lower()))


def _company_key(name: str) -> str:
    text = re.sub(r"\bclass\s+[a-z]\b", " ", name.lower())
    text = re.sub(r"[^a-z0-9 ]", "", text.replace(".", "").replace("&", " "))
    words = [w for w in text.split() if w not in _NAME_DROP]
    return " ".join(words)


def _rows(bucket: dict[str, float], labels: Callable[[str], str], unknown: float) -> list[dict]:
    rows = [{"key": k, "label": labels(k), "weight": float(v)}
            for k, v in bucket.items() if v > _WEIGHT_EPS]
    rows.sort(key=lambda r: -r["weight"])
    if unknown > 1e-9:
        rows.append({"key": "unknown", "label": UNKNOWN_LABEL, "weight": float(unknown)})
    return rows


def _quiet(fn: Callable, *args, **kwargs):
    from tradingagents.dataflows.errors import NoMarketDataError
    from tradingagents.market.store import DataNotCached

    try:
        return fn(*args, **kwargs)
    except (DataNotCached, NoMarketDataError, OSError, ValueError):
        return None


def exposures(store: MarketStore, weights: Mapping[str, float], *, offline: bool = False) -> dict:
    """Where the money is: by instrument kind, asset class, currency, country and sector.

    ETFs and funds are looked through with the store's fund data (sector
    weights and asset classes; top holdings merged with direct positions in
    the same company). Whatever cannot be classified is reported as
    ``unknown`` and never guessed.
    """
    w = _normalise_weights(weights)
    by_kind: dict[str, float] = {}
    by_class: dict[str, float] = {}
    by_currency: dict[str, float] = {}
    by_country: dict[str, float] = {}
    by_sector: dict[str, float] = {}
    unknown = dict.fromkeys(("kind", "asset_class", "currency", "country", "sector"), 0.0)
    holdings: dict[str, dict] = {}
    positions: list[dict] = []
    notes: list[str] = []
    looked_through: list[str] = []

    def add(bucket: dict, key: str, value: float) -> None:
        bucket[key] = bucket.get(key, 0.0) + value

    def add_holding(symbol: str, name: str, weight: float, via: str) -> None:
        key = _company_key(name) if name else ""
        match = None
        for k, h in holdings.items():
            if symbol and symbol in h["symbols"]:
                match = k
                break
            if key and h["key"] == key:
                match = k
                break
        if match is None:
            match = symbol or key
            holdings[match] = {"symbol": symbol, "name": name, "key": key, "weight": 0.0,
                               "symbols": set(), "sources": []}
        h = holdings[match]
        h["weight"] += weight
        if symbol:
            h["symbols"].add(symbol)
        if not h["name"] and name:
            h["name"] = name
        h["sources"].append({"via": via, "weight": weight})

    for ticker, weight in w.items():
        t = str(ticker)
        info = _quiet(store.info, t, offline=offline) or {}
        meta = (_quiet(store.meta, t) or {}) if hasattr(store, "meta") else {}
        # The store answers "stock" and "USD" for a symbol it knows nothing about: that is a guess.
        kind = _quiet(store.kind, t, offline=offline) if info or meta.get("kind") else None
        known_currency = bool(info.get("currency") or meta.get("currency"))
        currency = _quiet(store.currency, t, offline=offline) if known_currency else None
        name = (info.get("longName") or info.get("shortName") or "") if info else ""
        pos = {"ticker": t, "weight": float(weight), "kind": kind, "name": name or t,
               "currency": currency, "country": None, "sector": None}
        if kind:
            add(by_kind, kind, weight)
        else:
            unknown["kind"] += weight
        if currency:
            add(by_currency, currency, weight)
        else:
            unknown["currency"] += weight

        if kind in ("etf", "fund"):
            fund = _quiet(store.fund, t, offline=offline) or {}
            sectors = fund.get("sector_weightings") or {}
            classes = fund.get("asset_classes") or {}
            unknown["country"] += weight
            class_known = 0.0
            for raw_key, share in classes.items():
                cls = _FUND_CLASSES.get(raw_key)
                if cls and share and share > 0:
                    add(by_class, cls, weight * share)
                    class_known += share
            unknown["asset_class"] += weight * max(0.0, 1.0 - class_known) if classes else weight
            equity_share = float(classes.get("stockPosition", 0.0) or 0.0) if classes else None
            sector_known = 0.0
            if sectors:
                base = equity_share if equity_share is not None else 1.0
                for raw_key, share in sectors.items():
                    sk = _sector_key(raw_key)
                    if share and share > 0:
                        add(by_sector, sk or str(raw_key), weight * base * share)
                        sector_known += base * share
            if classes:
                non_equity = sum(float(v or 0.0) for k, v in classes.items()
                                 if k != "stockPosition" and k in _FUND_CLASSES)
                if non_equity > 0:
                    add(by_sector, "non_equity", weight * non_equity)
                    sector_known += non_equity
            unknown["sector"] += weight * max(0.0, 1.0 - sector_known)
            for h in fund.get("top_holdings") or []:
                hw = h.get("weight")
                if hw is not None and hw > 0:
                    add_holding(str(h.get("symbol") or ""), str(h.get("name") or ""), weight * hw, t)
            if sectors or classes or fund.get("top_holdings"):
                looked_through.append(t)
            pos["sector"] = "fondo (vedi ripartizione)" if sectors else None
        elif kind == "stock":
            add(by_class, "equity", weight)
            sk = _sector_key(info.get("sector"))
            raw_sector = info.get("sector")
            if sk or (isinstance(raw_sector, str) and raw_sector.strip()):
                add(by_sector, sk or raw_sector.strip(), weight)
                pos["sector"] = sk or raw_sector.strip()
            else:
                unknown["sector"] += weight
            country = info.get("country")
            if isinstance(country, str) and country.strip():
                add(by_country, country.strip(), weight)
                pos["country"] = country.strip()
            else:
                unknown["country"] += weight
            add_holding(t, name, weight, "diretta")
        elif kind == "crypto":
            add(by_class, "crypto", weight)
            add(by_sector, "non_equity", weight)
            add(by_country, "none", weight)
        else:
            unknown["asset_class"] += weight
            unknown["sector"] += weight
            unknown["country"] += weight
        positions.append(pos)

    cash = 1.0 - float(w.sum())
    if cash > 1e-9:
        add(by_class, "cash", cash)

    def sector_label(k: str) -> str:
        if k == "non_equity":
            return "Parte non azionaria (obbligazioni, liquidità, altro)"
        return _SECTOR_LABELS.get(k, k)

    def country_label(k: str) -> str:
        return "Nessun paese (cripto-valute)" if k == "none" else _COUNTRY_LABELS.get(k, k)

    top = sorted(holdings.values(), key=lambda h: -h["weight"])[:25]
    top_rows = [{"symbol": h["symbol"], "name": h["name"] or h["symbol"], "weight": h["weight"],
                 "sources": h["sources"]} for h in top]

    if looked_through:
        notes.append("Per gli ETF e i fondi (" + ", ".join(looked_through) + ") la ripartizione "
                     "per settore e per classe di attivo viene dai dati del fondo pubblicati da "
                     "Yahoo Finance, che possono essere vecchi di qualche mese.")
        notes.append("Dei fondi sono note solo le partecipazioni principali (di solito le prime "
                     "dieci): i pesi delle singole aziende sono quindi un minimo, non il totale.")
    if any(p["kind"] in ("etf", "fund") for p in positions):
        notes.append("Yahoo non fornisce la ripartizione per paese dei fondi: quella parte è "
                     "indicata come non classificata. La valuta di un ETF è quella di quotazione, "
                     "non quella dei titoli che contiene.")
    if any(v > 1e-9 for v in unknown.values()):
        notes.append("La quota non classificata è quella per cui mancano dati: non viene "
                     "attribuita a occhio a nessuna categoria.")

    return to_jsonable({
        "by_kind": _rows(by_kind, lambda k: _KIND_LABELS.get(k, k), unknown["kind"]),
        "by_asset_class": _rows(by_class, lambda k: _ASSET_CLASS_LABELS.get(k, k),
                                unknown["asset_class"]),
        "by_currency": _rows(by_currency, lambda k: k, unknown["currency"]),
        "by_country": _rows(by_country, country_label, unknown["country"]),
        "by_sector": _rows(by_sector, sector_label, unknown["sector"]),
        "top_holdings": top_rows,
        "unknown": unknown,
        "cash": max(cash, 0.0),
        "positions": positions,
        "notes": notes,
    })


# --------------------------------------------------------------------------- one call


def analyse(store: MarketStore, weights: Mapping[str, float], *, currency: str | None = None,
            start=None, end=None, benchmark: str | None = None, offline: bool = False,
            **sim_kwargs) -> dict:
    """Simulate a mix from the store and describe it: one JSON-safe dictionary for the dashboard.

    Prices are total-return closes converted into ``currency`` when given.
    ``sim_kwargs`` go to :func:`simulate_mix` (rebalance, threshold, initial,
    monthly_contribution, costs, tax_rate, deposit_fee_pct, cash_rate, rf, min_trade).
    """
    from tradingagents.market.symbols import normalise_ticker
    from tradingagents.quant.optimize import covariance

    raw = _normalise_weights(weights)
    w: dict[str, float] = {}
    for k, v in raw.items():
        t = normalise_ticker(str(k))
        w[t] = w.get(t, 0.0) + float(v)
    bench = normalise_ticker(benchmark) if benchmark else None
    tickers = list(w)
    wanted = tickers + ([bench] if bench and bench not in tickers else [])
    matrix = store.matrix(wanted, field="adj_close", start=start, end=end, currency=currency,
                          dropna="none", offline=offline)
    missing = [t for t in wanted if t not in matrix.columns or matrix[t].notna().sum() < 3]
    if missing:
        raise ValueError(f"Prezzi insufficienti per: {', '.join(missing)}.")
    prices = matrix[tickers]
    bench_series = matrix[bench].dropna().rename(bench) if bench else None
    kinds = cost_kinds(store, tickers, offline=offline)
    if "kinds" in sim_kwargs and sim_kwargs["kinds"] is not None:
        kinds = {**kinds, **sim_kwargs.pop("kinds")}
    else:
        sim_kwargs.pop("kinds", None)
    report = simulate_mix(prices, w, kinds=kinds, benchmark=bench_series, **sim_kwargs)

    px = prices.loc[report.window["start"]:report.window["end"]].ffill().dropna(how="any")
    w_used = pd.Series(report.weights, dtype=float)
    rets = qm.simple_returns(px).dropna(how="any")
    corr = qm.correlation_matrix(rets)
    cov = covariance(rets, method="sample")
    rc = risk_contributions(w_used, cov)

    stress_table = stress(px, report.weights)
    if bench_series is not None and len(stress_table):
        b = bench_series.loc[report.window["start"]:report.window["end"]]
        b_ret, b_dd = [], []
        for key in stress_table.index:
            _, s, e = CRISES[key]
            seg = b.loc[b.index[b.index <= pd.Timestamp(s)][-1]:pd.Timestamp(e)] \
                if (b.index <= pd.Timestamp(s)).any() else b.iloc[:0]
            b_ret.append(float(seg.iloc[-1] / seg.iloc[0] - 1.0) if len(seg) >= 2 else np.nan)
            b_dd.append(qm.max_drawdown(seg) if len(seg) >= 2 else np.nan)
        stress_table = stress_table.assign(benchmark_return=b_ret, benchmark_max_drawdown=b_dd)

    names = {t: _quiet(store.name, t, offline=offline) or t for t in wanted}
    out = report.to_dict()
    notes = list(out.get("notes") or [])
    if currency:
        notes.append(f"Tutti i prezzi sono convertiti in {currency.upper()} con i cambi giornalieri "
                     "di Yahoo Finance: il risultato include l'effetto del cambio. Il costo di "
                     "conversione della valuta non è incluso.")
    notes.append("Le crisi elencate sono solo quelle interamente coperte dai dati; i valori sono "
                  "senza costi, con ribilanciamento mensile.")
    out.update(to_jsonable({
        "currency": currency.upper() if currency else None,
        "names": names,
        "kinds": kinds,
        "exposures": exposures(store, w, offline=offline),
        "stress": [{"key": k, **row} for k, row in stress_table.to_dict(orient="index").items()],
        "correlation": {"assets": list(corr.columns), "matrix": corr.to_numpy().tolist()},
        "clusters": correlation_clusters(corr, 0.8),
        "risk": {
            "contributions": rc,
            "diversification_ratio": diversification_ratio(w_used, cov),
            "effective_bets": effective_bets(w_used, cov),
            "effective_positions": effective_bets(w_used),
            "volatility_estimate": float(math.sqrt(max(float(
                w_used.reindex(cov.index).fillna(0).to_numpy() @ cov.to_numpy()
                @ w_used.reindex(cov.index).fillna(0).to_numpy()), 0.0))),
        },
        "notes": notes,
    }))
    return out
