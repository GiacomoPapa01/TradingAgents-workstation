"""The agents' routes end to end through a real server, with a fake graph that never spends."""

from __future__ import annotations

import json
import threading

import pytest

from tests.dashboard_helpers import (
    PM_TEXT,
    FakeGraph,
    call,
    fake_graph_factory,
    make_workspace,
    running_server,
    wait_analysis,
)
from tradingagents.dashboard.routes_agents import record_payload, report_markdown
from tradingagents.dashboard.service import AnalysisRecord


@pytest.fixture
def ws(tmp_path):
    workspace = make_workspace(tmp_path)
    yield workspace
    workspace.close()


@pytest.mark.unit
def test_settings_report_profiles_costs_and_availability(ws, tmp_path):
    with running_server(ws) as base:
        status, data, _ = call(base, "GET", "/api/agents/settings")
    assert status == 200 and data["available"] is True and data["provider"] == "anthropic"
    assert [p["key"] for p in data["profiles"]] == ["completa", "rapida", "snella"]
    assert data["profiles"][0]["cost_usd"] == 0.2 and data["language"] == "Italian"
    assert data["data_dir"] == str(tmp_path / "dashboard") and data["memory_days"] == 10
    assert data["api_key_env"] == "ANTHROPIC_API_KEY" and data["api_key_present"] is True


@pytest.mark.unit
def test_full_analysis_lifecycle(ws):
    graph = ws.graph_factory.graph
    with running_server(ws) as base:
        status, record, _ = call(base, "POST", "/api/agents/analyses",
                                 {"ticker": "acme", "profile": "rapida", "shares": "5",
                                  "avg_price": "", "note": "n"})
        assert status == 202
        assert record["ticker"] == "ACME" and record["status"] == "queued"
        assert record["stages"][0] == "Analisti" and record["price"] > 0
        assert record["id"].endswith("-ACME")

        current = wait_analysis(base, record["id"])
        assert current["status"] == "done" and current["rating"] == "Overweight"
        assert "<strong>Rating</strong>: Overweight" in current["html"]["final"]
        assert current["labels"]["final"] == "Portfolio manager"
        assert current["fields"]["Time Horizon"] == "6-12 months"
        assert graph.calls[0]["ticker"] == "ACME" and "holds 5 units of ACME" in \
            graph.calls[0]["position_context"]

        status, text, headers = call(base, "GET", f"/api/agents/analyses/{record['id']}/report.md")
        assert status == 200 and "## Portfolio manager" in text and PM_TEXT.splitlines()[0] in text
        assert headers["Content-Type"].startswith("text/markdown")
        assert f'filename="{record["id"]}.md"' in headers["Content-Disposition"]

        status, data, _ = call(base, "GET", "/api/agents/history?ticker=acme")
        assert status == 200 and data["ticker"] == "ACME"
        assert data["analyses"][0]["id"] == record["id"]
        assert data["analyses"][0]["position"]["shares"] == 5.0

        status, data, _ = call(base, "GET", "/api/agents/recent")
        assert data["analyses"][0]["ticker"] == "ACME"
        assert call(base, "GET", "/api/agents/recent?limit=0")[0] == 400


@pytest.mark.unit
def test_analyses_are_archived_under_prefixed_folders(ws, tmp_path):
    with running_server(ws) as base:
        status, record, _ = call(base, "POST", "/api/agents/analyses", {"ticker": "CON.DE"})
        assert status == 202
        wait_analysis(base, record["id"])
    assert (tmp_path / "dashboard" / "analyses" / "t_CON.DE" / f"{record['id']}.json").is_file()


@pytest.mark.unit
def test_validation_conflicts_and_unknown_ids(tmp_path):
    gate = threading.Event()
    ws = make_workspace(tmp_path, graph_factory=fake_graph_factory(FakeGraph(gate=gate)))
    try:
        with running_server(ws) as base:
            post = "/api/agents/analyses"
            status, data, _ = call(base, "POST", post, {"ticker": "ACME", "shares": "many"})
            assert status == 400 and "shares" in data["error"] and data["code"] == "bad_request"
            assert call(base, "POST", post, {"ticker": "ACME", "shares": "-1"})[0] == 400
            assert call(base, "POST", post, {"ticker": "ACME", "avg_price": True})[0] == 400
            status, data, _ = call(base, "POST", post, {"ticker": ""})
            assert status == 400 and "Ticker" in data["error"]
            status, data, _ = call(base, "POST", post, {"ticker": "ACME", "profile": "nope"})
            assert status == 400 and "Profilo" in data["error"]
            status, data, _ = call(base, "POST", post, {"ticker": "ZZZZ"})
            assert status == 400 and "Nessun dato di mercato" in data["error"]
            assert call(base, "POST", post, "[1, 2]")[0] == 400

            status, first, _ = call(base, "POST", post, {"ticker": "ACME", "shares": "2,5"})
            assert status == 202 and first["position"]["shares"] == 2.5
            status, data, _ = call(base, "POST", post, {"ticker": "acme"})
            assert status == 409 and data["code"] == "busy"
            gate.set()
            assert wait_analysis(base, first["id"])["status"] == "done"

            for bad in ("20260101-000000-AAA", "nope", "20260101-000000-..",
                        "20260101-000000-..%2F..%2Fsecret", "..%2F..%2Fx"):
                status, data, _ = call(base, "GET", f"/api/agents/analyses/{bad}")
                assert status == 404, bad
                assert call(base, "GET", f"/api/agents/analyses/{bad}/report.md")[0] == 404
            assert call(base, "GET", "/api/agents/history?ticker=bad%20one")[0] == 400
            assert call(base, "GET", "/api/agents/history")[0] == 400
    finally:
        gate.set()
        ws.close()


@pytest.mark.unit
def test_without_a_key_only_spending_is_refused(tmp_path, monkeypatch):
    seed = make_workspace(tmp_path)
    with running_server(seed) as base:
        status, record, _ = call(base, "POST", "/api/agents/analyses", {"ticker": "ACME"})
        wait_analysis(base, record["id"])
    seed.close()

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    ws = make_workspace(tmp_path)
    try:
        with running_server(ws) as base:
            status, data, _ = call(base, "GET", "/api/agents/settings")
            assert status == 200 and data["available"] is False
            assert "ANTHROPIC_API_KEY" in data["reason"] and data["api_key_present"] is False
            status, data, _ = call(base, "POST", "/api/agents/analyses", {"ticker": "ACME"})
            assert status == 503 and data["code"] == "agents_unavailable"
            assert ws.graph_factory.graph.calls == []
            # The archive is free to read.
            assert call(base, "GET", f"/api/agents/analyses/{record['id']}")[0] == 200
            assert call(base, "GET", "/api/agents/history?ticker=ACME")[1]["analyses"]
            assert call(base, "GET", "/api/agents/recent")[1]["analyses"][0]["id"] == record["id"]
            # The free snapshot keeps working.
            assert call(base, "GET", "/api/ticker/ACME/snapshot")[0] == 200
    finally:
        ws.close()


@pytest.mark.unit
def test_payload_and_markdown_helpers():
    record = AnalysisRecord(id="20260101-090000-AAA", ticker="AAA", asset_type="stock",
                            date="2026-01-01", profile="rapida", rating="Hold", cost_usd=0.05,
                            seconds=61.0, position_text="no position",
                            reports={"market": "# Mercato\n\nRSI 50.", "final": PM_TEXT})
    payload = record_payload(record)
    assert payload["labels"]["market"] == "Analista di mercato" and "<h4>Mercato</h4>" in payload["html"]["market"]
    assert json.dumps(payload)
    text = report_markdown(record)
    assert text.startswith("# AAA - analisi TradingAgents del 2026-01-01")
    assert "costo API: $0.05" in text and "durata: 61s" in text
    assert "## Posizione comunicata agli agenti" in text
    assert text.index("## Analista di mercato") < text.index("## Portfolio manager")
