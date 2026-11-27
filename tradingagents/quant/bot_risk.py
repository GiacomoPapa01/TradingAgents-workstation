"""Risk module of the demo bot (docs/BOT_SPEC.md section 7): hard limits, size, selector, breaker.

Pure computation: no network, no LLM, no broker import, no environment or file
reads. The hard limits are module constants; a ``RiskLimits`` can only lower
them, never raise them, and nothing outside the code can change that.

``RiskSelector`` plugs into ``trade_sim.simulate`` (and, later, into the bot's
evening decision); ``CircuitBreaker`` is the same object in the backtest and
in the bot.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
import pandas as pd

from tradingagents.quant.trade_sim import BookView, EntryOrder, Rejection

HARD_BUDGET_EUR = 1000.0
HARD_MAX_POSITIONS = 3
HARD_MAX_POSITION_EUR = 300.0
HARD_MAX_NEW_PER_DAY = 3
MIN_ORDER_EUR = 100.0

RESET_WORD = "RIATTIVA"


def _is_number(v) -> bool:
    return (not isinstance(v, bool) and isinstance(v, (int, float, np.integer, np.floating))
            and math.isfinite(float(v)))


def _is_whole(v) -> bool:
    return not isinstance(v, bool) and isinstance(v, (int, np.integer))


def _need(cond: bool, message: str) -> None:
    if not cond:
        raise ValueError(message)


@dataclass(frozen=True)
class RiskLimits:
    """Limits of the bot. Every value may be lowered; none may exceed the hard constants."""

    budget_eur: float = HARD_BUDGET_EUR
    max_positions: int = HARD_MAX_POSITIONS
    max_position_eur: float = HARD_MAX_POSITION_EUR
    max_new_per_day: int = HARD_MAX_NEW_PER_DAY
    position_fraction: float = 0.30
    min_order_eur: float = MIN_ORDER_EUR
    corr_window: int = 60
    corr_max: float = 0.80
    fx_margin: float = 0.02

    def __post_init__(self) -> None:
        _need(_is_number(self.budget_eur) and 0 < self.budget_eur <= HARD_BUDGET_EUR,
              f"budget_eur deve essere tra 0 (escluso) e {HARD_BUDGET_EUR:g} (ricevuto {self.budget_eur!r}).")
        _need(_is_whole(self.max_positions) and 1 <= self.max_positions <= HARD_MAX_POSITIONS,
              f"max_positions deve essere un intero tra 1 e {HARD_MAX_POSITIONS} "
              f"(ricevuto {self.max_positions!r}).")
        _need(_is_number(self.max_position_eur) and 0 < self.max_position_eur <= HARD_MAX_POSITION_EUR,
              f"max_position_eur deve essere tra 0 (escluso) e {HARD_MAX_POSITION_EUR:g} "
              f"(ricevuto {self.max_position_eur!r}).")
        _need(_is_whole(self.max_new_per_day) and 1 <= self.max_new_per_day <= HARD_MAX_NEW_PER_DAY,
              f"max_new_per_day deve essere un intero tra 1 e {HARD_MAX_NEW_PER_DAY} "
              f"(ricevuto {self.max_new_per_day!r}).")
        _need(_is_number(self.min_order_eur) and self.min_order_eur >= MIN_ORDER_EUR,
              f"min_order_eur non può essere sotto {MIN_ORDER_EUR:g} (ricevuto {self.min_order_eur!r}).")
        _need(_is_number(self.position_fraction) and 0 < self.position_fraction <= 1,
              f"position_fraction deve essere in (0, 1] (ricevuto {self.position_fraction!r}).")
        _need(_is_whole(self.corr_window) and self.corr_window >= 10,
              f"corr_window deve essere un intero di almeno 10 (ricevuto {self.corr_window!r}).")
        _need(_is_number(self.corr_max) and 0 < self.corr_max <= 1,
              f"corr_max deve essere in (0, 1] (ricevuto {self.corr_max!r}).")
        _need(_is_number(self.fx_margin) and 0 <= self.fx_margin <= 0.2,
              f"fx_margin deve essere in [0, 0.2] (ricevuto {self.fx_margin!r}).")


def size_eur(capital_eur: float, exposure_eur: float, limits: RiskLimits,
             already_allocated_eur: float = 0.0) -> float:
    """``min(fraction x min(budget, capital), max position, room under the budget)``, or 0.

    ``already_allocated_eur`` is what other orders of the same decision already
    use (orders accepted earlier that evening, entries waiting for the open).
    Below ``min_order_eur`` the order is not worth placing: returns 0.0.
    """
    if not (_is_number(capital_eur) and _is_number(exposure_eur) and _is_number(already_allocated_eur)):
        return 0.0
    if capital_eur <= 0:
        return 0.0
    room = limits.budget_eur - exposure_eur - already_allocated_eur
    size = min(limits.position_fraction * min(limits.budget_eur, capital_eur),
               limits.max_position_eur, room)
    return float(size) if size >= limits.min_order_eur else 0.0


def _returns(frame: pd.DataFrame, date: pd.Timestamp, window: int) -> pd.Series:
    """Daily close-to-close returns of the last ``window`` rows up to ``date`` (never later)."""
    n = frame.index.searchsorted(date, side="right")
    close = frame["Close"].iloc[max(n - window - 1, 0):n].astype(float)
    return close.pct_change().dropna().tail(window)


class RiskSelector:
    """Turns the day's candidates into entry orders within the limits.

    Order: deepest dip first (``candidate.depth``), then ticker. Rejections
    carry these reasons: ``posti`` (no free slot), ``limite giornaliero``,
    ``correlazione`` (60-day correlation above the limit with a position that
    stays, a queued entry or an order accepted the same evening), ``tetto``
    (size would be below the minimum order).

    Correlation is computed from daily close-to-close returns of the last
    ``corr_window`` rows up to ``date``, on the dates both instruments have.
    With fewer than ``corr_window - 5`` shared returns, with a missing frame or
    with a constant series the correlation is *unknown* and the candidate is
    allowed (the other limits still apply).
    """

    def __init__(self, limits: RiskLimits | None = None) -> None:
        self.limits = limits or RiskLimits()

    def select(self, candidates: list, book: BookView, date: pd.Timestamp
               ) -> tuple[list[EntryOrder], list[Rejection]]:
        lim = self.limits
        ordered = sorted(candidates, key=lambda c: (-float(c.depth), c.ticker))
        staying = [p.ticker for p in book.positions if p.ticker not in book.pending_exit]
        free = max(lim.max_positions - len(staying) - len(book.pending_entry), 0)
        quota = min(free, lim.max_new_per_day)
        held = sorted(set(staying) | set(book.pending_entry))

        orders: list[EntryOrder] = []
        rejections: list[Rejection] = []
        allocated = float(book.pending_entry_eur)
        cache: dict[str, pd.Series] = {}
        for c in ordered:
            if len(orders) >= quota:
                reason = "posti" if free <= lim.max_new_per_day else "limite giornaliero"
                rejections.append(Rejection(c.ticker, reason))
                continue
            others = held + [o.ticker for o in orders]
            if any(self._too_correlated(c.ticker, o, book, date, cache) for o in others):
                rejections.append(Rejection(c.ticker, "correlazione"))
                continue
            size = size_eur(book.equity, book.exposure_eur, lim, allocated)
            if size <= 0.0:
                rejections.append(Rejection(c.ticker, "tetto"))
                continue
            allocated += size
            orders.append(EntryOrder(
                ticker=c.ticker, signal_date=date, signal_close=float(c.close), size_eur=size,
                sl_pct=float(c.sl_pct), tp_pct=float(c.tp_pct), rank=float(c.depth)))
        return orders, rejections

    def _ret(self, ticker: str, book: BookView, date: pd.Timestamp, cache: dict) -> pd.Series | None:
        if ticker not in cache:
            frame = book.frames.get(ticker)
            cache[ticker] = None if frame is None or "Close" not in frame.columns else _returns(
                frame, date, self.limits.corr_window)
        return cache[ticker]

    def _too_correlated(self, a: str, b: str, book: BookView, date: pd.Timestamp, cache: dict) -> bool:
        ra, rb = self._ret(a, book, date, cache), self._ret(b, book, date, cache)
        if ra is None or rb is None:
            return False
        both = pd.concat([ra, rb], axis=1, join="inner").dropna()
        if len(both) < self.limits.corr_window - 5:
            return False
        x, y = both.iloc[:, 0].to_numpy(), both.iloc[:, 1].to_numpy()
        if np.std(x) == 0 or np.std(y) == 0:
            return False
        return bool(np.corrcoef(x, y)[0, 1] > self.limits.corr_max)


class CircuitBreaker:
    """Latching breaker: once halted it stays halted until ``reset("RIATTIVA")``.

    Halts when the drawdown from the high-water mark reaches ``dd_halt``, when
    ``max_losing_streak`` trades in a row close at a loss, when the exposure
    reaches ``budget_eur``, or when the capital is not a finite number.
    ``auto_reset_after=N`` is for backtest sensitivity only: after N updates
    while halted it resets itself as ``reset`` would.
    """

    def __init__(self, dd_halt: float = 0.07, max_losing_streak: int = 5,
                 budget_eur: float = 1000.0, auto_reset_after: int | None = None) -> None:
        _need(_is_number(dd_halt) and 0 < dd_halt < 1, f"dd_halt deve essere in (0, 1) (ricevuto {dd_halt!r}).")
        _need(_is_whole(max_losing_streak) and max_losing_streak >= 1,
              f"max_losing_streak deve essere un intero positivo (ricevuto {max_losing_streak!r}).")
        _need(_is_number(budget_eur) and budget_eur > 0,
              f"budget_eur deve essere positivo (ricevuto {budget_eur!r}).")
        _need(auto_reset_after is None or (_is_whole(auto_reset_after) and auto_reset_after >= 1),
              f"auto_reset_after deve essere None o un intero positivo (ricevuto {auto_reset_after!r}).")
        self.dd_halt = float(dd_halt)
        self.max_losing_streak = int(max_losing_streak)
        self.budget_eur = float(budget_eur)
        self.auto_reset_after = auto_reset_after
        self._halted = False
        self._reason: str | None = None
        self._hwm = self.budget_eur
        self._streak = 0
        self._last_capital = self.budget_eur
        self._halted_updates = 0

    # -- state ----------------------------------------------------------------------------
    @property
    def halted(self) -> bool:
        return self._halted

    @property
    def reason(self) -> str | None:
        return self._reason

    def state(self) -> dict:
        return {"halted": self._halted, "reason": self._reason, "hwm": self._hwm,
                "streak": self._streak, "last_capital": self._last_capital,
                "halted_updates": self._halted_updates}

    @classmethod
    def from_state(cls, state: Mapping, **params) -> CircuitBreaker:
        b = cls(**params)
        b._halted = bool(state.get("halted", False))
        b._reason = state.get("reason")
        b._hwm = float(state.get("hwm", b.budget_eur))
        b._streak = int(state.get("streak", 0))
        b._last_capital = float(state.get("last_capital", b._hwm))
        b._halted_updates = int(state.get("halted_updates", 0))
        return b

    # -- behaviour ------------------------------------------------------------------------
    def update(self, date: pd.Timestamp, capital_eur: float, closed_trades: list[dict],
               exposure_eur: float) -> str | None:
        """Feed one evening: trades closed since the last call, in exit order. Returns the reason if halted."""
        for t in closed_trades:
            pnl = t.get("pnl_eur") if isinstance(t, Mapping) else None
            self._streak = 0 if (_is_number(pnl) and pnl >= 0) else self._streak + 1

        finite_capital = _is_number(capital_eur)
        if finite_capital:
            self._last_capital = float(capital_eur)

        if self._halted:
            self._halted_updates += 1
            if self.auto_reset_after is not None and self._halted_updates >= self.auto_reset_after:
                self._clear(self._last_capital)
            else:
                if finite_capital:
                    self._hwm = max(self._hwm, float(capital_eur))
                return self._reason

        if not finite_capital:
            return self._latch("capitale non valido")
        self._hwm = max(self._hwm, float(capital_eur))
        drawdown = (self._hwm - capital_eur) / self._hwm if self._hwm > 0 else 0.0
        if drawdown >= self.dd_halt - 1e-12:
            return self._latch(f"drawdown {drawdown:.1%} dal massimo (soglia {self.dd_halt:.1%})")
        if self._streak >= self.max_losing_streak:
            return self._latch(f"{self._streak} trade in perdita di fila (soglia {self.max_losing_streak})")
        if _is_number(exposure_eur) and exposure_eur >= self.budget_eur - 1e-9:
            return self._latch(f"esposizione {exposure_eur:.2f} € al budget di {self.budget_eur:.0f} €")
        return None

    def _latch(self, reason: str) -> str:
        self._halted, self._reason, self._halted_updates = True, reason, 0
        return reason

    def _clear(self, capital: float) -> None:
        self._halted, self._reason, self._halted_updates = False, None, 0
        self._streak = 0
        self._hwm = float(capital)

    def reset(self, typed: str) -> None:
        """Release the latch. Only the exact word ``RIATTIVA`` works."""
        if typed != RESET_WORD:
            raise ValueError(f"Per riattivare scrivi esattamente {RESET_WORD}.")
        self._clear(self._last_capital)
