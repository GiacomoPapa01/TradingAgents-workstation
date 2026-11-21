"""From a strategy's target weights to the orders that move the account there.

Pure arithmetic, no network. The strategy says what share of its budget each
ticker should hold; the account says what it holds today. The difference becomes
a list of buys (an amount in USD) and sells (units to close). Nothing is sent
from here: every line goes through the order desk's preview and confirmation.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from typing import Any

import pandas as pd

FULL_EXIT = 0.97       # a sale of 97% or more of a position closes all of it


def latest_weights(targets: pd.DataFrame) -> tuple[pd.Timestamp, dict[str, float]]:
    """The weights wanted today: the last row of a strategy's target table."""
    if not isinstance(targets, pd.DataFrame) or targets.empty:
        raise ValueError("La strategia non ha prodotto nessun peso.")
    row = targets.iloc[-1]
    weights = {str(t): float(w) for t, w in row.items() if math.isfinite(float(w)) and float(w) > 1e-9}
    if sum(weights.values()) > 1.0 + 1e-6:
        raise ValueError("I pesi della strategia superano il 100% del capitale.")
    return targets.index[-1], weights


def _closes(position_rows: list[Mapping[str, Any]], units_wanted: float | None) -> list[dict]:
    """Which positions to close, and how many units of each (``None`` = the whole position)."""
    rows = sorted((r for r in position_rows if r.get("position_id") and (r.get("units") or 0) > 0),
                  key=lambda r: -float(r["units"]))
    if units_wanted is None:
        return [{"position_id": int(r["position_id"]), "units": None} for r in rows]
    left, out = units_wanted, []
    for r in rows:
        if left <= 1e-12:
            break
        units = float(r["units"])
        take = min(left, units)
        out.append({"position_id": int(r["position_id"]),
                    "units": None if take >= units * FULL_EXIT else round(take, 8)})
        left -= take
    return out


def plan_orders(weights: Mapping[str, float], universe: list[str], budget_usd: float,
                held: Mapping[str, Mapping[str, Any]], *, min_order_usd: float = 25.0,
                min_order_pct: float = 0.02) -> dict:
    """Buy and sell lines that bring ``universe`` to ``weights`` of ``budget_usd``.

    ``held[ticker]`` is ``{"value": USD, "units": n, "positions": [{position_id, units}],
    "instrument_id": id}`` for what the account holds in that ticker. Differences below
    ``max(min_order_usd, min_order_pct * budget)`` are left alone, except that a ticker
    the strategy no longer wants is always sold completely.
    """
    if not (math.isfinite(budget_usd) and budget_usd > 0):
        raise ValueError("Il budget della strategia deve essere un numero di dollari maggiore di zero.")
    threshold = max(min_order_usd, min_order_pct * budget_usd)
    lines: list[dict] = []
    for ticker in universe:
        weight = float(weights.get(ticker, 0.0))
        target = weight * budget_usd
        have = held.get(ticker) or {}
        current = float(have.get("value") or 0.0)
        delta = target - current
        line: dict[str, Any] = {"ticker": ticker, "weight": weight, "target_usd": round(target, 2),
                                "current_usd": round(current, 2), "action": "hold", "amount_usd": 0.0,
                                "instrument_id": have.get("instrument_id"), "symbol": have.get("symbol"),
                                "close": [],
                                "reason": "Già in linea con l'obiettivo."}
        if weight <= 0 and current > 0:
            line.update(action="sell", amount_usd=round(current, 2),
                        close=_closes(list(have.get("positions") or []), None),
                        reason="La strategia non lo vuole più: si chiude la posizione.")
        elif delta >= threshold:
            line.update(action="buy", amount_usd=round(delta, 2),
                        reason="Nuovo ingresso." if current <= 0 else "Si aumenta fino all'obiettivo.")
        elif delta <= -threshold and current > 0:
            fraction = min(1.0, -delta / current)
            units_total = float(have.get("units") or 0.0)
            full = fraction >= FULL_EXIT
            units = None if full else fraction * units_total
            line.update(action="sell", amount_usd=round(current if full else -delta, 2),
                        close=_closes(list(have.get("positions") or []), units),
                        reason="Si chiude la posizione." if full else "Si riduce fino all'obiettivo.")
        elif 0.01 < abs(delta) < threshold:
            line["reason"] = (f"Differenza di {abs(delta):.0f} $ sotto la soglia di {threshold:.0f} $: "
                              "non vale i costi dell'ordine.")
        lines.append(line)
    lines.sort(key=lambda r: (r["action"] != "sell", r["action"] != "buy", r["ticker"]))
    buys = sum(r["amount_usd"] for r in lines if r["action"] == "buy")
    sells = sum(r["amount_usd"] for r in lines if r["action"] == "sell")
    return {"lines": lines, "buy_total_usd": round(buys, 2), "sell_total_usd": round(sells, 2),
            "threshold_usd": round(threshold, 2), "budget_usd": float(budget_usd)}


def resolve_instrument(client: Any, yahoo: str, *, overrides: Mapping[str, str],
                       exchange_name: Callable[[Mapping], str | None]) -> dict | None:
    """The eToro instrument that is certainly the Yahoo ticker ``yahoo``, or ``None``.

    Candidates come from your ``symbol_map.json`` (reversed), from ``COIN-USD`` for crypto and
    from the plain symbol of a US-style ticker. A candidate counts only when the workstation's
    own mapping turns it back into the same Yahoo ticker, so a wrong instrument is never bought.
    """
    from tradingagents.broker.etoro import instrument_field, yahoo_symbol

    candidates: list[str] = [k for k, v in overrides.items() if v == yahoo]
    if yahoo.endswith("-USD"):
        candidates.append(yahoo[:-4])
    elif re.fullmatch(r"[A-Z]{1,5}", yahoo):
        candidates.append(yahoo)
    for candidate in dict.fromkeys(candidates):
        items = (client.instruments(ids=[int(candidate)]) if candidate.isdigit()
                 else client.instruments(symbols=[candidate]))
        for item in items:
            if yahoo_symbol(item, exchange_name=exchange_name(item), overrides=overrides) != yahoo:
                continue
            iid = instrument_field(item, "instrumentId", "instrumentID", "InstrumentID")
            if iid is not None:
                return {"instrument_id": int(iid),
                        "symbol": str(instrument_field(item, "symbol", "Symbol") or candidate)}
    return None
