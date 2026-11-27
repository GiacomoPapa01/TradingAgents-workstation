"""Tests for the walk-forward helpers. Fake runs only: no market data, no network."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from tradingagents.quant.walkforward import (
    NoEligiblePoint,
    anchored_yearly,
    data_fingerprint,
    evaluate_grid,
    freeze_selection,
    grid_points,
    pick_by_neighbourhood,
)

GRID = {"k": [1.8, 2.0, 2.2], "stop": [2.0, 2.5, 3.0]}


class FakeResult:
    def __init__(self, **m):
        self._m = {"n_trades": 200, "pnl_eur": 0.0, "expectancy_pct": 0.0, "profit_factor": 1.0,
                   "max_drawdown": 0.05, **m}

    def metrics(self, *a, **k):
        return dict(self._m)


def table(pnl, n_trades=200, grid=GRID):
    """Score table in grid order; ``pnl`` is a dict {(i, j): value} or a flat list."""
    pts = grid_points(grid)
    if isinstance(pnl, dict):
        values = [pnl.get((i, j), 0.0) for i in range(3) for j in range(3)]
    else:
        values = list(pnl)
    nt = [n_trades] * len(pts) if isinstance(n_trades, int) else list(n_trades)
    return pd.DataFrame([{**p, "pnl_eur": v, "n_trades": n} for p, v, n in zip(pts, values, nt, strict=True)])


# --------------------------------------------------------------------------------------
# grid
# --------------------------------------------------------------------------------------


def test_grid_points_cartesian_product_in_deterministic_order():
    pts = grid_points(GRID)
    assert len(pts) == 9
    assert pts[0] == {"k": 1.8, "stop": 2.0} and pts[1] == {"k": 1.8, "stop": 2.5}
    assert pts[3] == {"k": 2.0, "stop": 2.0} and pts[-1] == {"k": 2.2, "stop": 3.0}
    assert grid_points(GRID) == pts


def test_grid_points_single_axis_and_empty():
    assert grid_points({"a": [1, 2]}) == [{"a": 1}, {"a": 2}]
    assert grid_points({}) == [{}]


def test_evaluate_grid_runs_every_point_with_the_same_window():
    calls = []

    def run(params, start, end):
        calls.append((dict(params), start, end))
        return FakeResult(pnl_eur=params["k"] * 10, n_trades=150)

    out = evaluate_grid(run, grid_points(GRID), "2013-01-01", "2020-12-31")
    assert len(calls) == 9 and {c[1:] for c in calls} == {("2013-01-01", "2020-12-31")}
    assert list(out.columns[:2]) == ["k", "stop"]
    for col in ["n_trades", "pnl_eur", "expectancy_pct", "profit_factor", "max_drawdown"]:
        assert col in out.columns
    assert list(out.k) == [p["k"] for p in grid_points(GRID)]
    assert out.pnl_eur.iloc[0] == pytest.approx(18.0) and (out.n_trades == 150).all()


# --------------------------------------------------------------------------------------
# neighbourhood pick
# --------------------------------------------------------------------------------------


def test_neighbourhood_beats_isolated_peak():
    # a lucky spike at corner (0,0) next to losers vs a plateau around (2,2)
    pnl = {(0, 0): 100.0, (0, 1): -50, (1, 0): -50, (1, 1): -50}
    pnl.update({(2, 2): 30, (2, 1): 30, (1, 2): 30, (1, 1): 30 - 80})
    params, scores = pick_by_neighbourhood(table(pnl), GRID)
    # score at (2,2) = mean of (1,1),(1,2),(2,1),(2,2) = (-50+30+30+30)/4 = 10
    # score at (0,0) = mean of (0,0),(0,1),(1,0),(1,1) = (100-50-50-50)/4 = -12.5
    assert params == {"k": 2.2, "stop": 3.0}
    row = scores[(scores.k == 2.2) & (scores.stop == 3.0)].iloc[0]
    assert row.score == pytest.approx(10.0)
    lucky = scores[(scores.k == 1.8) & (scores.stop == 2.0)].iloc[0]
    assert lucky.score == pytest.approx(-12.5)


def test_neighbourhood_includes_diagonals_and_whole_grid_for_centre():
    pnl = [0, 0, 0, 0, 90, 0, 0, 0, 0]  # only the centre has value
    _, scores = pick_by_neighbourhood(table(pnl), GRID)
    assert scores.score.iloc[4] == pytest.approx(10.0)  # all 9 points are neighbours of the centre
    assert scores.score.iloc[0] == pytest.approx(90 / 4)  # corner: itself + 3 neighbours
    assert scores.score.iloc[1] == pytest.approx(90 / 6)  # edge: 6 points


def test_min_trades_makes_a_point_ineligible_but_neighbours_still_count():
    pnl = [0, 0, 0, 0, 0, 0, 0, 0, 0]
    pnl[0] = 1000.0  # best score by far at (0,0), but it has too few trades
    nt = [50] + [200] * 8
    params, scores = pick_by_neighbourhood(table(pnl, nt), GRID, min_trades=100)
    assert params != {"k": 1.8, "stop": 2.0}
    assert not scores.eligible.iloc[0] and scores.eligible.iloc[1:].all()
    # (0,1) is eligible and its mean includes the ineligible (0,0) neighbour: (1000 + 0*5)/6
    assert scores.score.iloc[1] == pytest.approx(1000 / 6)
    assert params == {"k": 1.8, "stop": 2.5}


def test_no_eligible_point_raises():
    with pytest.raises(NoEligiblePoint):
        pick_by_neighbourhood(table([1] * 9, n_trades=10), GRID, min_trades=100)


def test_tie_goes_to_the_point_closest_to_the_grid_centre():
    params, _ = pick_by_neighbourhood(table([5.0] * 9), GRID)
    assert params == {"k": 2.0, "stop": 2.5}


def test_tie_between_equidistant_points_goes_to_grid_order():
    # corners and edge-middles all score 5.0; the edge-middles are closer to the centre,
    # and the four of them are equidistant, so the first in grid order wins
    pnl = [0, 10, 0, 10, 0, 10, 0, 10, 0]
    params, scores = pick_by_neighbourhood(table(pnl), GRID)
    assert scores.score.max() == pytest.approx(5.0)
    assert params == {"k": 1.8, "stop": 2.5}


def test_pick_is_stable_when_rows_are_shuffled():
    pnl = {(0, 0): 100.0, (0, 1): -50, (1, 0): -50, (1, 1): -50, (2, 2): 30, (2, 1): 30, (1, 2): 30}
    t = table(pnl)
    p1, _ = pick_by_neighbourhood(t, GRID)
    p2, _ = pick_by_neighbourhood(t.sample(frac=1.0, random_state=1).reset_index(drop=True), GRID)
    assert p1 == p2


# --------------------------------------------------------------------------------------
# freeze + fingerprint
# --------------------------------------------------------------------------------------


def test_freeze_selection_writes_json_and_refuses_to_overwrite(tmp_path):
    path = tmp_path / "selezione.json"
    freeze_selection(path, {"k": np.float64(2.0), "stop": 2.5}, "abc123", extra={"periodo": "train"})
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["params"] == {"k": 2.0, "stop": 2.5} and saved["fingerprint"] == "abc123"
    assert saved["extra"] == {"periodo": "train"}
    assert pd.Timestamp(saved["timestamp_utc"]).tzinfo is not None
    with pytest.raises(FileExistsError):
        freeze_selection(path, {"k": 1.8, "stop": 2.0}, "other")
    assert json.loads(path.read_text(encoding="utf-8"))["params"] == {"k": 2.0, "stop": 2.5}
    freeze_selection(path, {"k": 1.8, "stop": 2.0}, "other", overwrite=True)
    assert json.loads(path.read_text(encoding="utf-8"))["fingerprint"] == "other"


def _ohlc(seed, n=50, start="2020-01-01"):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, periods=n)
    c = 100 + rng.normal(0, 1, n).cumsum()
    return pd.DataFrame({"Open": c, "High": c + 1, "Low": c - 1, "Close": c, "Volume": 5}, index=idx)


def test_data_fingerprint_is_stable_order_free_and_sensitive():
    a, b = _ohlc(1), _ohlc(2)
    f1 = data_fingerprint({"A": a, "B": b}, "2020-01-01", "2020-03-01")
    assert f1 == data_fingerprint({"B": b, "A": a}, "2020-01-01", "2020-03-01")
    assert len(f1) == 64
    changed = a.copy()
    changed.iloc[10, changed.columns.get_loc("Close")] += 0.01
    assert data_fingerprint({"A": changed, "B": b}, "2020-01-01", "2020-03-01") != f1
    # outside the window or other columns: no effect
    later = a.copy()
    later.iloc[-1, later.columns.get_loc("Close")] += 5
    assert data_fingerprint({"A": later, "B": b}, "2020-01-01", "2020-02-14") == \
        data_fingerprint({"A": a, "B": b}, "2020-01-01", "2020-02-14")
    vol = a.copy()
    vol["Volume"] = 999
    assert data_fingerprint({"A": vol, "B": b}, "2020-01-01", "2020-03-01") == f1


# --------------------------------------------------------------------------------------
# anchored yearly
# --------------------------------------------------------------------------------------


def test_anchored_yearly_never_sees_the_test_year():
    calls = []

    def run(params, start, end):
        calls.append((pd.Timestamp(start), pd.Timestamp(end), dict(params)))
        return FakeResult(pnl_eur=-params["k"] - params["stop"], n_trades=120)

    out = anchored_yearly(run, GRID, 2017, 2019, "2013-01-01")
    assert list(out.year) == [2017, 2018, 2019]
    for year in (2017, 2018, 2019):
        sel = [c for c in calls if c[0] == pd.Timestamp("2013-01-01") and c[1].year == year - 1]
        oos = [c for c in calls if c[0] == pd.Timestamp(f"{year}-01-01")]
        assert len(sel) == 9 and len(oos) == 1  # nine selection runs, one blind run
        assert oos[0][1] == pd.Timestamp(f"{year}-12-31")
        assert all(c[1] == pd.Timestamp(f"{year - 1}-12-31") for c in sel)
    # no selection call ever reaches into its own test year or beyond
    for start, end, _ in calls:
        if start == pd.Timestamp("2013-01-01"):
            test_year = end.year + 1
            assert end < pd.Timestamp(f"{test_year}-01-01")
    # test windows do not overlap each other
    windows = sorted((s, e) for s, e, _ in calls if s != pd.Timestamp("2013-01-01"))
    assert all(a[1] < b[0] for a, b in zip(windows, windows[1:], strict=False))


def test_anchored_yearly_choice_ignores_what_the_test_year_would_reward():
    # inside the selection windows (ending before the test year) the best cell is (0,0);
    # the future (test year) rewards another cell, which must not influence the pick
    def run(params, start, end):
        in_test_year = pd.Timestamp(start) >= pd.Timestamp("2017-01-01")
        good = (params["k"], params["stop"]) == ((2.2, 3.0) if in_test_year else (1.8, 2.0))
        return FakeResult(pnl_eur=100.0 if good else 0.0, n_trades=150)

    out = anchored_yearly(run, GRID, 2017, 2017, "2013-01-01")
    row = out.iloc[0]
    assert (row.k, row.stop) == (1.8, 2.0)
    assert row.pnl_eur == 0.0  # the blind year did not reward the (stale) choice


def test_anchored_yearly_reports_oos_metrics_and_params():
    def run(params, start, end):
        return FakeResult(pnl_eur=7.5, n_trades=130, max_drawdown=0.04)

    out = anchored_yearly(run, GRID, 2020, 2021, "2013-01-01")
    assert {"year", "k", "stop", "pnl_eur", "n_trades", "max_drawdown", "selection_end"} <= set(out.columns)
    assert (out.pnl_eur == 7.5).all() and (out.max_drawdown == 0.04).all()
    assert list(out.selection_end) == ["2019-12-31", "2020-12-31"]


def test_anchored_yearly_respects_min_trades():
    def run(params, start, end):
        few = (params["k"], params["stop"]) == (1.8, 2.0)
        return FakeResult(pnl_eur=500.0 if few else 1.0, n_trades=5 if few else 150)

    out = anchored_yearly(run, GRID, 2017, 2017, "2013-01-01", min_trades=100)
    assert (out.iloc[0].k, out.iloc[0].stop) != (1.8, 2.0)
