"""Backtest harness for the TradingAgents graph.

Two halves, kept separate so the expensive part (LLM runs) is resumable and
the cheap part (scoring against prices) can be re-run freely:

* :func:`run_grid` walks the decision dates in chronological order, so the
  memory log's reflections only ever see the past, and for each ticker calls
  ``TradingAgentsGraph.propagate``. Every decision is appended to
  ``decisions.csv`` the moment it lands; pairs already decided are skipped, so
  an interrupted run continues where it stopped.
* :func:`simulate` turns those decisions into a daily target weight per ticker,
  executed at the close of the first trading day after the decision, charges
  broker fees on every order, and compares the portfolio in dollars with
  buy-and-hold on the same tickers. The LLM spend recorded by ``run_grid`` is
  subtracted as well, so the bottom line is what an account would actually
  have made.

The framework has no notion of a portfolio or of sizing: each ticker is
analysed in isolation. The portfolio rule here is the simplest a small
account can follow: split the capital equally once, and never rebalance.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pandas as pd
from langchain_core.callbacks import BaseCallbackHandler

from tradingagents.quant.costs import TradingCosts as TradingCosts

logger = logging.getLogger(__name__)

DECISIONS_FILE = "decisions.csv"
DECISION_COLUMNS = [
    "ticker", "date", "asset_type", "rating", "status", "error",
    "llm_calls", "tokens_in", "tokens_out", "cost_usd", "seconds", "models",
]

DEFAULT_CAPITAL_USD = 1400.0

# Rating -> target weight of the sleeve (the fraction of its allocation held in
# the instrument, the rest sits in cash). ``None`` keeps the current weight:
# Hold means "do nothing", never "go flat". This is the rule position-aware
# runs are told about (see :func:`position_context`) and scored under.
RATING_TO_WEIGHT: dict[str, float | None] = {
    "Buy": 1.0, "Overweight": 0.75, "Hold": None, "Underweight": 0.25, "Sell": 0.0,
}

# Legacy all-or-nothing rule: Overweight enters fully, Underweight exits fully.
# Runs without a ``run.json`` (made before position-aware runs existed) are
# scored under it so their published numbers stay reproducible.
RATING_TO_POSITION: dict[str, int | None] = {
    "Buy": 1, "Overweight": 1, "Hold": None, "Underweight": 0, "Sell": 0,
}

RUN_FILE = "run.json"

# Anthropic list prices, USD per million tokens (input, output), as of 2026-10.
# The longest matching prefix wins, so ``claude-sonnet-5-5`` is priced before
# ``claude-sonnet-5``. Models missing here leave ``cost_usd`` blank rather
# than guessing.
PRICES_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-opus-4-7": (5.00, 25.00),
    "claude-opus-4-6": (5.00, 25.00),
    "claude-fable-5-1": (10.00, 50.00),
    "claude-fable-5": (10.00, 50.00),
}

_CRYPTO_SUFFIXES_FALLBACK = ("-USD", "-USDT", "-USDC", "-BTC", "-ETH")
PORTFOLIO_TAGS = ("stock", "etf", "crypto")


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def _portfolio_lines(path: str | os.PathLike) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        parts = raw.split("#", 1)[0].split()
        if not parts:
            continue
        ticker = parts[0].upper()
        tag = parts[1].lower() if len(parts) > 1 else ""
        if tag and tag not in PORTFOLIO_TAGS:
            raise ValueError(
                f"unknown tag {tag!r} for {ticker} in {path}; use one of {PORTFOLIO_TAGS}"
            )
        rows.append((ticker, tag))
    if not rows:
        raise ValueError(f"no tickers found in {path}")
    return rows


def load_portfolio(path: str | os.PathLike) -> list[str]:
    """Read one ticker per line; ``#`` starts a comment, blank lines are skipped.

    An optional second word tags the instrument (``stock``, ``etf`` or
    ``crypto``) so the scorer can apply the right fee schedule; see
    :func:`load_portfolio_tags`.
    """
    return [ticker for ticker, _ in _portfolio_lines(path)]


def load_portfolio_tags(path: str | os.PathLike) -> dict[str, str]:
    """Ticker -> tag (``""`` when the line carries none)."""
    return dict(_portfolio_lines(path))


def decision_dates(start: str, end: str, every: str = "10B") -> list[str]:
    """Business days from ``start`` to ``end`` stepping by a pandas offset.

    ``every`` is a business-day step such as ``5B`` (weekly), ``10B`` (every
    two weeks) or ``21B`` (roughly monthly).
    """
    dates = pd.bdate_range(start, end, freq=every)
    if dates.empty:
        raise ValueError(f"no business days between {start} and {end} with step {every}")
    return [d.strftime("%Y-%m-%d") for d in dates]


def asset_type_for(ticker: str) -> str:
    """``"crypto"`` for coin pairs, ``"stock"`` otherwise (mirrors the CLI)."""
    try:
        from cli.utils import CRYPTO_SUFFIXES
    except Exception:  # pragma: no cover - CLI extras unavailable
        CRYPTO_SUFFIXES = _CRYPTO_SUFFIXES_FALLBACK
    try:
        from tradingagents.dataflows.symbol_utils import normalize_symbol

        canonical = normalize_symbol(ticker)
    except Exception:  # pragma: no cover - keep the harness usable without data extras
        canonical = ticker.upper()
    return "crypto" if canonical.upper().endswith(CRYPTO_SUFFIXES) else "stock"


# ---------------------------------------------------------------------------
# Usage / cost tracking
# ---------------------------------------------------------------------------


class UsageByModel(BaseCallbackHandler):
    """Accumulate LLM calls and token usage per model id across a run."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self.calls = 0
        self.tokens: dict[str, list[int]] = {}  # model -> [input, output]

    def on_chat_model_start(self, serialized: dict, messages: list, **kwargs: Any) -> None:
        with self._lock:
            self.calls += 1

    def on_llm_start(self, serialized: dict, prompts: list[str], **kwargs: Any) -> None:
        with self._lock:
            self.calls += 1

    def on_llm_end(self, response: Any, **kwargs: Any) -> None:
        try:
            message = response.generations[0][0].message
        except (IndexError, AttributeError, TypeError):
            return
        usage = getattr(message, "usage_metadata", None) or {}
        if not usage:
            return
        meta = getattr(message, "response_metadata", None) or {}
        model = meta.get("model") or meta.get("model_name") or "unknown"
        with self._lock:
            bucket = self.tokens.setdefault(model, [0, 0])
            bucket[0] += usage.get("input_tokens", 0) or 0
            bucket[1] += usage.get("output_tokens", 0) or 0

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "calls": self.calls,
                "tokens": {m: (v[0], v[1]) for m, v in self.tokens.items()},
            }


def usage_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """What was consumed between two :meth:`UsageByModel.snapshot` calls."""
    tokens: dict[str, tuple[int, int]] = {}
    for model, (tokens_in, tokens_out) in after["tokens"].items():
        prev_in, prev_out = before["tokens"].get(model, (0, 0))
        delta = (tokens_in - prev_in, tokens_out - prev_out)
        if delta != (0, 0):
            tokens[model] = delta
    return {"calls": after["calls"] - before["calls"], "tokens": tokens}


def _price_for(model: str) -> tuple[float, float] | None:
    for prefix in sorted(PRICES_USD_PER_MTOK, key=len, reverse=True):
        if model.startswith(prefix):
            return PRICES_USD_PER_MTOK[prefix]
    return None


def estimate_cost_usd(tokens: dict[str, tuple[int, int]]) -> float | None:
    """Price a per-model token dict; ``None`` when any model is not in the table."""
    total = 0.0
    for model, (tokens_in, tokens_out) in tokens.items():
        price = _price_for(model)
        if price is None:
            return None
        total += tokens_in * price[0] / 1e6 + tokens_out * price[1] / 1e6
    return round(total, 4)


# ---------------------------------------------------------------------------
# Running the grid
# ---------------------------------------------------------------------------


# Graph keys without company fundamentals: coins, and funds (ETF, mutual fund, index),
# which the dashboard passes as "fund" in the lean profile only.
NO_FUNDAMENTALS = ("crypto", "fund")


def default_graph_factory(asset_type: str, config: dict, callbacks: list) -> Any:
    """Build a ``TradingAgentsGraph`` for one asset type (crypto and funds skip fundamentals)."""
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    analysts = ["market", "social", "news", "fundamentals"]
    if asset_type in NO_FUNDAMENTALS:
        analysts.remove("fundamentals")
    return TradingAgentsGraph(
        selected_analysts=analysts, debug=False, config=config, callbacks=callbacks,
    )


def read_decisions(out_dir: str | os.PathLike) -> pd.DataFrame:
    """All rows of ``decisions.csv`` (empty frame when the file does not exist yet)."""
    path = Path(out_dir) / DECISIONS_FILE
    if not path.exists() or path.stat().st_size == 0:
        # A grid that is still on its first analysis has created the file but
        # not flushed the header yet.
        return pd.DataFrame(columns=DECISION_COLUMNS)
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def api_cost_usd(decisions: pd.DataFrame) -> float:
    """Total estimated LLM spend recorded in ``decisions.csv`` (failed runs included)."""
    if decisions.empty or "cost_usd" not in decisions.columns:
        return 0.0
    return float(pd.to_numeric(decisions["cost_usd"], errors="coerce").fillna(0).sum())


def read_run_meta(out_dir: str | os.PathLike) -> dict[str, Any]:
    """Settings recorded by a position-aware :func:`run_grid` (empty for legacy runs)."""
    path = Path(out_dir) / RUN_FILE
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def write_run_meta(out_dir: str | os.PathLike, **meta: Any) -> None:
    """Record the run settings so :func:`evaluate` scores under the same rule.

    A resume must keep the start weight it was launched with, otherwise the
    weights replayed from ``decisions.csv`` would not match what the earlier
    runs were told.
    """
    path = Path(out_dir) / RUN_FILE
    previous = read_run_meta(out_dir)
    if previous and previous.get("initial_position") != meta.get("initial_position"):
        raise ValueError(
            f"{path} was started with initial_position={previous.get('initial_position')}, "
            f"not {meta.get('initial_position')}; keep the same value to resume"
        )
    path.write_text(json.dumps({**previous, **meta}, indent=2), encoding="utf-8")


def replay_positions(
    decisions: pd.DataFrame,
    tickers: Sequence[str],
    initial: float,
    weights: Mapping[str, float | None] = RATING_TO_WEIGHT,
) -> dict[str, float]:
    """Weight each ticker holds after the successful decisions so far, in date order."""
    positions = {t: float(initial) for t in tickers}
    if decisions.empty:
        return positions
    ok = decisions[decisions["status"] == "ok"].sort_values("date", kind="stable")
    for row in ok.itertuples():
        target = weights.get(row.rating)
        if target is not None:
            positions[row.ticker] = float(target)
    return positions


def position_context(
    ticker: str,
    weight: float,
    weights: Mapping[str, float | None] = RATING_TO_WEIGHT,
    review: str = "about two weeks",
) -> str:
    """Prompt text telling the agents what they hold and how ratings execute.

    The framework analyses each ticker in isolation and has no notion of the
    book, so without this the Portfolio Manager invents a position ("trim to
    half weight") that the simulator cannot see. Injected into the Research
    Manager, Trader and Portfolio Manager prompts.
    """

    def pct(w: float) -> str:
        return f"{w * 100:.0f}%"

    held = (
        f"no position in {ticker} (this sleeve is all cash)" if weight <= 0
        else f"{pct(weight)} of this sleeve's allocation in {ticker}"
        + (" (the rest is cash)" if weight < 1 else " (fully invested)")
    )
    rules = ", ".join(
        f"{rating} = keep the current {pct(weight)}" if target is None
        else f"{rating} = {pct(target)}"
        for rating, target in weights.items()
    )
    return (
        f"Managed-portfolio position: you currently hold {held}. Your rating is executed "
        f"as a target weight at the next close and held until the next review in {review}: "
        f"{rules}. Pick the rating whose target weight you actually want held; Hold is a "
        "real choice, not a default, and a sleeve left in cash earns nothing."
    )


def start_label(initial: float) -> str:
    """File/label suffix for a starting weight: ``cash``, ``invested`` or ``w50``."""
    if initial == 0:
        return "cash"
    if initial == 1:
        return "invested"
    return f"w{round(float(initial) * 100)}"


def run_grid(
    tickers: Sequence[str],
    dates: Sequence[str],
    out_dir: str | os.PathLike,
    config: dict,
    *,
    graph_factory: Callable[[str, dict, list], Any] = default_graph_factory,
    max_consecutive_errors: int = 3,
    max_cost_usd: float | None = None,
    log: Callable[[str], None] = logger.info,
    initial_position: float | None = None,
    weights: Mapping[str, float | None] = RATING_TO_WEIGHT,
) -> pd.DataFrame:
    """Analyse every ticker on every date, appending to ``out_dir/decisions.csv``.

    Dates are the outer loop so the memory log, which feeds past decisions and
    realised returns into later runs, only ever sees earlier dates. The run
    keeps its own memory log, result logs and checkpoints under ``out_dir`` so
    it never mixes with live analyses. A failed pair is recorded with
    ``status=error`` and retried on the next invocation; after
    ``max_consecutive_errors`` failures in a row the run aborts, since that
    usually means a bad key or a dead endpoint rather than a flaky ticker.
    ``max_cost_usd`` caps the estimated API spend of the whole output
    directory (earlier invocations included): the run stops after the row
    that reaches it, so the overshoot is at most one analysis.

    ``initial_position`` makes the run position-aware: every sleeve starts at
    that weight, each analysis is told the weight it currently holds and how
    ratings execute (:func:`position_context`), and the weight is updated after
    every decision through ``weights``. The settings land in ``run.json`` so
    :func:`evaluate` scores the run under the very rule the agents were told.
    ``None`` keeps the legacy behaviour: the agents learn nothing about the
    book and the run is scored all-or-nothing from both starts.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    config = dict(config)
    config["results_dir"] = str(out / "logs")
    config["memory_log_path"] = str(out / "memory.md")
    config["checkpoint_enabled"] = True

    existing = read_decisions(out)
    done = {
        (row.ticker, row.date) for row in existing.itertuples() if row.status == "ok"
    }
    positions: dict[str, float] = {}
    if initial_position is not None:
        write_run_meta(
            out,
            initial_position=float(initial_position),
            weights=dict(weights),
            memory_holding_days=config.get("memory_holding_days"),
            llm_provider=config.get("llm_provider"),
            quick_think_llm=config.get("quick_think_llm"),
            deep_think_llm=config.get("deep_think_llm"),
            anthropic_effort=config.get("anthropic_effort"),
        )
        positions = replay_positions(existing, tickers, initial_position, weights)
    path = out / DECISIONS_FILE
    new_file = not path.exists()
    usage = UsageByModel()
    graphs: dict[str, Any] = {}
    consecutive_errors = 0
    spent = api_cost_usd(existing)
    rows: list[dict[str, Any]] = []

    with path.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=DECISION_COLUMNS)
        if new_file:
            writer.writeheader()
            fh.flush()
        for trade_date in dates:
            for ticker in tickers:
                if (ticker, trade_date) in done:
                    continue
                asset_type = asset_type_for(ticker)
                graph = graphs.get(asset_type)
                if graph is None:
                    graph = graphs[asset_type] = graph_factory(asset_type, config, [usage])

                before = usage.snapshot()
                started = time.monotonic()
                row: dict[str, Any] = {
                    "ticker": ticker, "date": trade_date, "asset_type": asset_type,
                    "rating": "", "status": "ok", "error": "",
                }
                kwargs: dict[str, Any] = {}
                if initial_position is not None:
                    kwargs["position_context"] = position_context(
                        ticker, positions[ticker], weights
                    )
                try:
                    _, rating = graph.propagate(
                        ticker, trade_date, asset_type=asset_type, **kwargs
                    )
                    row["rating"] = rating
                    consecutive_errors = 0
                    if initial_position is not None and weights.get(rating) is not None:
                        positions[ticker] = float(weights[rating])
                except Exception as exc:  # one bad ticker must not kill the grid
                    row["status"] = "error"
                    row["error"] = " ".join(f"{type(exc).__name__}: {exc}".split())[:500]
                    consecutive_errors += 1

                delta = usage_delta(before, usage.snapshot())
                cost = estimate_cost_usd(delta["tokens"])
                row.update(
                    llm_calls=delta["calls"],
                    tokens_in=sum(v[0] for v in delta["tokens"].values()),
                    tokens_out=sum(v[1] for v in delta["tokens"].values()),
                    cost_usd="" if cost is None else f"{cost:.4f}",
                    seconds=round(time.monotonic() - started, 1),
                    models=";".join(sorted(delta["tokens"])),
                )
                writer.writerow(row)
                fh.flush()
                rows.append(row)
                cost_note = f", ${row['cost_usd']}" if row["cost_usd"] else ""
                error_note = f" {row['error']}" if row["error"] else ""
                log(
                    f"{ticker} {trade_date}: {row['rating'] or row['status']}"
                    f" ({row['seconds']}s, {row['tokens_in']} in / {row['tokens_out']} out"
                    f"{cost_note}){error_note}"
                )
                if consecutive_errors >= max_consecutive_errors:
                    raise RuntimeError(
                        f"{consecutive_errors} consecutive failures, last: {row['error']}. "
                        "Fix the cause and re-run: finished pairs are skipped."
                    )
                spent += cost or 0.0
                if max_cost_usd is not None and spent >= max_cost_usd:
                    raise RuntimeError(
                        f"API budget of ${max_cost_usd:.2f} reached (${spent:.2f} spent "
                        f"on {out / DECISIONS_FILE}). Raise --max-cost-usd to continue."
                    )

    new_rows = pd.DataFrame(rows, columns=DECISION_COLUMNS).astype(str)
    return pd.concat([existing, new_rows], ignore_index=True)


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


@dataclass
class SimulationResult:
    initial_position: float
    per_ticker: pd.DataFrame
    portfolio: dict[str, float]
    daily: pd.DataFrame


def max_drawdown(equity: pd.Series) -> float:
    """Worst peak-to-trough fall of an equity curve, as a negative fraction."""
    if equity.empty:
        return 0.0
    return float((equity / equity.cummax() - 1.0).min())


def position_series(
    index: pd.DatetimeIndex,
    decisions: pd.DataFrame,
    initial: float,
    weights: Mapping[str, float | None] = RATING_TO_WEIGHT,
) -> pd.Series:
    """Target weight held at each close of ``index``.

    A decision dated ``d`` takes effect at the close of the first trading day
    strictly after ``d`` (next-close execution): the agents decide on ``d``'s
    data after the close, and the order fills on the following session.
    ``weights`` maps a rating to its target (``None`` keeps the current one).
    """
    pending = sorted(
        (pd.Timestamp(d), weights.get(r))
        for d, r in zip(decisions["date"], decisions["rating"], strict=True)
    )
    state = float(initial)
    j = 0
    states: list[float] = []
    for t in index:
        while j < len(pending) and pending[j][0] < t:
            if pending[j][1] is not None:
                state = float(pending[j][1])
            j += 1
        states.append(state)
    return pd.Series(states, index=index, dtype=float)


def sleeve_equity(
    start_value: float,
    returns: pd.Series,
    position: pd.Series,
    fixed_fee: float,
    pct_fee: float,
) -> tuple[pd.Series, float, int]:
    """Dollar value of one ticker's sleeve, charging a fee on every order.

    The sleeve starts in cash. ``position`` is the target weight (0 to 1) at
    each close; the return on day ``t`` is earned by the shares held at the
    close of ``t-1``. When the target changes at the close of ``t`` the sleeve
    trades to it and pays ``fixed_fee + pct_fee * traded notional``; between
    decisions the holding drifts with the price and is never rebalanced.
    Returns the value series, the total fees paid and the number of orders
    (an initial purchase counts).
    """
    cash = float(start_value)
    held = 0.0
    prev = 0.0
    values: list[float] = []
    fees = 0.0
    orders = 0
    for t in returns.index:
        r = returns[t]
        held *= 1 + (0.0 if pd.isna(r) else r)
        target = float(position[t])
        if target != prev:
            value = cash + held
            fee = fixed_fee + pct_fee * abs(target * value - held)
            value -= fee
            held = target * value
            cash = value - held
            fees += fee
            orders += 1
            prev = target
        values.append(cash + held)
    return pd.Series(values, index=returns.index), fees, orders


def simulate(
    prices: pd.DataFrame,
    decisions: pd.DataFrame,
    initial_position: float = 0,
    *,
    capital: float = DEFAULT_CAPITAL_USD,
    costs: TradingCosts | None = None,
    etfs: Sequence[str] = (),
    api_cost: float = 0.0,
    weights: Mapping[str, float | None] = RATING_TO_WEIGHT,
) -> SimulationResult:
    """Score decisions against adjusted closes (one column per ticker), in dollars.

    ``capital`` is converted once (paying the FX fee) and split equally across
    the tickers that have prices; sleeves are never rebalanced.
    ``initial_position`` is the weight every sleeve starts at: 0 (all cash),
    1 (all invested at the first close) or anything between, bought at the
    first close. ``weights`` is the rating-to-target rule
    (:data:`RATING_TO_WEIGHT`, or :data:`RATING_TO_POSITION` for the legacy
    all-or-nothing scoring). Buy-and-hold buys every sleeve at the first close
    and never trades again. ``etfs`` names the tickers that pay the ETF
    schedule; coin pairs are detected automatically; everything else is a
    stock. ``api_cost`` (the LLM spend of the backtest) is subtracted from the
    strategy's final value for the net figures.
    """
    costs = costs or TradingCosts()
    etf_set = {t.upper() for t in etfs}
    if "status" in decisions.columns:
        decisions = decisions[decisions["status"] == "ok"]
    if decisions.empty:
        raise ValueError("no successful decisions to simulate")

    prices = prices.sort_index()
    first = pd.Timestamp(decisions["date"].min())
    window = prices.loc[prices.index >= first]
    if len(window) < 2:
        raise ValueError(f"fewer than two price rows on or after {first.date()}")

    priced: dict[str, pd.Series] = {}
    for ticker in decisions["ticker"].unique():
        if ticker not in window.columns:
            logger.warning("no prices for %s; skipped", ticker)
            continue
        px = window[ticker].dropna()
        if len(px) < 2:
            logger.warning("fewer than two prices for %s; skipped", ticker)
            continue
        priced[ticker] = px
    if not priced:
        raise ValueError("none of the decided tickers has price data")

    deposit_fee = capital * costs.fx_fee_pct
    sleeve_start = (capital - deposit_fee) / len(priced)

    strategy: dict[str, pd.Series] = {}
    benchmark: dict[str, pd.Series] = {}
    rows: dict[str, dict[str, Any]] = {}
    for ticker, px in priced.items():
        kind = "crypto" if asset_type_for(ticker) == "crypto" else (
            "etf" if ticker in etf_set else "stock"
        )
        fixed_fee, pct_fee = costs.per_side(kind)
        returns = px.pct_change()
        position = position_series(
            px.index, decisions[decisions["ticker"] == ticker], initial_position, weights
        )
        strat_value, strat_fees, orders = sleeve_equity(
            sleeve_start, returns, position, fixed_fee, pct_fee
        )
        hold_value, hold_fees, _ = sleeve_equity(
            sleeve_start, returns, pd.Series(1.0, index=px.index), fixed_fee, pct_fee
        )
        strategy[ticker] = strat_value
        benchmark[ticker] = hold_value
        rows[ticker] = {
            "kind": kind,
            "strategy_return": float(strat_value.iloc[-1] / sleeve_start - 1),
            "buy_hold_return": float(hold_value.iloc[-1] / sleeve_start - 1),
            "strategy_max_dd": max_drawdown(strat_value),
            "buy_hold_max_dd": max_drawdown(hold_value),
            "trades": orders,
            "fees_usd": round(strat_fees, 2),
            "buy_hold_fees_usd": round(hold_fees, 2),
            "time_invested": float(position.mean()),
        }

    # Sleeves trade on their own calendars (crypto has weekends); carry the
    # last known value forward so the portfolio total is defined every day.
    strat_df = pd.concat(strategy, axis=1).sort_index().ffill()
    hold_df = pd.concat(benchmark, axis=1).sort_index().ffill()
    daily = pd.DataFrame({
        "strategy_value": strat_df.sum(axis=1),
        "buy_hold_value": hold_df.sum(axis=1),
    })
    strategy_value = float(daily["strategy_value"].iloc[-1])
    hold_value_total = float(daily["buy_hold_value"].iloc[-1])
    net_value = strategy_value - api_cost
    portfolio = {
        "capital": capital,
        "deposit_fee": round(deposit_fee, 2),
        "strategy_value": round(strategy_value, 2),
        "strategy_return": strategy_value / capital - 1,
        "strategy_max_dd": max_drawdown(daily["strategy_value"]),
        "strategy_fees": round(sum(r["fees_usd"] for r in rows.values()), 2),
        "strategy_trades": sum(r["trades"] for r in rows.values()),
        "buy_hold_value": round(hold_value_total, 2),
        "buy_hold_return": hold_value_total / capital - 1,
        "buy_hold_max_dd": max_drawdown(daily["buy_hold_value"]),
        "buy_hold_fees": round(sum(r["buy_hold_fees_usd"] for r in rows.values()), 2),
        "api_cost": round(api_cost, 2),
        "net_value": round(net_value, 2),
        "net_return": net_value / capital - 1,
        "exit_costs": round(costs.withdrawal_fee + strategy_value * costs.fx_fee_pct, 2),
    }
    per_ticker = pd.DataFrame.from_dict(rows, orient="index")
    per_ticker.index.name = "ticker"
    return SimulationResult(initial_position, per_ticker, portfolio, daily)


def load_prices(tickers: Sequence[str], start: str, end: str) -> pd.DataFrame:
    """Adjusted closes from Yahoo Finance, one column per ticker."""
    import yfinance as yf

    data = yf.download(
        list(tickers), start=start, end=end, auto_adjust=True, progress=False,
        group_by="column",
    )
    close = data["Close"]
    if isinstance(close, pd.Series):
        close = close.to_frame(name=tickers[0])
    close.index = pd.to_datetime(close.index)
    if close.index.tz is not None:
        close.index = close.index.tz_localize(None)
    return close


def evaluate(
    out_dir: str | os.PathLike,
    *,
    prices_loader: Callable[[Sequence[str], str, str], pd.DataFrame] = load_prices,
    end: str | None = None,
    capital: float = DEFAULT_CAPITAL_USD,
    costs: TradingCosts | None = None,
    etfs: Sequence[str] = (),
    initial_positions: Sequence[float] | None = None,
    weights: Mapping[str, float | None] | None = None,
) -> dict[float, SimulationResult]:
    """Score ``out_dir/decisions.csv`` against prices, fees and the API spend.

    A position-aware run (``run.json`` present) is scored once, from the start
    weight the agents were told and under the weights they were told. A
    legacy run is scored from an all-cash and an all-invested start under the
    all-or-nothing rule. Both can be overridden explicitly. The LLM spend
    recorded in ``decisions.csv`` is charged against the strategy. Writes
    ``summary.csv`` (per-ticker and portfolio rows per start) and one
    ``daily_<start>.csv`` value curve per start.
    """
    out = Path(out_dir)
    decisions = read_decisions(out)
    ok = decisions[decisions["status"] == "ok"].drop_duplicates(
        subset=["ticker", "date"], keep="last"
    )
    if ok.empty:
        raise ValueError(f"no successful decisions in {out / DECISIONS_FILE}")

    meta = read_run_meta(out)
    aware = "initial_position" in meta
    if initial_positions is None:
        initial_positions = (float(meta["initial_position"]),) if aware else (0, 1)
    if weights is None:
        weights = meta.get("weights") or (RATING_TO_WEIGHT if aware else RATING_TO_POSITION)

    tickers = sorted(ok["ticker"].unique())
    start = (pd.Timestamp(ok["date"].min()) - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
    end = end or (pd.Timestamp.today() + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    prices = prices_loader(tickers, start, end)
    spend = api_cost_usd(decisions)

    results = {
        initial: simulate(
            prices, ok, initial, capital=capital, costs=costs, etfs=etfs,
            api_cost=spend, weights=weights,
        )
        for initial in initial_positions
    }

    summary_rows = []
    for initial, result in results.items():
        label = start_label(initial)
        for ticker, row in result.per_ticker.iterrows():
            summary_rows.append({"start": label, "ticker": ticker, **row.to_dict()})
        summary_rows.append({"start": label, "ticker": "PORTFOLIO", **result.portfolio})
        result.daily.to_csv(out / f"daily_{label}.csv", index_label="date")
    pd.DataFrame(summary_rows).to_csv(out / "summary.csv", index=False)
    return results


def format_report(
    decisions: pd.DataFrame,
    results: dict[float, SimulationResult],
    costs: TradingCosts | None = None,
) -> str:
    """Plain-text summary of a backtest for the terminal."""
    costs = costs or TradingCosts()
    ok = decisions[decisions["status"] == "ok"]
    errors = decisions[decisions["status"] == "error"]
    lines = [f"Decisions: {len(ok)} ok, {len(errors)} failed"]
    if not ok.empty:
        counts = ok["rating"].value_counts()
        lines.append("Ratings: " + ", ".join(f"{r} {n}" for r, n in counts.items()))
        tokens_in = pd.to_numeric(ok["tokens_in"], errors="coerce").sum()
        tokens_out = pd.to_numeric(ok["tokens_out"], errors="coerce").sum()
        lines.append(
            f"Tokens: {int(tokens_in):,} in / {int(tokens_out):,} out, "
            f"estimated API cost ${api_cost_usd(decisions):.2f}"
        )
    lines.append(
        f"Broker costs: stock ${costs.stock_commission:.2f}/side, "
        f"ETF ${costs.etf_commission:.2f}/side, crypto {costs.crypto_fee_pct:.2%}/side, "
        f"spread {costs.spread_pct:.3%}/side, FX {costs.fx_fee_pct:.2%}, "
        f"withdrawal ${costs.withdrawal_fee:.2f}"
    )

    def pct(x: float) -> str:
        return f"{x * 100:+.1f}%"

    def usd(x: float) -> str:
        return f"${x:,.2f}"

    for initial, result in results.items():
        label = {0: "all cash", 1: "all invested"}.get(initial, f"{initial:.0%} invested")
        p = result.portfolio
        first, last = result.daily.index[0].date(), result.daily.index[-1].date()
        lines.append("")
        lines.append(
            f"Start {label}, {first} to {last}, capital {usd(p['capital'])} "
            f"(FX fee on deposit {usd(p['deposit_fee'])}), next-close execution:"
        )
        lines.append(
            f"  strategy      {usd(p['strategy_value'])} ({pct(p['strategy_return'])}), "
            f"broker fees {usd(p['strategy_fees'])} over {p['strategy_trades']} orders, "
            f"max drawdown {pct(p['strategy_max_dd'])}"
        )
        lines.append(
            f"  buy-and-hold  {usd(p['buy_hold_value'])} ({pct(p['buy_hold_return'])}), "
            f"broker fees {usd(p['buy_hold_fees'])}, max drawdown {pct(p['buy_hold_max_dd'])}"
        )
        lines.append(
            f"  strategy net of API cost {usd(p['api_cost'])}: "
            f"{usd(p['net_value'])} ({pct(p['net_return'])})"
        )
        lines.append(
            f"  cashing out would cost another {usd(p['exit_costs'])} "
            "(withdrawal + FX back)"
        )
        table = result.per_ticker.copy()
        for col in ("strategy_return", "buy_hold_return", "strategy_max_dd", "buy_hold_max_dd"):
            table[col] = table[col].map(pct)
        table["time_invested"] = table["time_invested"].map(lambda x: f"{x * 100:.0f}%")
        lines.append(table.to_string())
    return "\n".join(lines)


def costs_from_overrides(**overrides: float | None) -> TradingCosts:
    """``TradingCosts`` with the given fields replaced (``None`` keeps the default)."""
    return replace(TradingCosts(), **{k: v for k, v in overrides.items() if v is not None})
