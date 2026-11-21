"""Routes of the AI research dashboard through a real server; no network, no model spend."""

from __future__ import annotations

import pytest

from tests.dashboard_helpers import (
    FakeGraph,
    call,
    fake_graph_factory,
    make_workspace,
    running_server,
    wait_analysis,
    wait_job,
)
from tradingagents.dashboard import routes_research
from tradingagents.dashboard.research_sources import TRACER
from tradingagents.dashboard.service import AnalysisRecord


class TracingGraph(FakeGraph):
    """A graph whose analysts 'fetch' through the traced vendor wrappers, like the real engine."""

    def propagate(self, ticker, date, asset_type="stock", position_context="", on_chunk=None):
        news = TRACER._wrap("get_news", "yfinance",
                            lambda t, s, e: "### Headline (source: Wire)\nLink: https://example.com/h\n\n")
        macro = TRACER._wrap("get_macro_indicators", "fred", lambda *a: "DATA_UNAVAILABLE: no key")
        news(ticker, "2026-11-14", date)
        macro("DGS10", date, 30)
        return super().propagate(ticker, date, asset_type, position_context, on_chunk)


@pytest.fixture
def ws(tmp_path):
    workspace = make_workspace(tmp_path, graph_factory=fake_graph_factory(TracingGraph()))
    yield workspace
    workspace.close()


@pytest.mark.unit
def test_config_describes_the_engine_without_inventing_options(ws):
    with running_server(ws) as base:
        status, data, _ = call(base, "GET", "/api/research/config")
    assert status == 200 and data["available"] and data["provider"] == "anthropic"
    assert data["cancellation"] is False
    assert [s["stage"] for s in data["pipeline"]] == list(data["stages"])
    keys = [a["key"] for s in data["pipeline"] for a in s["agents"]]
    assert keys[:4] == ["market", "sentiment", "news", "fundamentals"] and keys[-1] == "final"
    assert data["rounds"] == {"debate": 1, "risk": 1} and data["crypto_skips"] == ["Analista dei fondamentali"]
    assert "ANTHROPIC_API_KEY" in data["key_env"] and "sk-" not in str(data)


@pytest.mark.unit
def test_target_identifies_the_asset_and_its_last_research(ws):
    with running_server(ws) as base:
        status, empty, _ = call(base, "GET", "/api/research/target?ticker=acme")
        assert status == 200 and empty["ticker"] == "ACME" and empty["last_analysis"] is None
        assert empty["asset_type"] == "stock" and len(empty["analysts"]) == 4
        status, rec, _ = call(base, "POST", "/api/agents/analyses", {"ticker": "ACME", "profile": "rapida"})
        wait_analysis(base, rec["id"])
        status, after, _ = call(base, "GET", "/api/research/target?ticker=ACME")
        status_c, crypto, _ = call(base, "GET", "/api/research/target?ticker=BTC-USD")
    assert after["last_analysis"]["id"] == rec["id"] and after["analyses_count"] == 1
    assert status_c == 200 and crypto["asset_type"] == "crypto" and len(crypto["analysts"]) == 3


@pytest.mark.unit
def test_target_unknown_symbol_is_a_clear_error(ws):
    with running_server(ws) as base:
        status, data, _ = call(base, "GET", "/api/research/target?ticker=ZZZZ")
    assert status == 404 and data["code"] == "no_data"


@pytest.mark.unit
def test_providers_listing_makes_no_request_and_hides_keys(ws, monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("listing must not touch the network")

    monkeypatch.setattr(routes_research, "run_provider_test", forbidden)
    with running_server(ws) as base:
        status, data, _ = call(base, "GET", "/api/research/providers")
    rows = {p["key"]: p for p in data["providers"]}
    assert status == 200 and rows["web_search"]["status"] == "absent"
    assert rows["yfinance"]["status"] == "untested"      # code exists, but nothing proved it works
    assert "sk-" not in str(data)


@pytest.mark.unit
def test_provider_test_runs_as_a_job_and_updates_the_status(ws, monkeypatch):
    seen = []

    def fake_test(key, config, health, *, ticker, env):
        seen.append((key, ticker))
        result = {"key": key, "ok": key == "fred", "checks": [], "summary": "s", "at": "2026-11-21T10:00:00"}
        health.set_test(key, result)
        return result

    monkeypatch.setattr(routes_research, "run_provider_test", fake_test)
    with running_server(ws) as base:
        status, started, _ = call(base, "POST", "/api/research/providers/test",
                                  {"providers": ["fred", "polymarket"], "ticker": "msft"})
        assert status == 202
        job = wait_job(base, started["job_id"])
    assert seen == [("fred", "MSFT"), ("polymarket", "MSFT")]
    states = {p["key"]: p["status"] for p in job["result"]["providers"]}
    assert states["fred"] == "ok" and states["polymarket"] == "failing"


@pytest.mark.unit
@pytest.mark.parametrize("body", [{"providers": ["nope"]}, {"providers": "fred"}, {"providers": [1]}])
def test_provider_test_rejects_bad_input(ws, body):
    with running_server(ws) as base:
        status, data, _ = call(base, "POST", "/api/research/providers/test", body)
    assert status == 400 and "error" in data


@pytest.mark.unit
def test_provider_test_needs_the_session_token(ws):
    with running_server(ws) as base:
        status, _, _ = call(base, "POST", "/api/research/providers/test", {}, token=None)
    assert status in (401, 403)


@pytest.mark.unit
def test_a_research_keeps_its_sources_and_they_survive_a_reload(ws):
    with running_server(ws) as base:
        _, rec, _ = call(base, "POST", "/api/agents/analyses", {"ticker": "ACME", "profile": "rapida"})
        done = wait_analysis(base, rec["id"])
        _, again, _ = call(base, "GET", f"/api/agents/analyses/{rec['id']}")
    assert done["status"] == "done"
    sources = again["sources"]
    assert [s["tool"] for s in sources] == ["get_news", "get_macro_indicators"]
    news, macro = sources
    assert news["provider"] == "yfinance" and news["status"] == "ok" and news["items"][0]["url"] == "https://example.com/h"
    assert macro["provider"] == "fred" and macro["status"] == "error"
    assert again["reports"]["final"] and "html" in again


@pytest.mark.unit
def test_old_records_without_sources_still_load():
    old = AnalysisRecord.from_dict({"id": "20260101-000000-X", "ticker": "X", "asset_type": "stock",
                                    "date": "2026-01-01", "profile": "rapida"})
    assert old.sources == []
