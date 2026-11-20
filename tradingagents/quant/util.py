"""Shared helpers of the quantitative toolkit: sampling frequency and JSON conversion."""

from __future__ import annotations

import dataclasses
import datetime as dt
import enum
import math
from decimal import Decimal
from pathlib import PurePath
from typing import Any

import numpy as np
import pandas as pd

_FREQUENCIES = (365.0, 252.0, 52.0, 12.0, 4.0, 1.0)
_WEEKEND_SHARE = 0.1


def _as_dates(index: pd.Index) -> pd.DatetimeIndex | None:
    if isinstance(index, pd.DatetimeIndex):
        return index
    if pd.api.types.is_numeric_dtype(index.dtype) or pd.api.types.is_bool_dtype(index.dtype):
        return None
    try:
        return pd.DatetimeIndex(pd.to_datetime(index, format="ISO8601"))
    except (TypeError, ValueError, OverflowError):
        return None


def periods_per_year(index: pd.Index) -> float:
    """Observations per year implied by a date index (252, 365, 52, 12, 4 or 1).

    Measured from the index itself, so crypto and weekly data are not treated
    as business-day data: daily-spaced data counts as 365 a year when it has
    weekend dates and as 252 when it has none. ``nan`` when there are fewer
    than 3 dates or the index does not hold dates.
    """
    if index is None or len(index) < 3:
        return float("nan")
    idx = _as_dates(pd.Index(index))
    if idx is None:
        return float("nan")
    idx = idx[~idx.isna()].unique().sort_values()
    if len(idx) < 3:
        return float("nan")
    gaps = np.asarray((idx[1:] - idx[:-1]).total_seconds(), dtype=float) / 86_400.0
    if 0.5 <= float(np.median(gaps)) <= 1.5:
        weekend = float(np.mean(idx.dayofweek >= 5))
        return 365.0 if weekend >= _WEEKEND_SHARE else 252.0
    days = float(gaps.sum())
    if days <= 0:
        return float("nan")
    rate = (len(idx) - 1) / (days / 365.25)
    return min(_FREQUENCIES, key=lambda c: abs(math.log(c / rate)))


def _round(x: float, digits: int | None) -> float | None:
    if math.isnan(x) or math.isinf(x):
        return None
    return x if digits is None else round(x, digits)


def _timestamp_text(t: dt.datetime) -> str:
    if t.tzinfo is None and t.hour == 0 and t.minute == 0 and t.second == 0 and t.microsecond == 0:
        return t.date().isoformat()
    return t.isoformat()


def _key(k: Any) -> str:
    if isinstance(k, str):
        return str(k)
    if isinstance(k, enum.Enum):
        return str(k.value)
    if k is pd.NaT or k is None:
        return "null"
    if isinstance(k, dt.datetime):
        return _timestamp_text(k)
    if isinstance(k, dt.date):
        return k.isoformat()
    if isinstance(k, np.datetime64):
        return _timestamp_text(pd.Timestamp(k))
    return str(k)


def _conv(o: Any, d: int | None) -> Any:
    if o is None or o is pd.NA or o is pd.NaT:
        return None
    if isinstance(o, (bool, np.bool_)):
        return bool(o)
    if isinstance(o, enum.Enum):
        return _conv(o.value, d)
    if isinstance(o, str):
        return str(o)
    if isinstance(o, (int, np.integer)):
        return int(o)
    if isinstance(o, (float, np.floating)):
        return _round(float(o), d)
    if isinstance(o, Decimal):
        return None if o.is_nan() else _round(float(o), d)
    if isinstance(o, np.datetime64):
        return None if np.isnat(o) else _timestamp_text(pd.Timestamp(o))
    if isinstance(o, dt.datetime):
        return _timestamp_text(o)
    if isinstance(o, dt.date):
        return o.isoformat()
    if isinstance(o, (dt.timedelta, np.timedelta64)):
        td = pd.Timedelta(o)
        return None if td is pd.NaT else td.total_seconds()
    if isinstance(o, pd.Period):
        return str(o)
    if isinstance(o, PurePath):
        return str(o)
    if isinstance(o, pd.Series):
        if isinstance(o.index, pd.DatetimeIndex):
            return series_json(o, digits=d)
        return {_key(k): _conv(v, d) for k, v in zip(o.index, o.tolist(), strict=True)}
    if isinstance(o, pd.DataFrame):
        if isinstance(o.index, pd.DatetimeIndex):
            return frame_json(o, digits=d)
        return table_json(o, digits=d)
    if isinstance(o, pd.Index):
        return [_conv(v, d) for v in o.tolist()]
    if isinstance(o, np.ndarray):
        if o.dtype.kind == "M":
            return [_conv(v, d) for v in pd.DatetimeIndex(o.ravel())]
        if o.dtype.kind == "m":
            return [_conv(v, d) for v in pd.TimedeltaIndex(o.ravel())]
        return _conv(o.tolist(), d)
    if isinstance(o, pd.api.extensions.ExtensionArray):
        return [_conv(v, d) for v in o.tolist()]
    if isinstance(o, dict):
        return {_key(k): _conv(v, d) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_conv(v, d) for v in o]
    if isinstance(o, (set, frozenset)):
        items = [_conv(v, d) for v in o]
        try:
            return sorted(items)
        except TypeError:
            return items
    if dataclasses.is_dataclass(o) and not isinstance(o, type):
        return {f.name: _conv(getattr(o, f.name), d) for f in dataclasses.fields(o)}
    to_dict = getattr(o, "to_dict", None)
    if callable(to_dict):
        return _conv(to_dict(), d)
    if isinstance(o, np.generic):
        return _conv(o.item(), d)
    return str(o)


def to_jsonable(obj: Any, *, digits: int | None = 6) -> Any:
    """Convert anything the toolkit produces into plain JSON-safe data.

    NaN and infinities become ``None``, floats are rounded to ``digits``
    (``None`` keeps them), timestamps become ISO text and pandas objects
    become the compact payloads of :func:`series_json`, :func:`frame_json`
    and :func:`table_json`.
    """
    return _conv(obj, digits)


def series_json(s: pd.Series, *, digits: int | None = 6) -> dict:
    """``{"dates": [...], "values": [...]}`` for a series (labels become text)."""
    return {
        "dates": [_conv(v, digits) if isinstance(v, (pd.Timestamp, dt.date)) else _key(v)
                  for v in s.index.tolist()],
        "values": [_conv(v, digits) for v in s.tolist()],
    }


def frame_json(df: pd.DataFrame, *, digits: int | None = 6) -> dict:
    """``{"dates": [...], "columns": [...], "data": {col: [...]}}`` for a date-indexed frame."""
    columns = [_key(c) for c in df.columns]
    data = {
        name: [_conv(v, digits) for v in df.iloc[:, i].tolist()]
        for i, name in enumerate(columns)
    }
    return {
        "dates": [_conv(v, digits) if isinstance(v, (pd.Timestamp, dt.date)) else _key(v)
                  for v in df.index.tolist()],
        "columns": columns,
        "data": data,
    }


def table_json(df: pd.DataFrame, *, digits: int | None = 6) -> dict:
    """``{"index": [...], "columns": [...], "rows": [[...], ...]}`` for any frame."""
    rows = df.astype(object).to_numpy().tolist()
    return {
        "index": [_conv(v, digits) if isinstance(v, (pd.Timestamp, dt.date)) else _key(v)
                  for v in df.index.tolist()],
        "columns": [_key(c) for c in df.columns],
        "rows": [[_conv(v, digits) for v in row] for row in rows],
    }


def downsample(s_or_df: pd.Series | pd.DataFrame, max_points: int = 1500):
    """Thin a series or frame evenly to at most ``max_points`` rows, keeping the first and last."""
    n = len(s_or_df)
    max_points = max(int(max_points), 2)
    if n <= max_points:
        return s_or_df
    positions = np.unique(np.round(np.linspace(0, n - 1, max_points)).astype(int))
    return s_or_df.iloc[positions]
