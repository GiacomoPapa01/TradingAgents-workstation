"""The Backtest page API: prices are fetched when missing, the rule runs on them, parameters are swept.

Everything goes through a real server on the fake market: no network, nothing outside tmp_path.
"""

from __future__ import annotations

import pandas as pd
import pytest

from tests.dashboard_helpers import FakeFetcher, call, make_workspace, running_server, wait_job

pytestmark = pytest.mark.unit


@pytest.fixture()
def server(tmp_path):
    fetcher = FakeFetcher()
    ws = make_workspace(tmp_path, fetcher=fetcher)
    with running_server(ws) as url:
        yield url, ws, fetcher
    ws.close()


def run_job(base, path, body, timeout=60):
    status, data, _ = call(base, "POST", path, body)
    assert status == 202, data
    return wait_job(base, data["job_id"], timeout=timeout)


def test_run_downloads_missing_prices_and_reports_the_data_used(server):
    base, ws, fetcher = server
    assert ws.store.tickers() == []                      # nothing on disk yet
    job = run_job(base, "/api/backtest/run",
                  {"key": "sma_trend", "tickers": ["ACME"], "params": {"n": 50}})
    assert job["status"] == "done", job
    r = job["result"]
    assert r["params"] == {"n": 50} and r["metrics"]["final_value"] > 0
    assert r["price"]["values"] and "baseline_metrics" in r
    data = r["data"]
    assert [row["ticker"] for row in data["rows"]] == ["ACME"]
    row = data["rows"][0]
    assert row["status"] == "scaricato ora" and row["rows"] > 500
    assert data["window"]["days"] > 500 and data["window"]["start"] < data["window"]["end"]
    assert ("history", "ACME") in fetcher.calls


def test_second_run_uses_the_disk_without_downloading_again(server):
    base, _ws, fetcher = server
    body = {"key": "buy_hold", "tickers": ["SPY"]}
    assert run_job(base, "/api/backtest/run", body)["status"] == "done"
    before = fetcher.calls[("history", "SPY")]
    job = run_job(base, "/api/backtest/run", body)
    assert job["status"] == "done"
    assert job["result"]["data"]["rows"][0]["status"] == "già sul disco"
    assert fetcher.calls[("history", "SPY")] == before


def test_period_and_capital_are_respected(server):
    base, _ws, _f = server
    job = run_job(base, "/api/backtest/run",
                  {"key": "buy_hold", "tickers": ["SPY"], "start": "2025-01-02",
                   "end": "2026-01-02", "initial": 5000, "fees": False})
    assert job["status"] == "done", job
    w = job["result"]["data"]["window"]
    assert w["start"] >= "2025-01-02" and w["end"] <= "2026-01-02"
    assert job["result"]["metrics"]["invested"] == pytest.approx(5000)


def test_multi_asset_rule_and_benchmark(server):
    base, _ws, _f = server
    job = run_job(base, "/api/backtest/run",
                  {"key": "momentum_rotation", "tickers": ["SPY", "QQQ", "TLT", "GLD"],
                   "params": {"top_n": 2}, "benchmark": "SWDA.MI"})
    assert job["status"] == "done", job
    r = job["result"]
    assert set(r["tickers"]) == {"SPY", "QQQ", "TLT", "GLD"}
    assert r["benchmark_metrics"] is not None
    assert {x["ticker"] for x in r["data"]["rows"]} == {"SPY", "QQQ", "TLT", "GLD"}


def test_bad_input_is_a_400_before_any_job(server):
    base, _ws, fetcher = server
    for body, word in [
        ({"key": "non_esiste", "tickers": ["SPY"]}, "key"),
        ({"key": "sma_trend", "tickers": ["SPY"], "params": {"window": 5}}, "window"),
        ({"key": "sma_trend", "tickers": ["SPY"], "params": {"n": 9999}}, "n"),
        ({"key": "sma_trend", "tickers": []}, "ticker"),
        ({"key": "sma_trend", "tickers": ["SPY"], "start": "ieri"}, "data"),
        ({"key": "sma_trend", "tickers": ["SPY"], "start": "2026-01-01", "end": "2025-01-01"}, "prima"),
        ({"key": "sma_trend", "tickers": ["SPY"], "initial": -5}, "initial"),
    ]:
        status, data, _ = call(base, "POST", "/api/backtest/run", body)
        assert status == 400, (body, data)
        assert word in data["error"].lower() or word in data["error"], (body, data)
    assert not fetcher.calls                              # validation never reached the network


def test_ticker_without_prices_fails_with_its_name(server):
    base, _ws, _f = server
    job = run_job(base, "/api/backtest/run", {"key": "buy_hold", "tickers": ["SPY", "ZZZZ"]})
    assert job["status"] == "error"
    assert "ZZZZ" in job["error"]


def test_short_common_history_names_the_ticker_that_limits_it(server):
    base, ws, fetcher = server
    frame = fetcher.frame("ACME")
    fetcher.overrides["NEWCO"] = {"history": frame.iloc[-100:]}   # 100 days only
    job = run_job(base, "/api/backtest/run", {"key": "buy_hold", "tickers": ["ACME", "NEWCO"]})
    assert job["status"] == "error"
    assert "NEWCO" in job["error"] and "260" in job["error"]


def test_the_ticker_that_shortens_the_window_is_reported(server):
    base, ws, fetcher = server
    frame = fetcher.frame("ACME")
    cut = frame.iloc[-400:]
    fetcher.overrides["NEWCO"] = {"history": cut}
    job = run_job(base, "/api/backtest/run", {"key": "buy_hold", "tickers": ["ACME", "NEWCO"]})
    assert job["status"] == "done", job
    notes = " ".join(job["result"]["data"]["notes"])
    assert "NEWCO" in notes
    first = pd.Timestamp(job["result"]["data"]["window"]["start"])
    assert first >= cut.index[0] - pd.Timedelta(days=5)


def test_a_short_exchange_rate_history_is_named_as_the_limit(server):
    base, _ws, fetcher = server
    fetcher.overrides["USDEUR=X"] = {"history": fetcher.frame("USDEUR=X").iloc[-500:]}
    job = run_job(base, "/api/backtest/run", {"key": "buy_hold", "tickers": ["SPY"], "currency": "EUR"})
    assert job["status"] == "done", job
    data = job["result"]["data"]
    assert data["window"]["days"] < data["rows"][0]["rows"] - 200       # the rate trimmed it
    assert any("cambio" in n and "EUR" in n for n in data["notes"]), data["notes"]


def test_failed_refresh_falls_back_to_the_disk_and_says_so(server):
    base, ws, fetcher = server
    assert run_job(base, "/api/backtest/run", {"key": "buy_hold", "tickers": ["SPY"]})["status"] == "done"
    # make the stored prices stale and the network fail
    ws.store._update_meta("SPY", lambda m: m["fetched_at"].__setitem__("prices", "2020-01-01T00:00:00Z"))
    fetcher.fail.add("SPY")
    job = run_job(base, "/api/backtest/run", {"key": "buy_hold", "tickers": ["SPY"]})
    assert job["status"] == "done", job
    assert "aggiornamento non riuscito" in job["result"]["data"]["rows"][0]["status"]


def test_sweep_job_downloads_then_ranks_parameters(server):
    base, _ws, fetcher = server
    job = run_job(base, "/api/backtest/sweep",
                  {"key": "sma_trend", "tickers": ["ACME"], "grid": {"n": [20, 50, 100]}})
    assert job["status"] == "done", job
    r = job["result"]
    assert r["n_trials"] == 3 and r["verdict"]
    assert ("history", "ACME") in fetcher.calls


def test_sweep_without_grid_is_a_400(server):
    base, _ws, _f = server
    status, data, _ = call(base, "POST", "/api/backtest/sweep", {"key": "sma_trend", "tickers": ["ACME"]})
    assert status == 400 and "parametro" in data["error"]


def test_old_strategy_backtest_route_still_works(server):
    base, _ws, _f = server
    run_job(base, "/api/data/download", {"tickers": ["ACME"], "what": ["prices"]})
    status, r, _ = call(base, "POST", "/api/strategies/backtest",
                        {"key": "sma_trend", "tickers": ["ACME"], "params": {"n": 50}}, timeout=60)
    assert status == 200, r
    assert r["params"] == {"n": 50} and r["price"]["values"]
