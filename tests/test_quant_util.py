"""Quant util: sampling frequency, JSON conversion and chart downsampling."""

import dataclasses
import datetime as dt
import enum
import json
import math
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tradingagents.quant import util


class _Colour(enum.Enum):
    RED = "rosso"


@dataclasses.dataclass
class _Point:
    x: float
    when: pd.Timestamp


class _WithDict:
    def to_dict(self):
        return {"a": np.float64(1.5), "b": float("nan")}


@pytest.mark.unit
def test_periods_per_year_business_days():
    assert util.periods_per_year(pd.bdate_range("2020-01-01", periods=500)) == 252


@pytest.mark.unit
def test_periods_per_year_business_days_with_holidays():
    idx = pd.bdate_range("2021-01-01", "2023-12-31")
    idx = idx.delete(np.arange(10, len(idx), 40))
    assert util.periods_per_year(idx) == 252


@pytest.mark.unit
def test_periods_per_year_every_day():
    assert util.periods_per_year(pd.date_range("2020-01-01", periods=800, freq="D")) == 365


@pytest.mark.unit
def test_periods_per_year_weekly():
    assert util.periods_per_year(pd.date_range("2020-01-05", periods=150, freq="W")) == 52


@pytest.mark.unit
def test_periods_per_year_monthly_quarterly_yearly():
    assert util.periods_per_year(pd.date_range("2010-01-31", periods=60, freq="ME")) == 12
    assert util.periods_per_year(pd.date_range("2010-03-31", periods=24, freq="QE")) == 4
    assert util.periods_per_year(pd.date_range("2000-12-31", periods=15, freq="YE")) == 1


@pytest.mark.unit
def test_periods_per_year_too_short():
    assert math.isnan(util.periods_per_year(pd.bdate_range("2020-01-01", periods=2)))
    assert math.isnan(util.periods_per_year(pd.DatetimeIndex([])))


@pytest.mark.unit
def test_periods_per_year_short_business_day_series_is_not_daily():
    # One week of trading days spans no weekend, so the calendar rate looks like 365;
    # the absence of weekend dates is what identifies business-day data.
    assert util.periods_per_year(pd.bdate_range("2024-01-01", periods=5)) == 252
    assert util.periods_per_year(pd.bdate_range("2024-01-01", periods=3)) == 252
    assert util.periods_per_year(pd.date_range("2024-01-01", periods=7, freq="D")) == 365
    assert util.periods_per_year(pd.date_range("2024-01-05", periods=3, freq="D")) == 365


@pytest.mark.unit
def test_periods_per_year_ignores_order_duplicates_and_timezone():
    idx = pd.bdate_range("2022-01-03", periods=300, tz="Europe/Rome")
    shuffled = idx[np.random.default_rng(0).permutation(len(idx))].append(idx[:20])
    assert util.periods_per_year(shuffled) == 252
    crypto = pd.date_range("2024-01-01", periods=400, freq="D", tz="UTC")
    assert util.periods_per_year(crypto) == 365


@pytest.mark.unit
def test_periods_per_year_sparse_daily_snaps_to_the_nearest_frequency():
    every_other = pd.bdate_range("2020-01-01", periods=600)[::2]
    assert util.periods_per_year(every_other) == 252


@pytest.mark.unit
def test_periods_per_year_without_dates_is_nan_not_an_error():
    assert math.isnan(util.periods_per_year(pd.RangeIndex(500)))
    assert math.isnan(util.periods_per_year(pd.Index([0.5, 1.5, 2.5, 3.5])))
    assert math.isnan(util.periods_per_year(pd.Index(["a", "b", "c"])))
    as_text = pd.Index([d.date().isoformat() for d in pd.bdate_range("2021-01-01", periods=300)])
    assert util.periods_per_year(as_text) == 252


@pytest.mark.unit
def test_to_jsonable_never_leaks_nan_or_raises_on_odd_inputs():
    payload = {
        "snan": Decimal("sNaN"),
        "qnan": Decimal("NaN"),
        "inf_dec": Decimal("-Infinity"),
        "ext": pd.array([1.5, None, np.inf], dtype="Float64"),
        "cat": pd.Categorical(["a", None]),
        "td": np.array([1_500_000_000, 2_000_000_000], dtype="timedelta64[ns]"),
        "f32": np.array([np.float32("nan"), np.float32(2.0)]),
        "nested": [{"x": (np.inf, {np.float64(1.0): [float("nan")]})}],
        "complex": complex(float("nan"), 1.0),
        "frame": pd.DataFrame({"a": [np.nan, np.inf], "b": pd.array([None, 2], dtype="Int64")}),
    }
    out = util.to_jsonable(payload)
    json.dumps(out, allow_nan=False)
    assert out["snan"] is None and out["qnan"] is None and out["inf_dec"] is None
    assert out["ext"] == [1.5, None, None]
    assert out["cat"] == ["a", None]
    assert out["td"] == [1.5, 2.0]
    assert out["frame"]["rows"] == [[None, None], [None, 2]]


@pytest.mark.unit
def test_to_jsonable_floats():
    out = util.to_jsonable({"a": float("nan"), "b": float("inf"), "c": -math.inf, "d": 1 / 3})
    assert out == {"a": None, "b": None, "c": None, "d": 0.333333}
    assert util.to_jsonable(1 / 3, digits=None) == 1 / 3


@pytest.mark.unit
def test_to_jsonable_numpy_and_pandas_scalars():
    out = util.to_jsonable([np.int64(3), np.float32(0.5), np.bool_(True), np.float64("nan"),
                            pd.NA, pd.NaT, np.array([[1, 2], [3, 4]])])
    assert out == [3, 0.5, True, None, None, None, [[1, 2], [3, 4]]]
    assert type(out[0]) is int and type(out[1]) is float and type(out[2]) is bool


@pytest.mark.unit
def test_to_jsonable_dates():
    assert util.to_jsonable(pd.Timestamp("2024-03-05")) == "2024-03-05"
    assert util.to_jsonable(pd.Timestamp("2024-03-05 14:30")) == "2024-03-05T14:30:00"
    assert util.to_jsonable(dt.date(2024, 3, 5)) == "2024-03-05"
    assert util.to_jsonable(dt.datetime(2024, 3, 5)) == "2024-03-05"
    assert util.to_jsonable(np.datetime64("2024-03-05")) == "2024-03-05"


@pytest.mark.unit
def test_to_jsonable_containers_and_special_types():
    out = util.to_jsonable({
        1: (1, 2),
        pd.Timestamp("2024-01-02"): {3, 1, 2},
        "p": Path("a") / "b",
        "dec": Decimal("1.25"),
        "enum": _Colour.RED,
        "obj": _WithDict(),
        "dc": _Point(0.1234567, pd.Timestamp("2024-01-01")),
    })
    assert out["1"] == [1, 2]
    assert out["2024-01-02"] == [1, 2, 3]
    assert out["p"] == str(Path("a") / "b")
    assert out["dec"] == 1.25
    assert out["enum"] == "rosso"
    assert out["obj"] == {"a": 1.5, "b": None}
    assert out["dc"] == {"x": 0.123457, "when": "2024-01-01"}


@pytest.mark.unit
def test_to_jsonable_series_and_frames():
    idx = pd.date_range("2024-01-01", periods=3)
    s = pd.Series([1.0, np.nan, 3.0], index=idx)
    assert util.to_jsonable(s) == {"dates": ["2024-01-01", "2024-01-02", "2024-01-03"],
                                   "values": [1.0, None, 3.0]}
    plain = pd.Series({"a": 1.0, "b": np.inf})
    assert util.to_jsonable(plain) == {"a": 1.0, "b": None}

    df = pd.DataFrame({"x": [1.0, 2.0, 3.0], "y": [np.nan, 5.0, 6.0]}, index=idx)
    assert util.to_jsonable(df) == {
        "dates": ["2024-01-01", "2024-01-02", "2024-01-03"],
        "columns": ["x", "y"],
        "data": {"x": [1.0, 2.0, 3.0], "y": [None, 5.0, 6.0]},
    }
    table = pd.DataFrame({"a": [1.5, np.nan], "b": ["u", "v"]}, index=[2020, 2021])
    assert util.to_jsonable(table) == {
        "index": ["2020", "2021"], "columns": ["a", "b"], "rows": [[1.5, "u"], [None, "v"]]}


@pytest.mark.unit
def test_to_jsonable_table_with_dates_and_missing_dates():
    df = pd.DataFrame({"peak": [pd.Timestamp("2024-01-02")], "recovery": [pd.NaT],
                       "depth": [-0.1]})
    out = util.to_jsonable(df)
    assert out["rows"] == [["2024-01-02", None, -0.1]]


@pytest.mark.unit
def test_to_jsonable_output_is_strict_json():
    idx = pd.date_range("2024-01-01", periods=4)
    payload = {"s": pd.Series([np.nan, np.inf, 1.0, 2.0], index=idx),
               "df": pd.DataFrame({"a": [np.nan] * 4}, index=idx), "x": np.float64("inf")}
    text = json.dumps(util.to_jsonable(payload), allow_nan=False)
    assert "NaN" not in text and "Infinity" not in text


@pytest.mark.unit
def test_downsample_keeps_first_and_last():
    idx = pd.bdate_range("2015-01-01", periods=5000)
    s = pd.Series(np.arange(5000.0), index=idx)
    out = util.downsample(s, 500)
    assert len(out) <= 500
    assert out.index[0] == idx[0] and out.index[-1] == idx[-1]
    assert out.index.is_monotonic_increasing
    frame = util.downsample(pd.DataFrame({"a": s, "b": -s}), 100)
    assert frame.index[0] == idx[0] and frame.index[-1] == idx[-1] and len(frame) <= 100


@pytest.mark.unit
def test_downsample_short_input_untouched():
    s = pd.Series(range(10), index=pd.date_range("2024-01-01", periods=10))
    assert util.downsample(s, 1500) is s
    assert len(util.downsample(s, 2)) == 2
