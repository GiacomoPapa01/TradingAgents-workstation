"""Your own strategies end to end: files in a folder, saved with a budget, turned into orders.

No network and nothing outside tmp: a fake market, a fake eToro client, a real local server.
"""

from __future__ import annotations

import textwrap

import numpy as np
import pandas as pd
import pytest

from tests.dashboard_helpers import call, make_workspace, running_server, wait_job
from tradingagents.broker import rebalance
from tradingagents.quant import strategies
from tradingagents.quant.user_strategies import SavedStrategies, ensure_folder

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _restore_registry():
    """Strategy files register into a process-wide table: put it back after every test."""
    before = dict(strategies.STRATEGIES)
    yield
    strategies.STRATEGIES.clear()
    strategies.STRATEGIES.update(before)


def prices(n=700, cols="ABCD", seed=3):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2021-01-01", periods=n)
    data = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.01, (n, len(cols))), axis=0))
    return pd.DataFrame(data, index=idx, columns=list(cols))


# --------------------------------------------------------------------------- the folder of files


def test_example_file_is_created_once_and_runs(tmp_path):
    folder = tmp_path / "s"
    ensure_folder(folder)
    (folder / "esempio_momentum.py").write_text("# edited by the user", encoding="utf-8")
    ensure_folder(folder)                                   # a second call never overwrites
    assert (folder / "esempio_momentum.py").read_text(encoding="utf-8") == "# edited by the user"
    ensure_folder(tmp_path / "t")
    report = strategies.load_user_strategies(tmp_path / "t")
    assert report["loaded"] == ["momentum_con_trend"] and not report["errors"]
    assert strategies.STRATEGIES["momentum_con_trend"].source == "esempio_momentum.py"
    px = prices()
    targets = strategies.build_targets("momentum_con_trend", px, top_n=2)
    assert (targets.sum(axis=1) <= 1 + 1e-9).all() and (targets >= 0).all().all()
    result = strategies.backtest("momentum_con_trend", px, params={"top_n": 2})
    assert result.metrics["final_value"] > 0


def test_broken_files_are_reported_and_do_not_stop_the_others(tmp_path):
    folder = tmp_path / "s"
    ensure_folder(folder)
    (folder / "rotto.py").write_text("raise RuntimeError('boom')", encoding="utf-8")
    (folder / "vuoto.py").write_text("x = 1", encoding="utf-8")
    (folder / "_ignorato.py").write_text("raise RuntimeError('mai letto')", encoding="utf-8")
    (folder / "doppio.py").write_text(textwrap.dedent("""
        from tradingagents.quant.strategies import strategy
        @strategy(key="buy_hold", label="x", description="x")
        def f(prices): return prices.iloc[:1] * 0
    """), encoding="utf-8")
    report = strategies.load_user_strategies(folder)
    assert report["loaded"] == ["momentum_con_trend"]
    assert {e["file"] for e in report["errors"]} == {"rotto.py", "vuoto.py", "doppio.py"}
    assert strategies.STRATEGIES["buy_hold"].source == ""   # the built-in rule was not replaced


def test_reload_picks_up_edits_and_forgets_deleted_files(tmp_path):
    folder = tmp_path / "s"
    ensure_folder(folder)
    strategies.load_user_strategies(folder)
    (folder / "esempio_momentum.py").unlink()
    report = strategies.load_user_strategies(folder)
    assert report["loaded"] == [] and "momentum_con_trend" not in strategies.STRATEGIES


def test_strategy_key_must_be_a_plain_name():
    with pytest.raises(ValueError):
        strategies.strategy(key="con spazio", label="x", description="x")


# --------------------------------------------------------------------------- saved strategies


def test_saved_strategies_roundtrip(tmp_path):
    store = SavedStrategies(tmp_path)
    one = store.save(name="Il mio momentum", key="momentum_rotation", tickers=["SPY", "QQQ"],
                     params={"top_n": 1}, budget_usd=1000)
    two = store.save(name="Il mio momentum", key="dual_momentum", tickers=["SPY"], params={},
                     budget_usd=500)
    assert one["id"] == "il-mio-momentum" and two["id"] == "il-mio-momentum-2"
    changed = store.save(name="Rinominata", key="momentum_rotation", tickers=["SPY"], params={},
                         budget_usd=2000, sid=one["id"])
    assert changed["created"] == one["created"] and store.get(one["id"])["name"] == "Rinominata"
    assert len(store.list()) == 2
    store.delete(one["id"])
    assert [r["id"] for r in store.list()] == [two["id"]]
    with pytest.raises(KeyError):
        store.delete("non-esiste")
    for bad in ({"name": "", "budget_usd": 1}, {"name": "x", "budget_usd": 0},
                {"name": "x", "budget_usd": True}):
        with pytest.raises(ValueError):
            store.save(key="buy_hold", tickers=["SPY"], params={}, **bad)


# --------------------------------------------------------------------------- orders from weights


def held(value, units, pid=1, iid=10, symbol="X"):
    return {"value": value, "units": units, "instrument_id": iid, "symbol": symbol,
            "positions": [{"position_id": pid, "units": units}]}


def test_latest_weights_takes_the_last_decision():
    targets = pd.DataFrame({"A": [0.0, 0.5], "B": [0.0, 0.5], "C": [0.0, 0.0]},
                           index=pd.to_datetime(["2024-01-02", "2024-02-01"]))
    asof, weights = rebalance.latest_weights(targets)
    assert str(asof.date()) == "2024-02-01" and weights == {"A": 0.5, "B": 0.5}
    with pytest.raises(ValueError):
        rebalance.latest_weights(targets.assign(A=0.9, B=0.9))


def test_plan_from_cash_buys_every_wanted_ticker():
    plan = rebalance.plan_orders({"A": 0.5, "B": 0.5}, ["A", "B", "C"], 1000, {})
    lines = {r["ticker"]: r for r in plan["lines"]}
    assert lines["A"]["action"] == lines["B"]["action"] == "buy" and lines["A"]["amount_usd"] == 500
    assert lines["C"]["action"] == "hold" and plan["buy_total_usd"] == 1000


def test_plan_sells_what_is_no_longer_wanted_before_buying():
    plan = rebalance.plan_orders({"B": 1.0}, ["A", "B"], 1000, {"A": held(400, 4, pid=7)})
    assert [r["action"] for r in plan["lines"]] == ["sell", "buy"]
    sell = plan["lines"][0]
    assert sell["ticker"] == "A" and sell["close"] == [{"position_id": 7, "units": None}]
    assert plan["lines"][1]["amount_usd"] == 1000


def test_plan_partial_sale_closes_the_right_number_of_units():
    plan = rebalance.plan_orders({"A": 0.5}, ["A"], 1000, {"A": held(800, 8, pid=3)})
    line = plan["lines"][0]
    assert line["action"] == "sell" and line["amount_usd"] == 300
    assert line["close"] == [{"position_id": 3, "units": pytest.approx(3.0)}]


def test_plan_partial_sale_spans_positions_and_nearly_full_becomes_full():
    have = {"value": 900, "units": 9, "instrument_id": 1, "symbol": "A",
            "positions": [{"position_id": 1, "units": 6}, {"position_id": 2, "units": 3}]}
    line = rebalance.plan_orders({"A": 0.4}, ["A"], 1000, {"A": have})["lines"][0]
    assert line["action"] == "sell"
    assert [c["position_id"] for c in line["close"]] == [1, 2] or [c["position_id"] for c in line["close"]] == [1]
    assert sum((c["units"] or 0) for c in line["close"]) <= 9
    full = rebalance.plan_orders({"A": 0.01}, ["A"], 1000, {"A": held(900, 9)})["lines"][0]
    assert full["close"] == [{"position_id": 1, "units": None}]


def test_plan_ignores_small_differences():
    plan = rebalance.plan_orders({"A": 0.5}, ["A"], 1000, {"A": held(490, 4)})
    line = plan["lines"][0]
    assert line["action"] == "hold" and "soglia" in line["reason"]
    assert plan["lines"][0]["amount_usd"] == 0


def test_plan_rejects_a_bad_budget():
    for bad in (0, -5, float("nan")):
        with pytest.raises(ValueError):
            rebalance.plan_orders({"A": 1.0}, ["A"], bad, {})


class FakeClient:
    def __init__(self, items):
        self.items = items
        self.asked = []

    def instruments(self, *, symbols=None, ids=None):
        self.asked.append(symbols or ids)
        wanted = {str(s).upper() for s in (symbols or [])} | {str(i) for i in (ids or [])}
        return [i for i in self.items if i["symbol"].upper() in wanted or str(i["instrumentId"]) in wanted]


def test_resolve_instrument_only_accepts_a_certain_match():
    nvda = {"instrumentId": 1137, "symbol": "NVDA", "type": "Stocks", "exchangeId": 4}
    client = FakeClient([nvda, {"instrumentId": 5, "symbol": "BTC", "type": "Crypto", "exchangeId": 8}])
    nasdaq = lambda item: "NASDAQ"  # noqa: E731
    found = rebalance.resolve_instrument(client, "NVDA", overrides={}, exchange_name=nasdaq)
    assert found == {"instrument_id": 1137, "symbol": "NVDA"}
    # a different exchange name means the mapping is not certain: never guess
    assert rebalance.resolve_instrument(client, "NVDA", overrides={}, exchange_name=lambda i: "LSE") is None
    assert rebalance.resolve_instrument(client, "BTC-USD", overrides={}, exchange_name=nasdaq)["instrument_id"] == 5
    # your symbol_map.json can name an instrument by id
    mapped = rebalance.resolve_instrument(client, "VWCE.DE", overrides={"1137": "VWCE.DE"}, exchange_name=nasdaq)
    assert mapped == {"instrument_id": 1137, "symbol": "NVDA"}
    assert rebalance.resolve_instrument(client, "ENI.MI", overrides={}, exchange_name=nasdaq) is None


# --------------------------------------------------------------------------- through the server


@pytest.fixture()
def server(tmp_path):
    ws = make_workspace(tmp_path)
    with running_server(ws) as url:
        yield url, ws
    ws.close()


def test_registry_lists_your_file_and_reload_reads_a_new_one(server):
    url, ws = server
    status, data, _ = call(url, "GET", "/api/strategies")
    assert status == 200 and data["folder"] == str(ws.dirs["strategies"])
    mine = [s for s in data["strategies"] if s["source"]]
    assert [s["key"] for s in mine] == ["momentum_con_trend"] and data["errors"] == []
    (ws.dirs["strategies"] / "nuova.py").write_text(textwrap.dedent("""
        from tradingagents.quant.strategies import Param, strategy, decisions, period_ends
        import numpy as np
        @strategy(key="prima_della_classe", label="Prima della classe", description="Il migliore, tutto",
                  params=(Param("lookback", "Giorni", 60, 5, 300, 1),))
        def build(prices, lookback):
            last = prices.pct_change(lookback).to_numpy()
            def choose(i):
                if np.isnan(last[i]).any():
                    return None
                w = np.zeros(prices.shape[1]); w[int(np.argmax(last[i]))] = 1.0
                return w
            return decisions(prices, period_ends(prices.index, "monthly"), choose, keep_all=False)
    """), encoding="utf-8")
    (ws.dirs["strategies"] / "rotta.py").write_text("1/0", encoding="utf-8")
    status, data, _ = call(url, "POST", "/api/strategies/reload", {})
    assert status == 200 and "prima_della_classe" in data["loaded"]
    assert [e["file"] for e in data["errors"]] == ["rotta.py"] and "ZeroDivisionError" in data["errors"][0]["error"]


def test_save_validates_and_lists(server):
    url, _ws = server
    ok = {"name": "Rotazione", "key": "momentum_rotation", "tickers": ["SPY", "TLT", "GLD"],
          "params": {"top_n": 2}, "budget_usd": 1500}
    status, row, _ = call(url, "POST", "/api/strategies/saved", ok)
    assert status == 200 and row["params"]["lookback"] == 126 and row["budget_usd"] == 1500
    for bad in ({**ok, "params": {"top_n": 0}}, {**ok, "params": {"nope": 1}}, {**ok, "budget_usd": 0},
                {**ok, "key": "inventata"}, {**ok, "tickers": []}, {**ok, "name": ""}):
        assert call(url, "POST", "/api/strategies/saved", bad)[0] == 400, bad
    status, data, _ = call(url, "GET", "/api/strategies/saved")
    assert [r["id"] for r in data["strategies"]] == [row["id"]] and data["strategies"][0]["available"]
    assert call(url, "DELETE", f"/api/strategies/saved/{row['id']}")[0] == 200
    assert call(url, "DELETE", f"/api/strategies/saved/{row['id']}")[0] == 404


def test_proposal_without_etoro_is_a_simulation_from_an_empty_account(server):
    url, _ws = server
    tickers = ["SPY", "TLT", "GLD", "MSFT"]
    status, data, _ = call(url, "POST", "/api/data/download", {"tickers": tickers})
    assert wait_job(url, data["job_id"], timeout=60)["status"] == "done"
    status, row, _ = call(url, "POST", "/api/strategies/saved",
                          {"name": "Due più forti", "key": "momentum_rotation", "tickers": tickers,
                           "params": {"top_n": 2, "lookback": 60, "skip": 5}, "budget_usd": 1000})
    assert status == 200, row
    status, data, _ = call(url, "POST", f"/api/strategies/saved/{row['id']}/proposal", {})
    assert status == 202, data
    job = wait_job(url, data["job_id"], timeout=60)
    assert job["status"] == "done", job
    result = job["result"]
    assert result["connected"] is False and any("eToro non è collegato" in w for w in result["warnings"])
    plan = result["plan"]
    buys = [r for r in plan["lines"] if r["action"] == "buy"]
    assert len(buys) == 2 and plan["buy_total_usd"] == pytest.approx(1000) and plan["sell_total_usd"] == 0
    assert call(url, "POST", "/api/strategies/saved/non-esiste/proposal", {})[0] == 404


class FakeDesk:
    """An order desk whose account holds 600 $ of TLT (a ticker the rule will not want) and no cash issue."""

    environment = "demo"

    def __init__(self):
        self.client = FakeClient([{"instrumentId": 1137, "symbol": "SPY", "type": "ETF", "exchangeId": 4}])

    def exchange_name(self, instrument):
        return "NYSE Arca"

    def positions(self):
        return {"positions": [
            {"position_id": 99, "instrument_id": 77, "symbol": "TLT", "yahoo": "TLT", "units": 6.0,
             "value": 600.0, "is_buy": True},
            {"position_id": 5, "instrument_id": 1, "symbol": "AAPL", "yahoo": "AAPL", "units": 1.0,
             "value": 200.0, "is_buy": True}],              # not in the strategy: must stay untouched
            "cash": {"available": 5000.0}, "warnings": []}


def test_proposal_with_etoro_sells_unwanted_and_resolves_purchases(tmp_path):
    ws = make_workspace(tmp_path)
    ws._desk, ws._desk_built = FakeDesk(), True
    with running_server(ws) as url:
        tickers = ["SPY", "TLT"]
        status, data, _ = call(url, "POST", "/api/data/download", {"tickers": tickers})
        assert wait_job(url, data["job_id"], timeout=60)["status"] == "done"
        status, row, _ = call(url, "POST", "/api/strategies/saved",
                              {"name": "Uno solo", "key": "buy_hold", "tickers": ["SPY"], "budget_usd": 1000})
        assert status == 200, row
        status, row2, _ = call(url, "POST", "/api/strategies/saved",
                               {"name": "Obbligazioni", "key": "buy_hold", "tickers": ["TLT"], "budget_usd": 100})
        status, data, _ = call(url, "POST", f"/api/strategies/saved/{row2['id']}/proposal", {})
        job = wait_job(url, data["job_id"], timeout=60)
        assert job["status"] == "done", job
        lines = {r["ticker"]: r for r in job["result"]["plan"]["lines"]}
        assert lines["TLT"]["action"] == "sell" and lines["TLT"]["amount_usd"] == pytest.approx(500)
        assert lines["TLT"]["close"][0]["position_id"] == 99          # AAPL is never in the plan
        status, data, _ = call(url, "POST", f"/api/strategies/saved/{row['id']}/proposal", {})
        job = wait_job(url, data["job_id"], timeout=60)
        result = job["result"]
        buy = result["plan"]["lines"][0]
        assert result["connected"] and buy["action"] == "buy" and buy["instrument_id"] == 1137
        assert "blocked" not in buy and any("Obbligazioni" in w for w in result["warnings"]) is False
    ws.close()
