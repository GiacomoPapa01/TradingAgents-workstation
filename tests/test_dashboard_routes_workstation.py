"""Workstation routes through a real server on the fake market: chart, data, company, portfolio,
strategies, screener, advisor and broker (without eToro keys). No network, nothing outside tmp."""

from __future__ import annotations

import pytest

from tests.dashboard_helpers import call, make_workspace, running_server, wait_job

pytestmark = pytest.mark.unit

TICKERS = ["ACME", "MSFT", "BANK", "SPY", "TLT", "GLD", "SWDA.MI"]


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    ws = make_workspace(tmp_path_factory.mktemp("workstation"))
    with running_server(ws) as url:
        status, data, _ = call(url, "POST", "/api/data/download", {"tickers": TICKERS})
        assert status == 202, data
        job = wait_job(url, data["job_id"], timeout=60)
        assert job["status"] == "done", job
        assert job["result"]["summary"]["failed"] == 0
        yield url
    ws.close()


def job_result(base, path, body, timeout=60):
    status, data, _ = call(base, "POST", path, body)
    assert status == 202, data
    job = wait_job(base, data["job_id"], timeout=timeout)
    assert job["status"] == "done", job
    return job["result"]


# --------------------------------------------------------------------------- chart and data


def test_chart_routes(base):
    status, data, _ = call(base, "GET", "/api/chart/indicators")
    assert status == 200 and any(i["key"] == "sma" for i in data["indicators"])
    status, data, _ = call(base, "GET", "/api/chart/ACME?indicators=sma:50,rsi:14&compare=SPY")
    assert status == 200, data
    n = len(data["dates"])
    assert n > 200 and len(data["ohlcv"]["close"]) == n and len(data["drawdown"]) == n
    assert [i["key"] for i in data["indicators"]] == ["sma", "rsi"]
    assert data["compare"][0]["ticker"] == "SPY" and len(data["compare"][0]["values"]) == n
    status, data, _ = call(base, "GET", "/api/chart/ACME?indicators=nonesiste:3")
    assert status == 400
    status, data, _ = call(base, "GET", "/api/chart/ACME/stats")
    assert status == 200 and isinstance(data, dict)


def test_data_routes(base):
    status, data, _ = call(base, "GET", "/api/data/universes")
    assert status == 200 and any(u["key"] == "ftse_mib" for u in data["universes"])
    status, data, _ = call(base, "GET", "/api/data/universes/dow30")
    assert status == 200 and len(data["members"]) == 30
    assert call(base, "PUT", "/api/data/watchlists/prova", {"tickers": ["acme", "SPY"]})[0] == 200
    assert call(base, "POST", "/api/data/watchlists/prova/items", {"ticker": "tlt"})[0] == 200
    status, data, _ = call(base, "GET", "/api/data/watchlists")
    lists = {w["name"]: w for w in data["watchlists"]}
    assert lists["prova"]["tickers"] == ["ACME", "SPY", "TLT"]
    assert call(base, "DELETE", "/api/data/watchlists/prova/items/SPY")[0] == 200
    assert call(base, "DELETE", "/api/data/watchlists/prova")[0] == 200
    status, data, _ = call(base, "GET", "/api/data/status")
    assert status == 200 and {"ACME", "SPY"} <= {r["ticker"] for r in data["rows"]}
    assert call(base, "PUT", "/api/data/watchlists/x", {"tickers": "non una lista"})[0] == 400


# --------------------------------------------------------------------------- company


def test_company_routes(base):
    status, data, _ = call(base, "GET", "/api/company/ACME", timeout=60)
    assert status == 200, data
    assert data["ticker"] == "ACME" and data["summary"]
    status, data, _ = call(base, "POST", "/api/company/ACME/dcf", {"growth_1": 0.05, "discount_rate": 0.09})
    assert status in (200, 409), data
    status, text, headers = call(base, "GET", "/api/company/ACME/report.md", timeout=60)
    assert status == 200 and "ACME" in text and "markdown" in headers.get("Content-Type", "")
    assert call(base, "GET", "/api/company/ZZZZ")[0] == 404


# --------------------------------------------------------------------------- portfolio


def test_portfolio_analyse_optimise_project(base):
    status, r, _ = call(base, "POST", "/api/portfolio/analyse",
                        {"weights": {"ACME": 60, "TLT": 40}, "benchmark": "SPY"}, timeout=60)
    assert status == 200, r
    assert r["metrics"]["final_value"] > 0 and r["benchmark"] == "SPY"
    assert len(r["value"]["dates"]) > 200
    status, r, _ = call(base, "POST", "/api/portfolio/analyse", {"weights": {}})
    assert status == 400
    status, r, _ = call(base, "POST", "/api/portfolio/optimise",
                        {"tickers": ["ACME", "TLT", "GLD"], "max_weight": 0.6}, timeout=60)
    assert status == 200, r
    for res in r["results"].values():
        assert sum(res["weights"].values()) == pytest.approx(1.0, abs=1e-3)
        assert max(res["weights"].values()) <= 0.6 + 1e-3
    status, r, _ = call(base, "POST", "/api/portfolio/project",
                        {"weights": {"ACME": 0.5, "TLT": 0.5}, "years": 5, "annual_mean": 0.04}, timeout=60)
    assert status == 200, r
    p = r["terminal"]["percentiles"]
    assert p["p5"] <= p["p50"] <= p["p95"]


def test_portfolio_jobs_and_mixes(base):
    r = job_result(base, "/api/portfolio/combinations", {"tickers": ["ACME", "MSFT", "TLT", "GLD"], "k": 2})
    assert r["evaluated"] == 6 and r["verdict"]
    r = job_result(base, "/api/portfolio/walkforward", {"tickers": ["ACME", "TLT", "GLD"], "method": "min_variance"})
    assert r["verdict"] and "baseline" in r
    assert call(base, "PUT", "/api/portfolio/mixes/prudente", {"weights": {"SPY": 0.3, "TLT": 0.7}})[0] == 200
    status, data, _ = call(base, "GET", "/api/portfolio/mixes")
    assert data["mixes"]["prudente"]["TLT"] == pytest.approx(0.7)
    assert call(base, "DELETE", "/api/portfolio/mixes/prudente")[0] == 200
    assert "prudente" not in call(base, "GET", "/api/portfolio/mixes")[1]["mixes"]


# --------------------------------------------------------------------------- strategies and screener


def test_strategy_routes(base):
    status, data, _ = call(base, "GET", "/api/strategies")
    keys = {s["key"] for s in data["strategies"]}
    assert {"buy_hold", "sma_trend", "momentum_rotation"} <= keys
    status, r, _ = call(base, "POST", "/api/strategies/backtest",
                        {"key": "sma_trend", "tickers": ["ACME"], "params": {"n": 50}}, timeout=60)
    assert status == 200, r
    assert r["params"] == {"n": 50} and "baseline_metrics" in r and r["price"]["values"]
    status, r, _ = call(base, "POST", "/api/strategies/backtest",
                        {"key": "sma_trend", "tickers": ["ACME"], "params": {"window": 50}})
    assert status == 400 and "window" in r["error"]
    r = job_result(base, "/api/strategies/sweep",
                   {"key": "sma_trend", "tickers": ["ACME"], "grid": {"n": [20, 50, 100]}})
    assert r["n_trials"] == 3 and len(r["rows"]) == 3 and r["verdict"]


def test_screener_routes(base):
    status, meta, _ = call(base, "GET", "/api/screener/meta")
    assert status == 200 and meta["default_preset"] in meta["presets"]
    r = job_result(base, "/api/screener/run", {"tickers": ["ACME", "MSFT", "BANK", "SPY"], "preset": "momentum"})
    assert r["total"] == 4 and r["rows"][0]["score"] >= r["rows"][-1]["score"]
    r = job_result(base, "/api/screener/run", {"tickers": ["ACME", "MSFT", "SPY"], "filters": {"kinds": ["etf"]}})
    assert [row["ticker"] for row in r["rows"]] == ["SPY"]
    status, data, _ = call(base, "POST", "/api/screener/run", {"tickers": ["ACME"], "preset": "magia"})
    assert status == 400


# --------------------------------------------------------------------------- advisor


def test_advisor_routes(base):
    status, data, _ = call(base, "GET", "/api/advisor/profile")
    assert status == 200 and "bilanciato" in data["risk_levels"]
    status, data, _ = call(base, "PUT", "/api/advisor/profile",
                           {"capital": 5000, "risk_level": "bilanciato", "benchmark": "SWDA.MI"})
    assert status == 200 and data["profile"]["risk_level"] == "bilanciato"
    assert call(base, "PUT", "/api/advisor/profile", {"risk_level": "spericolato"})[0] == 400

    assert call(base, "PUT", "/api/advisor/holdings", {"positions": [], "cash": 1000})[0] == 200
    for ticker, units in (("SPY", 5), ("ACME", 10), ("TLT", 8)):
        status, data, _ = call(base, "POST", "/api/advisor/holdings",
                               {"ticker": ticker, "units": units, "avg_price": 50})
        assert status == 200, data
    value = data["value"]
    assert {p["ticker"] for p in value["positions"]} == {"SPY", "ACME", "TLT"}
    assert value["total"] == pytest.approx(value["invested"] + 1000)

    status, d, _ = call(base, "GET", "/api/advisor/dossier/ACME", timeout=60)
    assert status == 200 and d["verdict"]["class"]
    status, p, _ = call(base, "POST", "/api/advisor/pretrade", {"ticker": "MSFT", "amount": 300}, timeout=60)
    assert status == 200 and p["verdict"]["class"] in ("procedi", "riduci", "aspetta", "evita")
    assert p["checks"] and p["sizing"]["suggested_amount"] >= 0
    assert call(base, "POST", "/api/advisor/pretrade", {"ticker": "MSFT"})[0] == 400
    status, r, _ = call(base, "GET", "/api/advisor/review", timeout=60)
    assert status == 200 and r["summary"] and "diagnosis" in r
    status, r, _ = call(base, "POST", "/api/advisor/rebalance", {"method": "equal_weight"}, timeout=60)
    assert status == 200 and set(r["targets"]) == {"SPY", "ACME", "TLT"}
    status, r, _ = call(base, "POST", "/api/advisor/rebalance", {"weights": {"SPY": 0.5}}, timeout=60)
    assert status == 200 and r["targets"]["ACME"] == 0 and r["targets"]["TLT"] == 0
    assert {t["ticker"] for t in r["trades"] if t["side"] == "sell"} >= {"ACME", "TLT"}
    status, r, _ = call(base, "POST", "/api/advisor/contribution", {"amount": 600, "method": "equal_weight"}, timeout=60)
    assert status == 200 and r["amount"] == 600
    assert call(base, "POST", "/api/advisor/rebalance", {"method": "magia"})[0] == 400

    status, e, _ = call(base, "POST", "/api/advisor/journal",
                        {"ticker": "ACME", "action": "compra", "amount": 200, "thesis": "Conti solidi", "risks": "Prezzo"})
    assert status == 200, e
    entry_id = e["entry"]["id"]
    status, data, _ = call(base, "GET", "/api/advisor/journal")
    assert any(x["id"] == entry_id for x in data["entries"])
    assert call(base, "POST", "/api/advisor/journal", {"ticker": "ACME", "action": "scommetti"})[0] == 400
    assert call(base, "DELETE", f"/api/advisor/journal/{entry_id}")[0] == 200
    assert call(base, "DELETE", "/api/advisor/holdings/TLT")[0] == 200


# --------------------------------------------------------------------------- broker without keys


def test_broker_without_keys_never_trades(base):
    status, data, _ = call(base, "GET", "/api/broker/status")
    assert status == 200 and data["configured"] is False and data["how_to"]
    for method, path, body in (("GET", "/api/broker/positions", None),
                               ("GET", "/api/broker/search?q=apple", None),
                               ("POST", "/api/broker/preview", {"instrument_id": 1001, "amount_usd": 50}),
                               ("POST", "/api/broker/orders", {"confirm_token": "x"}),
                               ("POST", "/api/broker/close/preview", {"position_id": 1}),
                               ("POST", "/api/broker/close", {"confirm_token": "x"}),
                               ("POST", "/api/broker/sync-holdings", {})):
        status, data, _ = call(base, method, path, body)
        assert status == 409 and data["code"] == "not_configured", (path, data)
    status, data, _ = call(base, "POST", "/api/broker/preview", {"instrument_id": 1001}, token=None)
    assert status == 403
    status, data, _ = call(base, "GET", "/api/broker/audit")
    assert status == 200 and data["rows"] == []
