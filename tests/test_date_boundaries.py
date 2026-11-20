"""yfinance treats ``end`` as exclusive; we must request one extra day so the
requested end_date (and the current day) is actually included.

Regressions for #986 (current-day OHLCV excluded) and #987 (requested end_date
row omitted).
"""
import pandas as pd
import pytest

import tradingagents.dataflows.stockstats_utils as su
import tradingagents.dataflows.y_finance as yfin
from tradingagents.dataflows.config import set_config


@pytest.mark.unit
def test_get_yfin_requests_inclusive_end(monkeypatch):
    captured = {}

    class FakeTicker:
        def __init__(self, symbol):
            pass

        def history(self, start, end):
            captured["start"] = start
            captured["end"] = end
            idx = pd.to_datetime(["2025-05-08", "2025-05-09"])
            return pd.DataFrame(
                {"Open": [1.0, 2.0], "High": [1.0, 2.0], "Low": [1.0, 2.0],
                 "Close": [1.0, 2.0], "Volume": [1, 2]},
                index=idx,
            )

    monkeypatch.setattr(yfin.yf, "Ticker", FakeTicker)
    out = yfin.get_YFin_data_online("AAPL", "2025-05-01", "2025-05-09")

    # end is requested one day past end_date so 2025-05-09 is included (#987).
    assert captured["end"] == "2025-05-10"
    # Header still reflects the requested range, not the internal +1 day.
    assert "to 2025-05-09" in out


@pytest.mark.unit
def test_load_ohlcv_requests_inclusive_end(monkeypatch, tmp_path):
    set_config({"data_cache_dir": str(tmp_path)})
    captured = {}

    def fake_download(symbol, start, end, **kwargs):
        captured["end"] = end
        idx = pd.to_datetime([pd.Timestamp.today().normalize()])
        return pd.DataFrame(
            {"Open": [100.0], "High": [100.0], "Low": [100.0],
             "Close": [100.0], "Volume": [1]},
            index=idx,
        )

    monkeypatch.setattr(su.yf, "download", fake_download)
    today = pd.Timestamp.today().strftime("%Y-%m-%d")
    su.load_ohlcv("AAPL", today)

    expected_end = (pd.Timestamp.today() + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    assert captured["end"] == expected_end  # tomorrow -> today's row included (#986)


@pytest.mark.unit
def test_load_ohlcv_widens_window_for_dates_before_the_rolling_window(monkeypatch, tmp_path):
    """A backtest date older than 5 years must still get rows.

    The rolling 5y window downloads fine but every row postdates the requested
    date, so the curr_date filter empties the frame and the run dies on a bare
    "no OHLCV data". Such dates get the deep-history floor instead.
    """
    set_config({"data_cache_dir": str(tmp_path)})
    captured = {}

    def fake_download(symbol, start, end, **kwargs):
        captured["start"] = start
        idx = pd.date_range("2010-01-04", pd.Timestamp.today().normalize(), freq="B")
        return pd.DataFrame(
            {"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 1.0, "Volume": 1},
            index=idx,
        )

    monkeypatch.setattr(su.yf, "download", fake_download)
    old_date = (pd.Timestamp.today() - pd.DateOffset(years=6)).strftime("%Y-%m-%d")
    data = su.load_ohlcv("AAPL", old_date)

    assert captured["start"] == su.DEEP_HISTORY_START
    assert not data.empty
    assert data["Date"].max() <= pd.to_datetime(old_date)  # no look-ahead


@pytest.mark.unit
def test_load_ohlcv_keeps_rolling_window_for_recent_dates(monkeypatch, tmp_path):
    set_config({"data_cache_dir": str(tmp_path)})
    captured = {}

    def fake_download(symbol, start, end, **kwargs):
        captured["start"] = start
        idx = pd.date_range(start, pd.Timestamp.today().normalize(), freq="B")
        return pd.DataFrame(
            {"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 1.0, "Volume": 1},
            index=idx,
        )

    monkeypatch.setattr(su.yf, "download", fake_download)
    su.load_ohlcv("AAPL", pd.Timestamp.today().strftime("%Y-%m-%d"))

    # Recent dates keep the 5-year window: no deeper download than needed.
    assert captured["start"] != su.DEEP_HISTORY_START
