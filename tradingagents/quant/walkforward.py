"""Parameter grid, blind selection by neighbourhood, and anchored yearly walk-forward.

Phase 2 of the demo-only bot (docs/BOT_SPEC.md sections 11.2-11.3). ``run`` is any
callable ``run(params, start, end) -> TradeSimResult`` (only ``.metrics()`` is used).
Nothing here touches data, brokers or the network.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

KEY_METRICS = ("n_trades", "pnl_eur", "expectancy_pct", "profit_factor", "max_drawdown")
_TIE = 1e-9


class NoEligiblePoint(ValueError):
    """No grid point has enough trades to be picked ("prove insufficienti")."""


def grid_points(grid: Mapping[str, Sequence[float]]) -> list[dict]:
    """Cartesian product of the value lists, first key varying slowest."""
    keys = list(grid)
    return [dict(zip(keys, combo, strict=True)) for combo in itertools.product(*(grid[k] for k in keys))]


def evaluate_grid(
    run: Callable[[dict, str, str], Any], points: list[dict], start: str, end: str
) -> pd.DataFrame:
    """One row per point: its parameters followed by the key metrics."""
    rows = []
    for p in points:
        m = run(dict(p), start, end).metrics()
        rows.append({**p, **{k: m.get(k, math.nan) for k in KEY_METRICS}})
    return pd.DataFrame(rows)


def _index_of(value: float, values: Sequence[float]) -> int:
    for i, v in enumerate(values):
        if v == value or math.isclose(float(v), float(value), rel_tol=1e-9, abs_tol=1e-12):
            return i
    raise ValueError(f"{value!r} is not in the grid values {list(values)}")


def pick_by_neighbourhood(
    results: pd.DataFrame, grid: Mapping[str, Sequence[float]], min_trades: int = 100
) -> tuple[dict, pd.DataFrame]:
    """Pick the point whose neighbourhood has the best mean ``pnl_eur``.

    Neighbours of a point are all grid points (diagonals included) whose index
    differs by at most 1 in every dimension; the point itself counts. Only
    points with ``n_trades >= min_trades`` can be picked, but neighbours count
    whatever their trade count. Ties (within 1e-9) go to the smallest Euclidean
    index distance from the grid centre (middle element of each list), then to
    grid order. Returns ``(params, score_table)``; the table is in grid order
    with columns ``score``, ``eligible`` and ``dist_centre``.
    """
    keys = list(grid)
    idx = np.array([[_index_of(row[k], grid[k]) for k in keys] for _, row in results.iterrows()])
    pnl = results["pnl_eur"].to_numpy(dtype=float)
    centre = np.array([(len(grid[k]) - 1) // 2 for k in keys])
    score = np.empty(len(results))
    for n in range(len(results)):
        near = (np.abs(idx - idx[n]) <= 1).all(axis=1)
        score[n] = pnl[near].mean()
    table = results.copy()
    table["score"] = score
    table["eligible"] = (results["n_trades"] >= min_trades).to_numpy()
    table["dist_centre"] = np.sqrt(((idx - centre) ** 2).sum(axis=1))
    table["_order"] = [tuple(r) for r in idx]
    table = table.sort_values("_order", kind="stable").reset_index(drop=True)

    ok = table[table["eligible"]]
    if ok.empty:
        raise NoEligiblePoint(f"nessuna combinazione con almeno {min_trades} trade")
    tied = ok[ok["score"] >= ok["score"].max() - _TIE]
    best = tied.sort_values("dist_centre", kind="stable").iloc[0]
    params = {k: best[k].item() if hasattr(best[k], "item") else best[k] for k in keys}
    return params, table.drop(columns="_order")


def data_fingerprint(data: Mapping[str, pd.DataFrame], start: str, end: str) -> str:
    """sha256 over tickers, dates and OHLC values of every instrument inside the window."""
    h = hashlib.sha256()
    for tk in sorted(data):
        w = data[tk].sort_index().loc[start:end, ["Open", "High", "Low", "Close"]]
        h.update(tk.encode("utf-8"))
        h.update(w.index.to_numpy(dtype="datetime64[ns]").tobytes())
        h.update(np.ascontiguousarray(w.to_numpy(dtype="float64")).tobytes())
    return h.hexdigest()


def _json_default(o: Any) -> Any:
    if hasattr(o, "item"):
        return o.item()
    return str(o)


def freeze_selection(
    path: str | Path, params: dict, fingerprint: str, extra: dict | None = None,
    overwrite: bool = False,
) -> Path:
    """Write the choice to ``path`` before the test is run; refuse to overwrite it."""
    p = Path(path)
    payload = {
        "params": params,
        "fingerprint": fingerprint,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "extra": extra or {},
    }
    with p.open("w" if overwrite else "x", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, default=_json_default, ensure_ascii=False)
    return p


def anchored_yearly(
    run: Callable[[dict, str, str], Any],
    grid: Mapping[str, Sequence[float]],
    first_year: int,
    last_year: int,
    origin: str,
    min_trades: int = 0,
) -> pd.DataFrame:
    """For each year Y: choose on ``[origin, Y-1-12-31]``, then run once on year Y.

    The test year is never passed to a selection call. Raises ``NoEligiblePoint``
    if a year has no admissible point (with ``min_trades`` > 0).
    """
    points = grid_points(grid)
    rows = []
    for year in range(first_year, last_year + 1):
        sel_end = f"{year - 1}-12-31"
        results = evaluate_grid(run, points, origin, sel_end)
        params, _ = pick_by_neighbourhood(results, grid, min_trades=min_trades)
        m = run(dict(params), f"{year}-01-01", f"{year}-12-31").metrics()
        rows.append({
            "year": year, **params, "selection_end": sel_end,
            "pnl_eur": m.get("pnl_eur", math.nan), "n_trades": m.get("n_trades", 0),
            "max_drawdown": m.get("max_drawdown", math.nan),
        })
    return pd.DataFrame(rows)
