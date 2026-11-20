"""Ticker routes through a real server: the snapshot from the store and the ticker search."""

from __future__ import annotations

import pytest

from tests.dashboard_helpers import call, make_workspace, running_server


@pytest.fixture
def ws(tmp_path):
    workspace = make_workspace(tmp_path)
    yield workspace
    workspace.close()


@pytest.mark.unit
def test_snapshot_route_reads_the_store(ws, tmp_path):
    with running_server(ws) as base:
        status, data, _ = call(base, "GET", "/api/ticker/acme/snapshot")
        assert status == 200 and data["ticker"] == "ACME" and data["kind"] == "stock"
        assert data["name"] == "Acme Industries"
        assert {"technicals", "fundamentals", "checks", "series"} <= set(data)
        assert data["technicals"]["price"] > 0 and data["checks"]
        assert len(data["series"]["dates"]) == len(data["series"]["close"]) > 200
        assert (tmp_path / "market" / "t_ACME" / "prices.csv").is_file()

        status, data, _ = call(base, "GET", "/api/ticker/SPY/snapshot")
        assert status == 200 and data["kind"] == "etf"
        status, data, _ = call(base, "GET", "/api/ticker/%5EGSPC/snapshot")
        assert status == 200 and data["ticker"] == "^GSPC"
        status, data, _ = call(base, "GET", "/api/ticker/CON.DE/snapshot")
        assert status == 200 and (tmp_path / "market" / "t_CON.DE").is_dir()


@pytest.mark.unit
def test_snapshot_errors(ws):
    with running_server(ws) as base:
        status, data, _ = call(base, "GET", "/api/ticker/MSFT/snapshot?offline=1")
        assert status == 409 and data["code"] == "not_cached" and "MSFT" in data["error"]
        assert call(base, "GET", "/api/ticker/MSFT/snapshot")[0] == 200
        assert call(base, "GET", "/api/ticker/MSFT/snapshot?offline=1")[0] == 200
        status, data, _ = call(base, "GET", "/api/ticker/ZZZZ/snapshot")
        assert status == 404 and data["code"] == "no_data" and "ZZZZ" in data["error"]
        status, data, _ = call(base, "GET", "/api/ticker/bad%20one/snapshot")
        assert status == 400 and "Ticker non valido" in data["error"]
        status, data, _ = call(base, "GET", "/api/ticker/ACME/snapshot?offline=forse")
        assert status == 400 and data["code"] == "bad_request"
        ws.store.fetcher.fail.add("NVDA")
        status, data, _ = call(base, "GET", "/api/ticker/NVDA/snapshot")
        assert status == 404 and data["code"] == "no_data"


@pytest.mark.unit
def test_search_finds_universes_and_disk(ws):
    ws.store.download(["ACME", "SPY"], what=("prices", "info"))
    with running_server(ws) as base:
        status, data, _ = call(base, "GET", "/api/ticker/search?q=eni")
        assert status == 200 and data["query"] == "eni"
        first = data["results"][0]
        assert first["ticker"] == "ENI.MI" and first["name"] == "Eni"
        assert "ftse_mib" in first["universes"] and first["on_disk"] is False

        status, data, _ = call(base, "GET", "/api/ticker/search?q=industries")
        acme = next(r for r in data["results"] if r["ticker"] == "ACME")
        assert acme["on_disk"] is True and acme["kind"] == "stock" and acme["last_date"]

        status, data, _ = call(base, "GET", "/api/ticker/search?q=spy")
        spy = data["results"][0]
        assert spy["ticker"] == "SPY" and spy["on_disk"] is True

        status, data, _ = call(base, "GET", "/api/ticker/search")
        assert [r["ticker"] for r in data["results"]] == ["ACME", "SPY"]

        status, data, _ = call(base, "GET", "/api/ticker/search?q=QWXZ")
        assert data["results"] == [{"ticker": "QWXZ", "name": "", "kind": None, "on_disk": False,
                                    "last_date": None, "universes": [], "typed": True}]
        status, data, _ = call(base, "GET", "/api/ticker/search?q=a&limit=3")
        assert len(data["results"]) <= 4
        assert call(base, "GET", "/api/ticker/search?q=a&limit=0")[0] == 400
        assert call(base, "GET", "/api/ticker/search?q=a&limit=x")[0] == 400
        assert call(base, "GET", "/api/ticker/search?q=" + "a" * 61)[0] == 400
        # Free text that is not a symbol simply has no typed suggestion.
        status, data, _ = call(base, "GET", "/api/ticker/search?q=%3Cscript%3E")
        assert status == 200 and data["results"] == []
