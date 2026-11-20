"""The memory log measures each decision over ``memory_holding_days`` trading days
and, when resolving during a historical replay, never looks past the run date."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import MagicMock

import pandas as pd
import pytest

from tradingagents.graph import trading_graph as tg


class _FakeTicker:
    """Stands in for ``yf.Ticker``: records the window asked for, serves one close per day."""

    windows: list[tuple[str, str]] = []

    def __init__(self, symbol):
        self.symbol = symbol

    def history(self, start, end):
        _FakeTicker.windows.append((start, end))
        idx = pd.bdate_range(start, pd.Timestamp(end) - pd.Timedelta(days=1))
        base = 100.0 if self.symbol != "SPY" else 50.0
        return pd.DataFrame({"Close": [base + i for i in range(len(idx))]}, index=idx)


def _bare_graph(config):
    graph = tg.TradingAgentsGraph.__new__(tg.TradingAgentsGraph)
    graph.config = config
    graph.memory_log = MagicMock()
    graph.reflector = MagicMock()
    graph.reflector.reflect_on_final_decision.return_value = "lesson"
    return graph


@pytest.fixture
def fake_yf(monkeypatch):
    _FakeTicker.windows = []
    monkeypatch.setattr(tg.yf, "Ticker", _FakeTicker)
    return _FakeTicker


@pytest.mark.unit
def test_fetch_returns_uses_the_requested_horizon_and_caps_at_as_of(fake_yf):
    graph = _bare_graph({})
    raw, alpha, days = graph._fetch_returns("AAA", "2026-07-01", holding_days=10, benchmark="SPY")
    assert days == 10 and raw == pytest.approx(10 / 100) and alpha == pytest.approx(10 / 100 - 10 / 50)
    assert fake_yf.windows[0] == ("2026-07-01", "2026-07-28")  # 2 * 10 + 7 calendar days

    fake_yf.windows.clear()
    raw, alpha, days = graph._fetch_returns(
        "AAA", "2026-07-01", holding_days=10, benchmark="SPY", as_of="2026-07-08",
    )
    assert fake_yf.windows[0] == ("2026-07-01", "2026-07-09")  # nothing after the run date
    assert days == 5  # only the five closes that existed by then


@pytest.mark.unit
def test_resolve_pending_entries_reads_the_horizon_from_config_and_passes_the_run_date(fake_yf):
    graph = _bare_graph({"memory_holding_days": 10, "benchmark_map": {"": "SPY"}})
    graph.memory_log.get_pending_entries.return_value = [
        {"ticker": "AAA", "date": "2026-07-01", "decision": "**Rating**: Hold"},
        {"ticker": "BBB", "date": "2026-07-01", "decision": "other ticker, left alone"},
    ]
    graph._resolve_pending_entries("AAA", as_of="2026-07-15")
    updates = graph.memory_log.batch_update_with_outcomes.call_args.args[0]
    assert len(updates) == 1 and updates[0]["ticker"] == "AAA"
    assert updates[0]["holding_days"] == 10 and updates[0]["reflection"] == "lesson"
    assert all(end <= "2026-07-16" for _, end in fake_yf.windows)
    assert datetime.strptime(fake_yf.windows[0][1], "%Y-%m-%d") > datetime(2026, 7, 14)
