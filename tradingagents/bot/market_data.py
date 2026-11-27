"""Fresh daily bars for the evening decision (docs/BOT_SPEC.md sections 4 and 8).

Yahoo daily bars, dividend adjusted (``auto_adjust=True``), about 500 calendar days (enough for
the 200-day average), for the 11 ETFs of the universe plus EUR/USD. The fetch function is
injectable so that tests never touch the network.

The module refuses to produce data for a decision when it is before 19:00 Rome time (Yahoo gives a
partial bar dated today during the day) or when the EUR/USD bar is more than 3 days old.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import pandas as pd

from tradingagents.bot.config import (
    FX_YAHOO,
    ROME,
    UNIVERSE,
    BotConfig,
    BotError,
    decision_allowed,
    fx_problem,
)

HISTORY_CALENDAR_DAYS = 500
FX_MAX_AGE_DAYS = 3
OHLCV = ("Open", "High", "Low", "Close", "Volume")

FetchFn = Callable[[Sequence[str], date, date], Mapping[str, pd.DataFrame]]


def yahoo_fetch(symbols: Sequence[str], start: date, end: date) -> dict[str, pd.DataFrame]:
    """Daily bars from Yahoo through yfinance; a symbol that fails is simply left out."""
    import yfinance as yf

    out: dict[str, pd.DataFrame] = {}
    for symbol in symbols:
        try:
            frame = yf.Ticker(symbol).history(start=start.isoformat(), end=end.isoformat(),
                                              auto_adjust=True, actions=False)
        except Exception:  # a failing symbol must not stop the others; it is reported as missing
            continue
        if frame is not None and len(frame):
            out[symbol] = frame
    return out


def normalize_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Tz-naive midnight dates, sorted, no duplicates, no bars without a close, OHLCV only."""
    df = frame.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    index = pd.DatetimeIndex(df.index)
    if index.tz is not None:
        index = index.tz_localize(None)
    df.index = index.normalize()
    df = df[~df.index.duplicated(keep="last")].sort_index()
    keep = [c for c in OHLCV if c in df.columns]
    df = df[keep].apply(pd.to_numeric, errors="coerce")
    return df.dropna(subset=["Close"])


@dataclass
class MarketData:
    day: date
    frames: dict[str, pd.DataFrame]  # Yahoo symbol -> OHLCV
    eurusd: pd.Series
    missing: list[str] = field(default_factory=list)

    @property
    def eurusd_last(self) -> float:
        return float(self.eurusd.iloc[-1])

    def fx_eur(self) -> dict[str, float]:
        """EUR value of one unit of each listing currency."""
        return {"EUR": 1.0, "USD": 1.0 / self.eurusd_last}


def check_decision_time(now: datetime, config: BotConfig | None = None) -> None:
    if not decision_allowed(now, config):
        limit = (config or BotConfig()).decision_not_before
        raise BotError(f"Prima delle {limit:%H:%M} (ora italiana) il bot non decide: Yahoo pubblica "
                       "una barra parziale con la data di oggi. Riprova dopo le 19:00.")


def _eurusd(fetch: FetchFn, day: date, start: date) -> pd.Series:
    got = fetch([FX_YAHOO], start, day + timedelta(days=1))
    frame = got.get(FX_YAHOO) if got else None
    if frame is None or not len(frame):
        raise BotError("Non ho il cambio EUR/USD di Yahoo: senza cambio il bot non decide e non compra.")
    series = normalize_frame(frame)["Close"]
    series = series[series > 0]
    if series.empty:
        raise BotError("Il cambio EUR/USD di Yahoo non è valido.")
    age = (day - series.index[-1].date()).days
    if age > FX_MAX_AGE_DAYS:
        raise BotError(f"Il cambio EUR/USD è vecchio di {age} giorni (massimo {FX_MAX_AGE_DAYS}): "
                       "dati scaduti, niente decisioni.")
    return series


def load_fx(now: datetime, fetch: FetchFn | None = None) -> float:
    """Latest EUR/USD close (USD per EUR); refuses when the bar is older than 3 days."""
    day = now.astimezone(ROME).date()
    series = _eurusd(fetch or yahoo_fetch, day, day - timedelta(days=15))
    return float(series.iloc[-1])


def load_market(now: datetime, fetch: FetchFn | None = None, *, config: BotConfig | None = None,
                calendar_days: int = HISTORY_CALENDAR_DAYS) -> MarketData:
    """Bars of the universe and EUR/USD for the evening decision of ``now`` (Rome date)."""
    check_decision_time(now, config)
    fetcher = fetch or yahoo_fetch
    day = now.astimezone(ROME).date()
    start = day - timedelta(days=calendar_days)
    eurusd = _eurusd(fetcher, day, start)
    got = fetcher([i.yahoo for i in UNIVERSE], start, day + timedelta(days=1)) or {}
    frames, missing = {}, []
    for instrument in UNIVERSE:
        raw = got.get(instrument.yahoo)
        frame = normalize_frame(raw) if raw is not None and len(raw) else None
        if frame is None or frame.empty or not {"Open", "High", "Low", "Close"} <= set(frame.columns):
            missing.append(instrument.yahoo)
            continue
        frames[instrument.yahoo] = frame[frame.index <= pd.Timestamp(day)]
    return MarketData(day=day, frames=frames, eurusd=eurusd, missing=missing)


def check_eurusd(rate: float, *, previous: float | None = None, previous_day: str | date | None = None,
                 today: date | None = None) -> float:
    """``rate`` when it can be used; ``BotError`` when it is outside 0.85-1.45 or jumps more than 3%
    from the last accepted rate (BOT_SPEC 7.4). A rate that fails never sizes an order or an exposure."""
    problem = fx_problem(rate, previous=previous, previous_day=previous_day, today=today)
    if problem is not None:
        raise BotError(f"Cambio EUR/USD scartato: {problem}.")
    return float(rate)
