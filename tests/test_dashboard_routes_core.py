"""Core routes through a real server: meta, the route list and the background jobs."""

from __future__ import annotations

import sys
import threading
import types

import pytest

from tests.dashboard_helpers import call, make_workspace, running_server, wait_job


@pytest.fixture
def ws(tmp_path):
    workspace = make_workspace(tmp_path)
    yield workspace
    workspace.close()


@pytest.mark.unit
def test_meta_reports_version_features_directories_and_currency(ws, tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "tradingagents.advisor", None)
    monkeypatch.setitem(sys.modules, "tradingagents.advisor.profile", None)
    with running_server(ws) as base:
        status, meta, _ = call(base, "GET", "/api/meta")
    assert status == 200 and meta["app"] == "TradingAgents" and meta["version"]
    assert meta["directories"]["market"] == str(tmp_path / "market")
    assert set(meta["directories"]) == {"market", "advisor", "dashboard", "broker", "strategies"}
    assert meta["features"]["agents"]["available"] is True
    assert meta["features"]["advisor"]["available"] is False
    assert {"configured", "environment", "real_trading_allowed"} <= set(meta["features"]["etoro"])
    assert meta["base_currency"] == "EUR"          # default without an advisor profile
    assert {"routes_core", "routes_agents", "routes_ticker"} <= set(meta["modules"])
    assert ws.token not in str(meta)


@pytest.mark.unit
def test_meta_reads_the_base_currency_from_the_profile(ws, monkeypatch):
    package = types.ModuleType("tradingagents.advisor")
    package.__path__ = []
    profile = types.ModuleType("tradingagents.advisor.profile")

    class ProfileStore:
        def __init__(self, root):
            pass

        def load(self):
            return types.SimpleNamespace(base_currency="USD")

    profile.ProfileStore = ProfileStore
    monkeypatch.setitem(sys.modules, "tradingagents.advisor", package)
    monkeypatch.setitem(sys.modules, "tradingagents.advisor.profile", profile)
    with running_server(ws) as base:
        assert call(base, "GET", "/api/meta")[1]["base_currency"] == "USD"


@pytest.mark.unit
def test_route_list_documents_every_route(ws):
    with running_server(ws) as base:
        status, data, _ = call(base, "GET", "/api/meta/routes")
    assert status == 200
    routes = {(r["method"], r["pattern"]): r for r in data["routes"]}
    for key in [("GET", "/api/meta"), ("GET", "/api/meta/routes"), ("GET", "/api/jobs"),
                ("GET", "/api/jobs/{id}"), ("DELETE", "/api/jobs/{id}"),
                ("GET", "/api/agents/settings"), ("POST", "/api/agents/analyses"),
                ("GET", "/api/agents/analyses/{id}"), ("GET", "/api/agents/analyses/{id}/report.md"),
                ("GET", "/api/agents/history"), ("GET", "/api/agents/recent"),
                ("GET", "/api/ticker/{ticker}/snapshot"), ("GET", "/api/ticker/search")]:
        assert key in routes, key
        assert routes[key]["doc"], key
    assert routes[("GET", "/api/meta")]["module"] == "routes_core"
    assert routes[("POST", "/api/agents/analyses")]["module"] == "routes_agents"
    assert routes[("GET", "/api/ticker/search")]["module"] == "routes_ticker"


@pytest.mark.unit
def test_jobs_list_poll_and_cancel(ws):
    release = threading.Event()
    started = threading.Event()

    def slow(progress):
        progress(1, 2, "A metà")
        started.set()          # only after the first progress call, or the poll below races it
        while not release.wait(0.01):
            progress(1, 2, "A metà")
        return {"x": 1}

    with running_server(ws) as base:
        assert call(base, "GET", "/api/jobs")[1] == {"jobs": []}
        quick = ws.jobs.submit("demo", lambda progress: {"value": float("nan"), "ok": 2},
                               label="Veloce")
        done = wait_job(base, quick["id"])
        assert done["status"] == "done" and done["result"] == {"value": None, "ok": 2}

        job = ws.jobs.submit("demo", slow, label="Lento")
        assert started.wait(5)
        status, listed, _ = call(base, "GET", "/api/jobs")
        assert status == 200 and [j["id"] for j in listed["jobs"]][0] == job["id"]
        assert "result" not in listed["jobs"][1]
        status, running, _ = call(base, "GET", f"/api/jobs/{job['id']}")
        assert running["status"] == "running" and running["message"] == "A metà"

        status, data, _ = call(base, "DELETE", f"/api/jobs/{job['id']}")
        assert status == 200 and data["cancelled"] is True
        assert wait_job(base, job["id"])["status"] == "cancelled"
        status, data, _ = call(base, "DELETE", f"/api/jobs/{job['id']}")
        assert status == 200 and data["cancelled"] is False

        status, data, _ = call(base, "GET", "/api/jobs/unknown")
        assert status == 404 and data["code"] == "not_found"
        assert call(base, "DELETE", "/api/jobs/unknown")[0] == 404
        release.set()
