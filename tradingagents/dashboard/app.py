"""Everything a route needs: the stores, the background jobs and the optional services.

A :class:`Workspace` is built once per process and handed to every route
module's ``register(router, ws)``. The optional parts are created on first
use and degrade cleanly: the LLM agents need an API key, the advisor and the
broker are separate packages, and when one of them is missing the matching
method raises ``HttpError`` 503 with an Italian explanation while the rest
of the dashboard keeps working.
"""

from __future__ import annotations

import copy
import importlib
import logging
import os
import secrets
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tradingagents import paths
from tradingagents.dashboard.http import HttpError, Router
from tradingagents.dashboard.jobs import JobManager
from tradingagents.market.store import MarketStore
from tradingagents.market.universe import Watchlists

logger = logging.getLogger(__name__)

ROUTE_MODULES = ["routes_core", "routes_agents", "routes_ticker", "routes_data", "routes_chart",
                 "routes_company", "routes_portfolio", "routes_strategies", "routes_backtest", "routes_screener",
                 "routes_advisor", "routes_broker", "routes_research"]

ADVISOR_MISSING = ("Il consulente non è disponibile in questa installazione: il modulo "
                   "tradingagents.advisor non è presente.")
BROKER_MISSING = ("Il collegamento con eToro non è disponibile in questa installazione: il "
                  "modulo tradingagents.broker non è completo.")


# --------------------------------------------------------------------------- configuration


def resolve_agents_config(overrides: Mapping[str, Any] | None = None, *,
                          env: Mapping[str, str] | None = None) -> tuple[dict, list[str]]:
    """The agents' configuration: ``DEFAULT_CONFIG`` with ``overrides`` applied.

    The dashboard writes the agents' reports in Italian and measures memory
    over 10 trading days unless told otherwise. When the provider was not
    chosen explicitly, its key is missing and an Anthropic key is present,
    the provider becomes Anthropic (the dashboard profiles pick its models).
    Returns the configuration and the Italian notes to show the user.
    """
    from tradingagents.dashboard.service import api_key_present
    from tradingagents.default_config import DEFAULT_CONFIG

    over = {k: v for k, v in dict(overrides or {}).items() if v is not None}
    config = copy.deepcopy(DEFAULT_CONFIG)
    config.update(over)
    if "output_language" not in over:
        config["output_language"] = "Italian"
    if "memory_holding_days" not in over:
        config["memory_holding_days"] = 10
    notes: list[str] = []
    provider = str(config.get("llm_provider") or "").lower()
    if ("llm_provider" not in over and provider != "anthropic"
            and not api_key_present(provider, env) and api_key_present("anthropic", env)):
        config["llm_provider"] = "anthropic"
        notes.append(f"Nessuna chiave per {provider}: uso Anthropic (ANTHROPIC_API_KEY presente).")
    return config, notes


def _optional(module: str) -> Any | None:
    """Import an optional module; ``None`` when it (or a package it needs) is missing."""
    try:
        return importlib.import_module(module)
    except Exception as exc:  # absent, half-written or broken: the feature is unavailable
        logger.debug("optional module %s unavailable: %s", module, exc)
        return None


def _flag(env: Mapping[str, str], name: str) -> bool:
    return str(env.get(name) or "").strip().lower() in ("1", "true", "yes", "si", "sì", "on")


# --------------------------------------------------------------------------- the workspace


@dataclass
class Workspace:
    """The stores, jobs and optional services shared by every route."""

    store: MarketStore
    watchlists: Watchlists
    jobs: JobManager
    token: str
    config: dict
    dirs: dict[str, Path]
    graph_factory: Callable[[str, dict, list], Any] | None = field(default=None, repr=False)
    notes: list[str] = field(default_factory=list)
    env: Mapping[str, str] | None = field(default=None, repr=False)
    _lock: Any = field(default_factory=threading.RLock, repr=False, compare=False)
    _agents: Any = field(default=None, repr=False, compare=False)
    _profiles: Any = field(default=None, repr=False, compare=False)
    _holdings: Any = field(default=None, repr=False, compare=False)
    _journal: Any = field(default=None, repr=False, compare=False)
    strategy_report: dict = field(default_factory=dict, compare=False)
    _saved: Any = field(default=None, repr=False, compare=False)
    _desk: Any = field(default=None, repr=False, compare=False)
    _desk_built: bool = field(default=False, repr=False, compare=False)

    # ------------------------------------------------------------ construction

    @classmethod
    def create(cls, *, config: dict | None = None, fetcher: Any = None,
               market_dir: str | os.PathLike | None = None,
               advisor_dir: str | os.PathLike | None = None,
               dashboard_dir: str | os.PathLike | None = None,
               broker_dir: str | os.PathLike | None = None,
               strategies_dir: str | os.PathLike | None = None, token: str | None = None,
               graph_factory: Callable[[str, dict, list], Any] | None = None,
               jobs: JobManager | None = None,
               env: Mapping[str, str] | None = None) -> Workspace:
        """A workspace on the given folders (the defaults of :mod:`tradingagents.paths` otherwise).

        ``config`` holds overrides of the agents' configuration; ``fetcher``
        replaces Yahoo Finance (tests); ``graph_factory`` replaces the agents'
        graph (tests); ``env`` replaces ``os.environ`` when looking for keys.
        """
        dirs = {
            "market": Path(market_dir) if market_dir is not None else paths.market_dir(),
            "advisor": Path(advisor_dir) if advisor_dir is not None else paths.advisor_dir(),
            "dashboard": Path(dashboard_dir) if dashboard_dir is not None else paths.dashboard_dir(),
            "broker": Path(broker_dir) if broker_dir is not None else paths.broker_dir(),
            "strategies": (Path(strategies_dir) if strategies_dir is not None
                           else paths.strategies_dir()),
        }
        dirs = {k: v.expanduser() for k, v in dirs.items()}
        resolved, notes = resolve_agents_config(config, env=env)
        from tradingagents.quant import strategies as strategy_rules
        from tradingagents.quant.user_strategies import ensure_folder

        ensure_folder(dirs["strategies"])
        report = strategy_rules.load_user_strategies(dirs["strategies"])
        return cls(
            store=MarketStore(dirs["market"], fetcher=fetcher),
            watchlists=Watchlists(dirs["market"]),
            jobs=jobs or JobManager(),
            token=token or secrets.token_urlsafe(32),
            config=resolved,
            dirs=dirs,
            graph_factory=graph_factory,
            notes=notes,
            env=env,
            strategy_report=report,
        )

    def _environ(self) -> Mapping[str, str]:
        return os.environ if self.env is None else self.env

    def close(self) -> None:
        """Stop the background workers (tests and process exit)."""
        self.jobs.shutdown()

    # ------------------------------------------------------------ the LLM agents

    def agents_status(self) -> dict:
        """Whether the agents can run: available, provider, key_env, reason (Italian)."""
        from tradingagents.dashboard.service import api_key_env, api_key_present

        provider = str(self.config.get("llm_provider") or "")
        var = api_key_env(provider)
        available = api_key_present(provider, self._environ())
        reason = ""
        if not provider:
            reason = ("Le analisi con gli agenti non sono disponibili: nessun fornitore di "
                      "modelli è configurato.")
        elif not available:
            reason = (f"Le analisi con gli agenti non sono disponibili: manca la chiave {var} "
                      f"per il fornitore {provider}. Aggiungila al file .env e riavvia la "
                      "dashboard. Tutto il resto funziona anche senza.")
        return {"available": available, "provider": provider, "key_env": var, "reason": reason}

    def agents(self, *, require_key: bool = True) -> Any:
        """The LLM analysis service, created on first use.

        ``HttpError`` 503 ``agents_unavailable`` when the provider's key is
        missing. ``require_key=False`` gives the service anyway, for reading
        the archive of past analyses (which costs nothing).
        """
        status = self.agents_status()
        if require_key and not status["available"]:
            raise HttpError(503, status["reason"], "agents_unavailable")
        with self._lock:
            if self._agents is None:
                from tradingagents.dashboard.service import Dashboard
                from tradingagents.dashboard.snapshot import load_snapshot

                store = self.store
                kwargs: dict[str, Any] = {
                    "snapshot_loader": lambda ticker: load_snapshot(store, ticker),
                }
                if self.graph_factory is not None:
                    kwargs["graph_factory"] = self.graph_factory
                self._agents = Dashboard(self.config, self.dirs["dashboard"], **kwargs)
            return self._agents

    # ------------------------------------------------------------ the advisor

    def _advisor_module(self, name: str) -> Any:
        module = _optional(f"tradingagents.advisor.{name}")
        if module is None:
            raise HttpError(503, ADVISOR_MISSING, "advisor_unavailable")
        return module

    def profiles(self) -> Any:
        """The investor profile store (``advisor.profile.ProfileStore``), created on first use."""
        with self._lock:
            if self._profiles is None:
                module = self._advisor_module("profile")
                self._profiles = module.ProfileStore(self.dirs["advisor"])
            return self._profiles

    def holdings(self) -> Any:
        """The holdings store (``advisor.holdings.HoldingsStore``), created on first use."""
        with self._lock:
            if self._holdings is None:
                module = self._advisor_module("holdings")
                self._holdings = module.HoldingsStore(self.dirs["advisor"])
            return self._holdings

    def journal(self) -> Any:
        """The decision journal (``advisor.journal.Journal``), created on first use."""
        with self._lock:
            if self._journal is None:
                module = self._advisor_module("journal")
                self._journal = module.Journal(self.dirs["advisor"])
            return self._journal

    # ------------------------------------------------------------ your strategies

    def saved_strategies(self) -> Any:
        """The strategies you saved with their parameters and budget (``SavedStrategies``)."""
        from tradingagents.quant.user_strategies import SavedStrategies

        with self._lock:
            if self._saved is None:
                self._saved = SavedStrategies(self.dirs["strategies"])
            return self._saved

    def reload_strategies(self) -> dict:
        """Read the files of the strategies folder again; errors are reported, never raised."""
        from tradingagents.quant import strategies as strategy_rules

        with self._lock:
            self.strategy_report = strategy_rules.load_user_strategies(self.dirs["strategies"])
            return self.strategy_report

    # ------------------------------------------------------------ the broker

    def etoro_status(self) -> dict:
        """Read from the environment only: never a network call, never a key."""
        env = self._environ()
        configured = bool((env.get("ETORO_API_KEY") or "").strip()
                          and (env.get("ETORO_USER_KEY") or "").strip())
        environment = (env.get("ETORO_ENV") or "demo").strip().lower() or "demo"
        available = _optional("tradingagents.broker.orders") is not None
        return {
            "available": available,
            "configured": configured,
            "environment": environment,
            "real_trading_allowed": _flag(env, "ETORO_ALLOW_REAL_TRADING"),
        }

    def desk(self) -> Any:
        """``broker.orders.OrderDesk``, or ``None`` when the eToro keys are not in the environment."""
        orders = _optional("tradingagents.broker.orders")
        etoro = _optional("tradingagents.broker.etoro")
        if orders is None or etoro is None:
            raise HttpError(503, BROKER_MISSING, "broker_unavailable")
        with self._lock:
            if self._desk_built:
                return self._desk
            env = self._environ()
            try:
                config = etoro.EtoroConfig.from_env(env)
            except ValueError as exc:
                raise HttpError(503, f"Le chiavi eToro nel file .env non sono valide: {exc}",
                                "broker_config") from exc
            if config is None:
                self._desk, self._desk_built = None, True
                return None
            kwargs: dict[str, Any] = {"audit_dir": self.dirs["broker"],
                                      "allow_real": _flag(env, "ETORO_ALLOW_REAL_TRADING"),
                                      "allow_cfd": _flag(env, "ETORO_ALLOW_CFD")}
            max_order = (env.get("ETORO_MAX_ORDER_USD") or "").strip()
            if max_order:
                try:
                    kwargs["max_order_usd"] = float(max_order)
                except ValueError as exc:
                    raise HttpError(503, "ETORO_MAX_ORDER_USD nel file .env deve essere un "
                                         "numero di dollari.", "broker_config") from exc
            self._desk = orders.OrderDesk(etoro.EtoroClient(config), **kwargs)
            self._desk_built = True
            return self._desk

    # ------------------------------------------------------------ summary

    def features(self) -> dict:
        """What this installation can do; never touches the network."""
        from tradingagents.dashboard.service import PROFILES

        agents = self.agents_status()
        agents["profiles"] = list(PROFILES)
        agents["notes"] = list(self.notes)
        advisor = all(_optional(f"tradingagents.advisor.{name}") is not None
                      for name in ("profile", "holdings", "journal"))
        return {
            "agents": agents,
            "etoro": self.etoro_status(),
            "advisor": {"available": advisor,
                        "reason": "" if advisor else ADVISOR_MISSING},
        }


# --------------------------------------------------------------------------- the router


def build_router(ws: Workspace) -> Router:
    """A router with every route module that exists registered on ``ws``."""
    router = Router()
    for name in ROUTE_MODULES:
        full = f"tradingagents.dashboard.{name}"
        try:
            module = importlib.import_module(full)
        except ModuleNotFoundError as exc:
            if exc.name == full:
                router.skipped[name] = "non ancora presente"
                continue
            logger.warning("route module %s not loaded: %s", name, exc)
            router.skipped[name] = f"non caricato: {exc}"
            continue
        except Exception as exc:  # a half-written module must not stop the dashboard
            logger.exception("route module %s failed to import", name)
            router.skipped[name] = f"non caricato: {type(exc).__name__}: {exc}"
            continue
        register = getattr(module, "register", None)
        if not callable(register):
            router.skipped[name] = "manca la funzione register"
            continue
        try:
            register(router, ws)
        except Exception as exc:
            logger.exception("route module %s failed to register", name)
            router.skipped[name] = f"registrazione fallita: {type(exc).__name__}: {exc}"
    return router
