"""The Workspace: creation, lazy members, features, provider choice and the router builder."""

from __future__ import annotations

import sys
import types

import pytest

from tests.dashboard_helpers import TOKEN, make_workspace
from tradingagents.dashboard import app as app_mod
from tradingagents.dashboard.app import (
    ROUTE_MODULES,
    Workspace,
    build_router,
    resolve_agents_config,
)
from tradingagents.dashboard.http import HttpError
from tradingagents.dashboard.jobs import JobManager
from tradingagents.market.store import MarketStore
from tradingagents.market.universe import Watchlists

ADVISOR_MODULES = ("tradingagents.advisor", "tradingagents.advisor.profile",
                   "tradingagents.advisor.holdings", "tradingagents.advisor.journal")


@pytest.fixture
def no_advisor(monkeypatch):
    for name in ADVISOR_MODULES:
        monkeypatch.setitem(sys.modules, name, None)


@pytest.fixture
def fake_advisor(monkeypatch):
    """A stand-in advisor package with the three stores of the contract."""
    created = []

    class Store:
        def __init__(self, root):
            self.root = root
            created.append(type(self).__name__)

    class ProfileStore(Store):
        def load(self):
            return types.SimpleNamespace(base_currency="CHF")

    class HoldingsStore(Store):
        pass

    class Journal(Store):
        pass

    package = types.ModuleType("tradingagents.advisor")
    package.__path__ = []
    modules = {"tradingagents.advisor": package}
    for name, cls in (("profile", ProfileStore), ("holdings", HoldingsStore), ("journal", Journal)):
        module = types.ModuleType(f"tradingagents.advisor.{name}")
        setattr(module, cls.__name__, cls)
        modules[module.__name__] = module
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    return created


@pytest.mark.unit
def test_create_builds_the_stores_on_the_given_folders(tmp_path):
    ws = make_workspace(tmp_path)
    assert isinstance(ws.store, MarketStore) and ws.store.root == tmp_path / "market"
    assert isinstance(ws.watchlists, Watchlists) and isinstance(ws.jobs, JobManager)
    assert ws.token == TOKEN
    assert ws.dirs == {"market": tmp_path / "market", "advisor": tmp_path / "advisor",
                       "dashboard": tmp_path / "dashboard", "broker": tmp_path / "broker",
                       "strategies": tmp_path / "strategies"}
    assert ws.config["llm_provider"] == "anthropic" and ws.config["output_language"] == "Italian"
    # Nothing is created until it is used.
    assert not (tmp_path / "dashboard").exists() and ws._agents is None
    ws.close()


@pytest.mark.unit
def test_default_folders_follow_the_environment_and_tokens_are_random(tmp_path, monkeypatch):
    for area in ("MARKET", "ADVISOR", "DASHBOARD", "BROKER"):
        monkeypatch.setenv(f"TRADINGAGENTS_{area}_DIR", str(tmp_path / area.lower()))
    one = Workspace.create(config={"llm_provider": "anthropic"})
    two = Workspace.create(config={"llm_provider": "anthropic"})
    try:
        assert one.dirs["broker"] == tmp_path / "broker"
        assert one.store.root == tmp_path / "market"
        assert one.token != two.token and len(one.token) >= 32
    finally:
        one.close()
        two.close()


@pytest.mark.unit
def test_agents_are_created_lazily_once_and_use_the_store(tmp_path):
    ws = make_workspace(tmp_path)
    service = ws.agents()
    assert ws.agents() is service
    assert service.data_dir == tmp_path / "dashboard"
    snap = service.snapshot("acme")
    assert snap["ticker"] == "ACME" and snap["kind"] == "stock"
    assert (tmp_path / "market" / "t_ACME" / "prices.csv").is_file()
    ws.close()


@pytest.mark.unit
def test_agents_without_a_key_raise_503_but_the_archive_stays_readable(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    ws = make_workspace(tmp_path)
    with pytest.raises(HttpError) as info:
        ws.agents()
    assert info.value.status == 503 and info.value.code == "agents_unavailable"
    assert "ANTHROPIC_API_KEY" in info.value.message and "Tutto il resto funziona" in info.value.message
    assert ws.agents(require_key=False).recent() == []
    features = ws.features()["agents"]
    assert features["available"] is False and features["key_env"] == "ANTHROPIC_API_KEY"
    assert features["profiles"] == ["completa", "rapida", "snella"]
    ws.close()


@pytest.mark.unit
def test_provider_falls_back_to_anthropic_only_when_not_chosen(monkeypatch):
    from tradingagents import default_config

    monkeypatch.setitem(default_config.DEFAULT_CONFIG, "llm_provider", "openai")
    env = {"ANTHROPIC_API_KEY": "sk-x"}
    config, notes = resolve_agents_config({}, env=env)
    assert config["llm_provider"] == "anthropic" and "uso Anthropic" in notes[0]
    assert config["output_language"] == "Italian" and config["memory_holding_days"] == 10
    config, notes = resolve_agents_config({"llm_provider": "openai"}, env=env)
    assert config["llm_provider"] == "openai" and notes == []
    config, notes = resolve_agents_config({}, env={"OPENAI_API_KEY": "k", "ANTHROPIC_API_KEY": "a"})
    assert config["llm_provider"] == "openai" and notes == []
    config, notes = resolve_agents_config({}, env={})
    assert config["llm_provider"] == "openai" and notes == []
    config, _ = resolve_agents_config({"output_language": "English", "memory_holding_days": 5,
                                       "quick_think_llm": None}, env=env)
    assert config["output_language"] == "English" and config["memory_holding_days"] == 5


@pytest.mark.unit
def test_features_with_keys_and_without(tmp_path, no_advisor):
    env = {"ANTHROPIC_API_KEY": "sk", "ETORO_API_KEY": "a", "ETORO_USER_KEY": "b",
           "ETORO_ENV": "real", "ETORO_ALLOW_REAL_TRADING": "1"}
    ws = make_workspace(tmp_path, env=env)
    features = ws.features()
    assert features["agents"]["available"] is True and features["agents"]["provider"] == "anthropic"
    etoro = features["etoro"]
    assert etoro["configured"] is True and etoro["environment"] == "real"
    assert etoro["real_trading_allowed"] is True
    assert all(key not in str(features) for key in ("'a'", "'b'"))     # never the keys
    assert features["advisor"]["available"] is False
    ws.close()

    bare = make_workspace(tmp_path / "bare", env={})
    features = bare.features()
    assert features["agents"]["available"] is False and features["agents"]["reason"]
    assert features["etoro"] == {**features["etoro"], "configured": False, "environment": "demo",
                                 "real_trading_allowed": False}
    bare.close()


@pytest.mark.unit
def test_keyless_providers_are_always_available(tmp_path):
    ws = make_workspace(tmp_path, config={"llm_provider": "ollama"}, env={})
    assert ws.features()["agents"]["available"] is True and ws.features()["agents"]["key_env"] is None
    ws.close()


@pytest.mark.unit
def test_missing_advisor_package_gives_503(tmp_path, no_advisor):
    ws = make_workspace(tmp_path)
    for method in (ws.profiles, ws.holdings, ws.journal):
        with pytest.raises(HttpError) as info:
            method()
        assert info.value.status == 503 and "non è disponibile" in info.value.message
    ws.close()


@pytest.mark.unit
def test_advisor_stores_are_created_on_first_use(tmp_path, fake_advisor):
    ws = make_workspace(tmp_path)
    assert fake_advisor == []
    profiles = ws.profiles()
    assert ws.profiles() is profiles and profiles.root == tmp_path / "advisor"
    ws.holdings()
    ws.journal()
    ws.journal()
    assert fake_advisor == ["ProfileStore", "HoldingsStore", "Journal"]
    assert ws.features()["advisor"]["available"] is True
    ws.close()


@pytest.mark.unit
def test_desk_is_503_without_the_broker_package_and_none_without_keys(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "tradingagents.broker.orders", None)
    ws = make_workspace(tmp_path, env={})
    with pytest.raises(HttpError) as info:
        ws.desk()
    assert info.value.status == 503 and info.value.code == "broker_unavailable"
    assert ws.features()["etoro"]["available"] is False
    ws.close()

    built = []

    class FakeConfig:
        @classmethod
        def from_env(cls, env):
            if not env.get("ETORO_API_KEY"):
                return None
            return cls()

    class FakeClient:
        def __init__(self, config):
            self.config = config

    class FakeDesk:
        def __init__(self, client, **kwargs):
            built.append(kwargs)

    etoro = types.ModuleType("tradingagents.broker.etoro")
    etoro.EtoroConfig, etoro.EtoroClient = FakeConfig, FakeClient
    orders = types.ModuleType("tradingagents.broker.orders")
    orders.OrderDesk = FakeDesk
    monkeypatch.setitem(sys.modules, "tradingagents.broker.etoro", etoro)
    monkeypatch.setitem(sys.modules, "tradingagents.broker.orders", orders)

    keyless = make_workspace(tmp_path / "k", env={})
    assert keyless.desk() is None
    keyless.close()
    keyed = make_workspace(tmp_path / "d", env={"ETORO_API_KEY": "x", "ETORO_USER_KEY": "y",
                                                  "ETORO_MAX_ORDER_USD": "250"})
    desk = keyed.desk()
    assert isinstance(desk, FakeDesk) and keyed.desk() is desk
    assert built == [{"audit_dir": tmp_path / "d" / "broker", "allow_real": False,
                      "allow_cfd": False, "max_order_usd": 250.0}]
    keyed.close()


@pytest.mark.unit
def test_build_router_loads_the_existing_modules_and_skips_the_rest(tmp_path, monkeypatch):
    ws = make_workspace(tmp_path)
    router = build_router(ws)
    modules = {r["module"] for r in router.routes()}
    assert {"routes_core", "routes_agents", "routes_ticker"} <= modules
    assert set(router.skipped) | modules == set(ROUTE_MODULES)

    # A module that fails to import or to register never stops the others.
    broken = types.ModuleType("tradingagents.dashboard.routes_chart")

    def register(router, ws):
        raise RuntimeError("half written")

    broken.register = register
    monkeypatch.setitem(sys.modules, "tradingagents.dashboard.routes_chart", broken)
    monkeypatch.setitem(sys.modules, "tradingagents.dashboard.routes_data", None)
    router = build_router(ws)
    assert "routes_chart" in router.skipped and "half written" in router.skipped["routes_chart"]
    assert "routes_data" in router.skipped
    assert "routes_core" in {r["module"] for r in router.routes()}
    ws.close()


@pytest.mark.unit
def test_optional_import_reports_missing_and_broken_modules(monkeypatch):
    monkeypatch.setitem(sys.modules, "tradingagents.advisor.profile", None)
    assert app_mod._optional("tradingagents.advisor.profile") is None
    assert app_mod._optional("tradingagents.does_not_exist") is None
    assert app_mod._optional("json") is not None


@pytest.mark.unit
def test_the_test_workspace_can_never_spend_or_reach_the_network(tmp_path, monkeypatch):
    """Even when a test forgets the fakes and the developer has real keys loaded."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-real-looking-key")
    monkeypatch.setenv("ETORO_API_KEY", "real-api-key")
    monkeypatch.setenv("ETORO_USER_KEY", "real-user-key")
    ws = make_workspace(tmp_path, graph_factory=None, fetcher=None)
    try:
        with pytest.raises(AssertionError):
            ws.graph_factory("stock", {}, [])
        with pytest.raises(AssertionError):
            ws.store.fetcher.history("ACME")
        env = ws.env
        assert env is not None and "ETORO_API_KEY" not in env and "ETORO_USER_KEY" not in env
        assert env["ANTHROPIC_API_KEY"] != "sk-ant-real-looking-key"
        assert ws.features()["etoro"]["configured"] is False
        assert ws.agents_status()["available"] is True
    finally:
        ws.close()
