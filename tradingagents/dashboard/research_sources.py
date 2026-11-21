"""Source tracing and provider diagnostics for the AI research dashboard.

The research engine (``tradingagents.graph`` and ``tradingagents.dataflows``)
fetches its facts from several providers but keeps no record of where each
fact came from: the tool messages are deleted by the graph and the news text
drops the publication date. This module adds that record *around* the engine,
without changing any agent, prompt or vendor function:

* :class:`SourceTracer` wraps the vendor functions the engine routes to (the
  entries of ``dataflows.interface.VENDOR_METHODS``, the sentiment fetchers and
  the verified snapshot). While a run is active every call is recorded as one
  *source entry* (provider, tool, arguments, timestamps, status, articles).
  The wrappers always return the original value or re-raise the original error.
* :class:`ProviderHealth` keeps, per provider, the last success and last error,
  in a small JSON file, so the page can say what actually worked and when.
* :func:`registry`, :func:`run_diagnostics` describe every provider and test it
  with a real request. A provider is never reported as connected because its
  code exists: configured, authenticated and tested are separate facts.

Nothing here prints or returns an API key.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from tradingagents.dashboard.jobs import redact_secrets

logger = logging.getLogger(__name__)

MAX_ENTRIES = 400          # source entries kept per run
MAX_ITEMS = 40             # articles kept per entry

# Provider keys, as used by the engine's vendor tables where one exists.
PROVIDER_LABELS = {
    "yfinance": "Yahoo Finance (yfinance)",
    "fred": "FRED (Federal Reserve Bank of St. Louis)",
    "polymarket": "Polymarket",
    "stocktwits": "StockTwits",
    "reddit": "Reddit",
}

# Engine tool -> (category, kind). ``calculated`` means computed here from data a provider
# supplied (indicators, the verified snapshot); everything else is data as the provider sent it.
TOOL_INFO: dict[str, tuple[str, str]] = {
    "get_stock_data": ("market_data", "retrieved"),
    "get_indicators": ("technical_indicators", "calculated"),
    "get_fundamentals": ("fundamentals", "retrieved"),
    "get_balance_sheet": ("financial_statements", "retrieved"),
    "get_cashflow": ("financial_statements", "retrieved"),
    "get_income_statement": ("financial_statements", "retrieved"),
    "get_news": ("news", "retrieved"),
    "get_global_news": ("news", "retrieved"),
    "get_insider_transactions": ("insider", "retrieved"),
    "get_macro_indicators": ("economic", "retrieved"),
    "get_prediction_markets": ("economic", "retrieved"),
    "get_verified_market_snapshot": ("market_data", "calculated"),
    "fetch_stocktwits_messages": ("social", "retrieved"),
    "fetch_reddit_posts": ("social", "retrieved"),
}
CATEGORY_LABELS = {
    "market_data": "Dati di mercato",
    "technical_indicators": "Indicatori tecnici",
    "fundamentals": "Fondamentali",
    "financial_statements": "Bilanci",
    "news": "Notizie",
    "insider": "Operazioni degli insider",
    "economic": "Informazioni economiche",
    "social": "Sentiment social",
    "llm": "Modello linguistico",
    "web_search": "Ricerca web",
    "analyst": "Analisti (stime e raccomandazioni)",
}

_ERROR_PREFIXES = ("error", "<stocktwits unavailable", "<reddit unavailable", "data_unavailable",
                   "polymarket data is currently unavailable")
_EMPTY_MARKERS = ("no_data_available", "no news found", "no global news found",
                  "<no stocktwits messages", "<no reddit", "<skipped")
_NEWS_BLOCK = re.compile(r"^### (?P<title>.+?) \(source: (?P<pub>.*?)\)\s*$")
_DATE_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2})")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(when: datetime | None = None) -> str:
    return (when or _now()).astimezone().isoformat(timespec="seconds")


def clean_error(exc: BaseException | str) -> str:
    """One short line describing a failure, with every secret removed."""
    text = f"{type(exc).__name__}: {exc}" if isinstance(exc, BaseException) else str(exc)
    return redact_secrets(" ".join(text.split()))[:300]


def classify(text: Any) -> str:
    """``ok``, ``empty`` (the provider answered with nothing) or ``error`` for a tool's text."""
    low = str(text or "").strip().lower()
    if not low:
        return "empty"
    if low.startswith(_ERROR_PREFIXES):
        return "error"
    if low.startswith(_EMPTY_MARKERS):
        return "empty"
    return "ok"


# --------------------------------------------------------------------- article capture

_capture = threading.local()


@contextlib.contextmanager
def capture_articles() -> Iterator[list[dict]]:
    """Collect the articles that the engine's yfinance news parser extracts in this thread.

    The engine's text output omits the publication time; its parser sees it, so this is
    where the real publication time is read, never invented.
    """
    bucket: list[dict] = []
    previous = getattr(_capture, "bucket", None)
    _capture.bucket = bucket
    try:
        yield bucket
    finally:
        _capture.bucket = previous


def _install_article_capture() -> None:
    from tradingagents.dataflows import yfinance_news

    original = yfinance_news._extract_article_data
    if getattr(original, "_ta_traced", False):
        return

    def extract(article: dict) -> dict:
        data = original(article)
        bucket = getattr(_capture, "bucket", None)
        if bucket is not None:
            bucket.append(data)
        return data

    extract._ta_traced = True  # type: ignore[attr-defined]
    extract.__wrapped__ = original  # type: ignore[attr-defined]
    yfinance_news._extract_article_data = extract


def _parse_news_text(text: str) -> list[dict]:
    """Articles in the engine's news text: title, publisher, link (when present)."""
    items: list[dict] = []
    current: dict | None = None
    for line in str(text).splitlines():
        match = _NEWS_BLOCK.match(line)
        if match:
            current = {"title": match["title"].strip(), "publisher": match["pub"].strip(),
                       "url": "", "published_at": ""}
            items.append(current)
        elif current is not None and line.startswith("Link: "):
            current["url"] = line[6:].strip()
    return items


def _with_dates(items: list[dict], captured: list[dict]) -> list[dict]:
    """Attach the publication time seen by the parser to each article of the text."""
    by_title = {}
    for data in captured:
        by_title.setdefault(str(data.get("title") or "").strip(), data)
    for item in items:
        data = by_title.get(item["title"])
        when = data.get("pub_date") if data else None
        if isinstance(when, datetime):
            item["published_at"] = when.astimezone(timezone.utc).isoformat(timespec="seconds")
    return items


def mentions_target(items: list[dict], ticker: str, company: str = "") -> int:
    """How many titles name the ticker or the company's first word (a rough relevance estimate)."""
    words = [w for w in re.split(r"[\s,.]+", company) if len(w) >= 3]
    needles = {ticker.upper().split(".")[0].split("-")[0]} | ({words[0].lower()} if words else set())
    count = 0
    for item in items:
        title = str(item.get("title") or "").lower()
        if any(re.search(r"\b" + re.escape(n.lower()) + r"\b", title) for n in needles if n):
            count += 1
    return count


def news_quality(items: list[dict], now: datetime | None = None) -> dict[str, Any]:
    """Counts that say whether a list of articles is usable: dated, linked, recent, unique."""
    now = now or _now()
    titles = [i.get("title", "").strip().lower() for i in items if i.get("title")]
    urls = [i.get("url", "") for i in items if i.get("url")]
    ages: list[float] = []
    for item in items:
        try:
            when = datetime.fromisoformat(item.get("published_at") or "")
        except ValueError:
            continue
        ages.append((now - when).total_seconds() / 86400)
    return {
        "articles": len(items),
        "with_url": len(urls),
        "with_publisher": sum(1 for i in items if i.get("publisher") and i["publisher"] != "Unknown"),
        "with_date": len(ages),
        "duplicate_titles": len(titles) - len(set(titles)),
        "duplicate_urls": len(urls) - len(set(urls)),
        "newest_age_days": round(min(ages), 2) if ages else None,
        "oldest_age_days": round(max(ages), 2) if ages else None,
        "within_7_days": sum(1 for a in ages if a <= 7),
    }


# --------------------------------------------------------------------- health

class ProviderHealth:
    """Per provider: last success, last error, last real test; kept in one JSON file."""

    def __init__(self, path: str | os.PathLike | None = None) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.RLock()
        self._data: dict[str, dict[str, Any]] = {}
        if self.path and self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._data = {str(k): dict(v) for k, v in loaded.items() if isinstance(v, dict)}
            except (OSError, ValueError):
                logger.warning("provider health file unreadable: %s", self.path)

    def bind(self, path: str | os.PathLike) -> None:
        """Persist to ``path`` from now on, replacing what was held with what the file has."""
        with self._lock:
            self.path = Path(path)
            self._data = {}
            if self.path.is_file():
                try:
                    loaded = json.loads(self.path.read_text(encoding="utf-8"))
                    self._data = {str(k): dict(v) for k, v in loaded.items() if isinstance(v, dict)}
                except (OSError, ValueError, AttributeError):
                    logger.warning("provider health file unreadable: %s", self.path)

    def get(self, provider: str) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._data.get(provider, {})))

    def record(self, provider: str, *, ok: bool, tool: str = "", error: str = "",
               as_of: str = "") -> None:
        with self._lock:
            row = self._data.setdefault(provider, {})
            if ok:
                row["last_success_at"] = _iso()
                row["last_success_tool"] = tool
                if as_of:
                    row["last_data_as_of"] = as_of
            else:
                row["last_error_at"] = _iso()
                row["last_error"] = clean_error(error)
                row["last_error_tool"] = tool
            self._save()

    def set_test(self, provider: str, test: dict[str, Any]) -> None:
        with self._lock:
            self._data.setdefault(provider, {})["last_test"] = test
            self._save()

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            logger.warning("cannot save provider health: %s", exc)


# --------------------------------------------------------------------- tracer

class SourceTracer:
    """Records which provider answered which engine call, while a run is active."""

    def __init__(self, health: ProviderHealth | None = None) -> None:
        self.health = health or ProviderHealth()
        self._lock = threading.RLock()
        self._entries: list[dict[str, Any]] = []
        self._active = False
        self._installed = False

    # -- run lifecycle
    def begin(self) -> None:
        try:
            self.install()
        except Exception:   # tracing is an extra: a failure here must never stop a research
            logger.exception("cannot install the source tracer")
        with self._lock:
            self._entries = []
            self._active = True

    def end(self) -> list[dict[str, Any]]:
        with self._lock:
            self._active = False
            return list(self._entries)

    def entries(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._entries)

    # -- installation
    def install(self) -> None:
        """Wrap the engine's vendor functions once (idempotent)."""
        with self._lock:
            if self._installed:
                return
            from tradingagents.dataflows import interface

            for method, vendors in interface.VENDOR_METHODS.items():
                for vendor, impl in list(vendors.items()):
                    if isinstance(impl, list) or getattr(impl, "_ta_traced", False):
                        continue
                    vendors[vendor] = self._wrap(method, vendor, impl)
            self._wrap_module_function("tradingagents.agents.analysts.sentiment_analyst",
                                       "fetch_stocktwits_messages", "stocktwits")
            self._wrap_module_function("tradingagents.agents.analysts.sentiment_analyst",
                                       "fetch_reddit_posts", "reddit")
            self._wrap_module_function("tradingagents.agents.utils.market_data_validation_tools",
                                       "build_verified_market_snapshot", "yfinance",
                                       tool="get_verified_market_snapshot")
            _install_article_capture()
            self._installed = True

    def _wrap_module_function(self, module: str, name: str, provider: str, *,
                              tool: str | None = None) -> None:
        import importlib

        try:
            mod = importlib.import_module(module)
        except Exception as exc:  # the engine part is missing: nothing to trace there
            logger.debug("cannot trace %s.%s: %s", module, name, exc)
            return
        fn = getattr(mod, name, None)
        if callable(fn) and not getattr(fn, "_ta_traced", False):
            setattr(mod, name, self._wrap(tool or name, provider, fn))

    def _wrap(self, tool: str, provider: str, fn: Callable) -> Callable:
        tracer = self

        def traced(*args: Any, **kwargs: Any) -> Any:
            started = time.monotonic()
            requested = _now()
            with capture_articles() as captured:
                try:
                    out = fn(*args, **kwargs)
                except Exception as exc:
                    tracer._record(tool, provider, args, kwargs, requested, started,
                                   status="error", error=clean_error(exc), text="", captured=[])
                    raise
            tracer._record(tool, provider, args, kwargs, requested, started,
                           status=classify(out), error="", text=out, captured=captured)
            return out

        traced._ta_traced = True  # type: ignore[attr-defined]
        traced.__wrapped__ = fn  # type: ignore[attr-defined]
        traced.__name__ = getattr(fn, "__name__", tool)
        traced.__doc__ = getattr(fn, "__doc__", None)
        return traced

    def _record(self, tool: str, provider: str, args: tuple, kwargs: dict, requested: datetime,
                started: float, *, status: str, error: str, text: Any, captured: list[dict]) -> None:
        text = text if isinstance(text, str) else ("" if text is None else str(text))
        if status == "error" and not error:
            error = clean_error(text.splitlines()[0] if text else "errore")
        category, kind = TOOL_INFO.get(tool, ("other", "retrieved"))
        items: list[dict] = []
        as_of = ""
        if category == "news" and status == "ok":
            items = _with_dates(_parse_news_text(text), captured)[:MAX_ITEMS]
        elif tool == "get_stock_data" and status == "ok":
            dates = [m.group(1) for line in text.splitlines() if (m := _DATE_LINE.match(line))]
            as_of = max(dates) if dates else ""
        # Persist the health of the provider whether or not a run is being recorded.
        if status != "empty":
            self.health.record(provider, ok=status == "ok", tool=tool, error=error or status,
                               as_of=as_of)
        with self._lock:
            if not self._active or len(self._entries) >= MAX_ENTRIES:
                return
            self._entries.append({
                "seq": len(self._entries) + 1,
                "provider": provider,
                "provider_label": PROVIDER_LABELS.get(provider, provider),
                "tool": tool,
                "category": category,
                "kind": kind,
                "args": _describe_args(tool, args, kwargs),
                "status": status,
                "error": error,
                "requested_at": _iso(requested),
                "duration_s": round(time.monotonic() - started, 2),
                "chars": len(text),
                "as_of": as_of,
                "reference_url": reference_url(tool, provider, args, kwargs),
                "items": items,
            })


def _describe_args(tool: str, args: tuple, kwargs: dict) -> dict[str, Any]:
    """The meaningful arguments of an engine call, by position, as short strings."""
    names = {
        "get_stock_data": ("symbol", "start", "end"),
        "get_indicators": ("symbol", "indicator", "date", "look_back_days"),
        "get_fundamentals": ("ticker", "date"),
        "get_balance_sheet": ("ticker", "frequency", "date"),
        "get_cashflow": ("ticker", "frequency", "date"),
        "get_income_statement": ("ticker", "frequency", "date"),
        "get_news": ("ticker", "start", "end"),
        "get_global_news": ("date", "look_back_days", "limit"),
        "get_insider_transactions": ("ticker",),
        "get_macro_indicators": ("indicator", "date", "look_back_days"),
        "get_prediction_markets": ("topic", "limit"),
        "get_verified_market_snapshot": ("symbol", "date", "look_back_days"),
        "fetch_stocktwits_messages": ("ticker", "limit"),
        "fetch_reddit_posts": ("ticker",),
    }.get(tool, ())
    out: dict[str, Any] = {}
    for name, value in zip(names, args, strict=False):
        out[name] = str(value)[:80]
    for key, value in kwargs.items():
        out[str(key)] = str(value)[:80]
    return out


def reference_url(tool: str, provider: str, args: tuple, kwargs: dict) -> str:
    """A page of the provider about what was asked (not the exact request), or ``""``."""
    first = str(args[0]) if args else str(next(iter(kwargs.values()), ""))
    if provider == "yfinance" and tool not in ("get_global_news",) and re.fullmatch(
            r"[A-Za-z0-9.\-=^]{1,20}", first or ""):
        return f"https://finance.yahoo.com/quote/{first.upper()}"
    if provider == "fred" and re.fullmatch(r"[A-Za-z0-9_]{1,30}", first or ""):
        return ""   # an alias such as "cpi" is not a series id: do not guess one
    if provider == "polymarket":
        return "https://polymarket.com"
    if provider == "stocktwits" and first:
        return f"https://stocktwits.com/symbol/{first.upper()}"
    return ""


# The process-wide tracer; the dashboard service binds its health file under the data folder.
TRACER = SourceTracer()


# --------------------------------------------------------------------- registry

def _llm_key_env(provider: str) -> str | None:
    from tradingagents.dashboard.service import api_key_env

    return api_key_env(provider)


def _present(env: Mapping[str, str], name: str | None) -> bool:
    return bool(name) and bool(str(env.get(name, "")).strip())


def registry(config: Mapping[str, Any], env: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """Static facts about every provider the engine knows, from code and configuration only.

    ``implemented`` is always true for a listed provider; ``in_use`` says whether the current
    configuration actually routes calls to it; ``configured`` says whether what it needs
    (a key) is present. Nothing here touches the network.
    """
    env = os.environ if env is None else env
    vendors = config.get("data_vendors", {}) or {}
    tool_vendors = config.get("tool_vendors", {}) or {}
    chain = {v.strip() for value in [*vendors.values(), *tool_vendors.values()]
             for v in str(value).split(",")}
    provider = str(config.get("llm_provider") or "").lower()
    llm_env = _llm_key_env(provider)

    def row(key, name, categories, data, *, key_env=None, in_use, use_note, tests=True):
        configured = True if key_env is None else _present(env, key_env)
        return {
            "key": key, "name": name, "categories": categories,
            "category_labels": [CATEGORY_LABELS.get(c, c) for c in categories],
            "data": data, "implemented": True, "in_use": in_use, "use_note": use_note,
            "key_env": key_env, "needs_key": key_env is not None, "configured": configured,
            "testable": tests,
        }

    rows = [
        row("yfinance", PROVIDER_LABELS["yfinance"],
            ["market_data", "technical_indicators", "fundamentals", "financial_statements", "news",
             "insider"],
            "Prezzi OHLCV, indicatori, fondamentali, bilanci, notizie e insider da Yahoo Finance",
            in_use="yfinance" in chain or "default" in chain,
            use_note="Fornitore configurato per prezzi, fondamentali e notizie."),
        row("fred", PROVIDER_LABELS["fred"], ["economic"],
            "Serie macroeconomiche (tassi, inflazione, lavoro, crescita)",
            key_env="FRED_API_KEY", in_use="fred" in chain,
            use_note="Usato dall'analista delle notizie per il contesto macro."),
        row("polymarket", PROVIDER_LABELS["polymarket"], ["economic"],
            "Probabilità implicite dei mercati di previsione su eventi futuri",
            in_use="polymarket" in chain,
            use_note="Usato dall'analista delle notizie; senza chiave."),
        row("stocktwits", PROVIDER_LABELS["stocktwits"], ["social"],
            "Messaggi recenti degli utenti con etichetta rialzista o ribassista",
            in_use=True, use_note="Usato dall'analista del sentiment solo per date correnti; senza chiave."),
        row("reddit", PROVIDER_LABELS["reddit"], ["social"],
            "Post recenti in r/wallstreetbets, r/stocks, r/investing",
            in_use=True, use_note="Usato dall'analista del sentiment solo per date correnti; senza chiave."),
        row(f"llm:{provider}" if provider else "llm", f"Modello linguistico: {provider or 'non configurato'}",
            ["llm"], "I modelli che scrivono i rapporti degli agenti",
            key_env=llm_env, in_use=bool(provider),
            use_note="Fornitore dei modelli degli agenti.", tests=provider in LLM_TESTS),
    ]
    rows.append({
        "key": "web_search", "name": "Ricerca web", "categories": ["web_search"],
        "category_labels": [CATEGORY_LABELS["web_search"]], "data": "Nessuna integrazione nel motore",
        "implemented": False, "in_use": False, "use_note": "Il motore non ha strumenti di ricerca web.",
        "key_env": None, "needs_key": False, "configured": False, "testable": False,
    })
    rows.append({
        "key": "analyst_data", "name": "Stime e raccomandazioni degli analisti",
        "categories": ["analyst"], "category_labels": [CATEGORY_LABELS["analyst"]],
        "data": "Nessuna integrazione nel motore", "implemented": False, "in_use": False,
        "use_note": "Il motore non legge stime né target price di analisti esterni.",
        "key_env": None, "needs_key": False, "configured": False, "testable": False,
    })
    return rows


def describe(config: Mapping[str, Any], health: ProviderHealth, env: Mapping[str, str] | None = None
             ) -> list[dict[str, Any]]:
    """The registry joined with the stored health of each provider, with one status word."""
    out = []
    for row in registry(config, env):
        state = health.get(row["key"])
        test = state.get("last_test") or {}
        row = {**row, "last_success_at": state.get("last_success_at"),
               "last_success_tool": state.get("last_success_tool"),
               "last_data_as_of": state.get("last_data_as_of"),
               "last_error": state.get("last_error"), "last_error_at": state.get("last_error_at"),
               "last_test": test or None}
        row["authenticated"] = test.get("authenticated") if row["needs_key"] else None
        row["status"] = status_of(row)
        out.append(row)
    return out


def status_of(row: Mapping[str, Any]) -> str:
    """``absent`` | ``missing_key`` | ``unused`` | ``untested`` | ``ok`` | ``failing``."""
    if not row.get("implemented"):
        return "absent"
    if row.get("needs_key") and not row.get("configured"):
        return "missing_key"
    test = row.get("last_test")
    if test:
        return "ok" if test.get("ok") else "failing"
    if not row.get("in_use"):
        return "unused"
    return "untested"


# --------------------------------------------------------------------- real tests

def _unwrap(fn: Callable) -> Callable:
    while getattr(fn, "__wrapped__", None) is not None and getattr(fn, "_ta_traced", False):
        fn = fn.__wrapped__
    return fn


def _check(name: str, ok: bool, detail: str = "", **extra: Any) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail, **extra}


@contextlib.contextmanager
def captured_logs(*names: str) -> Iterator[list[str]]:
    """The warnings the engine's own loggers emit meanwhile (they say *why* a fetch came back empty)."""
    messages: list[str] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            messages.append(clean_error(record.getMessage()))

    handler = _Collect(level=logging.WARNING)
    loggers = [logging.getLogger(n) for n in names]
    for lg in loggers:
        lg.addHandler(handler)
    try:
        yield messages
    finally:
        for lg in loggers:
            lg.removeHandler(handler)


def _why(detail: str, logs: list[str]) -> str:
    return f"{detail} (motivo nei log del motore: {logs[0][:200]})" if logs else detail


def _days_old(date_text: str) -> float | None:
    try:
        when = datetime.fromisoformat(date_text[:10]).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return round((_now() - when).total_seconds() / 86400, 1)


def _test_yfinance(ticker: str, config: Mapping[str, Any]) -> dict[str, Any]:
    from tradingagents.dataflows import interface, yfinance_news

    _install_article_capture()
    checks: list[dict] = []
    today = _now().date()
    start = (today - timedelta(days=14)).isoformat()
    price = _unwrap(interface.VENDOR_METHODS["get_stock_data"]["yfinance"])
    out = price(ticker, start, today.isoformat())
    dates = [m.group(1) for line in str(out).splitlines() if (m := _DATE_LINE.match(line))]
    latest = max(dates) if dates else ""
    age = _days_old(latest) if latest else None
    checks.append(_check("Prezzi giornalieri", classify(out) == "ok" and bool(latest),
                         f"ultima barra {latest} ({age} giorni fa)" if latest else str(out)[:160],
                         as_of=latest, age_days=age))
    fund = _unwrap(interface.VENDOR_METHODS["get_fundamentals"]["yfinance"])
    text = fund(ticker, today.isoformat())
    name_line = next((ln for ln in str(text).splitlines() if ln.startswith("Name:")), "")
    checks.append(_check("Fondamentali", classify(text) == "ok" and bool(name_line),
                         name_line[:120] or str(text)[:160]))
    stm = _unwrap(interface.VENDOR_METHODS["get_income_statement"]["yfinance"])
    text = stm(ticker, "quarterly", today.isoformat())
    checks.append(_check("Conto economico", classify(text) == "ok", f"{len(str(text))} caratteri"))
    with capture_articles() as captured:
        news_text = yfinance_news.get_news_yfinance(
            ticker, (today - timedelta(days=int(config.get("global_news_lookback_days") or 7))).isoformat(),
            today.isoformat())
    items = _with_dates(_parse_news_text(news_text), captured)
    quality = news_quality(items)
    quality["mentions_target"] = mentions_target(items, ticker, name_line.removeprefix("Name:").strip())
    fresh = quality["newest_age_days"] is not None and quality["newest_age_days"] <= 7
    checks.append(_check("Notizie sul titolo", classify(news_text) == "ok" and bool(items),
                         f"{quality['articles']} articoli, il più recente di {quality['newest_age_days']} giorni fa"
                         if items else str(news_text)[:160], news=items[:MAX_ITEMS], quality=quality,
                         fresh=fresh))
    with capture_articles() as captured:
        global_text = yfinance_news.get_global_news_yfinance(today.isoformat(), 7, 10)
    gitems = _with_dates(_parse_news_text(global_text), captured)
    checks.append(_check("Notizie globali", classify(global_text) == "ok" and bool(gitems),
                         f"{len(gitems)} articoli" if gitems else str(global_text)[:160],
                         news=gitems[:MAX_ITEMS], quality=news_quality(gitems)))
    if not checks[3]["ok"] and checks[0]["ok"] and checks[4]["ok"]:
        checks[3]["detail"] += (" - Yahoo rifiuta la richiesta delle notizie per titolo mentre prezzi, "
                                "fondamentali e notizie globali rispondono: il motore lavora senza "
                                "notizie specifiche del titolo.")
    return {"ok": all(c["ok"] for c in checks), "authenticated": None, "checks": checks}


def _test_fred(ticker: str, config: Mapping[str, Any]) -> dict[str, Any]:
    from tradingagents.dataflows import interface

    fn = _unwrap(interface.VENDOR_METHODS["get_macro_indicators"]["fred"])
    try:
        out = str(fn("DGS10", _now().date().isoformat(), 30))
    except Exception as exc:
        msg = clean_error(exc)
        auth = False if re.search(r"api[_ ]key|unauthor|forbidden|bad request", msg, re.I) else None
        return {"ok": False, "authenticated": auth, "checks": [_check("Serie DGS10", False, msg)]}
    latest = re.search(r"\*\*Latest:\*\*[^(]*\((\d{4}-\d{2}-\d{2})\)", out)
    ok = classify(out) == "ok" and latest is not None
    return {"ok": ok, "authenticated": True if ok else None,
            "checks": [_check("Serie DGS10 (rendimento Treasury 10 anni)", ok,
                              out.strip().splitlines()[0][:140],
                              as_of=latest.group(1) if latest else "")]}


def _test_polymarket(ticker: str, config: Mapping[str, Any]) -> dict[str, Any]:
    from tradingagents.dataflows import interface

    fn = _unwrap(interface.VENDOR_METHODS["get_prediction_markets"]["polymarket"])
    out = str(fn("Federal Reserve", 3))
    status = classify(out)
    detail = out.strip().splitlines()[0][:260] if out.strip() else "risposta vuota"
    return {"ok": status == "ok", "authenticated": None, "checks": [_check("Ricerca mercati", status == "ok", detail)]}


def _test_stocktwits(ticker: str, config: Mapping[str, Any]) -> dict[str, Any]:
    from tradingagents.dataflows import stocktwits

    with captured_logs("tradingagents.dataflows.stocktwits") as logs:
        out = stocktwits.fetch_stocktwits_messages(ticker, limit=5)
    status = classify(out)
    return {"ok": status == "ok", "authenticated": None,
            "checks": [_check("Messaggi recenti", status == "ok",
                              _why(str(out).splitlines()[0][:160], logs if status != "ok" else []))]}


def _test_reddit(ticker: str, config: Mapping[str, Any]) -> dict[str, Any]:
    from tradingagents.dataflows import reddit

    with captured_logs("tradingagents.dataflows.reddit") as logs:
        out = reddit.fetch_reddit_posts(ticker, subreddits=("stocks",), limit_per_sub=3)
    status = classify(out)
    return {"ok": status == "ok", "authenticated": None,
            "checks": [_check("Post recenti (r/stocks)", status == "ok",
                              _why(str(out).splitlines()[0][:160], logs if status != "ok" else []))]}


# LLM providers whose key can be verified without spending tokens: list the models.
LLM_TESTS: dict[str, tuple[str, Callable[[str], dict[str, str]]]] = {
    "anthropic": ("https://api.anthropic.com/v1/models?limit=1",
                  lambda key: {"x-api-key": key, "anthropic-version": "2023-06-01"}),
    "openai": ("https://api.openai.com/v1/models", lambda key: {"Authorization": f"Bearer {key}"}),
    "google": ("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1",
               lambda key: {"x-goog-api-key": key}),
}


def _http_error_message(exc: urllib.error.HTTPError) -> str:
    """The provider's own error text for an HTTP failure (never a key), short."""
    try:
        body = json.loads(exc.read() or b"{}")
        text = (body.get("error") or {}).get("message") or ""
    except (ValueError, OSError, AttributeError):
        text = ""
    return clean_error(f"HTTP {exc.code}" + (f": {text}" if text else ""))


def _test_llm(provider: str, env: Mapping[str, str]) -> dict[str, Any]:
    """Authenticate with a free request, then (Anthropic) prove the account can be billed.

    Listing models costs nothing but cannot see an empty balance, which is exactly what stops
    a research. The second check asks the cheapest model for one token (a fraction of a cent).
    """
    url, headers = LLM_TESTS[provider]
    key = str(env.get(_llm_key_env(provider) or "", "")).strip()
    base = {**headers(key), "Accept": "application/json"}
    checks: list[dict[str, Any]] = []
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=base), timeout=15) as resp:
            body = json.loads(resp.read() or b"{}")
            count = len(body.get("data") or body.get("models") or [])
        checks.append(_check("Autenticazione (elenco modelli, gratuito)", True,
                             f"risposta HTTP {resp.status}, {count} modelli nella pagina"))
    except urllib.error.HTTPError as exc:
        auth = False if exc.code in (401, 403) else None
        return {"ok": False, "authenticated": auth,
                "checks": [_check("Autenticazione", False, _http_error_message(exc))]}
    except (OSError, ValueError) as exc:
        return {"ok": False, "authenticated": None, "checks": [_check("Autenticazione", False, clean_error(exc))]}
    if provider == "anthropic":
        from tradingagents.dashboard.service import PROFILES

        model = PROFILES["rapida"]["quick_think_llm"]
        payload = json.dumps({"model": model, "max_tokens": 1,
                              "messages": [{"role": "user", "content": "ok"}]}).encode()
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=payload, method="POST",
                                     headers={**base, "content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                resp.read()
            checks.append(_check(f"Richiesta reale a {model} (1 token, costo trascurabile)", True,
                                 f"risposta HTTP {resp.status}: credito e modello utilizzabili"))
        except urllib.error.HTTPError as exc:
            checks.append(_check(f"Richiesta reale a {model} (1 token)", False, _http_error_message(exc)))
        except (OSError, ValueError) as exc:
            checks.append(_check(f"Richiesta reale a {model} (1 token)", False, clean_error(exc)))
    return {"ok": all(c["ok"] for c in checks), "authenticated": True, "checks": checks}


def run_provider_test(key: str, config: Mapping[str, Any], health: ProviderHealth, *,
                      ticker: str = "AAPL", env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Send real requests to one provider and store the outcome. Never raises."""
    env = os.environ if env is None else env
    rows = {r["key"]: r for r in registry(config, env)}
    row = rows.get(key)
    started = time.monotonic()
    at = _iso()
    if row is None or not row["implemented"]:
        return {"key": key, "ok": False, "skipped": True, "at": at, "checks": [],
                "summary": "Nessuna integrazione nel motore: niente da testare."}
    if row["needs_key"] and not row["configured"]:
        result = {"ok": False, "authenticated": False, "skipped": True, "checks": [],
                  "summary": f"Chiave mancante: imposta {row['key_env']} nel file .env."}
    else:
        tests: dict[str, Callable[[str, Mapping[str, Any]], dict[str, Any]]] = {
            "yfinance": _test_yfinance, "fred": _test_fred,
            "polymarket": _test_polymarket, "stocktwits": _test_stocktwits, "reddit": _test_reddit,
        }
        try:
            if key.startswith("llm"):
                provider = key.split(":", 1)[1] if ":" in key else ""
                if provider not in LLM_TESTS:
                    result = {"ok": False, "authenticated": None, "skipped": True, "checks": [],
                              "summary": f"Verifica automatica non prevista per {provider or 'questo fornitore'}."}
                else:
                    result = _test_llm(provider, env)
            else:
                result = tests[key](ticker, config)
        except Exception as exc:
            logger.exception("provider test %s crashed", key)
            result = {"ok": False, "authenticated": None, "checks": [_check("Test", False, clean_error(exc))]}
        failed = [c for c in result["checks"] if not c["ok"]]
        result.setdefault("summary", "Tutte le verifiche superate." if not failed else
                          f"{len(failed)} verifiche su {len(result['checks'])} non superate.")
    result.update(key=key, at=at, duration_s=round(time.monotonic() - started, 1), ticker=ticker)
    if not result.get("skipped"):
        health.record(key, ok=bool(result["ok"]), tool="test",
                      error="; ".join(c["detail"] for c in result["checks"] if not c["ok"])[:300])
    health.set_test(key, result)
    return result
