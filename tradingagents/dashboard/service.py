"""Dashboard service: the free snapshot, one agent analysis at a time and a
JSON archive per ticker, on top of :class:`TradingAgentsGraph`.

Analyses share one memory log under the data directory, so every new run on a
ticker is told what the agents said last time and how it played out, exactly
as the CLI and the backtest do. The worker runs analyses one after another:
each one costs real money, and a queue keeps the spend predictable.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields as dc_fields
from datetime import datetime
from pathlib import Path
from typing import Any

from tradingagents.backtest import (
    UsageByModel,
    asset_type_for,
    default_graph_factory,
    estimate_cost_usd,
    usage_delta,
)
from tradingagents.backtest_report import parse_fields
from tradingagents.dashboard.jobs import redact_secrets
from tradingagents.dashboard.research_sources import TRACER
from tradingagents.dashboard.snapshot import load_snapshot
from tradingagents.dataflows.config import set_config
from tradingagents.dataflows.utils import safe_ticker_component
from tradingagents.market.symbols import TICKER_RE, normalise_ticker

logger = logging.getLogger(__name__)

__all__ = ["TICKER_RE", "PROFILES", "AnalysisRecord", "AnalysisStore", "Dashboard",
           "api_key_env", "position_text", "settings_for"]

# "<YYYYmmdd>-<HHMMSS>-<ticker as a path component>"
ANALYSIS_ID_RE = re.compile(r"^\d{8}-\d{6}-[A-Za-z0-9._\-^=+]{1,32}$")

# Model profiles (applied only when the provider is Anthropic; other providers
# keep the models in the config). Costs are the per-analysis averages measured
# in the 2026 backtests with effort "medium".
PROFILES: dict[str, dict[str, Any]] = {
    "completa": {
        "label": "Completa",
        "description": "Analisti con Haiku 5.5, manager e decisione con Opus 5.5",
        "quick_think_llm": "claude-haiku-5-5",
        "deep_think_llm": "claude-opus-5-5",
        "anthropic_effort": "medium",
        "cost_usd": 0.20,
        "minutes": 5,
    },
    "rapida": {
        "label": "Rapida",
        "description": "Tutto con Haiku 5.5: più economica, meno profonda",
        "quick_think_llm": "claude-haiku-5-5",
        "deep_think_llm": "claude-haiku-5-5",
        "anthropic_effort": "medium",
        "cost_usd": 0.05,
        "minutes": 5,
    },
    "snella": {
        "label": "Snella",
        "description": "Come Completa, con meno agenti: il research manager scrive anche "
                       "proposta e controllo del rischio; niente fondamentali su ETF e fondi",
        "quick_think_llm": "claude-haiku-5-5",
        "deep_think_llm": "claude-opus-5-5",
        "anthropic_effort": "medium",
        # Estimate, not measured: Completa minus the Trader and the three risk voices.
        "cost_usd": 0.17,
        "minutes": 4,
        "lean": True,
    },
}
DEFAULT_PROFILE = "completa"

# ``latest_speaker`` the lean Research Manager leaves in the risk state. Same value as
# ``agents.managers.lean_manager.LEAN_RISK_SPEAKER`` (not imported: that pulls in every
# agent and its data libraries at dashboard start-up; a test keeps the two equal).
LEAN_RISK_SPEAKER = "Lean Research Manager"

# Instrument kinds (dashboard snapshot) with no company fundamentals to analyse:
# the lean profile skips the fundamentals analyst for them.
NO_FUNDAMENTALS_KINDS = frozenset({"etf", "fund", "index", "fx", "future"})
FULL_AGENTS = "dibattito toro/orso · research manager · trader · tre voci di rischio · portfolio manager"
LEAN_AGENTS = ("dibattito toro/orso · research manager (anche proposta e controllo del rischio) · "
               "portfolio manager")

STAGES = ("Analisti", "Ricerca", "Trader", "Rischio", "Decisione")
ANALYST_KEYS = ("market", "sentiment", "news", "fundamentals")
REPORT_LABELS = {
    "market": "Analista di mercato",
    "sentiment": "Analista del sentiment",
    "news": "Analista delle notizie",
    "fundamentals": "Analista dei fondamentali",
    "bull": "Ricercatore toro",
    "bear": "Ricercatore orso",
    "research_manager": "Research manager",
    "trader": "Trader",
    "risk_aggressive": "Rischio: voce aggressiva",
    "risk_conservative": "Rischio: voce prudente",
    "risk_neutral": "Rischio: voce neutrale",
    "risk_review": "Rischio: controllo del research manager",
    "final": "Portfolio manager",
}


def reports_from_state(state: dict) -> dict[str, str]:
    """The agent reports present in a (partial) graph state, keyed for the page."""
    out: dict[str, str] = {}
    for key, source in (
        ("market", "market_report"), ("sentiment", "sentiment_report"),
        ("news", "news_report"), ("fundamentals", "fundamentals_report"),
    ):
        if state.get(source):
            out[key] = state[source]
    debate = state.get("investment_debate_state") or {}
    if debate.get("bull_history"):
        out["bull"] = debate["bull_history"]
    if debate.get("bear_history"):
        out["bear"] = debate["bear_history"]
    if debate.get("judge_decision"):
        out["research_manager"] = debate["judge_decision"]
    if state.get("trader_investment_plan"):
        out["trader"] = state["trader_investment_plan"]
    risk = state.get("risk_debate_state") or {}
    for key, source in (
        ("risk_aggressive", "aggressive_history"), ("risk_conservative", "conservative_history"),
        ("risk_neutral", "neutral_history"),
    ):
        if risk.get(source):
            out[key] = risk[source]
    if risk.get("latest_speaker") == LEAN_RISK_SPEAKER and risk.get("history"):
        out["risk_review"] = risk["history"]
    if state.get("final_trade_decision"):
        out["final"] = state["final_trade_decision"]
    return out


def progress(reports: dict[str, str]) -> tuple[int, str]:
    """(index of the stage in progress, Italian label); ``len(STAGES)`` when done."""
    if "final" in reports:
        return len(STAGES), "Decisione presa"
    if "risk_review" in reports:  # lean pipeline: plan, proposal and risk came in one step
        return 4, "Il portfolio manager decide"
    if "trader" in reports:
        return 3, "Dibattito sul rischio"
    if "research_manager" in reports:
        return 2, "Il trader prepara la proposta"
    if "bull" in reports or "bear" in reports:
        return 1, "Dibattito toro contro orso"
    done = sum(1 for k in ANALYST_KEYS if k in reports)
    return 0, f"Analisti al lavoro ({done} rapporti pronti)"


def position_text(
    ticker: str,
    *,
    shares: float | None = None,
    avg_price: float | None = None,
    last_price: float | None = None,
    currency: str = "USD",
    note: str = "",
) -> str:
    """Prompt block telling the agents what the investor holds and what each rating means."""
    t = ticker.upper()
    if shares and shares > 0:
        head = f"Investor position: the investor holds {shares:g} units of {t}"
        if avg_price:
            head += f" bought at an average of {avg_price:.2f} {currency}"
            if last_price:
                head += (
                    f" ({last_price / avg_price - 1:+.1%} versus the last close of "
                    f"{last_price:.2f} {currency})"
                )
        parts = [
            head + ".",
            "Treat the rating as advice to this investor: Buy = add meaningfully, "
            "Overweight = add a little or keep with conviction, Hold = keep the position "
            "unchanged, Underweight = trim part of it, Sell = exit completely.",
        ]
    else:
        parts = [
            f"Investor position: no position in {t}; the investor is deciding whether to buy now.",
            "Treat the rating as advice to this investor: Buy = open a full position now, "
            "Overweight = open a partial position, Hold = do not buy now and keep watching, "
            "Underweight or Sell = stay away.",
        ]
    parts.append(
        "Hold is a real choice, not a default. This is a private investor paying retail "
        "commissions, not a fund."
    )
    if note and note.strip():
        parts.append(f"Investor note: {note.strip()}")
    return " ".join(parts)


def api_key_env(provider: str) -> str | None:
    """The environment variable holding ``provider``'s key; ``None`` when it needs none."""
    from tradingagents.llm_clients.api_key_env import PROVIDER_API_KEY_ENV

    name = str(provider or "").strip().lower()
    if name in PROVIDER_API_KEY_ENV:
        return PROVIDER_API_KEY_ENV[name]
    return f"{name.upper()}_API_KEY" if name else None


def api_key_present(provider: str, env: Any = None) -> bool:
    """True when ``provider`` needs no key or its key is in the environment."""
    source = os.environ if env is None else env
    var = api_key_env(provider)
    if not str(provider or "").strip():
        return False
    return True if var is None else bool((source.get(var) or "").strip())


def _is_anthropic(config: dict) -> bool:
    return str(config.get("llm_provider", "")).lower() == "anthropic"


def graph_asset_type(asset_type: str, kind: str, lean: bool) -> str:
    """The graph factory's key: ``"fund"`` (no fundamentals) for funds in the lean profile."""
    if lean and asset_type != "crypto" and kind in NO_FUNDAMENTALS_KINDS:
        return "fund"
    return asset_type


def config_for_profile(config: dict, profiles: dict[str, dict[str, Any]], profile: str) -> dict:
    """The agents' configuration for one profile.

    Models change only for Anthropic; the lean pipeline applies with every provider.
    """
    cfg = dict(config)
    cfg["lean_pipeline"] = bool(profiles[profile].get("lean", False))
    if _is_anthropic(config):
        p = profiles[profile]
        cfg["quick_think_llm"] = p["quick_think_llm"]
        cfg["deep_think_llm"] = p["deep_think_llm"]
        cfg["anthropic_effort"] = p["anthropic_effort"]
    return cfg


def settings_for(config: dict, data_dir: str | os.PathLike,
                 profiles: dict[str, dict[str, Any]] = PROFILES) -> dict[str, Any]:
    """Provider, profiles with their estimated cost, language and archive folder."""
    provider = str(config.get("llm_provider", ""))
    anthropic = _is_anthropic(config)
    rows = []
    for key, p in profiles.items():
        cfg = config_for_profile(config, profiles, key)
        rows.append({
            "key": key, "label": p["label"], "description": p["description"],
            "cost_usd": p["cost_usd"] if anthropic else None,
            "minutes": p["minutes"],
            "models": f"{cfg.get('quick_think_llm')} + {cfg.get('deep_think_llm')}",
            "lean": bool(p.get("lean", False)),
            "agents": LEAN_AGENTS if p.get("lean") else FULL_AGENTS,
        })
    return {
        "provider": provider,
        "default_profile": DEFAULT_PROFILE if DEFAULT_PROFILE in profiles else next(iter(profiles)),
        "profiles": rows,
        "data_dir": str(Path(data_dir).expanduser()),
        "memory_days": int(config.get("memory_holding_days") or 10),
        "language": config.get("output_language", "English"),
        "api_key_env": api_key_env(provider),
        "api_key_present": api_key_present(provider),
    }


def _default_snapshot_loader() -> Callable[[str], dict]:
    """Snapshots read from the default market store, created on first use."""
    holder: dict[str, Any] = {}
    lock = threading.Lock()

    def loader(ticker: str) -> dict:
        with lock:
            if "store" not in holder:
                from tradingagents.market.store import MarketStore

                holder["store"] = MarketStore()
        return load_snapshot(holder["store"], ticker)

    return loader


@dataclass
class AnalysisRecord:
    id: str
    ticker: str
    asset_type: str
    date: str
    profile: str
    # Instrument kind from the snapshot (stock, etf, fund, ...); "" for older records.
    kind: str = ""
    status: str = "queued"  # queued | running | done | error
    stage: str = ""
    step: int = 0
    started_at: str = ""
    finished_at: str = ""
    seconds: float = 0.0
    rating: str = ""
    cost_usd: float | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    models: str = ""
    price: float | None = None
    currency: str = "USD"
    position: dict = field(default_factory=dict)
    position_text: str = ""
    error: str = ""
    reports: dict = field(default_factory=dict)
    fields: dict = field(default_factory=dict)
    # Where each fact came from: one entry per provider call (see research_sources).
    sources: list = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AnalysisRecord:
        known = {f.name for f in dc_fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})

    def summary(self) -> dict[str, Any]:
        """The list-row view: everything but the full reports."""
        return {
            "id": self.id, "ticker": self.ticker, "date": self.date, "profile": self.profile,
            "status": self.status, "stage": self.stage, "step": self.step,
            "started_at": self.started_at, "finished_at": self.finished_at,
            "seconds": self.seconds, "rating": self.rating, "cost_usd": self.cost_usd,
            "price": self.price, "currency": self.currency, "position": self.position,
            "error": self.error,
            "executive_summary": self.fields.get("Executive Summary", ""),
            "price_target": self.fields.get("Price Target", ""),
            "time_horizon": self.fields.get("Time Horizon", ""),
        }


class AnalysisStore:
    """One JSON file per analysis under ``root/t_<TICKER>/<id>.json``.

    The ``t_`` prefix keeps tickers such as ``CON.DE`` (``CON`` is a reserved
    name on Windows) usable as folder names, like the market store does.
    Analyses saved by older versions under ``root/<TICKER>/`` are still read.
    """

    def __init__(self, root: str | os.PathLike) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def id_component(ticker: str) -> str:
        """The ticker as it appears at the end of an analysis id."""
        return safe_ticker_component(ticker)

    @staticmethod
    def dir_name(ticker: str) -> str:
        return "t_" + safe_ticker_component(ticker)

    def _folders(self, component: str) -> list[Path]:
        """The current folder of a ticker, then its legacy un-prefixed one."""
        return [self.root / f"t_{component}", self.root / component]

    def path(self, record: AnalysisRecord) -> Path:
        return self.root / self.dir_name(record.ticker) / f"{record.id}.json"

    def save(self, record: AnalysisRecord) -> Path:
        path = self.path(record)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(record.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        return path

    @staticmethod
    def valid_id(analysis_id: str) -> bool:
        """True when ``analysis_id`` has the shape this store writes (and cannot leave ``root``)."""
        if not isinstance(analysis_id, str) or not ANALYSIS_ID_RE.match(analysis_id):
            return False
        component = analysis_id.split("-", 2)[2]
        return set(component) != {"."}

    def load(self, analysis_id: str) -> AnalysisRecord | None:
        if not self.valid_id(analysis_id):
            return None
        component = analysis_id.split("-", 2)[2]
        for folder in self._folders(component):
            path = folder / f"{analysis_id}.json"
            if path.is_file():
                return AnalysisRecord.from_dict(json.loads(path.read_text(encoding="utf-8")))
        return None

    def list(self, ticker: str) -> list[AnalysisRecord]:
        paths: dict[str, Path] = {}
        for folder in reversed(self._folders(self.id_component(ticker))):
            if folder.is_dir():
                for path in folder.glob("*.json"):
                    paths[path.name] = path        # the prefixed folder wins on a clash
        records = []
        for name in sorted(paths, reverse=True):
            path = paths[name]
            try:
                records.append(AnalysisRecord.from_dict(json.loads(path.read_text(encoding="utf-8"))))
            except (ValueError, TypeError) as exc:
                logger.warning("skipping unreadable analysis %s: %s", path, exc)
        return records

    def list_all(self, limit: int = 20) -> list[AnalysisRecord]:
        unique: dict[str, Path] = {}
        for path in self.root.glob("*/*.json"):
            if path.name not in unique or path.parent.name.startswith("t_"):
                unique[path.name] = path
        paths = [unique[name] for name in sorted(unique, reverse=True)[:limit]]
        records = []
        for path in paths:
            try:
                records.append(AnalysisRecord.from_dict(json.loads(path.read_text(encoding="utf-8"))))
            except (ValueError, TypeError) as exc:
                logger.warning("skipping unreadable analysis %s: %s", path, exc)
        return records


class Dashboard:
    """The service behind the page: snapshots, a queue of analyses, the archive."""

    def __init__(
        self,
        config: dict,
        data_dir: str | os.PathLike,
        *,
        graph_factory: Callable[[str, dict, list], Any] = default_graph_factory,
        snapshot_loader: Callable[[str], dict] | None = None,
        profiles: dict[str, dict[str, Any]] = PROFILES,
        snapshot_ttl: float = 600.0,
    ) -> None:
        if snapshot_loader is None:
            snapshot_loader = _default_snapshot_loader()
        self.data_dir = Path(data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.config = dict(config)
        self.config["results_dir"] = str(self.data_dir / "logs")
        self.config["memory_log_path"] = str(self.data_dir / "memory.md")
        self.config["checkpoint_enabled"] = False
        self.config.setdefault("memory_holding_days", 10)
        set_config(self.config)
        self.profiles = profiles
        self.graph_factory = graph_factory
        self.snapshot_loader = snapshot_loader
        self.snapshot_ttl = snapshot_ttl
        self.store = AnalysisStore(self.data_dir / "analyses")
        # Imported here: the agents package pulls in langgraph and the LLM stack,
        # which the rest of the dashboard never needs.
        from tradingagents.agents.utils.memory import TradingMemoryLog

        self.memory = TradingMemoryLog(self.config)
        TRACER.health.bind(self.data_dir / "research" / "provider_health.json")
        self._usage = UsageByModel()
        self._graphs: dict[tuple[str, str], Any] = {}
        self._queue: queue.Queue[AnalysisRecord] = queue.Queue()
        self._live: dict[str, AnalysisRecord] = {}
        self._starting: set[str] = set()       # tickers between the busy check and the queue
        self._lock = threading.RLock()
        self._snapshots: dict[str, tuple[float, dict]] = {}
        self._worker: threading.Thread | None = None

    # ----------------------------------------------------------------- inputs

    @staticmethod
    def normalise_ticker(raw: str | None) -> str:
        return normalise_ticker(raw or "")

    def _is_anthropic(self) -> bool:
        return _is_anthropic(self.config)

    def _config_for(self, profile: str) -> dict:
        return config_for_profile(self.config, self.profiles, profile)

    def settings(self) -> dict[str, Any]:
        return settings_for(self.config, self.data_dir, self.profiles)

    # --------------------------------------------------------------- snapshot

    def snapshot(self, ticker: str, *, max_age: float | None = None) -> dict:
        t = self.normalise_ticker(ticker)
        ttl = self.snapshot_ttl if max_age is None else max_age
        with self._lock:
            cached = self._snapshots.get(t)
            if cached and time.monotonic() - cached[0] < ttl:
                return cached[1]
        data = self.snapshot_loader(t)
        with self._lock:
            self._snapshots[t] = (time.monotonic(), data)
        return data

    # --------------------------------------------------------------- analyses

    def start_analysis(
        self,
        ticker: str,
        *,
        profile: str | None = None,
        shares: float | None = None,
        avg_price: float | None = None,
        note: str = "",
    ) -> AnalysisRecord:
        t = self.normalise_ticker(ticker)
        profile = profile or DEFAULT_PROFILE
        if profile not in self.profiles:
            raise ValueError(f"Profilo sconosciuto: {profile}")
        # The ticker is reserved under the lock until the record is queued, so two
        # quick requests (a double click) can never start - and pay for - two runs.
        with self._lock:
            if t in self._starting:
                raise RuntimeError(f"Un'analisi di {t} è già in partenza.")
            for live in self._live.values():
                if live.ticker == t and live.status in ("queued", "running"):
                    raise RuntimeError(f"Un'analisi di {t} è già in corso ({live.id}).")
            self._starting.add(t)
        try:
            return self._start(t, profile, shares=shares, avg_price=avg_price, note=note)
        finally:
            with self._lock:
                self._starting.discard(t)

    def _start(self, t: str, profile: str, *, shares: float | None, avg_price: float | None,
               note: str) -> AnalysisRecord:
        try:
            snap = self.snapshot(t)
        except Exception as exc:
            raise ValueError(f"Nessun dato di mercato per {t}: {exc}") from exc
        price = snap.get("technicals", {}).get("price")
        currency = snap.get("fundamentals", {}).get("currency") or "USD"
        now = datetime.now()
        record = AnalysisRecord(
            id=f"{now:%Y%m%d-%H%M%S}-{self.store.id_component(t)}",
            ticker=t,
            asset_type=asset_type_for(t),
            kind=str(snap.get("kind") or ""),
            date=now.date().isoformat(),
            profile=profile,
            started_at=now.isoformat(timespec="seconds"),
            price=price,
            currency=currency,
            position={"shares": shares, "avg_price": avg_price, "note": note or ""},
            position_text=position_text(
                t, shares=shares, avg_price=avg_price, last_price=price, currency=currency, note=note,
            ),
            stage="In coda",
        )
        self._save(record)
        with self._lock:
            self._live[record.id] = record
            self._ensure_worker()
        self._queue.put(record)
        return record

    def get(self, analysis_id: str) -> AnalysisRecord | None:
        with self._lock:
            live = self._live.get(analysis_id)
            if live is not None:
                return AnalysisRecord.from_dict(live.to_dict())
        return self.store.load(analysis_id)

    def history(self, ticker: str) -> list[dict[str, Any]]:
        t = self.normalise_ticker(ticker)
        outcomes = self._outcomes(t)
        rows = []
        for record in self.store.list(t):
            row = record.summary()
            row["outcome"] = outcomes.get(record.date)
            rows.append(row)
        return rows

    def recent(self, limit: int = 12) -> list[dict[str, Any]]:
        return [r.summary() for r in self.store.list_all(limit)]

    def wait(self, analysis_id: str, timeout: float = 60.0) -> AnalysisRecord:
        """Block until the analysis is done or failed (tests and scripts)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            record = self.get(analysis_id)
            if record is None:
                raise KeyError(analysis_id)
            if record.status in ("done", "error"):
                return record
            time.sleep(0.05)
        raise TimeoutError(f"analysis {analysis_id} still running after {timeout}s")

    # ---------------------------------------------------------------- internals

    def _outcomes(self, ticker: str) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for e in self.memory.load_entries():
            if e["ticker"] == ticker and not e.get("pending"):
                out[e["date"]] = {
                    "raw": e.get("raw"), "alpha": e.get("alpha"), "holding": e.get("holding"),
                    "reflection": e.get("reflection", ""),
                }
        return out

    def _save(self, record: AnalysisRecord) -> None:
        with self._lock:
            self.store.save(record)

    def _ensure_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._loop, name="dashboard-worker", daemon=True)
            self._worker.start()

    def _loop(self) -> None:
        while True:
            record = self._queue.get()
            try:
                self._run(record)
            except Exception:  # never let the worker die
                logger.exception("analysis %s crashed outside the run guard", record.id)
            finally:
                self._queue.task_done()

    def _graph(self, asset_type: str, profile: str, kind: str = "") -> Any:
        graph_type = graph_asset_type(asset_type, kind, bool(self.profiles[profile].get("lean")))
        key = (graph_type, profile)
        graph = self._graphs.get(key)
        if graph is None:
            graph = self._graphs[key] = self.graph_factory(
                graph_type, self._config_for(profile), [self._usage]
            )
        return graph

    def _run(self, record: AnalysisRecord) -> None:
        record.status = "running"
        record.stage = "Avvio degli agenti"
        self._save(record)
        before = self._usage.snapshot()
        started = time.monotonic()
        TRACER.begin()

        def on_chunk(state: dict) -> None:
            reports = reports_from_state(state)
            sources = TRACER.entries()
            if reports != record.reports or len(sources) != len(record.sources):
                record.reports = reports
                record.sources = sources
                record.step, record.stage = progress(reports)
                self._save(record)

        # The outcome is applied in one step under the lock, together with the cost and
        # the end time: a poll never sees "done" before the figures that go with it.
        outcome: dict[str, Any] = {"status": "error", "stage": "Errore",
                                   "error": "Analisi interrotta."}
        try:
            graph = self._graph(record.asset_type, record.profile, record.kind)
            final_state, rating = graph.propagate(
                record.ticker, record.date, asset_type=record.asset_type,
                position_context=record.position_text, on_chunk=on_chunk,
            )
            reports = reports_from_state(final_state) or record.reports
            outcome = {"reports": reports, "rating": rating,
                       "fields": parse_fields(reports.get("final", "")), "status": "done",
                       "step": len(STAGES), "stage": "Analisi completata"}
        except Exception as exc:  # the page shows the error; the worker lives on
            outcome = {"status": "error", "stage": "Errore",
                       "error": redact_secrets(" ".join(f"{type(exc).__name__}: {exc}".split()))[:500]}
            logger.exception("analysis %s failed", record.id)
        finally:
            delta = usage_delta(before, self._usage.snapshot())
            sources = TRACER.end()
            with self._lock:
                for key, value in outcome.items():
                    setattr(record, key, value)
                record.sources = sources
                record.tokens_in = sum(v[0] for v in delta["tokens"].values())
                record.tokens_out = sum(v[1] for v in delta["tokens"].values())
                record.cost_usd = estimate_cost_usd(delta["tokens"])
                record.models = ";".join(sorted(delta["tokens"]))
                record.seconds = round(time.monotonic() - started, 1)
                record.finished_at = datetime.now().isoformat(timespec="seconds")
                try:
                    self.store.save(record)
                finally:      # a disk error must not leave the ticker "busy" for ever
                    self._live.pop(record.id, None)
