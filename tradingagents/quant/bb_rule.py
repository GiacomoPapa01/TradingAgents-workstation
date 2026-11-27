"""Bollinger bounce rule for the demo bot (docs/BOT_SPEC.md sections 5 and 6).

Plugs into ``trade_sim.simulate`` as a ``Rule``: ``prepare`` adds causal
indicator columns, ``candidates`` lists the dips of one day, ``exit_reason``
flags the evening exits ("media" / "tempo"). Stops and targets are carried by
the ``sl_pct`` / ``tp_pct`` of each candidate, not decided here.

Pure computation: no network, no LLM, nothing about brokers.

Conventions: fractions, not percentages. The rolling standard deviation is the
population one (``ddof=0``), the same as ``indicators.bollinger``; ATR is
Wilder's (``indicators.atr``).
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
import pandas as pd

from tradingagents.quant import indicators as ind
from tradingagents.quant.trade_sim import OpenPosition

PRICE_COLUMNS = ("Open", "High", "Low", "Close")
INDICATOR_COLUMNS = ("mid", "sigma", "lower", "trend", "exit_mid", "atr", "sane")


def _whole(value, name: str) -> None:
    ok = (not isinstance(value, bool) and isinstance(value, (int, np.integer))
          and value >= 1)
    if not ok:
        raise ValueError(f"{name} deve essere un intero positivo (ricevuto {value!r}).")


def _positive(value, name: str) -> None:
    ok = (not isinstance(value, bool) and isinstance(value, (int, float, np.integer, np.floating))
          and math.isfinite(float(value)) and value > 0)
    if not ok:
        raise ValueError(f"{name} deve essere un numero finito positivo (ricevuto {value!r}).")


@dataclass(frozen=True)
class RuleParams:
    """Parameters of the rule; defaults are the fixed ones of the spec.

    ``min_target`` is the cost filter: twice the BASE round-trip cost (0.35%).
    It is fixed also in the stress scenario, so stress changes costs only.
    """

    bb_period: int = 20
    bb_k: float = 2.0
    trend_sma: int = 200
    exit_sma: int = 20
    atr_period: int = 14
    sl_atr: float = 2.5
    sl_min: float = 0.015
    sl_max: float = 0.04
    tp_min: float = 0.01
    tp_max: float = 0.05
    max_hold: int = 15
    min_target: float = 0.007
    max_daily_move: float = 0.15

    def __post_init__(self) -> None:
        for name in ("bb_period", "trend_sma", "exit_sma", "atr_period", "max_hold"):
            _whole(getattr(self, name), name)
        for name in ("bb_k", "sl_atr", "sl_min", "sl_max", "tp_min", "tp_max", "max_daily_move"):
            _positive(getattr(self, name), name)
        if not (isinstance(self.min_target, (int, float)) and not isinstance(self.min_target, bool)
                and math.isfinite(self.min_target) and self.min_target >= 0):
            raise ValueError(f"min_target deve essere un numero finito non negativo "
                             f"(ricevuto {self.min_target!r}).")
        if self.sl_min > self.sl_max:
            raise ValueError("sl_min non può superare sl_max.")
        if self.tp_min > self.tp_max:
            raise ValueError("tp_min non può superare tp_max.")


@dataclass(frozen=True)
class Candidate:
    ticker: str
    date: pd.Timestamp
    close: float
    lower: float
    mid: float
    sigma: float
    atr: float
    sl_pct: float
    tp_pct: float
    depth: float  # (lower - close) / sigma: how far below the band, in sigmas


def _clamp(x: float, lo: float, hi: float) -> float:
    return min(max(x, lo), hi)


class _DipRule:
    """Shared preparation, exit and candidate construction."""

    def __init__(self, params: RuleParams | None = None) -> None:
        self.params = params or RuleParams()

    # -- Rule protocol --------------------------------------------------------------------
    def prepare(self, ohlcv: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        keep = [c for c in (*PRICE_COLUMNS, "Volume") if c in ohlcv.columns]
        df = ohlcv[keep].copy()
        close = df["Close"].astype(float)
        bands = ind.bollinger(close, p.bb_period, p.bb_k)  # population std (ddof=0)
        df["mid"] = bands["mid"]
        df["sigma"] = close.rolling(p.bb_period).std(ddof=0)
        df["lower"] = bands["lower"]
        df["trend"] = ind.sma(close, p.trend_sma)
        df["exit_mid"] = ind.sma(close, p.exit_sma)
        df["atr"] = ind.atr(df["High"].astype(float), df["Low"].astype(float), close, p.atr_period)

        prev = close.shift(1)
        finite = np.isfinite(df[list(PRICE_COLUMNS)].astype(float)).all(axis=1)
        move = (close / prev - 1.0).abs()
        sane = finite & (move <= p.max_daily_move)
        if "Volume" in df.columns:
            sane &= ~((df["Volume"] == 0) & (close == prev))
        df["sane"] = sane.fillna(False).astype(bool)

        base = self._base_mask(df)
        df["bb_signal"] = (base & (close < df["lower"])).astype(bool)
        df["dip_signal"] = (base & (close < df["exit_mid"])).astype(bool)
        return df

    def _base_mask(self, df: pd.DataFrame) -> pd.Series:
        """Conditions shared by both rules: sane bar, above the trend, enough room to the mean."""
        close = df["Close"]
        target = (df["mid"] - close) / close
        ok = (df["sane"] & (close > df["trend"]) & (target >= self.params.min_target)
              & (df["sigma"] > 0) & df["atr"].notna() & (df["atr"] > 0) & df["exit_mid"].notna())
        return ok.fillna(False).astype(bool)

    def exit_reason(self, row: pd.Series, position: OpenPosition) -> str | None:
        close, exit_mid = float(row["Close"]), float(row["exit_mid"])
        if math.isfinite(exit_mid) and math.isfinite(close) and close > exit_mid:
            return "media"
        if position.bars_held >= self.params.max_hold:
            return "tempo"
        return None

    # -- helpers ----------------------------------------------------------------------------
    @staticmethod
    def _position_at(df: pd.DataFrame, date: pd.Timestamp) -> int | None:
        """Row position of ``date`` in ``df`` (never looks at later rows), or None."""
        n = df.index.searchsorted(date, side="right")
        if n == 0 or df.index[n - 1] != date:
            return None
        return int(n - 1)

    def _build(self, ticker: str, df: pd.DataFrame, i: int, depth: float | None = None) -> Candidate:
        p = self.params
        close = float(df["Close"].iat[i])
        mid, sigma = float(df["mid"].iat[i]), float(df["sigma"].iat[i])
        lower, atr = float(df["lower"].iat[i]), float(df["atr"].iat[i])
        return Candidate(
            ticker=ticker, date=df.index[i], close=close, lower=lower, mid=mid, sigma=sigma, atr=atr,
            sl_pct=_clamp(p.sl_atr * atr / close, p.sl_min, p.sl_max),
            tp_pct=_clamp((mid - close) / close, p.tp_min, p.tp_max),
            depth=(lower - close) / sigma if depth is None else depth,
        )


class BollingerRule(_DipRule):
    """Buy the close below the lower band while above the 200-day average."""

    def candidates(self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp) -> list[Candidate]:
        out = []
        for tk in sorted(frames):
            df = frames[tk]
            i = self._position_at(df, date)
            if i is not None and bool(df["bb_signal"].iat[i]):
                out.append(self._build(tk, df, i))
        return out


def _uniform(seed: int, ticker: str, date: pd.Timestamp, salt: str) -> float:
    """Deterministic number in [0, 1) for (seed, ticker, date): independent of visiting order."""
    key = f"{seed}|{ticker}|{pd.Timestamp(date).date().isoformat()}|{salt}".encode()
    return int.from_bytes(hashlib.blake2b(key, digest_size=8).digest(), "big") / 2.0**64


class RandomDipRule(_DipRule):
    """Control rule: buys random dips (below the 20-day mean) with a per-instrument probability.

    Same preparation, exits, stop and target formulas as ``BollingerRule``.
    The draw for a (ticker, date) is a hash of the seed, so a given seed gives
    the same candidates whatever the order instruments are visited in.
    """

    def __init__(self, params: RuleParams | None, probabilities: Mapping[str, float], seed: int) -> None:
        super().__init__(params)
        probs = {}
        for tk, v in probabilities.items():
            if isinstance(v, bool) or not isinstance(v, (int, float, np.integer, np.floating)) \
                    or not math.isfinite(float(v)) or not 0.0 <= float(v) <= 1.0:
                raise ValueError(f"Probabilità non valida per {tk}: {v!r} (serve un numero in [0, 1]).")
            probs[tk] = float(v)
        self.probabilities = probs
        self.seed = int(seed)

    def candidates(self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp) -> list[Candidate]:
        out = []
        for tk in sorted(frames):
            prob = self.probabilities.get(tk, 0.0)
            df = frames[tk]
            i = self._position_at(df, date)
            if prob <= 0.0 or i is None or not bool(df["dip_signal"].iat[i]):
                continue
            if _uniform(self.seed, tk, date, "take") < prob:
                out.append(self._build(tk, df, i, depth=_uniform(self.seed, tk, date, "depth")))
        return out


def _count(prepared: pd.DataFrame, column: str, start, end) -> int:
    window = prepared.loc[pd.Timestamp(start):pd.Timestamp(end), column]
    return int(window.sum())


def raw_signal_days(prepared: pd.DataFrame, start, end) -> int:
    """Days in ``[start, end]`` on which ``BollingerRule`` produces a candidate."""
    return _count(prepared, "bb_signal", start, end)


def eligible_dip_days(prepared: pd.DataFrame, start, end) -> int:
    """Days in ``[start, end]`` on which ``RandomDipRule`` could produce a candidate (p = 1).

    Sane bar, close below the 20-day mean and above the trend, enough room to
    the mean (``min_target``), finite indicators. This is the pool the random
    control draws from, so ``raw_signal_days / eligible_dip_days`` is the
    probability that matches the Bollinger rule's number of signals.
    """
    return _count(prepared, "dip_signal", start, end)
