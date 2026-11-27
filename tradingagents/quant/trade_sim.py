"""Per-trade backtest simulator (long only, daily bars, EUR budget).

Phase 2 of the demo-only bot (docs/BOT_SPEC.md sections 6, 7, 8, 11, 13).
Pure computation: no network, no LLM, nothing about brokers or orders.

Events of one day ``t``, always in this order (spec section 6):

1. open of ``t``: sells flagged at the previous close, then the buys decided at
   the previous close (gap guard, then the hard limits);
2. during ``t``: stop / target from Low and High (stop wins if both are touched);
3. close of ``t``: bars held, exit flags, mark to market, breaker, candidates,
   selection of tomorrow's buys.

The simulator enforces the hard limits by itself (number of positions, size
per position, budget cap, minimum order, cash), whatever the selector proposes.

Conventions: fractions, not percentages (``0.01`` is 1%); ``max_drawdown`` in
the metrics is a positive fraction of the peak equity.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import reduce
from typing import Any, Protocol

import numpy as np
import pandas as pd

from tradingagents.quant import metrics as qm

OHLC = ("Open", "High", "Low", "Close")

TRADE_COLUMNS = [
    "ticker", "signal_date", "entry_date", "exit_date", "fill", "exit_price", "units",
    "cost_eur", "fees_eur", "slippage_eur", "pnl_eur", "ret_net", "days", "reason",
    "open_at_end",
]


@dataclass(frozen=True)
class CostModel:
    """Fee on the EUR notional of each side; slippage worsens the execution price."""

    fee_per_side: float = 0.0015
    slippage_per_side: float = 0.00025

    @property
    def round_trip(self) -> float:
        return 2.0 * (self.fee_per_side + self.slippage_per_side)


BASE_COSTS = CostModel(fee_per_side=0.0015, slippage_per_side=0.00025)  # 0.35% round trip
STRESS_COSTS = CostModel(fee_per_side=0.0015, slippage_per_side=0.0005)  # 0.40% round trip
OPTIMISTIC_COSTS = CostModel(fee_per_side=0.0, slippage_per_side=0.0005)  # 0.10%, informative only


@dataclass(frozen=True)
class EntryOrder:
    """Decided at the close of ``signal_date``, executed at the next open."""

    ticker: str
    signal_date: pd.Timestamp
    signal_close: float
    size_eur: float
    sl_pct: float
    tp_pct: float
    rank: float = 0.0


@dataclass(frozen=True)
class Rejection:
    ticker: str
    reason: str


@dataclass
class OpenPosition:
    ticker: str
    signal_date: pd.Timestamp
    entry_date: pd.Timestamp
    fill: float  # native currency, slippage included
    units: float
    cost_eur: float  # notional in EUR at entry, fee excluded
    fee_in_eur: float
    slippage_in_eur: float
    sl_price: float
    tp_price: float
    sl_pct: float
    tp_pct: float
    bars_held: int = 0
    pending_exit: str | None = None
    last_close: float = 0.0
    last_fx: float = 1.0
    last_date: pd.Timestamp | None = None
    last_value_eur: float = 0.0


@dataclass(frozen=True)
class Limits:
    budget_eur: float
    max_positions: int
    max_position_eur: float
    min_order_eur: float


@dataclass(frozen=True)
class BookView:
    """Read-only snapshot given to the selector at the close of ``date``."""

    date: pd.Timestamp
    cash: float
    equity: float
    exposure_eur: float
    positions: tuple[OpenPosition, ...]  # copies
    pending_exit: frozenset[str]
    pending_entry: frozenset[str]
    pending_entry_eur: float
    frames: Mapping[str, pd.DataFrame]  # prepared frames, rows <= date only
    fx: Mapping[str, float]  # last known EUR value of one unit of each currency
    limits: Limits


class Rule(Protocol):
    def prepare(self, ohlcv: pd.DataFrame) -> pd.DataFrame: ...

    def candidates(self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp) -> list: ...

    def exit_reason(self, row: pd.Series, position: OpenPosition) -> str | None: ...


class Selector(Protocol):
    def select(
        self, candidates: list, book: BookView, date: pd.Timestamp
    ) -> tuple[list[EntryOrder], list[Rejection]]: ...


class Breaker(Protocol):
    @property
    def halted(self) -> bool: ...

    def update(
        self, date: pd.Timestamp, capital_eur: float, closed_trades: list[dict], exposure_eur: float
    ) -> Any: ...


# --------------------------------------------------------------------------------------
# Result
# --------------------------------------------------------------------------------------


@dataclass
class TradeSimResult:
    trades: pd.DataFrame
    equity: pd.Series
    exposure: pd.Series
    rejected: pd.DataFrame
    halts: list[dict] = field(default_factory=list)
    budget_eur: float = 1000.0
    drift: dict[str, float] = field(default_factory=dict)  # mean daily simple return per ticker

    def metrics(
        self, market_equity: pd.Series | None = None, include_open_at_end: bool = True
    ) -> dict:
        t = self.trades
        if not include_open_at_end and len(t):
            t = t[~t["open_at_end"]]
        n = len(t)
        out: dict[str, Any] = {"n_trades": n, "n_open_at_end": int(self.trades["open_at_end"].sum())}
        if n:
            pnl, ret = t["pnl_eur"], t["ret_net"]
            wins, losses = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
            drift = t["ticker"].map(self.drift).fillna(0.0)
            out.update(
                win_rate=float((pnl > 0).mean()),
                expectancy_pct=float(ret.mean()),
                excess_pct=float((ret - drift * t["days"]).mean()),
                profit_factor=float(wins / losses) if losses > 0 else (math.inf if wins > 0 else math.nan),
                pnl_eur=float(pnl.sum()),
                pnl_by_year={int(y): float(v) for y, v in pnl.groupby(t["exit_date"].dt.year).sum().items()},
                by_instrument={
                    str(tk): {"n_trades": int(len(g)), "mean_ret_net": float(g["ret_net"].mean()),
                              "pnl_eur": float(g["pnl_eur"].sum())}
                    for tk, g in t.groupby("ticker")
                },
                exit_reasons={str(k): int(v) for k, v in t["reason"].value_counts().items()},
            )
        else:
            nan = math.nan
            out.update(win_rate=nan, expectancy_pct=nan, excess_pct=nan, profit_factor=nan,
                       pnl_eur=0.0, pnl_by_year={}, by_instrument={}, exit_reasons={})
        eq = self.equity
        out["cagr"] = qm.cagr(eq) if len(eq) >= 2 else math.nan
        dd = qm.max_drawdown(eq) if len(eq) else math.nan
        out["max_drawdown"] = -dd if dd == dd else math.nan
        frac = (self.exposure / self.equity.replace(0, np.nan)).dropna()
        out["avg_exposure_fraction"] = float(frac.mean()) if len(frac) else math.nan
        if market_equity is not None and len(market_equity) >= 2:
            out["market_cagr"] = qm.cagr(market_equity)
            matched = exposure_matched(market_equity, out["avg_exposure_fraction"])
            out["market_cagr_matched"] = qm.cagr(matched)
        return out


# --------------------------------------------------------------------------------------
# Benchmarks
# --------------------------------------------------------------------------------------


def _eur_close(df: pd.DataFrame, fx: pd.Series | None) -> pd.Series:
    close = df["Close"].astype(float)
    return close * _fx_on(close.index, fx)


def _fx_on(index: pd.DatetimeIndex, fx: pd.Series | None) -> pd.Series:
    """EUR value of one currency unit on each date of ``index`` (forward filled, default 1)."""
    if fx is None or len(fx) == 0:
        return pd.Series(1.0, index=index)
    s = fx.astype(float).sort_index()
    s = s.reindex(s.index.union(index)).ffill().bfill()
    return s.reindex(index).fillna(1.0)


def market_benchmark(
    data: Mapping[str, pd.DataFrame],
    fx: Mapping[str, pd.Series] | None,
    start: str,
    end: str,
    budget_eur: float = 1000.0,
) -> pd.Series:
    """Equal-weight basket of the instruments with a price on each date.

    Rebalanced on the first date of each month, valued in EUR, no costs. An
    instrument joins at the first rebalance after its first price.
    """
    t0, t1 = pd.Timestamp(start), pd.Timestamp(end)
    cols = {tk: _eur_close(df.sort_index(), (fx or {}).get(tk)) for tk, df in data.items()}
    prices = pd.DataFrame(cols).sort_index()
    prices = prices.loc[(prices.index >= t0) & (prices.index <= t1)]
    if prices.empty:
        return pd.Series(dtype=float)
    prices = prices.ffill()  # available from the first price on; holidays carry the last price
    units = pd.Series(0.0, index=prices.columns)
    values, last_month = [], None
    for date, row in prices.iterrows():
        held = units.mul(row.fillna(0.0)).sum() if values else budget_eur
        month = (date.year, date.month)
        if month != last_month:
            avail = row.notna()
            units = pd.Series(0.0, index=prices.columns)
            if avail.any():
                units[avail] = held / avail.sum() / row[avail]
            else:
                units[:] = 0.0
            last_month = month
        values.append(float(units.mul(row.fillna(0.0)).sum()) if units.any() else held)
    return pd.Series(values, index=prices.index, name="market")


def exposure_matched(market_equity: pd.Series, fraction: float) -> pd.Series:
    """Market daily returns scaled by the constant ``fraction`` and compounded."""
    m = market_equity.astype(float)
    r = m.pct_change().fillna(0.0) * float(fraction)
    return float(m.iloc[0]) * (1.0 + r).cumprod()


# --------------------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------------------


@dataclass
class _Bars:
    index: pd.DatetimeIndex
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    fx: np.ndarray
    lookup: dict

    @classmethod
    def build(cls, df: pd.DataFrame, fx: pd.Series | None) -> _Bars:
        idx = pd.DatetimeIndex(df.index)
        a = {c: df[c].to_numpy(dtype=float) for c in OHLC}
        return cls(idx, a["Open"], a["High"], a["Low"], a["Close"],
                   _fx_on(idx, fx).to_numpy(dtype=float), {d: i for i, d in enumerate(idx)})


class _Sim:
    def __init__(self, frames, bars, rule, selector, costs, limits, breaker):
        self.frames, self.bars, self.rule, self.selector = frames, bars, rule, selector
        self.costs, self.limits, self.breaker = costs, limits, breaker
        self.cash = limits.budget_eur
        self.open: dict[str, OpenPosition] = {}
        self.pending: list[EntryOrder] = []
        self.trades: list[dict] = []
        self.rejected: list[dict] = []
        self.halts: list[dict] = []
        self._new_closed: list[dict] = []
        self._was_halted = False

    # -- helpers -----------------------------------------------------------------------
    def _reject(self, date, ticker, reason):
        self.rejected.append({"date": date, "ticker": ticker, "reason": reason})

    def _exposure(self) -> float:
        return float(sum(max(p.cost_eur, p.last_value_eur) for p in self.open.values()))

    def _sell(self, pos: OpenPosition, ref: float, date, reason: str, fx: float, days: int,
              exit_date=None, open_at_end: bool = False) -> None:
        c = self.costs
        price = ref * (1.0 - c.slippage_per_side)
        proceeds = pos.units * price * fx
        fee_out = c.fee_per_side * proceeds
        slip_out = pos.units * (ref - price) * fx
        self.cash += proceeds - fee_out
        pnl = proceeds - fee_out - pos.cost_eur - pos.fee_in_eur
        row = {
            "ticker": pos.ticker, "signal_date": pos.signal_date, "entry_date": pos.entry_date,
            "exit_date": exit_date if exit_date is not None else date, "fill": pos.fill,
            "exit_price": price, "units": pos.units, "cost_eur": pos.cost_eur,
            "fees_eur": pos.fee_in_eur + fee_out, "slippage_eur": pos.slippage_in_eur + slip_out,
            "pnl_eur": pnl, "ret_net": pnl / pos.cost_eur, "days": days, "reason": reason,
            "open_at_end": open_at_end,
        }
        self.trades.append(row)
        self._new_closed.append(row)
        del self.open[pos.ticker]

    # -- 1. open -----------------------------------------------------------------------
    def open_phase(self, date) -> None:
        for pos in list(self.open.values()):
            i = self.bars[pos.ticker].lookup.get(date)
            if i is not None and pos.pending_exit is not None:
                b = self.bars[pos.ticker]
                self._sell(pos, b.open[i], date, pos.pending_exit, b.fx[i], pos.bars_held)
        carried = []
        for order in self.pending:
            i = self.bars[order.ticker].lookup.get(date)
            if i is None:
                carried.append(order)
            else:
                self._fill(order, i, date)
        self.pending = carried

    def _fill(self, o: EntryOrder, i: int, date) -> None:
        b, lim, c = self.bars[o.ticker], self.limits, self.costs
        ref = float(b.open[i])
        if ref <= o.signal_close * (1 - o.sl_pct) or ref >= o.signal_close * (1 + o.tp_pct):
            return self._reject(date, o.ticker, "salto in apertura")
        if o.ticker in self.open:
            return self._reject(date, o.ticker, "duplicato")
        if len(self.open) >= lim.max_positions:
            return self._reject(date, o.ticker, "posti")
        size = min(o.size_eur, lim.max_position_eur, lim.budget_eur - self._exposure())
        if not size >= lim.min_order_eur:
            return self._reject(date, o.ticker, "tetto")
        fee = c.fee_per_side * size
        if size + fee > self.cash + 1e-9:
            return self._reject(date, o.ticker, "liquidità")
        fill = ref * (1 + c.slippage_per_side)
        fx = float(b.fx[i])
        units = size / (fill * fx)
        self.cash -= size + fee
        self.open[o.ticker] = OpenPosition(
            ticker=o.ticker, signal_date=o.signal_date, entry_date=date, fill=fill, units=units,
            cost_eur=size, fee_in_eur=fee, slippage_in_eur=units * (fill - ref) * fx,
            sl_price=fill * (1 - o.sl_pct), tp_price=fill * (1 + o.tp_pct),
            sl_pct=o.sl_pct, tp_pct=o.tp_pct, last_close=fill, last_fx=fx, last_date=date,
            last_value_eur=size,
        )

    # -- 2. during the day ---------------------------------------------------------------
    def intraday(self, date) -> None:
        for pos in list(self.open.values()):
            b = self.bars[pos.ticker]
            i = b.lookup.get(date)
            if i is None:
                continue
            fresh = pos.entry_date == date  # bought at this open: no open-gap checks
            o, h, lo, fx = b.open[i], b.high[i], b.low[i], b.fx[i]
            if not fresh and o <= pos.sl_price:
                ref, why = o, "stop"
            elif lo <= pos.sl_price:
                ref, why = pos.sl_price, "stop"
            elif not fresh and o >= pos.tp_price:
                ref, why = o, "target"
            elif h >= pos.tp_price:
                ref, why = pos.tp_price, "target"
            else:
                continue
            self._sell(pos, ref, date, why, fx, pos.bars_held + 1)

    # -- 3. close ------------------------------------------------------------------------
    def close_phase(self, date) -> None:
        for pos in self.open.values():
            b = self.bars[pos.ticker]
            i = b.lookup.get(date)
            if i is None:
                continue
            pos.bars_held += 1
            pos.last_close, pos.last_fx, pos.last_date = float(b.close[i]), float(b.fx[i]), date
            pos.last_value_eur = pos.units * pos.last_close * pos.last_fx
            pos.pending_exit = self.rule.exit_reason(self.frames[pos.ticker].iloc[i], replace(pos))

    def equity(self) -> float:
        return self.cash + float(sum(p.last_value_eur for p in self.open.values()))

    def liquidate(self) -> None:
        for pos in list(self.open.values()):
            self._sell(pos, pos.last_close, pos.last_date, "fine periodo", pos.last_fx,
                       pos.bars_held, exit_date=pos.last_date, open_at_end=True)

    def select(self, date, equity: float, exposure: float) -> None:
        if self.breaker is not None:
            self.breaker.update(date, equity, list(self._new_closed), exposure)
            self._new_closed = []
            halted = bool(self.breaker.halted)
            if halted and not self._was_halted:
                self.halts.append({"date": date, "capital_eur": equity, "exposure_eur": exposure})
            self._was_halted = halted
        else:
            self._new_closed = []
            halted = False
        queued = {o.ticker for o in self.pending}
        eligible = {
            tk: self._upto(tk, date) for tk in sorted(self.frames)
            if tk not in self.open and tk not in queued and date in self.bars[tk].lookup
        }
        cands = self.rule.candidates(eligible, date) if eligible else []
        if not cands:
            return
        if halted:
            for cand in cands:
                self._reject(date, getattr(cand, "ticker", str(cand)), "interruttore")
            return
        book = BookView(
            date=date, cash=self.cash, equity=equity, exposure_eur=exposure,
            positions=tuple(replace(p) for p in self.open.values()),
            pending_exit=frozenset(t for t, p in self.open.items() if p.pending_exit),
            pending_entry=frozenset(queued),
            pending_entry_eur=float(sum(o.size_eur for o in self.pending)),
            frames={tk: self._upto(tk, date) for tk in self.frames},
            fx={tk: float(b.fx[max(b.index.searchsorted(date, side="right") - 1, 0)])
                for tk, b in self.bars.items()},
            limits=self.limits,
        )
        orders, rejections = self.selector.select(cands, book, date)
        for r in rejections:
            self._reject(date, r.ticker, r.reason)
        for o in orders:
            if o.ticker not in self.bars:
                self._reject(date, o.ticker, "sconosciuto")
            elif not (o.size_eur > 0 and o.sl_pct > 0 and o.tp_pct > 0
                      and math.isfinite(o.size_eur) and o.signal_close > 0):
                self._reject(date, o.ticker, "ordine non valido")
            elif o.ticker in self.open or o.ticker in {p.ticker for p in self.pending}:
                self._reject(date, o.ticker, "duplicato")
            else:
                self.pending.append(o)

    def _upto(self, tk: str, date) -> pd.DataFrame:
        n = self.bars[tk].index.searchsorted(date, side="right")
        return self.frames[tk].iloc[:n]


def simulate(
    data: Mapping[str, pd.DataFrame],
    rule: Rule,
    selector: Selector,
    *,
    costs: CostModel = BASE_COSTS,
    start: str,
    end: str,
    fx: Mapping[str, pd.Series] | None = None,
    budget_eur: float = 1000.0,
    max_positions: int = 3,
    max_position_eur: float = 300.0,
    min_order_eur: float = 100.0,
    breaker: Breaker | None = None,
) -> TradeSimResult:
    """Run the rule day by day; see the module docstring for the order of events."""
    t0, t1 = pd.Timestamp(start), pd.Timestamp(end)
    if t1 < t0:
        raise ValueError("end precedes start")
    frames: dict[str, pd.DataFrame] = {}
    bars: dict[str, _Bars] = {}
    for tk in sorted(data):
        prepared = rule.prepare(data[tk].sort_index())
        missing = [c for c in OHLC if c not in prepared.columns]
        if missing:
            raise ValueError(f"{tk}: prepare() lost columns {missing}")
        frames[tk] = prepared
        bars[tk] = _Bars.build(prepared, (fx or {}).get(tk))
    drift = {}
    for tk, f in frames.items():
        r = f["Close"].loc[t0:t1].astype(float).pct_change().dropna()
        drift[tk] = float(r.mean()) if len(r) else 0.0

    all_dates = reduce(lambda a, b: a.union(b), [b.index for b in bars.values()]) if bars else None
    dates = [] if all_dates is None else [d for d in all_dates if t0 <= d <= t1]
    limits = Limits(budget_eur, max_positions, max_position_eur, min_order_eur)
    sim = _Sim(frames, bars, rule, selector, costs, limits, breaker)

    eq, ex = [], []
    for k, date in enumerate(dates):
        sim.open_phase(date)
        sim.intraday(date)
        sim.close_phase(date)
        exposure = sim._exposure()
        if k == len(dates) - 1:
            sim.liquidate()
            equity = sim.equity()
        else:
            equity = sim.equity()
            sim.select(date, equity, exposure)
        eq.append(equity)
        ex.append(exposure)

    trades = pd.DataFrame(sim.trades, columns=TRADE_COLUMNS)
    for col in ("signal_date", "entry_date", "exit_date"):
        trades[col] = pd.to_datetime(trades[col])
    trades["open_at_end"] = trades["open_at_end"].astype(bool)
    rejected = pd.DataFrame(sim.rejected, columns=["date", "ticker", "reason"])
    idx = pd.DatetimeIndex(dates)
    return TradeSimResult(
        trades=trades, equity=pd.Series(eq, index=idx, dtype=float, name="equity"),
        exposure=pd.Series(ex, index=idx, dtype=float, name="exposure"), rejected=rejected,
        halts=sim.halts, budget_eur=budget_eur, drift=drift,
    )


__all__: Sequence[str] = [
    "BASE_COSTS", "OPTIMISTIC_COSTS", "STRESS_COSTS", "BookView", "Breaker", "CostModel", "EntryOrder", "Limits",
    "OpenPosition", "Rejection", "Rule", "Selector", "TradeSimResult", "exposure_matched",
    "market_benchmark", "simulate",
]
