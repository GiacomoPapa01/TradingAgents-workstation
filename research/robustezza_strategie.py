"""Ricerca di robustezza: dual momentum (Antonacci) e altre regole contro l'S&P 500 total return.

Solo backtest su dati storici. Nessun LLM, nessun broker, nessun ordine: l'unica rete usata è lo
scaricamento dei prezzi da Yahoo (con ``--refresh`` o alla prima esecuzione). Le regole a pesi
passano dal motore del progetto (``tradingagents.quant.engine.simulate``): decisione sulla chiusura
del giorno t, esecuzione sulla chiusura del giorno dopo, costo in percentuale per lato.

Uso (dalla cartella del progetto):

    .venv/Scripts/python.exe research/robustezza_strategie.py --md tabelle.md --json numeri.json
    .venv/Scripts/python.exe research/robustezza_strategie.py --refresh ...   # riscarica i prezzi

Dichiarazioni fatte prima di guardare i risultati (riportate in docs/RESEARCH_2026-11-27.md):

* valutazione dal primo giorno di borsa del 1998 all'ultima barra dell'istantanea; walk-forward
  ancorato con un anno di test alla volta dal 2003 (addestramento: tutti gli anni prima);
* costi 0,15% per lato (base), 0,30% (stress), 0,40% (stress più 0,10% di slittamento);
  la liquidità (T-bill) non paga costi e rende il tasso dei T-bill a 3 mesi;
* al massimo 9 configurazioni per famiglia, tutte in ``FAMILIES`` (46), più al massimo 4
  ensemble 50/50 scelti con la regola scritta in ``pick_ensembles``.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import sys
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tradingagents import paths  # noqa: E402
from tradingagents.quant import strategies as st  # noqa: E402
from tradingagents.quant.costs import TradingCosts  # noqa: E402
from tradingagents.quant.engine import SimResult, simulate as engine_simulate  # noqa: E402

TICKERS = {"US": "^SP500TR", "INTL": "VGTSX", "BOND": "VBMFX", "IRX": "^IRX"}
ASSETS = ["US", "INTL", "BOND", "TBILL"]
RISKY = ["US", "INTL", "BOND"]
EQUITY = ["US", "INTL"]
# The engine prices orders by instrument kind: the funds go under the kind whose fee is a pure
# percentage of the amount, the T-bill under a kind left free (moving to cash costs only the sale).
KINDS = {"US": "crypto", "INTL": "crypto", "BOND": "crypto", "TBILL": "etf"}

EVAL_START = "1998-01-01"
FIRST_TEST_YEAR = 2003
COST_BASE, COST_STRESS, COST_SLIP = 0.0015, 0.0030, 0.0040
STABILITY_RATIO = 0.75          # every ±20% neighbour must keep at least 75% of the central Sharpe
MIN_POSITIVE_REGIMES = 3
MAX_YEAR_SHARE = 0.50

REGIMES = [
    ("2000-2002", "2000-01-01", "2002-12-31"),
    ("2008", "2008-01-01", "2008-12-31"),
    ("2011 mag-ott", "2011-05-01", "2011-10-31"),
    ("2015-16", "2015-05-21", "2016-02-11"),
    ("Q4 2018", "2018-10-01", "2018-12-31"),
    ("COVID 2020", "2020-02-19", "2020-03-23"),
    ("2022", "2022-01-01", "2022-12-31"),
]


def _grid(**axes) -> list[dict]:
    names = list(axes)
    return [dict(zip(names, combo, strict=True)) for combo in itertools.product(*axes.values())]


FAMILIES: dict[str, dict] = {
    "gem": {
        "label": "Dual momentum GEM (Antonacci)",
        "central": {"lookback": 12, "fallback": "BOND"},
        "grid": _grid(lookback=(6, 8, 10, 12, 14), fallback=("BOND",)) + [{"lookback": 12, "fallback": "TBILL"}],
        "neighbours": [{"lookback": 10, "fallback": "BOND"}, {"lookback": 14, "fallback": "BOND"}],
        "published": "2013-01-01",
    },
    "faber": {
        "label": "Trend 10 mesi (Faber)",
        "central": {"months": 10},
        "grid": _grid(months=(6, 8, 10, 12, 14)),
        "neighbours": [{"months": 8}, {"months": 12}],
        "published": "2007-01-01",
    },
    "tsmom": {
        "label": "Momentum 12-1 (Moskowitz, Ooi, Pedersen)",
        "central": {"lookback": 12, "skip": 1},
        "grid": _grid(lookback=(6, 8, 10, 12, 14), skip=(1,)),
        "neighbours": [{"lookback": 10, "skip": 1}, {"lookback": 14, "skip": 1}],
        "published": "2012-01-01",
    },
    "donchian": {
        "label": "Rottura di Donchian 55/20",
        "central": {"entry": 55, "exit": 20},
        "grid": _grid(entry=(44, 55, 66), exit=(16, 20, 24)),
        "neighbours": None,       # None = every other point of the grid (all ±20% combinations)
        "published": None,
    },
    "sma_cross": {
        "label": "Incrocio medie 50/200",
        "central": {"fast": 50, "slow": 200},
        "grid": _grid(fast=(40, 50, 60), slow=(160, 200, 240)),
        "neighbours": None,
        "published": None,
    },
    "bollinger": {
        "label": "Rimbalzo di Bollinger nel trend",
        "central": {"bb_period": 20, "bb_width": 2.0},
        "grid": _grid(bb_period=(16, 20, 24), bb_width=(1.6, 2.0, 2.4)),
        "neighbours": None,
        "published": None,
    },
    "risk_parity": {
        "label": "Parità di rischio semplice (1/volatilità)",
        "central": {"window": 126},
        "grid": _grid(window=(101, 126, 151)),
        "neighbours": [{"window": 101}, {"window": 151}],
        "published": None,
    },
}
BOLLINGER_FIXED = {"trend_period": 200, "exit_period": 20, "max_hold": 15}


def cfg_key(cfg: dict) -> str:
    return ",".join(f"{k}={v}" for k, v in cfg.items())


# --------------------------------------------------------------------------- data


def tbill_index(irx: pd.Series) -> pd.Series:
    """T-bill index from the 13-week yield in percent: yesterday's yield, act/360, calendar days."""
    y = irx.astype(float).ffill().fillna(0.0).to_numpy() / 100.0
    days = np.asarray((irx.index[1:] - irx.index[:-1]).total_seconds(), dtype=float) / 86_400
    growth = 1.0 + y[:-1] * days / 360.0
    return pd.Series(np.concatenate([[1.0], np.cumprod(growth)]), index=irx.index, name="TBILL")


def _download() -> pd.DataFrame:
    import yfinance as yf

    cols = {}
    for name, ticker in TICKERS.items():
        data = yf.download(ticker, start="1985-01-01", auto_adjust=True, progress=False)
        close = data["Close"]
        if isinstance(close, pd.DataFrame):
            close = close.iloc[:, 0]
        cols[name] = close.dropna()
    raw = pd.DataFrame(cols)
    raw.index = pd.DatetimeIndex(raw.index).tz_localize(None)
    return raw


def assemble(raw: pd.DataFrame) -> pd.DataFrame:
    """Daily frame on the S&P 500 trading days, from the first day all four series exist."""
    us = raw["US"].dropna()
    frame = pd.DataFrame({"US": us})
    for c in ("INTL", "BOND", "IRX"):
        s = raw[c].dropna()
        frame[c] = s.reindex(s.index.union(us.index)).ffill(limit=5).reindex(us.index)
        frame.loc[frame.index < s.index[0], c] = np.nan
    frame = frame.dropna()
    frame["TBILL"] = tbill_index(frame["IRX"])
    return frame[ASSETS]


def load_prices(refresh: bool = False, folder: Path | None = None) -> tuple[pd.DataFrame, pd.DataFrame, Path]:
    folder = folder or paths.home() / "ricerca"
    folder.mkdir(parents=True, exist_ok=True)
    snaps = sorted(folder.glob("prezzi_ricerca_*.csv"))
    if refresh or not snaps:
        raw = _download()
        path = folder / f"prezzi_ricerca_{raw.index[-1]:%Y%m%d}.csv"
        raw.to_csv(path)
    else:
        path = snaps[-1]
        raw = pd.read_csv(path, index_col=0, parse_dates=True)
    return assemble(raw), raw, path


# --------------------------------------------------------------------------- rules


def month_end_rows(index: pd.DatetimeIndex) -> np.ndarray:
    """Rows of the last trading day of each completed month (the project's convention)."""
    return st.period_ends(index, "monthly")


def _one_hot(name: str) -> np.ndarray:
    w = np.zeros(len(ASSETS))
    w[ASSETS.index(name)] = 1.0
    return w


def _monthly(px: pd.DataFrame, choose: Callable[[np.ndarray, np.ndarray, int], np.ndarray | None]
             ) -> pd.DataFrame:
    rows = month_end_rows(px.index)
    vals = px[ASSETS].to_numpy(dtype=float)
    dates, out = [], []
    for k in range(len(rows)):
        w = choose(vals, rows, k)
        if w is not None:
            dates.append(px.index[rows[k]])
            out.append(w)
    return pd.DataFrame(out, index=pd.DatetimeIndex(dates), columns=ASSETS, dtype=float)


_US, _INTL, _TB = ASSETS.index("US"), ASSETS.index("INTL"), ASSETS.index("TBILL")


def gem_targets(px: pd.DataFrame, lookback: int, fallback: str = "BOND") -> pd.DataFrame:
    """Antonacci's Global Equities Momentum, as in the book (2014).

    At each month end: if the S&P 500 return over ``lookback`` months beats the T-bills, hold
    the stronger of S&P 500 and international stocks; otherwise hold ``fallback`` (bonds in the
    book, T-bills as a variant).
    """
    if fallback not in ("BOND", "TBILL"):
        raise ValueError("fallback must be BOND or TBILL")

    def choose(vals, rows, k):
        if k < lookback:
            return None
        r = vals[rows[k]] / vals[rows[k - lookback]] - 1.0
        if not np.isfinite(r).all():
            return None
        if r[_US] > r[_TB]:
            return _one_hot("US" if r[_US] >= r[_INTL] else "INTL")
        return _one_hot(fallback)

    return _monthly(px, choose)


def faber_targets(px: pd.DataFrame, months: int) -> pd.DataFrame:
    """Faber (2007): S&P 500 if its month-end close is above the average of the last ``months``."""

    def choose(vals, rows, k):
        if k < months - 1:
            return None
        closes = vals[rows[k - months + 1: k + 1], _US]
        return _one_hot("US" if vals[rows[k], _US] > closes.mean() else "TBILL")

    return _monthly(px, choose)


def tsmom_targets(px: pd.DataFrame, lookback: int, skip: int = 1) -> pd.DataFrame:
    """Long-only time-series momentum: S&P 500 if its excess return from k-lookback to k-skip is > 0."""
    if not 0 <= skip < lookback:
        raise ValueError("skip must be in [0, lookback)")

    def choose(vals, rows, k):
        if k < lookback:
            return None
        a, b = vals[rows[k - lookback]], vals[rows[k - skip]]
        excess = (b[_US] / a[_US] - 1.0) - (b[_TB] / a[_TB] - 1.0)
        return _one_hot("US" if excess > 0 else "TBILL")

    return _monthly(px, choose)


def complete(targets: pd.DataFrame) -> pd.DataFrame:
    """All four columns; whatever the funds do not use goes to T-bills."""
    out = targets.reindex(columns=ASSETS).astype(float).fillna(0.0)
    out["TBILL"] = (1.0 - out[RISKY].sum(axis=1)).clip(lower=0.0)
    out.index.name = None
    return out


def build(family: str, px: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Complete targets of one configuration, built on the whole history (all rules are causal)."""
    if family == "gem":
        t = gem_targets(px, cfg["lookback"], cfg["fallback"])
    elif family == "faber":
        t = faber_targets(px, cfg["months"])
    elif family == "tsmom":
        t = tsmom_targets(px, cfg["lookback"], cfg["skip"])
    elif family == "donchian":
        t = st.build_targets("donchian", px[["US"]], entry=cfg["entry"], exit=cfg["exit"])
    elif family == "sma_cross":
        t = st.build_targets("sma_cross", px[["US"]], fast=cfg["fast"], slow=cfg["slow"])
    elif family == "bollinger":
        t = st.build_targets("bollinger_bounce", px[["US"]], bb_period=cfg["bb_period"],
                             bb_width=cfg["bb_width"], **BOLLINGER_FIXED)
    elif family == "risk_parity":
        t = st.build_targets("inverse_vol", px[RISKY], window=cfg["window"], rebalance="monthly")
    else:
        raise ValueError(f"unknown family {family}")
    return complete(t)


def window_targets(targets: pd.DataFrame, first: pd.Timestamp) -> pd.DataFrame:
    """Targets from ``first`` on, with the position in force at ``first`` re-dated to it."""
    first = pd.Timestamp(first)
    before, after = targets.loc[targets.index < first], targets.loc[targets.index >= first]
    if len(before) and (after.empty or after.index[0] != first):
        head = before.iloc[[-1]].copy()
        head.index = pd.DatetimeIndex([first])
        after = pd.concat([head, after])
    return after


def ensemble_targets(ta: pd.DataFrame, tb: pd.DataFrame, index: pd.DatetimeIndex) -> pd.DataFrame:
    """Half in each strategy; a row at every month end puts the two halves back to 50/50."""
    month_ends = index[month_end_rows(index)]
    dates = ta.index.union(tb.index).union(month_ends).union(index[:1])
    dates = dates[(dates >= index[0]) & (dates <= index[-1])]
    cash = pd.Series(_one_hot("TBILL"), index=ASSETS)

    def on(t):
        f = t.reindex(t.index.union(dates)).ffill().reindex(dates)
        empty = f.isna().all(axis=1)
        f.loc[empty] = cash.to_numpy()
        return f.fillna(0.0)

    return complete(0.5 * on(ta) + 0.5 * on(tb))


def costs_for(cost: float) -> TradingCosts:
    return TradingCosts(stock_commission=0.0, etf_commission=0.0, crypto_fee_pct=cost,
                        spread_pct=0.0, fx_fee_pct=0.0, withdrawal_fee=0.0)


def simulate(px: pd.DataFrame, targets: pd.DataFrame, cost: float, start, *, lag: int = 1,
             cash_zero: bool = False) -> SimResult:
    p = px.loc[pd.Timestamp(start):, ASSETS]
    if cash_zero:
        p = p.assign(TBILL=1.0)
    tw = window_targets(targets, p.index[0])
    return engine_simulate(p, tw, initial=10_000.0, costs=costs_for(cost), kinds=KINDS, lag=lag)


# --------------------------------------------------------------------------- statistics


def returns_of(res: SimResult) -> pd.Series:
    return res.twr.pct_change().fillna(0.0)


def excess_sharpe(r: pd.Series, rf: pd.Series, ppy: int = 252) -> float:
    ex = (r - rf.reindex(r.index).fillna(0.0)).dropna()
    sd = float(ex.std(ddof=1)) if len(ex) > 1 else float("nan")
    if not np.isfinite(sd) or sd < 1e-15:
        return float("nan")
    return float(ex.mean() / sd * math.sqrt(ppy))


def excess_sortino(r: pd.Series, rf: pd.Series, ppy: int = 252) -> float:
    ex = (r - rf.reindex(r.index).fillna(0.0)).dropna()
    down = math.sqrt(float((np.minimum(ex, 0.0) ** 2).mean())) if len(ex) else float("nan")
    if not np.isfinite(down) or down < 1e-15:
        return float("nan")
    return float(ex.mean() * ppy / (down * math.sqrt(ppy)))


def cagr_of(level: pd.Series) -> float:
    years = (level.index[-1] - level.index[0]).days / 365.25
    if years <= 0 or level.iloc[0] <= 0:
        return float("nan")
    return float((level.iloc[-1] / level.iloc[0]) ** (1.0 / years) - 1.0)


def max_dd(level: pd.Series) -> float:
    return float((level / level.cummax() - 1.0).min())


def equity_exposure(res: SimResult) -> pd.Series:
    return res.weights.reindex(columns=ASSETS).fillna(0.0)[EQUITY].sum(axis=1)


def summarize(res: SimResult, rf: pd.Series) -> dict:
    twr, r = res.twr, returns_of(res)
    years = (twr.index[-1] - twr.index[0]).days / 365.25
    eq = equity_exposure(res)
    trades = res.trades
    orders = int((trades["ticker"] != "TBILL").sum()) if len(trades) else 0
    return {
        "cagr": cagr_of(twr),
        "vol": float(r.std(ddof=1) * math.sqrt(252)),
        "sharpe": excess_sharpe(r, rf),
        "sortino": excess_sortino(r, rf),
        "max_dd": max_dd(twr),
        "exposure": float(eq.mean()),
        "days_in": float((eq > 0.5).mean()),
        "orders": orders,
        "orders_py": orders / years,
        "fees_py": float(res.fees / res.equity.mean() / years),
    }


def year_returns(level: pd.Series) -> pd.Series:
    last = level.groupby(level.index.year).last()
    prev = last.shift(1)
    prev.iloc[0] = level.iloc[0]
    return last / prev - 1.0


def year_shares(level: pd.Series) -> pd.Series:
    """Each calendar year's share of the total log return (NaN-free; total <= 0 gives +inf shares)."""
    lg = np.log1p(year_returns(level))
    total = float(lg.sum())
    if total <= 0:
        return pd.Series(np.inf, index=lg.index)
    return lg / total


def drawdown_episodes(level: pd.Series, threshold: float = 0.20) -> list[dict]:
    """Peak -> trough -> recovery of every fall deeper than ``threshold`` (recovery None if open)."""
    episodes = []
    peak_val, peak_date = float(level.iloc[0]), level.index[0]
    in_ep, trough_val, trough_date = False, 0.0, None
    for d, v in level.items():
        v = float(v)
        if v >= peak_val:
            if in_ep:
                episodes.append({"peak": peak_date, "trough": trough_date, "recovery": d,
                                 "depth": trough_val / peak_val - 1.0})
                in_ep = False
            peak_val, peak_date = v, d
        else:
            if not in_ep and v / peak_val - 1.0 <= -threshold:
                in_ep, trough_val, trough_date = True, v, d
            if in_ep and v < trough_val:
                trough_val, trough_date = v, d
    if in_ep:
        episodes.append({"peak": peak_date, "trough": trough_date, "recovery": None,
                         "depth": trough_val / peak_val - 1.0})
    return episodes


def _months(a: pd.Timestamp, b: pd.Timestamp) -> float:
    return (b - a).days / 30.44


def episode_view(twr: pd.Series, eq: pd.Series, bench: pd.Series, ep: dict) -> dict:
    """What a strategy did during one fall of the benchmark."""
    peak, trough = ep["peak"], ep["trough"]
    rec = ep["recovery"] or twr.index[-1]
    v0 = float(twr.loc[peak])
    seg = twr.loc[peak:rec]
    e0 = float(eq.loc[peak])
    out = {"ret_pt": float(twr.loc[trough] / v0 - 1.0), "own_dd": max_dd(seg),
           "exp_peak": e0, "exp_trough": float(eq.loc[trough]),
           "exp_mean": float(eq.loc[peak:trough].mean()),
           "exit": None, "exit_bench": None, "reentry": None, "recovery": None,
           "bench_recovery": _months(peak, ep["recovery"]) if ep["recovery"] is not None else None}
    if e0 < 0.05:
        out["exit"] = "fuori"
    else:
        below = eq.loc[peak:trough]
        below = below[below < 0.5 * e0]
        if len(below):
            d = below.index[0]
            out["exit"] = _months(peak, d)
            out["exit_bench"] = float(bench.loc[d] / bench.loc[peak] - 1.0)
            after = eq.loc[trough:]
            back = after[after >= 0.5 * e0]
            if float(eq.loc[trough]) >= 0.5 * e0:
                out["reentry"] = 0.0
            elif len(back):
                out["reentry"] = _months(trough, back.index[0])
    low_date = seg.idxmin()
    if float(seg.min()) >= v0:
        out["recovery"] = 0.0
    else:
        later = twr.loc[low_date:]
        hit = later[later >= v0]
        if len(hit):
            out["recovery"] = _months(peak, hit.index[0])
    return out


def window_stats(twr: pd.Series, eq: pd.Series, start: str, end: str) -> dict:
    a, b = pd.Timestamp(start), pd.Timestamp(end)
    prior = twr.loc[:a - pd.Timedelta(days=1)]
    base_date = prior.index[-1] if len(prior) else twr.index[0]
    seg = twr.loc[base_date:b]
    return {"ret": float(seg.iloc[-1] / seg.iloc[0] - 1.0), "max_dd": max_dd(seg),
            "exposure": float(eq.loc[a:b].mean())}


def walk_forward(rets: dict[str, pd.Series], weights: dict[str, pd.DataFrame], rf: pd.Series,
                 first_year: int, last_year: int, cost: float) -> tuple[pd.Series, dict[int, str]]:
    """Anchored walk-forward: each year runs the configuration with the best Sharpe on all years before.

    A change of configuration pays ``cost`` on the turnover between the two portfolios held at the
    end of the training window, charged on the first test day.
    """
    pieces, picks, prev = [], {}, None
    for y in range(first_year, last_year + 1):
        cut = pd.Timestamp(f"{y}-01-01")
        best, best_s = None, -math.inf
        for k, r in rets.items():
            s = excess_sharpe(r.loc[r.index < cut], rf)
            if np.isfinite(s) and s > best_s:
                best, best_s = k, s
        if best is None:
            best = next(iter(rets))
        year = rets[best].loc[rets[best].index.year == y].copy()
        if prev is not None and best != prev and len(year):
            w_new = weights[best].loc[weights[best].index < cut].iloc[-1]
            w_old = weights[prev].loc[weights[prev].index < cut].iloc[-1]
            turnover = float((w_new.reindex(RISKY).fillna(0) - w_old.reindex(RISKY).fillna(0)).abs().sum())
            year.iloc[0] -= cost * turnover
        pieces.append(year)
        picks[y] = best
        prev = best
    return pd.concat(pieces), picks


def held_weights(targets: pd.DataFrame, index: pd.DatetimeIndex, lag: int = 1) -> pd.DataFrame:
    """Weights earning each day's return: decided at close t, traded at close t+lag, earning from t+lag+1."""
    ff = targets.reindex(targets.index.union(index)).ffill().reindex(index)
    held = ff.shift(lag + 1)
    empty = held.isna().all(axis=1)
    held.loc[empty] = _one_hot("TBILL")
    return held.fillna(0.0)[ASSETS]


def vector_returns(held: pd.DataFrame, rets: pd.DataFrame, cost: float) -> pd.Series:
    """Daily returns of weights rebalanced to ``held`` each day, paying ``cost`` on fund turnover."""
    h = held[ASSETS].to_numpy(dtype=float)
    gross = (h * rets[ASSETS].to_numpy(dtype=float)).sum(axis=1)
    risky = held[RISKY].to_numpy(dtype=float)
    turn = np.abs(np.diff(risky, axis=0, prepend=risky[:1])).sum(axis=1)
    return pd.Series(gross - cost * turn, index=held.index)


def shift_pvalue(held: pd.DataFrame, rets: pd.DataFrame, rf: pd.Series, cost: float, *,
                 n: int = 1000, seed: int = 11, min_shift: int = 252) -> tuple[float, float]:
    """Sharpe of the real timing and the share of random circular shifts of it that do as well."""
    actual = excess_sharpe(vector_returns(held, rets, cost), rf)
    h = held[ASSETS].to_numpy(dtype=float)
    rng = np.random.default_rng(seed)
    hits = 0
    for k in rng.integers(min_shift, len(h) - min_shift, n):
        shifted = pd.DataFrame(np.roll(h, int(k), axis=0), index=held.index, columns=ASSETS)
        if excess_sharpe(vector_returns(shifted, rets, cost), rf) >= actual:
            hits += 1
    return actual, (1 + hits) / (1 + n)


def monthly_returns(level: pd.Series) -> pd.Series:
    return level.resample("ME").last().pct_change().dropna()


def block_bootstrap_sharpe_diff(rs_m: pd.Series, rb_m: pd.Series, rf_m: pd.Series, *,
                                block: int = 12, n: int = 2000, seed: int = 7) -> dict:
    """Paired circular block bootstrap of the monthly Sharpe difference (strategy minus benchmark)."""
    df = pd.concat([rs_m, rb_m, rf_m], axis=1, keys=["s", "b", "f"]).dropna()
    x = df.to_numpy(dtype=float)
    t = len(x)

    def diff(a: np.ndarray) -> float:
        es, eb = a[:, 0] - a[:, 2], a[:, 1] - a[:, 2]
        ss = es.mean() / es.std(ddof=1) if es.std(ddof=1) > 0 else 0.0
        sb = eb.mean() / eb.std(ddof=1) if eb.std(ddof=1) > 0 else 0.0
        return float((ss - sb) * math.sqrt(12))

    rng = np.random.default_rng(seed)
    nb = math.ceil(t / block)
    draws = np.empty(n)
    for i in range(n):
        starts = rng.integers(0, t, nb)
        idx = ((starts[:, None] + np.arange(block)[None, :]) % t).ravel()[:t]
        draws[i] = diff(x[idx])
    return {"obs": diff(x), "lo": float(np.percentile(draws, 5)), "hi": float(np.percentile(draws, 95)),
            "p_le0": float((draws <= 0).mean())}


def seg_metrics(level: pd.Series, rf: pd.Series, a, b=None) -> dict:
    seg = level.loc[pd.Timestamp(a): (pd.Timestamp(b) if b else None)]
    r = seg.pct_change().dropna()
    return {"cagr": cagr_of(seg), "sharpe": excess_sharpe(r, rf), "max_dd": max_dd(seg)}


# --------------------------------------------------------------------------- the research


def _verdict(c1: bool, others: list[bool]) -> str:
    if c1 and all(others):
        return "promossa a demo"
    return "candidato" if c1 else "scartata"


def _criteria(oos_sharpe, bh_oos_sharpe, cagr_stress, regimes, stable, max_share,
              bench_regimes) -> dict:
    """The five promotion criteria. Criterion 3 is read literally (return > 0 in the window);
    the relative reading (better than the benchmark in the window) is reported beside it."""
    positives = sum(1 for v in regimes.values() if v["ret"] > 0)
    better = sum(1 for n, v in regimes.items() if v["ret"] > bench_regimes[n]["ret"])
    c = {
        "c1": bool(np.isfinite(oos_sharpe) and oos_sharpe > bh_oos_sharpe),
        "c2": bool(np.isfinite(cagr_stress) and cagr_stress > 0),
        "c3": positives >= MIN_POSITIVE_REGIMES,
        "c3_rel": better >= MIN_POSITIVE_REGIMES,
        "c4": bool(stable),
        "c5": bool(np.isfinite(max_share) and max_share <= MAX_YEAR_SHARE),
        "positives": positives,
        "better": better,
    }
    c["verdict"] = _verdict(c["c1"], [c["c2"], c["c3"], c["c4"], c["c5"]])
    c["verdict_rel"] = _verdict(c["c1"], [c["c2"], c["c3_rel"], c["c4"], c["c5"]])
    return c


def pick_ensembles(oos_sharpe: dict[str, float]) -> list[tuple[str, str]]:
    """Pairs among the three families with the best walk-forward Sharpe, plus GEM + Bollinger
    (momentum + mean reversion) if it is not already one of them. Fixed before the run."""
    ranked = sorted(oos_sharpe, key=lambda k: -oos_sharpe[k] if np.isfinite(oos_sharpe[k]) else math.inf)
    pairs = list(itertools.combinations(ranked[:3], 2))
    if ("gem", "bollinger") not in pairs and ("bollinger", "gem") not in pairs:
        pairs.append(("gem", "bollinger"))
    return pairs


def _profile(res: SimResult, rf, episodes, bench_level) -> dict:
    eq = equity_exposure(res)
    shares = year_shares(res.twr)
    return {
        "summary": summarize(res, rf),
        "regimes": {name: window_stats(res.twr, eq, a, b) for name, a, b in REGIMES},
        "episodes": [episode_view(res.twr, eq, bench_level, ep) for ep in episodes],
        "years": {int(y): float(v) for y, v in year_returns(res.twr).items()},
        "max_share": float(shares.max()),
        "max_share_year": int(shares.idxmax()),
    }


def run_research(px: pd.DataFrame, *, n_boot: int = 2000, n_shift: int = 1000,
                 log: Callable[[str], None] = print) -> dict:
    start = px.index[px.index >= pd.Timestamp(EVAL_START)][0]
    end = px.index[-1]
    rf = px["TBILL"].pct_change().fillna(0.0)
    asset_rets = px[ASSETS].pct_change().fillna(0.0).loc[start:]
    bench_level = px["US"].loc[start:]
    episodes = drawdown_episodes(bench_level, 0.20)
    oos_dates = bench_level.index[bench_level.index.year >= FIRST_TEST_YEAR]
    rf_m = monthly_returns(px["TBILL"].loc[start:])

    first = px.index[:1]
    month_rows = px.index[month_end_rows(px.index)]
    bench_targets = {
        "bh": complete(pd.DataFrame({"US": [1.0]}, index=first)),
        "6040": complete(pd.DataFrame({"US": 0.6, "BOND": 0.4}, index=first.union(month_rows))),
        "cash": complete(pd.DataFrame({"TBILL": [1.0]}, index=first)),
    }
    bench_labels = {"bh": "S&P 500 TR compra e tieni", "6040": "60/40 (ribil. mensile)",
                    "cash": "Liquidità (T-bill 3 mesi)"}
    report: dict = {"meta": {}, "benchmarks": {}, "families": {}, "ensembles": {}}
    bench_res = {}
    for k, t in bench_targets.items():
        res = simulate(px, t, COST_BASE, start)
        bench_res[k] = res
        prof = _profile(res, rf, episodes, bench_level)
        prof["label"] = bench_labels[k]
        prof["oos"] = seg_metrics(res.twr, rf, oos_dates[0])
        prof["stress"] = summarize(simulate(px, t, COST_STRESS, start), rf)
        report["benchmarks"][k] = prof
    bh = bench_res["bh"]
    bh_oos_sharpe = excess_sharpe(returns_of(bh).loc[oos_dates], rf)
    bh_m = monthly_returns(bh.twr)

    central_targets, oos_series, stable_of = {}, {}, {}
    for fam, spec in FAMILIES.items():
        t0 = time.time()
        runs = {}
        for cfg in spec["grid"]:
            t = build(fam, px, cfg)
            res = simulate(px, t, COST_BASE, start)
            runs[cfg_key(cfg)] = (t, res)
        ckey = cfg_key(spec["central"])
        tc, rc = runs[ckey]
        central_targets[fam] = tc
        grid_rows = {k: summarize(r, rf) for k, (_, r) in runs.items()}
        neighbours = ([cfg_key(n) for n in spec["neighbours"]] if spec["neighbours"] is not None
                      else [k for k in runs if k != ckey])
        c_sharpe = grid_rows[ckey]["sharpe"]
        nb_min = min(grid_rows[k]["sharpe"] for k in neighbours)
        stable = bool(c_sharpe > 0 and nb_min >= STABILITY_RATIO * c_sharpe)
        stable_of[fam] = stable

        sens = {"0,15%": grid_rows[ckey],
                "0,30%": summarize(simulate(px, tc, COST_STRESS, start), rf),
                "0,40%": summarize(simulate(px, tc, COST_SLIP, start), rf),
                "ritardo +1 giorno": summarize(simulate(px, tc, COST_BASE, start, lag=2), rf),
                "liquidità a 0%": summarize(simulate(px, tc, COST_BASE, start, cash_zero=True), rf)}

        oos, picks = walk_forward({k: returns_of(r) for k, (_, r) in runs.items()},
                                  {k: r.weights for k, (_, r) in runs.items()},
                                  rf, FIRST_TEST_YEAR, end.year, COST_BASE)
        oos_series[fam] = oos
        oos_level = (1.0 + oos).cumprod()
        wf = {"sharpe": excess_sharpe(oos, rf), "cagr": cagr_of(oos_level), "max_dd": max_dd(oos_level),
              "central_sharpe": excess_sharpe(returns_of(rc).loc[oos_dates], rf),
              "picks": {int(y): p for y, p in picks.items()}}

        boot = block_bootstrap_sharpe_diff(monthly_returns(rc.twr), bh_m, rf_m, n=n_boot)
        held = held_weights(tc, px.index).loc[start:]
        vec_sharpe, p_shift = shift_pvalue(held, asset_rets, rf, COST_BASE, n=n_shift)

        prof = _profile(rc, rf, episodes, bench_level)
        post = None
        if spec["published"]:
            post = {"from": spec["published"],
                    "strategy": seg_metrics(rc.twr, rf, spec["published"]),
                    "bh": seg_metrics(bh.twr, rf, spec["published"])}
        crit = _criteria(wf["sharpe"], bh_oos_sharpe, sens["0,30%"]["cagr"], prof["regimes"],
                         stable, prof["max_share"], report["benchmarks"]["bh"]["regimes"])
        report["families"][fam] = {
            "label": spec["label"], "central": ckey, "n_configs": len(runs), **prof,
            "grid": grid_rows, "neighbours": neighbours, "neighbour_min_sharpe": nb_min,
            "stable": stable, "sensitivity": sens, "walk_forward": wf,
            "bootstrap": boot, "shift": {"vector_sharpe": vec_sharpe, "p": p_shift},
            "post_publication": post, "criteria": crit,
        }
        log(f"{fam}: {len(runs)} configurazioni, Sharpe centrale {c_sharpe:.2f}, "
            f"walk-forward {wf['sharpe']:.2f} ({time.time() - t0:.0f} s)")

    ctrl = report["benchmarks"]["6040"]          # control: a fixed mix with no timing and no parameters
    ctrl["criteria"] = _criteria(ctrl["oos"]["sharpe"], bh_oos_sharpe, ctrl["stress"]["cagr"],
                                 ctrl["regimes"], True, ctrl["max_share"],
                                 report["benchmarks"]["bh"]["regimes"])

    pairs = pick_ensembles({f: report["families"][f]["walk_forward"]["sharpe"] for f in FAMILIES})
    for a, b in pairs:
        key = f"{a}+{b}"
        te = ensemble_targets(central_targets[a], central_targets[b], px.index)
        res = simulate(px, te, COST_BASE, start)
        stress = summarize(simulate(px, te, COST_STRESS, start), rf)
        prof = _profile(res, rf, episodes, bench_level)
        oos = 0.5 * oos_series[a] + 0.5 * oos_series[b]
        oos_level = (1.0 + oos).cumprod()
        wf = {"sharpe": excess_sharpe(oos, rf), "cagr": cagr_of(oos_level), "max_dd": max_dd(oos_level)}
        boot = block_bootstrap_sharpe_diff(monthly_returns(res.twr), bh_m, rf_m, n=n_boot)
        stable = stable_of[a] and stable_of[b]
        crit = _criteria(wf["sharpe"], bh_oos_sharpe, stress["cagr"], prof["regimes"], stable,
                         prof["max_share"], report["benchmarks"]["bh"]["regimes"])
        report["ensembles"][key] = {"label": f"50/50 {FAMILIES[a]['label']} + {FAMILIES[b]['label']}",
                                    "members": [a, b], **prof, "stress": stress, "walk_forward": wf,
                                    "bootstrap": boot, "stable": stable, "criteria": crit}
        log(f"ensemble {key}: Sharpe {prof['summary']['sharpe']:.2f}, walk-forward {wf['sharpe']:.2f}")

    report["meta"] = {
        "start": str(start.date()), "end": str(end.date()), "first_data": str(px.index[0].date()),
        "first_test_year": FIRST_TEST_YEAR, "oos_start": str(oos_dates[0].date()),
        "bh_oos_sharpe": bh_oos_sharpe,
        "costs": {"base": COST_BASE, "stress": COST_STRESS, "slip": COST_SLIP},
        "n_configs": sum(len(s["grid"]) for s in FAMILIES.values()), "n_ensembles": len(pairs),
        "n_boot": n_boot, "n_shift": n_shift,
        "episodes": [{"peak": str(e["peak"].date()), "trough": str(e["trough"].date()),
                      "recovery": str(e["recovery"].date()) if e["recovery"] is not None else None,
                      "depth": e["depth"]} for e in episodes],
    }
    return report


# --------------------------------------------------------------------------- Markdown


def _pct(x, d=1, sign=False) -> str:
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "n/d"
    s = f"{x * 100:+.{d}f}%" if sign else f"{x * 100:.{d}f}%"
    return s.replace(".", ",")


def _num(x, d=2) -> str:
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "n/d"
    return f"{x:.{d}f}".replace(".", ",")


def _yes(b: bool) -> str:
    return "SI" if b else "NO"


def _months_txt(x) -> str:
    if x is None:
        return "mai (finora)"
    if isinstance(x, str):
        return "già fuori"
    return _num(x, 1)


def _rows(report: dict) -> list[tuple[str, dict]]:
    out = [(b["label"], b) for b in report["benchmarks"].values()]
    out += [(f["label"], f) for f in report["families"].values()]
    out += [(e["label"], e) for e in report["ensembles"].values()]
    return out


def render_markdown(report: dict, data_checks: list[str]) -> str:
    m = report["meta"]
    L: list[str] = []
    w = L.append
    w(f"Periodo di valutazione {m['start']} → {m['end']} (prezzi dal {m['first_data']} per il "
      f"riscaldamento). Costi per lato: base {_pct(m['costs']['base'], 2)}, stress "
      f"{_pct(m['costs']['stress'], 2)}, stress con slittamento {_pct(m['costs']['slip'], 2)}. "
      f"Configurazioni provate: {m['n_configs']} nelle famiglie + {m['n_ensembles']} ensemble. "
      f"Bootstrap {m['n_boot']} ricampionamenti, test del tempismo casuale {m['n_shift']} spostamenti.")
    w("")
    w("### T1. Strategie e benchmark sull'intero periodo (costi base, parametri della letteratura)")
    w("")
    w("| Strategia | Parametri | CAGR | Volatilità | Sharpe | Sortino | Calo max | Esposizione azionaria media | Giorni in azioni | Ordini/anno | Costi/anno |")
    w("|---|---|---|---|---|---|---|---|---|---|---|")
    for label, r in _rows(report):
        s = r["summary"]
        params = r.get("central", "–")
        w(f"| {label} | {params} | {_pct(s['cagr'])} | {_pct(s['vol'])} | {_num(s['sharpe'])} | "
          f"{_num(s['sortino'])} | {_pct(s['max_dd'])} | {_pct(s['exposure'], 0)} | "
          f"{_pct(s['days_in'], 0)} | {_num(s['orders_py'], 1)} | {_pct(s['fees_py'], 2)} |")
    w("")
    w("Sharpe e Sortino sono calcolati sul rendimento in eccesso sui T-bill. \"Costi/anno\" sono le "
      "commissioni pagate divise per il capitale medio. Gli ensemble ribilanciano a fine mese: il "
      "costo del ribilanciamento è dentro \"Costi/anno\".")
    w("")
    w("### T2. Sensibilità ai costi, al ritardo e al rendimento della liquidità (configurazione centrale)")
    w("")
    w("| Strategia | CAGR 0,15% | CAGR 0,30% | CAGR 0,40% | CAGR ritardo +1 g | CAGR liquidità 0% | Sharpe 0,15% | Sharpe 0,30% | Sharpe 0,40% |")
    w("|---|---|---|---|---|---|---|---|---|")
    bh = report["benchmarks"]["bh"]
    w(f"| {bh['label']} | {_pct(bh['summary']['cagr'])} | {_pct(bh['stress']['cagr'])} | – | – | – | "
      f"{_num(bh['summary']['sharpe'])} | {_num(bh['stress']['sharpe'])} | – |")
    for f in report["families"].values():
        s = f["sensitivity"]
        w(f"| {f['label']} | {_pct(s['0,15%']['cagr'])} | {_pct(s['0,30%']['cagr'])} | "
          f"{_pct(s['0,40%']['cagr'])} | {_pct(s['ritardo +1 giorno']['cagr'])} | "
          f"{_pct(s['liquidità a 0%']['cagr'])} | {_num(s['0,15%']['sharpe'])} | "
          f"{_num(s['0,30%']['sharpe'])} | {_num(s['0,40%']['sharpe'])} |")
    for e in report["ensembles"].values():
        w(f"| {e['label']} | {_pct(e['summary']['cagr'])} | {_pct(e['stress']['cagr'])} | – | – | – | "
          f"{_num(e['summary']['sharpe'])} | {_num(e['stress']['sharpe'])} | – |")
    w("")
    w("### T3. Griglia e stabilità dei parametri (±20%)")
    w("")
    for f in report["families"].values():
        w(f"**{f['label']}**: centrale `{f['central']}`, Sharpe centrale "
          f"{_num(f['grid'][f['central']]['sharpe'])}, minimo dei vicini ±20% "
          f"{_num(f['neighbour_min_sharpe'])} (soglia {_num(STABILITY_RATIO * f['grid'][f['central']]['sharpe'])}) "
          f"→ stabile: **{_yes(f['stable'])}**")
        w("")
        w("| Configurazione | CAGR | Sharpe | Calo max | Ordini/anno |")
        w("|---|---|---|---|---|")
        for k, g in f["grid"].items():
            tag = " (centrale)" if k == f["central"] else (" (vicino)" if k in f["neighbours"] else "")
            w(f"| `{k}`{tag} | {_pct(g['cagr'])} | {_num(g['sharpe'])} | {_pct(g['max_dd'])} | "
              f"{_num(g['orders_py'], 1)} |")
        w("")
    w(f"### T4. Walk-forward ancorato, test anno per anno dal {m['first_test_year']} (fuori campione)")
    w("")
    w(f"Benchmark S&P 500 TR nello stesso periodo: Sharpe {_num(m['bh_oos_sharpe'])}, CAGR "
      f"{_pct(report['benchmarks']['bh']['oos']['cagr'])}, calo max {_pct(report['benchmarks']['bh']['oos']['max_dd'])}. "
      f"60/40 nello stesso periodo: Sharpe {_num(report['benchmarks']['6040']['oos']['sharpe'])}, CAGR "
      f"{_pct(report['benchmarks']['6040']['oos']['cagr'])}, calo max {_pct(report['benchmarks']['6040']['oos']['max_dd'])}.")
    w("")
    w("| Strategia | Sharpe fuori campione | CAGR fuori campione | Calo max | Sharpe config. centrale, stesso periodo | Configurazioni scelte (anni) |")
    w("|---|---|---|---|---|---|")
    for f in report["families"].values():
        wf = f["walk_forward"]
        counts: dict[str, int] = {}
        for p in wf["picks"].values():
            counts[p] = counts.get(p, 0) + 1
        picks = "; ".join(f"`{k}` ×{v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1]))
        w(f"| {f['label']} | {_num(wf['sharpe'])} | {_pct(wf['cagr'])} | {_pct(wf['max_dd'])} | "
          f"{_num(wf['central_sharpe'])} | {picks} |")
    for e in report["ensembles"].values():
        wf = e["walk_forward"]
        w(f"| {e['label']} | {_num(wf['sharpe'])} | {_pct(wf['cagr'])} | {_pct(wf['max_dd'])} | – | "
          "metà e metà dei due walk-forward |")
    w("")
    w("### T5. Vantaggio contro il caso")
    w("")
    w("| Strategia | Differenza di Sharpe vs S&P 500 (mensile) | Intervallo 5-95% | Ricampionamenti con differenza ≤ 0 | Sharpe modello vettoriale | p tempismo casuale |")
    w("|---|---|---|---|---|---|")
    for f in report["families"].values():
        b, sh = f["bootstrap"], f["shift"]
        w(f"| {f['label']} | {_num(b['obs'])} | {_num(b['lo'])} … {_num(b['hi'])} | {_pct(b['p_le0'], 0)} | "
          f"{_num(sh['vector_sharpe'])} | {_num(sh['p'], 3)} |")
    for e in report["ensembles"].values():
        b = e["bootstrap"]
        w(f"| {e['label']} | {_num(b['obs'])} | {_num(b['lo'])} … {_num(b['hi'])} | {_pct(b['p_le0'], 0)} | – | – |")
    w("")
    w("Bootstrap a blocchi di 12 mesi, appaiato con il benchmark. \"p tempismo casuale\": quota di "
      "spostamenti circolari casuali della stessa sequenza di posizioni (almeno un anno) con Sharpe "
      "uguale o migliore; misura se conta *quando* la regola è investita, a parità di esposizione e "
      "numero di cambi. Con 7 famiglie, la soglia corretta per i test multipli (Bonferroni) è 0,05/7 ≈ 0,007.")
    w("")
    w("### T6. Regimi obbligatori: rendimento nella finestra (esposizione azionaria media)")
    w("")
    names = [r[0] for r in REGIMES]
    bh_reg = report["benchmarks"]["bh"]["regimes"]
    w("| Strategia | " + " | ".join(names) + " | Finestre positive | Meglio dell'S&P 500 |")
    w("|---|" + "---|" * (len(names) + 2))
    for label, r in _rows(report):
        cells = [f"{_pct(r['regimes'][n]['ret'], 1, True)} ({_pct(r['regimes'][n]['exposure'], 0)})" for n in names]
        pos = sum(1 for n in names if r["regimes"][n]["ret"] > 0)
        better = sum(1 for n in names if r["regimes"][n]["ret"] > bh_reg[n]["ret"])
        w(f"| {label} | " + " | ".join(cells) + f" | {pos}/{len(names)} | {better}/{len(names)} |")
    w("")
    w("Finestre: " + "; ".join(f"{n} = {a} → {b}" for n, a, b in REGIMES) + ".")
    w("")
    w("### T7. Cali dell'S&P 500 oltre il 20% (total return, chiusure giornaliere)")
    w("")
    for i, ep in enumerate(m["episodes"]):
        rec = ep["recovery"] or "non ancora"
        w(f"**Episodio {i + 1}**: picco {ep['peak']}, minimo {ep['trough']} ({_pct(ep['depth'])}), "
          f"recupero del picco {rec}.")
        w("")
        w("| Strategia | Rendimento picco→minimo | Calo max nell'episodio | Esposizione al picco → al minimo | Uscita: mesi dopo il picco (S&P a quel punto) | Rientro: mesi dopo il minimo | Recupero: mesi dal picco |")
        w("|---|---|---|---|---|---|---|")
        for label, r in _rows(report):
            v = r["episodes"][i]
            ex = _months_txt(v["exit"]) if v["exit"] is not None else "nessuna"
            if isinstance(v["exit"], float) and v["exit_bench"] is not None:
                ex += f" ({_pct(v['exit_bench'], 1, True)})"
            re_ = _num(v["reentry"], 1) if v["reentry"] is not None else ("–" if not isinstance(v["exit"], float) else "non ancora")
            w(f"| {label} | {_pct(v['ret_pt'], 1, True)} | {_pct(v['own_dd'])} | "
              f"{_pct(v['exp_peak'], 0)} → {_pct(v['exp_trough'], 0)} | {ex} | {re_} | "
              f"{_months_txt(v['recovery'])} |")
        w("")
    w("\"Uscita\": primo giorno in cui l'esposizione azionaria scende sotto la metà di quella al "
      "picco. \"Recupero\": mesi dal picco dell'S&P 500 a quando la strategia torna al valore che "
      "aveva quel giorno (0 = non è mai scesa sotto).")
    w("")
    w("### T8. Rendimento per anno solare")
    w("")
    rows = _rows(report)
    w("| Anno | " + " | ".join(label for label, _ in rows) + " |")
    w("|---|" + "---|" * len(rows))
    years = sorted(report["benchmarks"]["bh"]["years"])
    for y in years:
        w(f"| {y} | " + " | ".join(_pct(r["years"].get(y), 1, True) for _, r in rows) + " |")
    w("| Quota max di un anno | " + " | ".join(
        f"{_pct(r['max_share'], 0) if np.isfinite(r['max_share']) else 'totale ≤ 0'} ({r['max_share_year']})"
        for _, r in rows) + " |")
    w("")
    w("Il primo e l'ultimo anno sono parziali. La quota è la parte del rendimento logaritmico totale "
      "dovuta a quell'anno.")
    w("")
    w("### T9. Dopo la pubblicazione (configurazione della fonte, nessuna scelta sui dati)")
    w("")
    w("| Strategia | Da | CAGR | Sharpe | Calo max | S&P 500 CAGR | S&P 500 Sharpe | S&P 500 calo max |")
    w("|---|---|---|---|---|---|---|---|")
    for f in report["families"].values():
        p = f["post_publication"]
        if p:
            w(f"| {f['label']} | {p['from']} | {_pct(p['strategy']['cagr'])} | {_num(p['strategy']['sharpe'])} | "
              f"{_pct(p['strategy']['max_dd'])} | {_pct(p['bh']['cagr'])} | {_num(p['bh']['sharpe'])} | "
              f"{_pct(p['bh']['max_dd'])} |")
    w("")
    w("### T10. Criteri di promozione")
    w("")
    w("| Strategia | 1. Sharpe walk-forward > S&P 500 | 2. CAGR > 0 con 0,30% | 3. Positiva in ≥ 3 regimi | 4. Parametri stabili | 5. Nessun anno > 50% | Esito (lettura letterale) | 3 bis. Meglio dell'S&P 500 in ≥ 3 regimi | Esito con la lettura relativa |")
    w("|---|---|---|---|---|---|---|---|---|")
    ctrl = dict(report["benchmarks"]["6040"], label="Controllo: 60/40 fisso (nessun timing, nessun parametro)")
    for group in ("control", "families", "ensembles"):
        for f in ([ctrl] if group == "control" else report[group].values()):
            c = f["criteria"]
            w(f"| {f['label']} | {_yes(c['c1'])} | {_yes(c['c2'])} | {_yes(c['c3'])} ({c['positives']}/7) | "
              f"{_yes(c['c4'])} | {_yes(c['c5'])} | **{c['verdict']}** | {_yes(c['c3_rel'])} ({c['better']}/7) | "
              f"{c['verdict_rel']} |")
    w("")
    w("Il criterio 3 è applicato alla lettera (rendimento sopra zero nella finestra). La lettura "
      "relativa (rendimento sopra quello dell'S&P 500 nella stessa finestra) è solo informazione: "
      "decidere quale vale spetta all'utente.")
    w("")
    w("### Dati di controllo")
    w("")
    for line in data_checks:
        w(f"- {line}")
    w("")
    return "\n".join(L)


def data_checks(raw: pd.DataFrame, px: pd.DataFrame) -> list[str]:
    out = []
    for name, ticker in TICKERS.items():
        s = raw[name].dropna()
        out.append(f"{name} = `{ticker}` su Yahoo (chiusure rettificate per dividendi): {len(s)} giorni, "
                   f"{s.index[0].date()} → {s.index[-1].date()}.")
    for c in RISKY:
        r = px[c].pct_change().dropna()
        d = r.abs().idxmax()
        out.append(f"Massima variazione giornaliera di {c}: {_pct(float(r.loc[d]), 1, True)} il {d.date()}.")
    out.append(f"Tabella unita sui giorni di borsa dell'S&P 500: {len(px)} righe, "
               f"{px.index[0].date()} → {px.index[-1].date()}.")
    return out


def _jsonable(o):
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, list | tuple):
        return [_jsonable(v) for v in o]
    if isinstance(o, float | np.floating):
        return float(o) if np.isfinite(o) else None
    if isinstance(o, np.integer | np.bool_):
        return o.item()
    return o


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Ricerca di robustezza delle strategie (solo backtest).")
    ap.add_argument("--refresh", action="store_true", help="riscarica i prezzi da Yahoo")
    ap.add_argument("--cartella", type=Path, default=None, help="cartella delle istantanee dei prezzi")
    ap.add_argument("--md", type=Path, required=True, help="file Markdown con le tabelle")
    ap.add_argument("--json", type=Path, default=None, help="file JSON con i numeri grezzi")
    ap.add_argument("--bootstrap", type=int, default=2000)
    ap.add_argument("--spostamenti", type=int, default=1000)
    args = ap.parse_args(argv)
    t0 = time.time()
    px, raw, snap = load_prices(args.refresh, args.cartella)
    print(f"Prezzi: {snap} ({len(px)} righe, {px.index[0].date()} -> {px.index[-1].date()})")
    report = run_research(px, n_boot=args.bootstrap, n_shift=args.spostamenti)
    report["meta"]["snapshot"] = snap.name
    checks = data_checks(raw, px)
    checks.append(f"Istantanea dei prezzi: `{snap.name}`. Tempo di calcolo: {time.time() - t0:.0f} s.")
    args.md.write_text(render_markdown(report, checks), encoding="utf-8")
    if args.json:
        args.json.write_text(json.dumps(_jsonable(report), indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"Scritto {args.md} in {time.time() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
