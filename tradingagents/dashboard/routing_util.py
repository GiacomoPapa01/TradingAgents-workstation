"""Helpers shared by the page route modules: inputs, profile defaults, small JSON files."""

from __future__ import annotations

import json
import math
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import HttpError
from tradingagents.market.symbols import normalise_ticker
from tradingagents.market.universe import resolve
from tradingagents.quant.costs import TradingCosts

MAX_TICKERS = 600


def tickers_of(ws: Workspace, value: Any, *, limit: int = MAX_TICKERS, required: bool = True) -> list[str]:
    """Tickers from a list, a comma string, ``@universe`` or ``#lista``; Italian errors."""
    if value is None or value == "" or value == []:
        if required:
            raise ValueError("Indica almeno un ticker.")
        return []
    out = resolve(value, ws.watchlists)
    if not out and required:
        raise ValueError("Indica almeno un ticker.")
    if len(out) > limit:
        raise ValueError(f"Troppi ticker ({len(out)}): il massimo è {limit}.")
    return out


def number(body: Mapping, key: str, default: float | None = None, *, lo: float | None = None,
           hi: float | None = None) -> float | None:
    """A finite number from a JSON body, within ``[lo, hi]``; ``default`` when missing."""
    value = body.get(key)
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError(f"Il campo {key} deve essere un numero.")
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"Il campo {key} deve essere un numero.") from None
    if not math.isfinite(out):
        raise ValueError(f"Il campo {key} deve essere un numero finito.")
    if (lo is not None and out < lo) or (hi is not None and out > hi):
        raise ValueError(f"Il campo {key} deve essere compreso tra {lo} e {hi}.")
    return out


def text(body: Mapping, key: str, default: str = "", *, choices: tuple[str, ...] = ()) -> str:
    value = body.get(key)
    out = default if value is None or value == "" else str(value).strip()
    if choices and out not in choices:
        raise ValueError(f"Il campo {key} deve essere uno tra: {', '.join(choices)}.")
    return out


def weights_of(body: Mapping, key: str = "weights") -> dict[str, float]:
    """Weights as ``{ticker: fraction}`` from a mapping or a list of ``{ticker, weight}``."""
    raw = body.get(key)
    items: list[tuple[Any, Any]]
    if isinstance(raw, Mapping):
        items = list(raw.items())
    elif isinstance(raw, list):
        items = [(r.get("ticker"), r.get("weight")) for r in raw if isinstance(r, Mapping)]
    else:
        raise ValueError("Indica i pesi del portafoglio: almeno un ticker con il suo peso.")
    out: dict[str, float] = {}
    for name, weight in items:
        ticker = normalise_ticker(str(name or ""))
        try:
            w = float(weight)
        except (TypeError, ValueError):
            raise ValueError(f"Il peso di {ticker} deve essere un numero.") from None
        if not math.isfinite(w) or w < 0:
            raise ValueError(f"Il peso di {ticker} deve essere un numero positivo.")
        if w > 0:
            out[ticker] = out.get(ticker, 0.0) + w
    if not out:
        raise ValueError("Indica almeno un ticker con un peso maggiore di zero.")
    total = sum(out.values())
    if total > 1.5:                      # percentages typed as 60 and 40
        out = {t: w / 100.0 for t, w in out.items()}
        total = sum(out.values())
    if total > 1.0 + 1e-9:
        out = {t: w / total for t, w in out.items()}
    return out


def defaults(ws: Workspace) -> dict[str, Any]:
    """Currency, benchmark, capital, fees and tax from the investor profile, or plain defaults."""
    try:
        profile = ws.profiles().load()
    except HttpError:
        return {"currency": "EUR", "benchmark": "SWDA.MI", "initial": 10_000.0, "monthly": 0.0,
                "costs": TradingCosts(), "tax_rate": 0.26, "rf": 0.02, "profile": None,
                "from_profile": False}
    return {"currency": profile.base_currency, "benchmark": profile.benchmark,
            "initial": float(profile.capital) or 10_000.0,
            "monthly": float(profile.monthly_contribution), "costs": profile.trading_costs(),
            "tax_rate": float(profile.tax_rate), "rf": float(profile.risk_free),
            "profile": profile, "from_profile": True}


def costs_of(body: Mapping, base: TradingCosts) -> TradingCosts:
    """The fee schedule of a request: fees stay on unless the body says ``"fees": false``."""
    return TradingCosts.none() if body.get("fees") is False else base


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data: Any) -> None:
    """Atomic write: a reader never sees half a file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
