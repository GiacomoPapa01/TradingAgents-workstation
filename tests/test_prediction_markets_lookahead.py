"""Prediction markets only serve today's odds, so a historical run must skip them."""

from datetime import date

import pytest

import tradingagents.agents.utils.prediction_markets_tools as mod


@pytest.mark.unit
def test_historical_date_skips_the_vendor(monkeypatch):
    called = []
    monkeypatch.setattr(mod, "route_to_vendor", lambda *a: called.append(a) or "ODDS")

    out = mod.get_prediction_markets.invoke(
        {"topic": "Fed rate cut", "curr_date": "2026-03-13", "limit": 3}
    )

    assert called == []
    assert "skipped for the historical date 2026-03-13" in out
    assert "look-ahead" in out


@pytest.mark.unit
def test_live_date_reaches_the_vendor(monkeypatch):
    called = []
    monkeypatch.setattr(mod, "route_to_vendor", lambda *a: called.append(a) or "ODDS")

    out = mod.get_prediction_markets.invoke(
        {"topic": "Fed rate cut", "curr_date": date.today().isoformat(), "limit": 3}
    )

    assert out == "ODDS"
    assert called == [("get_prediction_markets", "Fed rate cut", 3)]


@pytest.mark.unit
def test_curr_date_is_a_required_tool_argument():
    schema = mod.get_prediction_markets.args_schema.model_json_schema()
    assert "curr_date" in schema["required"]
