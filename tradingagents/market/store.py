"""The local market-data store: one folder per ticker with prices, company
information, statements, calendar, earnings and ETF look-through.

Every other module of the workstation reads market data through
:class:`MarketStore`. Only a :class:`Fetcher` talks to the network, so tests
inject a fake one and the store itself never needs Yahoo to be reachable to
serve what is already on disk.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import pandas as pd

from tradingagents import paths
from tradingagents.dataflows.errors import NoMarketDataError
from tradingagents.dataflows.utils import safe_ticker_component
from tradingagents.market.symbols import TICKER_RE, normalise_ticker

__all__ = [
    "PRICE_COLUMNS",
    "STATEMENT_KEYS",
    "PARTS",
    "TICKER_RE",
    "normalise_ticker",
    "DataNotCached",
    "Fetcher",
    "YFinanceFetcher",
    "Statements",
    "DownloadResult",
    "MarketStore",
]

logger = logging.getLogger(__name__)

PRICE_COLUMNS = ["open", "high", "low", "close", "adj_close", "volume", "dividend", "split"]
STATEMENT_KEYS = ["income_annual", "income_quarterly", "balance_annual", "balance_quarterly",
                  "cashflow_annual", "cashflow_quarterly"]
EARNINGS_COLUMNS = ["eps_estimate", "eps_reported", "surprise_pct"]
PARTS = ("prices", "info", "statements", "calendar", "earnings", "fund")

DEFAULT_MAX_AGE_HOURS: dict[str, float] = {
    "prices": 18, "info": 168, "statements": 168, "calendar": 24, "earnings": 168, "fund": 168,
}
BATCH_SIZE = 40
_FX_MISSING_HOURS = 6

# Price-like fields: scaled from minor units and converted between currencies.
_PRICE_FIELDS = ("open", "high", "low", "close", "adj_close")
_MONEY_FIELDS = (*_PRICE_FIELDS, "dividend")
_ZERO_FILL_FIELDS = ("volume", "dividend", "split")

_PART_FILES: dict[str, tuple[str, ...]] = {
    "prices": ("prices.csv",),
    "info": ("info.json",),
    "statements": tuple(f"{key}.csv" for key in STATEMENT_KEYS),
    "calendar": ("calendar.json",),
    "earnings": ("earnings.csv",),
    "fund": ("fund.json",),
}

_PART_LABELS = {
    "prices": "prezzi", "info": "dati anagrafici", "statements": "bilanci",
    "calendar": "dati del calendario", "earnings": "dati sugli utili",
    "fund": "dati sulla composizione del fondo",
}

# Parts that only make sense for some kinds of instrument; download() skips the rest.
_PART_KINDS: dict[str, frozenset[str]] = {
    "statements": frozenset({"stock"}),
    "earnings": frozenset({"stock"}),
    "fund": frozenset({"etf", "fund"}),
    "calendar": frozenset({"stock", "etf", "fund"}),
}

_YAHOO_PRICE_COLUMNS = {
    "open": "open", "high": "high", "low": "low", "close": "close",
    "adj close": "adj_close", "adj_close": "adj_close", "adjclose": "adj_close",
    "volume": "volume", "dividends": "dividend", "dividend": "dividend",
    "stock splits": "split", "stock_splits": "split", "splits": "split", "split": "split",
}

_QUOTE_TYPE_KINDS = {
    "EQUITY": "stock", "ETF": "etf", "MUTUALFUND": "fund", "MONEYMARKET": "fund",
    "CRYPTOCURRENCY": "crypto", "INDEX": "index", "CURRENCY": "fx", "FUTURE": "future",
}

# Yahoo codes for prices quoted in minor units (pence, cents, agorot).
_MINOR_CURRENCIES = {
    "GBp": "GBP", "GBX": "GBP", "GBx": "GBP",
    "ZAc": "ZAR", "ZAC": "ZAR",
    "ILA": "ILS", "ILa": "ILS",
}

_CRYPTO_SUFFIX_RE = re.compile(r"-(USD|USDT|USDC|EUR|GBP|BTC|ETH)$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


class DataNotCached(LookupError):
    """An offline read asked for something that was never downloaded."""


class Fetcher(Protocol):
    """The only code that talks to the network."""

    def history(self, symbol: str) -> pd.DataFrame: ...

    def history_many(self, symbols: Sequence[str]) -> dict[str, pd.DataFrame]: ...

    def info(self, symbol: str) -> dict: ...

    def statements(self, symbol: str) -> dict[str, pd.DataFrame]: ...

    def calendar(self, symbol: str) -> dict: ...

    def earnings(self, symbol: str) -> pd.DataFrame: ...

    def fund(self, symbol: str) -> dict: ...


class YFinanceFetcher:
    """Yahoo Finance through yfinance, retried on rate limits."""

    _STATEMENT_ATTRS = {
        "income_annual": "income_stmt",
        "income_quarterly": "quarterly_income_stmt",
        "balance_annual": "balance_sheet",
        "balance_quarterly": "quarterly_balance_sheet",
        "cashflow_annual": "cashflow",
        "cashflow_quarterly": "quarterly_cashflow",
    }

    @staticmethod
    def _yf():
        import yfinance as yf

        return yf

    @staticmethod
    def _retry(func: Callable[[], Any]) -> Any:
        from tradingagents.dataflows.stockstats_utils import yf_retry

        return yf_retry(func)

    def _ticker(self, symbol: str):
        return self._yf().Ticker(symbol)

    def history(self, symbol: str) -> pd.DataFrame:
        """Full daily history, unadjusted closes plus Adj Close and actions."""
        ticker = self._ticker(symbol)
        frame = self._retry(lambda: ticker.history(
            period="max", interval="1d", auto_adjust=False, actions=True))
        return frame if isinstance(frame, pd.DataFrame) else pd.DataFrame()

    def history_many(self, symbols: Sequence[str]) -> dict[str, pd.DataFrame]:
        """Full daily histories of several symbols in one request; failures are absent."""
        symbols = list(dict.fromkeys(symbols))
        if not symbols:
            return {}
        yf = self._yf()
        data = self._retry(lambda: yf.download(
            symbols, period="max", interval="1d", auto_adjust=False, actions=True,
            group_by="ticker", threads=True, progress=False))
        if not isinstance(data, pd.DataFrame) or data.empty:
            return {}
        out: dict[str, pd.DataFrame] = {}
        if isinstance(data.columns, pd.MultiIndex):
            level0 = set(data.columns.get_level_values(0))
            for symbol in symbols:
                if symbol not in level0:
                    continue
                frame = data[symbol].dropna(how="all")
                if not frame.empty and "Close" in frame and frame["Close"].notna().any():
                    out[symbol] = frame
        elif len(symbols) == 1:
            frame = data.dropna(how="all")
            if not frame.empty:
                out[symbols[0]] = frame
        return out

    def info(self, symbol: str) -> dict:
        ticker = self._ticker(symbol)
        info = self._retry(lambda: ticker.info)
        return dict(info) if isinstance(info, dict) else {}

    def statements(self, symbol: str) -> dict[str, pd.DataFrame]:
        ticker = self._ticker(symbol)
        out: dict[str, pd.DataFrame] = {}
        errors: list[Exception] = []
        for key, attr in self._STATEMENT_ATTRS.items():
            try:
                frame = self._retry(lambda attr=attr: getattr(ticker, attr))
            except Exception as exc:
                errors.append(exc)
                frame = None
            out[key] = frame if isinstance(frame, pd.DataFrame) else pd.DataFrame()
        if len(errors) == len(self._STATEMENT_ATTRS):
            raise errors[0]
        return out

    def calendar(self, symbol: str) -> dict:
        ticker = self._ticker(symbol)
        cal = self._retry(lambda: ticker.calendar)
        if isinstance(cal, pd.DataFrame):
            return {} if cal.empty else {str(k): v for k, v in cal.iloc[:, 0].items()}
        return dict(cal) if isinstance(cal, dict) else {}

    def earnings(self, symbol: str) -> pd.DataFrame:
        ticker = self._ticker(symbol)
        frame = self._retry(lambda: ticker.earnings_dates)
        return frame if isinstance(frame, pd.DataFrame) else pd.DataFrame()

    def fund(self, symbol: str) -> dict:
        ticker = self._ticker(symbol)
        try:
            data = self._retry(lambda: ticker.funds_data)
        except Exception:
            return {}
        if data is None:
            return {}
        out: dict[str, Any] = {}
        for key, attr in (("sector_weightings", "sector_weightings"),
                          ("asset_classes", "asset_classes"),
                          ("top_holdings", "top_holdings"),
                          ("overview", "fund_overview"),
                          ("operations", "fund_operations")):
            try:
                out[key] = self._retry(lambda attr=attr: getattr(data, attr))
            except Exception:
                continue
        out["expense_ratio"] = _expense_ratio(out.pop("operations", None))
        return out


@dataclass
class Statements:
    """Yahoo financial statements of one company.

    Every frame: index = Yahoo line-item label, columns = period ends (most
    recent first), float values. ETFs, indices, currencies and crypto have
    empty frames.
    """

    income_annual: pd.DataFrame
    income_quarterly: pd.DataFrame
    balance_annual: pd.DataFrame
    balance_quarterly: pd.DataFrame
    cashflow_annual: pd.DataFrame
    cashflow_quarterly: pd.DataFrame

    def is_empty(self) -> bool:
        """True when no statement has any value."""
        return all(getattr(self, key).empty for key in STATEMENT_KEYS)

    def get(self, key: str) -> pd.DataFrame:
        """The frame stored under one of ``STATEMENT_KEYS``."""
        if key not in STATEMENT_KEYS:
            raise KeyError(key)
        return getattr(self, key)


@dataclass
class DownloadResult:
    """What ``MarketStore.download`` did for one ticker."""

    ticker: str
    ok: bool
    parts: dict[str, str] = field(default_factory=dict)
    rows: int = 0
    first_date: str | None = None
    last_date: str | None = None
    seconds: float = 0.0
    error: str = ""


# --------------------------------------------------------------------------- helpers


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _iso_utc(value: datetime) -> str:
    return _utc(value).isoformat(timespec="seconds")


def _parse_iso(text: Any) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        return _utc(datetime.fromisoformat(text))
    except ValueError:
        return None


def _float(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _iso_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        ts = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    if ts is pd.NaT or pd.isna(ts):
        return None
    if ts.tzinfo is not None:
        ts = ts.tz_localize(None)
    return ts.strftime("%Y-%m-%d")


def _jsonable(obj: Any) -> Any:
    """A JSON-safe copy: no NaN or infinity, dates as ISO text, numpy as Python."""
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, (int, np.integer)) and not isinstance(obj, bool):
        return int(obj)
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, (float, np.floating)):
        return float(obj) if math.isfinite(float(obj)) else None
    if isinstance(obj, (pd.Timestamp, datetime)):
        if pd.isna(obj):
            return None
        ts = pd.Timestamp(obj)
        if ts.tzinfo is None and ts == ts.normalize():
            return ts.strftime("%Y-%m-%d")
        return ts.isoformat()
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, pd.Series):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, pd.DataFrame):
        return [_jsonable(row) for row in obj.reset_index().to_dict(orient="records")]
    if isinstance(obj, np.ndarray):
        return [_jsonable(v) for v in obj.tolist()]
    if obj is pd.NaT:
        return None
    return str(obj)


def _naive_dates(index: Any) -> pd.DatetimeIndex:
    """Local calendar dates without a timezone (never converted to UTC first)."""
    try:
        idx = pd.DatetimeIndex(pd.to_datetime(index, errors="coerce"))
    except (TypeError, ValueError):
        # Mixed UTC offsets (a DST change in text or datetime objects): keep each wall time.
        idx = pd.DatetimeIndex([_naive_timestamp_or_nat(v) for v in index])
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    return idx.normalize().as_unit("ns")


def _naive_timestamp_or_nat(value: Any) -> pd.Timestamp:
    try:
        ts = pd.Timestamp(value)
    except (TypeError, ValueError):
        return pd.NaT
    if ts is pd.NaT:
        return pd.NaT
    return ts.tz_localize(None) if ts.tzinfo is not None else ts


def _expense_ratio(operations: Any) -> float | None:
    label = "Annual Report Expense Ratio"
    if not isinstance(operations, pd.DataFrame) or operations.empty:
        return None
    if label in operations.index:
        return _float(operations.loc[label].iloc[0])
    first = operations.iloc[:, 0].astype(str)
    hits = first[first == label]
    if len(hits) and operations.shape[1] > 1:
        return _float(operations.loc[hits.index[0]].iloc[1])
    return None


def _empty_prices() -> pd.DataFrame:
    index = pd.DatetimeIndex([], name="date").as_unit("ns")
    return pd.DataFrame({c: pd.Series([], dtype=float) for c in PRICE_COLUMNS}, index=index)


def _normalise_prices(raw: Any) -> pd.DataFrame:
    """Yahoo history into PRICE_COLUMNS on a naive, unique, ascending daily index."""
    if not isinstance(raw, pd.DataFrame) or raw.empty:
        return _empty_prices()
    df = raw.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(-1)
    if not isinstance(df.index, pd.DatetimeIndex):
        for name in ("date", "Date", "Datetime", "index"):
            if name in df.columns:
                df = df.set_index(name)
                break
    rename = {c: _YAHOO_PRICE_COLUMNS[str(c).strip().lower()] for c in df.columns
              if str(c).strip().lower() in _YAHOO_PRICE_COLUMNS}
    df = df.rename(columns=rename)
    df = df.loc[:, [c for c in dict.fromkeys(df.columns) if c in PRICE_COLUMNS]]
    df = df.loc[:, ~df.columns.duplicated()]
    if "close" not in df.columns:
        return _empty_prices()
    df.index = _naive_dates(df.index)
    df = df.loc[df.index.notna()]
    data = {c: pd.to_numeric(df[c], errors="coerce").astype(float) if c in df.columns
            else pd.Series(np.nan, index=df.index, dtype=float) for c in PRICE_COLUMNS}
    df = pd.DataFrame(data, index=df.index)
    if df.index.has_duplicates:
        agg = dict.fromkeys(PRICE_COLUMNS, "last")
        agg.update(dividend="max", split="max")
        df = df.groupby(level=0, sort=False).agg(agg)
    if df["adj_close"].isna().all():
        df["adj_close"] = df["close"]
    for col in ("dividend", "split"):
        df[col] = df[col].fillna(0.0)
    df = df.sort_index()
    valid = np.asarray(df["close"].notna() & (df["close"] > 0))
    if not valid.all():
        df = _carry_actions(df, valid)
    df = df.loc[valid]
    df.index = pd.DatetimeIndex(df.index, name="date").as_unit("ns")
    return df[PRICE_COLUMNS]


def _carry_actions(df: pd.DataFrame, valid: np.ndarray) -> pd.DataFrame:
    """Move dividends and splits of rows about to be dropped onto the next kept row.

    Yahoo sometimes reports an action on a row without a price (a holiday or a
    weekend); dropping it would lose the cash or the split ratio.
    """
    dividend = df["dividend"].to_numpy(dtype=float).copy()
    split = df["split"].to_numpy(dtype=float).copy()
    pending_div, pending_split = 0.0, 0.0
    for i in range(len(df)):
        if not valid[i]:
            pending_div += dividend[i]
            if split[i] > 0:
                pending_split = (pending_split or 1.0) * split[i]
            continue
        if pending_div:
            dividend[i] += pending_div
            pending_div = 0.0
        if pending_split:
            split[i] = (split[i] if split[i] > 0 else 1.0) * pending_split
            pending_split = 0.0
    out = df.copy()
    out["dividend"] = dividend
    out["split"] = split
    return out


def _empty_statement() -> pd.DataFrame:
    return pd.DataFrame(index=pd.Index([], name="item", dtype=str),
                        columns=pd.DatetimeIndex([]).as_unit("ns"), dtype=float)


def _normalise_statement(raw: Any) -> pd.DataFrame:
    if not isinstance(raw, pd.DataFrame) or raw.empty:
        return _empty_statement()
    df = raw.copy()
    cols = _naive_dates(df.columns)
    keep = np.asarray(cols.notna())
    df = df.loc[:, keep]
    df.columns = cols[keep]
    df = df.loc[:, ~df.columns.duplicated()]
    df.index = pd.Index([str(i) for i in df.index], name="item", dtype=str)
    df = df.loc[~df.index.duplicated()]
    df = df.apply(lambda s: pd.to_numeric(s, errors="coerce")).astype(float)
    df = df.loc[:, df.columns.sort_values(ascending=False)]
    if df.empty:
        return _empty_statement()
    df.columns = pd.DatetimeIndex(df.columns).as_unit("ns")
    return df


def _normalise_statements(raw: Any) -> Statements:
    raw = raw if isinstance(raw, dict) else {}
    return Statements(**{key: _normalise_statement(raw.get(key)) for key in STATEMENT_KEYS})


def _empty_earnings() -> pd.DataFrame:
    index = pd.DatetimeIndex([], name="date").as_unit("ns")
    return pd.DataFrame({c: pd.Series([], dtype=float) for c in EARNINGS_COLUMNS}, index=index)


def _normalise_earnings(raw: Any) -> pd.DataFrame:
    if not isinstance(raw, pd.DataFrame) or raw.empty:
        return _empty_earnings()
    df = raw.copy()
    if "date" in df.columns:
        df = df.set_index("date")
    out = pd.DataFrame(index=_naive_dates(df.index))
    sources = {"eps_estimate": ("EPS Estimate", "eps_estimate"),
               "eps_reported": ("Reported EPS", "eps_reported"),
               "surprise_pct": ("Surprise(%)", "surprise_pct")}
    for col, names in sources.items():
        values = pd.Series(np.nan, index=out.index, dtype=float)
        for name in names:
            if name in df.columns:
                values = pd.Series(pd.to_numeric(df[name], errors="coerce").to_numpy(dtype=float),
                                   index=out.index)
                if name == "Surprise(%)":
                    values = values / 100.0
                break
        out[col] = values
    out = out.loc[out.index.notna()]
    out = out.loc[~out.index.duplicated(keep="last")].sort_index()
    out.index = pd.DatetimeIndex(out.index, name="date").as_unit("ns")
    return out[EARNINGS_COLUMNS]


def _normalise_calendar(raw: Any) -> dict:
    if isinstance(raw, pd.DataFrame):
        raw = {} if raw.empty else {str(k): v for k, v in raw.iloc[:, 0].items()}
    if not isinstance(raw, dict) or not raw:
        return {}

    def dates(value: Any) -> list[str]:
        items = value if isinstance(value, (list, tuple, np.ndarray, pd.Index)) else [value]
        return sorted({d for d in (_iso_date(v) for v in items) if d})

    earnings = dates(raw.get("Earnings Date", []))
    ex_div = dates(raw.get("Ex-Dividend Date"))
    div = dates(raw.get("Dividend Date"))
    return {
        "earnings_dates": earnings,
        "ex_dividend_date": ex_div[0] if ex_div else None,
        "dividend_date": div[0] if div else None,
        "yahoo": _jsonable(raw),
    }


def _normalise_fund(raw: Any) -> dict:
    if not isinstance(raw, dict) or not raw:
        return {}

    def weights(value: Any) -> dict[str, float]:
        if isinstance(value, pd.Series):
            value = value.to_dict()
        if isinstance(value, pd.DataFrame) and not value.empty:
            value = value.iloc[:, 0].to_dict()
        if not isinstance(value, dict):
            return {}
        return {str(k): v for k, v in ((k, _float(v)) for k, v in value.items()) if v is not None}

    holdings: list[dict] = []
    top = raw.get("top_holdings")
    if isinstance(top, pd.DataFrame) and not top.empty:
        name_col = next((c for c in top.columns if str(c).lower() == "name"), None)
        weight_col = next((c for c in top.columns if "percent" in str(c).lower()
                           or str(c).lower() == "weight"), None)
        for symbol, row in top.iterrows():
            holdings.append({
                "symbol": str(symbol),
                "name": str(row[name_col]) if name_col is not None and pd.notna(row[name_col]) else "",
                "weight": _float(row[weight_col]) if weight_col is not None else None,
            })
    elif isinstance(top, list):
        for item in top:
            if isinstance(item, dict):
                holdings.append({"symbol": str(item.get("symbol", "")),
                                 "name": str(item.get("name") or ""),
                                 "weight": _float(item.get("weight"))})
    expense = _float(raw.get("expense_ratio"))
    if expense is None:
        expense = _expense_ratio(raw.get("fund_operations", raw.get("operations")))
    overview = raw.get("overview", raw.get("fund_overview"))
    out = {
        "sector_weightings": weights(raw.get("sector_weightings")),
        "asset_classes": weights(raw.get("asset_classes")),
        "top_holdings": holdings,
        "expense_ratio": expense,
        "overview": _jsonable(overview) if isinstance(overview, dict) else {},
    }
    if not (out["sector_weightings"] or out["asset_classes"] or holdings
            or expense is not None or out["overview"]):
        return {}
    return out


def _currency_from_raw(raw: Any) -> tuple[str | None, float]:
    if not isinstance(raw, str) or not raw.strip():
        return None, 1.0
    raw = raw.strip()
    if raw in _MINOR_CURRENCIES:
        return _MINOR_CURRENCIES[raw], 0.01
    code = raw.upper()
    return (code, 1.0) if _CURRENCY_RE.match(code) else (None, 1.0)


def _kind_from_symbol(symbol: str) -> str:
    if _CRYPTO_SUFFIX_RE.search(symbol):
        return "crypto"
    if symbol.endswith("=X"):
        return "fx"
    if symbol.endswith("=F"):
        return "future"
    if symbol.startswith("^"):
        return "index"
    return "stock"


def _describe(exc: BaseException) -> str:
    if isinstance(exc, NoMarketDataError) and exc.detail:
        return exc.detail
    text = str(exc).strip() or type(exc).__name__
    return text if isinstance(exc, (NoMarketDataError, DataNotCached)) else (
        f"{type(exc).__name__}: {text}")


def _csv_text(frame: pd.DataFrame, index_label: str) -> str:
    return frame.to_csv(index_label=index_label, lineterminator="\n")


def _read_csv(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, keep_default_na=False, na_values=[""])


# --------------------------------------------------------------------------- the store


class MarketStore:
    """Per-ticker folders of market data, fetched on demand and kept fresh."""

    def __init__(self, root: str | os.PathLike | None = None, *, fetcher: Fetcher | None = None,
                 now: Callable[[], datetime] | None = None):
        self.root = Path(root) if root is not None else paths.market_dir()
        if fetcher is None:
            from tradingagents.market.etoro_fetcher import default_fetcher

            fetcher = default_fetcher()
        self.fetcher: Fetcher = fetcher
        self._now = now or (lambda: datetime.now(UTC))
        self._locks: dict[str, threading.RLock] = {}
        self._locks_guard = threading.Lock()
        self._fx_missing: dict[str, datetime] = {}

    # ----------------------------------------------------------------- plumbing

    def _clock(self) -> datetime:
        return _utc(self._now())

    def _lock(self, canon: str) -> threading.RLock:
        with self._locks_guard:
            lock = self._locks.get(canon)
            if lock is None:
                lock = self._locks[canon] = threading.RLock()
            return lock

    def _folder(self, canon: str) -> Path:
        return self.root / ("t_" + safe_ticker_component(canon))

    @staticmethod
    def _canon(ticker: str) -> str:
        canon = normalise_ticker(ticker)
        if canon.endswith("."):
            # Windows drops a trailing dot from folder names: "ABC." would share t_ABC.
            raise ValueError(f"Ticker non valido: {ticker.strip()!r}. Un simbolo non può "
                             "finire con un punto.")
        return canon

    def _write_text(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=path.suffix, dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
            for attempt in range(6):
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:
                    # Windows refuses to replace a file another reader holds open for a moment.
                    if attempt == 5:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def _write_json(self, path: Path, obj: Any) -> None:
        self._write_text(path, json.dumps(_jsonable(obj), ensure_ascii=False, indent=1,
                                          allow_nan=False))

    @staticmethod
    def _read_json(path: Path) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _read_meta(self, canon: str) -> dict:
        meta = self._read_json(self._folder(canon) / "meta.json")
        return meta if isinstance(meta, dict) else {}

    def _update_meta(self, canon: str, update: Callable[[dict], None]) -> None:
        with self._lock(canon):
            meta = self._read_meta(canon)
            meta.setdefault("ticker", canon)
            meta.setdefault("fetched_at", {})
            meta.setdefault("errors", {})
            update(meta)
            self._write_json(self._folder(canon) / "meta.json", meta)

    def _has_part(self, canon: str, part: str) -> bool:
        folder = self._folder(canon)
        return all((folder / name).is_file() for name in _PART_FILES[part])

    def _is_fresh(self, meta: dict, part: str, max_age_hours: float | None) -> bool:
        if max_age_hours is None:
            return True
        fetched = _parse_iso((meta.get("fetched_at") or {}).get(part))
        if fetched is None:
            return False
        return self._clock() - fetched <= timedelta(hours=float(max_age_hours))

    def _fresh_on_disk(self, canon: str, part: str, max_age_hours: float | None) -> bool:
        return self._has_part(canon, part) and self._is_fresh(self._read_meta(canon), part,
                                                              max_age_hours)

    def _record_error(self, canon: str, part: str, message: str) -> None:
        if not self._folder(canon).is_dir():
            return
        stamp = _iso_utc(self._clock())

        def update(meta: dict) -> None:
            meta["errors"][part] = {"at": stamp, "message": message}

        self._update_meta(canon, update)

    # ------------------------------------------------------------- part codecs

    def _normalise(self, part: str, raw: Any) -> Any:
        return {
            "prices": _normalise_prices,
            "info": lambda r: _jsonable(dict(r)) if isinstance(r, dict) else {},
            "statements": _normalise_statements,
            "calendar": _normalise_calendar,
            "earnings": _normalise_earnings,
            "fund": _normalise_fund,
        }[part](raw)

    def _fetch_raw(self, part: str, canon: str) -> Any:
        return {
            "prices": self.fetcher.history,
            "info": self.fetcher.info,
            "statements": self.fetcher.statements,
            "calendar": self.fetcher.calendar,
            "earnings": self.fetcher.earnings,
            "fund": self.fetcher.fund,
        }[part](canon)

    @staticmethod
    def _is_empty(part: str, value: Any) -> bool:
        if part == "statements":
            return value.is_empty()
        if isinstance(value, pd.DataFrame):
            return value.empty
        return not value

    def _write_part(self, canon: str, part: str, value: Any) -> None:
        folder = self._folder(canon)
        if part == "prices":
            out = value.copy()
            out.index = out.index.strftime("%Y-%m-%d")
            self._write_text(folder / "prices.csv", _csv_text(out, "date"))
        elif part == "statements":
            for key in STATEMENT_KEYS:
                frame = value.get(key).copy()
                frame.columns = [ts.strftime("%Y-%m-%d") for ts in frame.columns]
                self._write_text(folder / f"{key}.csv", _csv_text(frame, "item"))
        elif part == "earnings":
            out = value.copy()
            out.index = out.index.strftime("%Y-%m-%d")
            self._write_text(folder / "earnings.csv", _csv_text(out, "date"))
        else:
            self._write_json(folder / _PART_FILES[part][0], value)

    def _read_part(self, canon: str, part: str) -> Any:
        folder = self._folder(canon)
        if part == "prices":
            return self._read_dated_csv(folder / "prices.csv", PRICE_COLUMNS)
        if part == "earnings":
            return self._read_dated_csv(folder / "earnings.csv", EARNINGS_COLUMNS)
        if part == "statements":
            return Statements(**{key: self._read_statement(folder / f"{key}.csv")
                                 for key in STATEMENT_KEYS})
        data = self._read_json(folder / _PART_FILES[part][0])
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _read_dated_csv(path: Path, columns: list[str]) -> pd.DataFrame:
        raw = _read_csv(path)
        index = pd.DatetimeIndex(pd.to_datetime(raw["date"], format="%Y-%m-%d"),
                                 name="date").as_unit("ns")
        data = {c: (pd.to_numeric(raw[c], errors="coerce").to_numpy(dtype=float)
                    if c in raw.columns else np.full(len(raw), np.nan)) for c in columns}
        return pd.DataFrame(data, index=index)

    @staticmethod
    def _read_statement(path: Path) -> pd.DataFrame:
        raw = _read_csv(path)
        if raw.empty or "item" not in raw.columns or raw.shape[1] < 2:
            return _empty_statement()
        frame = raw.set_index("item")
        frame.index = pd.Index([str(i) for i in frame.index], name="item", dtype=str)
        frame.columns = pd.DatetimeIndex(pd.to_datetime(list(frame.columns),
                                                        format="%Y-%m-%d")).as_unit("ns")
        return frame.apply(lambda s: pd.to_numeric(s, errors="coerce")).astype(float)

    def _after_write(self, meta: dict, part: str, value: Any) -> None:
        if part == "prices":
            meta["rows"] = len(value)
            meta["first_date"] = value.index[0].strftime("%Y-%m-%d") if len(value) else None
            meta["last_date"] = value.index[-1].strftime("%Y-%m-%d") if len(value) else None
        elif part == "statements":
            meta["has_statements"] = not value.is_empty()
        elif part == "info":
            name = value.get("longName") or value.get("shortName")
            if name:
                meta["name"] = str(name)
            code, scale = _currency_from_raw(value.get("currency"))
            if code:
                meta["currency"] = code
                meta["currency_raw"] = value.get("currency")
                meta["price_scale"] = scale
            kind = _QUOTE_TYPE_KINDS.get(str(value.get("quoteType") or "").upper())
            if kind:
                meta["kind"] = kind

    # ------------------------------------------------------------- the loader

    def _load(self, ticker: str, part: str, *, max_age_hours: float | None, refresh: bool,
              offline: bool, raw: Any = None, have_raw: bool = False) -> tuple[Any, str]:
        """Return ``(value, status)`` for one part, fetching it when needed."""
        canon = self._canon(ticker)
        with self._lock(canon):
            present = self._has_part(canon, part)
            if offline:
                if present:
                    return self._read_part(canon, part), "fresh"
                raise DataNotCached(
                    f"{canon}: {_PART_LABELS[part]} non ancora scaricati. Avvia un download "
                    "oppure disattiva la modalità offline.")
            meta = self._read_meta(canon)
            if present and not refresh and self._is_fresh(meta, part, max_age_hours):
                return self._read_part(canon, part), "fresh"

            stub_info = False
            try:
                fetched = raw if have_raw else self._fetch_raw(part, canon)
                value = self._normalise(part, fetched)
                if part == "prices" and value.empty:
                    raise NoMarketDataError(
                        ticker, canon, f"Yahoo Finance non ha prezzi giornalieri per {canon}.")
                if part == "info" and not value.get("quoteType"):
                    stub_info = True
                    raise NoMarketDataError(
                        ticker, canon, f"Yahoo Finance non ha informazioni utili per {canon}.")
            except Exception as exc:
                message = _describe(exc)
                logger.info("market store: %s %s failed: %s", canon, part, message)
                if part == "info" and stub_info and not present and self._has_part(canon, "prices"):
                    # Yahoo answered with nothing usable: remember that, do not ask again soon.
                    self._store(canon, part, {})
                    self._record_error(canon, part, message)
                    return {}, "empty"
                self._record_error(canon, part, message)
                if present:
                    return self._read_part(canon, part), f"error: {message}"
                if part == "info" and self._has_part(canon, "prices"):
                    return {}, f"error: {message}"
                if isinstance(exc, NoMarketDataError):
                    raise
                raise NoMarketDataError(ticker, canon, message) from exc

            empty = self._is_empty(part, value)
            if empty and not self._folder(canon).is_dir():
                # Nothing is known about this symbol: an empty answer is no reason to
                # create a folder (an unknown ticker would then appear in tickers()).
                return value, "empty"
            self._store(canon, part, value)
            return self._read_part(canon, part), "empty" if empty else "fetched"

    def _store(self, canon: str, part: str, value: Any) -> None:
        self._write_part(canon, part, value)
        stamp = _iso_utc(self._clock())

        def update(meta: dict) -> None:
            meta["fetched_at"][part] = stamp
            meta["errors"].pop(part, None)
            self._after_write(meta, part, value)

        self._update_meta(canon, update)

    # ------------------------------------------------------------- reading API

    def prices(self, ticker: str, *, start: Any = None, end: Any = None,
               max_age_hours: float | None = 18, refresh: bool = False,
               offline: bool = False) -> pd.DataFrame:
        """Daily prices, oldest first, on a naive ``date`` index; start and end inclusive."""
        frame, _ = self._load(ticker, "prices", max_age_hours=max_age_hours, refresh=refresh,
                              offline=offline)
        return _slice_dates(frame, start, end)

    def info(self, ticker: str, *, max_age_hours: float | None = 168, refresh: bool = False,
             offline: bool = False) -> dict:
        """The Yahoo info dictionary (``{}`` when Yahoo has nothing but prices exist)."""
        value, _ = self._load(ticker, "info", max_age_hours=max_age_hours, refresh=refresh,
                              offline=offline)
        return value

    def statements(self, ticker: str, *, max_age_hours: float | None = 168,
                   refresh: bool = False, offline: bool = False) -> Statements:
        """Annual and quarterly income, balance and cash-flow statements."""
        value, _ = self._load(ticker, "statements", max_age_hours=max_age_hours,
                              refresh=refresh, offline=offline)
        return value

    def calendar(self, ticker: str, *, max_age_hours: float | None = 24, refresh: bool = False,
                 offline: bool = False) -> dict:
        """Next earnings, ex-dividend and dividend dates, plus Yahoo's raw calendar."""
        value, _ = self._load(ticker, "calendar", max_age_hours=max_age_hours, refresh=refresh,
                              offline=offline)
        return value

    def earnings(self, ticker: str, *, max_age_hours: float | None = 168,
                 refresh: bool = False, offline: bool = False) -> pd.DataFrame:
        """Past and scheduled earnings: EPS estimate, reported EPS, surprise as a fraction."""
        value, _ = self._load(ticker, "earnings", max_age_hours=max_age_hours, refresh=refresh,
                              offline=offline)
        return value

    def fund(self, ticker: str, *, max_age_hours: float | None = 168, refresh: bool = False,
             offline: bool = False) -> dict:
        """ETF look-through: sectors, asset classes, top holdings, expense ratio."""
        value, _ = self._load(ticker, "fund", max_age_hours=max_age_hours, refresh=refresh,
                              offline=offline)
        return value

    def meta(self, ticker: str) -> dict:
        """The bookkeeping of one ticker as stored on disk (``{}`` when never fetched)."""
        return self._read_meta(self._canon(ticker))

    # ------------------------------------------------------------- identity

    def _info_quiet(self, canon: str, offline: bool) -> dict:
        try:
            return self.info(canon, max_age_hours=None, offline=offline)
        except Exception:
            return {}

    def name(self, ticker: str, *, offline: bool = False) -> str:
        """The long name from Yahoo, or the ticker itself when unknown."""
        canon = self._canon(ticker)
        meta = self._read_meta(canon)
        if meta.get("name"):
            return str(meta["name"])
        info = self._info_quiet(canon, offline)
        return str(info.get("longName") or info.get("shortName") or canon)

    def _currency_and_scale(self, canon: str, offline: bool, *,
                            network: bool = True) -> tuple[str, float]:
        meta = self._read_meta(canon)
        if meta.get("currency"):
            return str(meta["currency"]), float(meta.get("price_scale") or 1.0)
        if network:
            info = self._info_quiet(canon, offline)
        else:
            info = self._read_json(self._folder(canon) / "info.json")
        code, scale = _currency_from_raw(info.get("currency") if isinstance(info, dict) else None)
        if code:
            return code, scale
        if canon.endswith("=X") and len(canon) == 8 and _CURRENCY_RE.match(canon[3:6]):
            return canon[3:6], 1.0
        return "USD", 1.0

    def currency(self, ticker: str, *, offline: bool = False) -> str:
        """Trading currency as an ISO code (pence, cents and agorot map to the major unit)."""
        return self._currency_and_scale(self._canon(ticker), offline)[0]

    def price_scale(self, ticker: str, *, offline: bool = False) -> float:
        """0.01 for instruments quoted in minor units, else 1.0."""
        return self._currency_and_scale(self._canon(ticker), offline)[1]

    def _kind_on_disk(self, canon: str) -> str:
        meta = self._read_meta(canon)
        if meta.get("kind"):
            return str(meta["kind"])
        info = self._read_json(self._folder(canon) / "info.json")
        if isinstance(info, dict):
            kind = _QUOTE_TYPE_KINDS.get(str(info.get("quoteType") or "").upper())
            if kind:
                return kind
        return _kind_from_symbol(canon)

    def kind(self, ticker: str, *, offline: bool = False) -> str:
        """stock, etf, fund, crypto, index, fx or future."""
        canon = self._canon(ticker)
        meta = self._read_meta(canon)
        if meta.get("kind"):
            return str(meta["kind"])
        info = self._info_quiet(canon, offline)
        return _QUOTE_TYPE_KINDS.get(str(info.get("quoteType") or "").upper()) or \
            _kind_from_symbol(canon)

    # ------------------------------------------------------------- FX and matrices

    def _fx_closes(self, symbol: str, offline: bool) -> pd.Series:
        # Pairs Yahoo does not list are remembered for a while so that every
        # conversion does not probe them again before trying the inverse.
        missing_since = self._fx_missing.get(symbol)
        if missing_since is not None and self._has_part(symbol, "prices"):
            # Downloaded since it was found missing (download() or another caller).
            self._fx_missing.pop(symbol, None)
            missing_since = None
        if (not offline and missing_since is not None
                and self._clock() - missing_since < timedelta(hours=_FX_MISSING_HOURS)):
            raise NoMarketDataError(symbol, symbol, f"Cambio {symbol} non disponibile.")
        try:
            return self.prices(symbol, offline=offline)["close"]
        except NoMarketDataError:
            self._fx_missing[symbol] = self._clock()
            raise

    def _fx_pair(self, base: str, quote: str, offline: bool,
                 errors: list[Exception]) -> pd.Series | None:
        try:
            return self._fx_closes(f"{base}{quote}=X", offline)
        except (NoMarketDataError, DataNotCached) as exc:
            errors.append(exc)
        try:
            return 1.0 / self._fx_closes(f"{quote}{base}=X", offline)
        except (NoMarketDataError, DataNotCached) as exc:
            errors.append(exc)
        return None

    def fx(self, base: str, quote: str, *, offline: bool = False) -> pd.Series:
        """Units of ``quote`` per one unit of ``base``, daily closes."""
        b = str(base).strip().upper()
        q = str(quote).strip().upper()
        if not _CURRENCY_RE.match(b) or not _CURRENCY_RE.match(q):
            raise ValueError(f"Valuta non valida: {base!r} / {quote!r}. Usa codici ISO come EUR o USD.")
        if b == q:
            raise ValueError(f"Cambio {b}/{q} inutile: la valuta di partenza e di arrivo coincidono.")
        errors: list[Exception] = []
        rate = self._fx_pair(b, q, offline, errors)
        if rate is None and "USD" not in (b, q):
            leg1 = self._fx_pair(b, "USD", offline, errors)
            leg2 = self._fx_pair("USD", q, offline, errors) if leg1 is not None else None
            if leg1 is not None and leg2 is not None:
                both = pd.concat([leg1, leg2], axis=1, join="outer").sort_index().ffill(limit=5)
                rate = (both.iloc[:, 0] * both.iloc[:, 1]).dropna()
        if rate is None:
            if offline and any(isinstance(e, DataNotCached) for e in errors):
                raise DataNotCached(f"Cambio {b}/{q} non presente sul disco (modalità offline).")
            raise NoMarketDataError(f"{b}{q}=X", f"{b}{q}=X",
                                    f"Nessun cambio {b}/{q} disponibile su Yahoo Finance.")
        rate = rate.astype(float)
        rate.name = f"{b}{q}"
        rate.index.name = "date"
        return rate

    def matrix(self, tickers: Sequence[str], *, field: str = "adj_close", start: Any = None,
               end: Any = None, ffill_limit: int = 5, currency: str | None = None,
               dropna: str = "common", offline: bool = False) -> pd.DataFrame:
        """One column per ticker on the union of their dates (see the architecture contract)."""
        if field not in PRICE_COLUMNS:
            raise ValueError(f"Campo sconosciuto: {field!r}. Valori ammessi: {', '.join(PRICE_COLUMNS)}.")
        if dropna not in ("common", "none"):
            raise ValueError("dropna deve essere 'common' oppure 'none'.")
        target = currency.strip().upper() if currency else None
        canons = list(dict.fromkeys(self._canon(t) for t in tickers))
        columns: dict[str, pd.Series] = {}
        for canon in canons:
            col = self.prices(canon, offline=offline)[field].astype(float)
            if field in _MONEY_FIELDS:
                code, scale = self._currency_and_scale(canon, offline)
                if scale != 1.0:
                    col = col * scale
                if target and code != target:
                    rate = self.fx(code, target, offline=offline)
                    aligned = rate.reindex(col.index.union(rate.index))
                    if ffill_limit and ffill_limit > 0:
                        aligned = aligned.ffill(limit=ffill_limit)
                    aligned = aligned.reindex(col.index)
                    col = col * aligned
            columns[canon] = col
        if not columns:
            return pd.DataFrame(index=pd.DatetimeIndex([], name="date").as_unit("ns"))
        frame = pd.concat(columns, axis=1, join="outer").sort_index()
        if field in _ZERO_FILL_FIELDS:
            for canon in frame.columns:
                s = frame[canon]
                first, last = s.first_valid_index(), s.last_valid_index()
                if first is None:
                    continue
                inside = (frame.index >= first) & (frame.index <= last)
                frame.loc[inside, canon] = s.loc[inside].fillna(0.0)
        else:
            frame = frame.ffill(limit=ffill_limit) if ffill_limit and ffill_limit > 0 else frame
        frame = _slice_dates(frame, start, end)
        if dropna == "common":
            frame = frame.dropna(how="any")
        frame.index.name = "date"
        frame.columns.name = None
        return frame

    def coverage(self, tickers: Sequence[str]) -> dict[str, tuple[str, str, int]]:
        """First date, last date and row count of the prices on disk (absent tickers omitted)."""
        out: dict[str, tuple[str, str, int]] = {}
        for ticker in tickers:
            canon = self._canon(ticker)
            row = self._price_summary(canon)
            if row[2] > 0:
                out[canon] = row  # type: ignore[assignment]
        return out

    def _price_summary(self, canon: str) -> tuple[str | None, str | None, int]:
        meta = self._read_meta(canon)
        if not self._has_part(canon, "prices"):
            return None, None, 0
        if "rows" in meta:
            return meta.get("first_date"), meta.get("last_date"), int(meta.get("rows") or 0)
        frame = self._read_part(canon, "prices")
        if frame.empty:
            return None, None, 0
        return (frame.index[0].strftime("%Y-%m-%d"), frame.index[-1].strftime("%Y-%m-%d"),
                len(frame))

    # ------------------------------------------------------------- bulk download

    def download(self, tickers: Sequence[str], *,
                 what: Sequence[str] = ("prices", "info", "statements"),
                 max_age_hours: float | None = 18, workers: int = 4,
                 on_progress: Callable[[int, int, DownloadResult], None] | None = None,
                 ) -> list[DownloadResult]:
        """Fetch what is missing or stale for many tickers; never raises for a bad ticker."""
        unknown = [p for p in what if p not in PARTS]
        if unknown:
            raise ValueError(f"Parti sconosciute: {', '.join(map(str, unknown))}. "
                             f"Valori ammessi: {', '.join(PARTS)}.")
        wanted = [p for p in PARTS if p in what]
        slots: list[DownloadResult | str] = []
        seen: set[str] = set()
        for raw in tickers:
            try:
                canon = self._canon(raw)
            except ValueError as exc:
                slots.append(DownloadResult(ticker=str(raw), ok=False, error=str(exc)))
                continue
            if canon not in seen:
                seen.add(canon)
                slots.append(canon)
        canons = [s for s in slots if isinstance(s, str)]
        total = len(slots)
        done = 0

        def report(result: DownloadResult) -> None:
            nonlocal done
            done += 1
            if on_progress is not None:
                try:
                    on_progress(done, total, result)
                except Exception:
                    logger.exception("market store: progress callback failed")

        for slot in slots:
            if isinstance(slot, DownloadResult):
                report(slot)

        batch_status: dict[str, str] = {}
        batch_seconds: dict[str, float] = {}
        if "prices" in wanted:
            need = [c for c in canons if not self._fresh_on_disk(c, "prices", max_age_hours)]
            for i in range(0, len(need), BATCH_SIZE):
                chunk = need[i:i + BATCH_SIZE]
                t0 = time.monotonic()
                try:
                    got = self.fetcher.history_many(chunk) or {}
                except Exception as exc:
                    logger.info("market store: batch download failed: %s", _describe(exc))
                    got = {}
                share = (time.monotonic() - t0) / max(1, len(chunk))
                for canon in chunk:
                    batch_seconds[canon] = share
                    frame = got.get(canon)
                    if frame is None or _normalise_prices(frame).empty:
                        continue
                    try:
                        _, status = self._load(canon, "prices", max_age_hours=max_age_hours,
                                               refresh=True, offline=False, raw=frame,
                                               have_raw=True)
                        batch_status[canon] = status
                    except Exception as exc:
                        logger.info("market store: %s batch prices unusable: %s", canon,
                                    _describe(exc))

        results: dict[str, DownloadResult] = {}
        with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
            futures = {pool.submit(self._download_one, canon, wanted, max_age_hours,
                                   batch_status.get(canon), batch_seconds.get(canon, 0.0)): canon
                       for canon in canons}
            for future in as_completed(futures):
                canon = futures[future]
                try:
                    result = future.result()
                except Exception as exc:
                    result = DownloadResult(ticker=canon, ok=False, error=_describe(exc))
                results[canon] = result
                report(result)
        return [results[s] if isinstance(s, str) else s for s in slots]

    def _download_one(self, canon: str, wanted: list[str], max_age_hours: float | None,
                      prices_status: str | None, extra_seconds: float) -> DownloadResult:
        t0 = time.monotonic()
        parts: dict[str, str] = {}
        no_prices = False
        for part in wanted:
            if part == "prices" and prices_status is not None:
                parts[part] = prices_status
                continue
            if no_prices:
                parts[part] = "error: simbolo senza prezzi su Yahoo Finance, parte saltata"
                continue
            allowed = _PART_KINDS.get(part)
            if allowed is not None and self._kind_on_disk(canon) not in allowed:
                parts[part] = "empty"
                continue
            if part == "prices" or max_age_hours is None:
                age = max_age_hours
            else:
                age = max(float(max_age_hours), DEFAULT_MAX_AGE_HOURS[part])
            try:
                _, status = self._load(canon, part, max_age_hours=age, refresh=False,
                                       offline=False)
            except Exception as exc:
                status = f"error: {_describe(exc)}"
                if part == "prices" and not self._has_part(canon, "prices"):
                    no_prices = True
            parts[part] = status
        first, last, rows = self._price_summary(canon)
        errors = [f"{p}: {s[len('error: '):]}" for p, s in parts.items() if s.startswith("error")]
        return DownloadResult(
            ticker=canon, ok=not errors, parts=parts, rows=rows, first_date=first,
            last_date=last, seconds=round(time.monotonic() - t0 + extra_seconds, 3),
            error="; ".join(errors),
        )

    # ------------------------------------------------------------- disk inventory

    def tickers(self) -> list[str]:
        """Every ticker with a folder in the store, sorted."""
        if not self.root.is_dir():
            return []
        out = []
        for folder in self.root.iterdir():
            if not folder.is_dir() or not folder.name.startswith("t_"):
                continue
            if not ((folder / "meta.json").is_file() or (folder / "prices.csv").is_file()):
                continue
            meta = self._read_json(folder / "meta.json")
            ticker = meta.get("ticker") if isinstance(meta, dict) else None
            out.append(str(ticker or folder.name[2:]))
        return sorted(set(out))

    def status(self, tickers: Sequence[str] | None = None) -> list[dict]:
        """One row per ticker describing what is on disk; never touches the network."""
        rows = []
        for ticker in (self.tickers() if tickers is None else tickers):
            try:
                canon = self._canon(ticker)
            except ValueError as exc:
                rows.append(self._status_row(str(ticker), {}, (None, None, 0), error=str(exc)))
                continue
            meta = self._read_meta(canon)
            summary = self._price_summary(canon)
            error = "; ".join(f"{part}: {err.get('message', '')}"
                              for part, err in (meta.get("errors") or {}).items()
                              if isinstance(err, dict))
            if not self._folder(canon).is_dir():
                error = "Nessun dato scaricato per questo ticker."
            currency = self._currency_and_scale(canon, True, network=False)[0]
            rows.append(self._status_row(canon, meta, summary, error=error,
                                         kind=self._kind_on_disk(canon), currency=currency))
        return rows

    @staticmethod
    def _status_row(ticker: str, meta: dict, summary: tuple, *, error: str,
                    kind: str | None = None, currency: str | None = None) -> dict:
        fetched = meta.get("fetched_at") or {}
        return {
            "ticker": ticker,
            "name": str(meta.get("name") or ticker),
            "kind": kind,
            "currency": currency,
            "rows": summary[2],
            "first_date": summary[0],
            "last_date": summary[1],
            "prices_fetched_at": fetched.get("prices"),
            "info_fetched_at": fetched.get("info"),
            "statements_fetched_at": fetched.get("statements"),
            "has_statements": bool(meta.get("has_statements")),
            "error": error,
        }

    def delete(self, ticker: str) -> None:
        """Remove everything stored for one ticker."""
        canon = self._canon(ticker)
        with self._lock(canon):
            folder = self._folder(canon)
            if folder.is_dir():
                shutil.rmtree(folder)
            self._fx_missing.pop(canon, None)


def _slice_dates(frame: pd.DataFrame, start: Any, end: Any) -> pd.DataFrame:
    if start is None and end is None:
        return frame
    mask = np.ones(len(frame), dtype=bool)
    if start is not None:
        mask &= np.asarray(frame.index >= _naive_timestamp(start))
    if end is not None:
        mask &= np.asarray(frame.index <= _naive_timestamp(end))
    return frame.loc[mask]


def _naive_timestamp(value: Any) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.tzinfo is not None:
        ts = ts.tz_localize(None)
    return ts.normalize()
