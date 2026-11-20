"""Optimisers, covariance estimates, combination search and walk-forward: correctness and causality."""

from __future__ import annotations

import itertools
import json
import math

import numpy as np
import pandas as pd
import pytest

from tradingagents.quant import optimize as opt
from tradingagents.quant.costs import TradingCosts
from tradingagents.quant.engine import simulate
from tradingagents.quant.portfolio import diversification_ratio, risk_contributions

pytestmark = pytest.mark.unit


def _cov_frame(c: np.ndarray) -> pd.DataFrame:
    names = [f"A{i}" for i in range(c.shape[0])]
    return pd.DataFrame(c, index=names, columns=names)


def _random_cov(rng, n: int, scale: float = 0.2) -> pd.DataFrame:
    a = rng.normal(size=(n, n + 2)) * scale
    return _cov_frame(a @ a.T / (n + 2) + np.eye(n) * 0.002)


def _prices(rng, n_rows: int, n_assets: int, start="2012-01-02", drift=0.0003) -> pd.DataFrame:
    a = rng.normal(size=(n_assets, n_assets)) * 0.008
    cov = a @ a.T + np.eye(n_assets) * 5e-5
    mus = drift + rng.normal(0, 0.0002, size=n_assets)
    r = rng.multivariate_normal(mus, cov, size=n_rows)
    px = 100.0 * np.exp(np.cumsum(r, axis=0))
    return pd.DataFrame(px, index=pd.date_range(start, periods=n_rows, freq="B"),
                        columns=[f"T{i}" for i in range(n_assets)])


def _var(w, cov: pd.DataFrame) -> float:
    w = np.asarray(w, dtype=float)
    return float(w @ cov.to_numpy() @ w)


# --------------------------------------------------------------------------- projection


@pytest.mark.parametrize("seed", [0, 1, 2, 3])
def test_projection_matches_brute_force(seed):
    rng = np.random.default_rng(seed)
    v = rng.normal(0.3, 0.6, size=3)
    lo, hi = 0.05, 0.6
    w = opt.project_bounded_simplex(v, lo, hi)
    assert w.sum() == pytest.approx(1.0, abs=1e-12)
    assert (w >= lo - 1e-12).all() and (w <= hi + 1e-12).all()
    grid = np.arange(lo, hi + 1e-9, 0.001)
    w1, w2 = np.meshgrid(grid, grid, indexing="ij")
    w3 = 1.0 - w1 - w2
    ok = (w3 >= lo - 1e-12) & (w3 <= hi + 1e-12)
    d = (w1 - v[0]) ** 2 + (w2 - v[1]) ** 2 + (w3 - v[2]) ** 2
    best = float(np.sqrt(d[ok].min()))
    mine = float(np.linalg.norm(w - v))
    assert mine <= best + 1e-12
    assert mine >= best - 0.002
    rows = opt._project_rows(v[None, :], lo, hi)[0]
    np.testing.assert_allclose(w, rows, atol=1e-12)


def test_projection_is_identity_inside_and_handles_ties():
    v = np.array([0.2, 0.3, 0.5])
    np.testing.assert_allclose(opt.project_bounded_simplex(v), v, atol=1e-15)
    np.testing.assert_allclose(opt.project_bounded_simplex(np.zeros(4)), np.full(4, 0.25))
    w = opt.project_bounded_simplex(np.array([5.0, 5.0, -1.0, -1.0]), 0.0, 0.4)
    np.testing.assert_allclose(w, [0.4, 0.4, 0.1, 0.1], atol=1e-12)


def test_infeasible_bounds_raise_italian_error():
    with pytest.raises(ValueError, match="non si arriva al 100%"):
        opt.project_bounded_simplex(np.zeros(3), 0.0, 0.3)
    with pytest.raises(ValueError, match="non si arriva al 100%"):
        opt.min_variance(_random_cov(np.random.default_rng(0), 4), max_weight=0.2)
    with pytest.raises(ValueError, match="peso minimo"):
        opt.min_variance(_random_cov(np.random.default_rng(0), 4), min_weight=0.3)


# --------------------------------------------------------------------------- min variance


@pytest.mark.parametrize("n, cap", [(3, 1.0), (3, 0.45), (4, 1.0), (4, 0.35)])
def test_min_variance_beats_dense_random_search(n, cap):
    rng = np.random.default_rng(10 + n)
    cov = _random_cov(rng, n)
    w = opt.min_variance(cov, max_weight=cap)
    assert w.sum() == pytest.approx(1.0, abs=1e-10)
    assert (w <= cap + 1e-10).all() and (w >= -1e-12).all()
    cand = opt._project_rows(rng.dirichlet(np.ones(n) * 0.7, size=60_000), 0.0, cap)
    if n == 3:
        g = np.linspace(0, 1, 401)
        a, b = np.meshgrid(g, g, indexing="ij")
        grid = np.stack([a.ravel(), b.ravel(), 1 - a.ravel() - b.ravel()], axis=1)
        grid = grid[(grid >= -1e-12).all(axis=1) & (grid <= cap + 1e-12).all(axis=1)]
        cand = np.vstack([cand, grid])
    c = cov.to_numpy()
    best = float(np.min(np.einsum("ij,jk,ik->i", cand, c, cand)))
    assert _var(w, cov) <= best + 1e-12


def test_min_variance_matches_closed_form_when_constraints_are_slack():
    c = np.array([[0.04, 0.006, 0.004], [0.006, 0.09, 0.01], [0.004, 0.01, 0.0625]])
    cov = _cov_frame(c)
    inv = np.linalg.inv(c)
    closed = inv @ np.ones(3) / (np.ones(3) @ inv @ np.ones(3))
    assert (closed > 0).all()
    np.testing.assert_allclose(opt.min_variance(cov).to_numpy(), closed, atol=1e-7)


def test_degenerate_covariance_falls_back_to_equal_weights_with_a_note():
    cov = _cov_frame(np.zeros((3, 3)))
    for fn in (opt.min_variance, opt.risk_parity, opt.max_diversification, opt.inverse_volatility):
        w = fn(cov)
        np.testing.assert_allclose(w.to_numpy(), np.full(3, 1 / 3))
        assert any("pesi uguali" in note for note in w.attrs["notes"])
    nan_cov = _cov_frame(np.full((2, 2), np.nan))
    assert opt.min_variance(nan_cov).attrs["notes"]


# --------------------------------------------------------------------------- other optimisers


def test_every_optimiser_respects_the_cap():
    rng = np.random.default_rng(5)
    cov = _random_cov(rng, 6)
    mu = pd.Series(rng.normal(0.08, 0.05, size=6), index=cov.index)
    cap = 0.25
    for w in (opt.min_variance(cov, max_weight=cap), opt.risk_parity(cov, max_weight=cap),
              opt.max_diversification(cov, max_weight=cap), opt.inverse_volatility(cov, max_weight=cap),
              opt.max_sharpe(mu, cov, max_weight=cap)):
        assert w.sum() == pytest.approx(1.0, abs=1e-9)
        assert (w <= cap + 1e-9).all() and (w >= -1e-12).all()


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_risk_parity_contributions_are_equal(seed):
    rng = np.random.default_rng(seed)
    cov = _random_cov(rng, 5)
    w = opt.risk_parity(cov)
    rc = risk_contributions(w, cov)
    np.testing.assert_allclose(rc.to_numpy(), np.full(5, 0.2), atol=1e-8)
    assert not w.attrs["notes"]


def test_risk_parity_with_negative_correlation_and_binding_cap():
    c = np.array([[0.01, -0.004, 0.0], [-0.004, 0.04, 0.002], [0.0, 0.002, 0.09]])
    cov = _cov_frame(c)
    w = opt.risk_parity(cov)
    np.testing.assert_allclose(risk_contributions(w, cov).to_numpy(), np.full(3, 1 / 3), atol=1e-8)
    assert w["A0"] > 0.4
    capped = opt.risk_parity(cov, max_weight=0.4)
    assert capped["A0"] == pytest.approx(0.4, abs=1e-9)
    assert capped.sum() == pytest.approx(1.0, abs=1e-12)
    rc = risk_contributions(capped, cov)
    assert rc["A1"] == pytest.approx(rc["A2"], abs=1e-8)


def test_inverse_volatility_is_proportional_to_one_over_sigma():
    cov = _cov_frame(np.diag([0.04, 0.01, 0.0025]))
    w = opt.inverse_volatility(cov)
    np.testing.assert_allclose(w.to_numpy(), np.array([5, 10, 20]) / 35, atol=1e-12)
    capped = opt.inverse_volatility(cov, max_weight=0.5)
    np.testing.assert_allclose(capped.to_numpy(), [0.5 * 5 / 15, 0.5 * 10 / 15, 0.5], atol=1e-12)


@pytest.mark.parametrize("cap", [1.0, 0.4])
def test_max_sharpe_beats_random_portfolios(cap):
    rng = np.random.default_rng(42)
    cov = _random_cov(rng, 5)
    mu = pd.Series([0.06, 0.09, 0.12, 0.05, 0.10], index=cov.index)
    rf = 0.02
    w = opt.max_sharpe(mu, cov, rf=rf, max_weight=cap)
    sh = (float(w @ mu) - rf) / math.sqrt(_var(w, cov))
    rand = opt.random_portfolios(mu, cov, n=20_000, seed=1, max_weight=cap, rf=rf)
    assert sh >= float(rand["sharpe"].max()) - 1e-9
    assert opt.MU_NOTE in w.attrs["notes"]


def test_max_diversification_beats_random_portfolios_and_equals_one_for_identical_assets():
    rng = np.random.default_rng(3)
    cov = _random_cov(rng, 4)
    w = opt.max_diversification(cov, max_weight=0.6)
    dr = diversification_ratio(w, cov)
    rand = opt._project_rows(rng.dirichlet(np.ones(4), size=20_000), 0.0, 0.6)
    c = cov.to_numpy()
    sd = np.sqrt(np.diag(c))
    rand_dr = (rand @ sd) / np.sqrt(np.einsum("ij,jk,ik->i", rand, c, rand))
    assert dr >= rand_dr.max() - 1e-9


def test_efficient_frontier_is_monotone_and_inside_the_bounds():
    rng = np.random.default_rng(7)
    cov = _random_cov(rng, 5)
    mu = pd.Series([0.04, 0.07, 0.11, 0.06, 0.09], index=cov.index)
    cap = 0.45
    fr = opt.efficient_frontier(mu, cov, points=25, max_weight=cap)
    assert 5 <= len(fr) <= 25
    assert list(fr.columns[:3]) == ["expected_return", "volatility", "sharpe"]
    assert fr["volatility"].is_monotonic_increasing
    assert (np.diff(fr["expected_return"].to_numpy()) > -1e-12).all()
    weights = fr[list(cov.index)].to_numpy()
    np.testing.assert_allclose(weights.sum(axis=1), 1.0, atol=1e-9)
    assert (weights <= cap + 1e-9).all() and (weights >= -1e-12).all()
    w_min = opt.min_variance(cov, max_weight=cap)
    assert fr["volatility"].iloc[0] == pytest.approx(math.sqrt(_var(w_min, cov)), rel=1e-6)
    top = opt._corner(mu.to_numpy(), 0.0, cap)
    assert fr["expected_return"].iloc[-1] == pytest.approx(float(top @ mu.to_numpy()), abs=1e-9)
    assert opt.MU_NOTE in fr.attrs["notes"]


def _grid_weights(n: int, cap: float, step: float) -> np.ndarray:
    """Every mix on a grid of ``step`` with weights in [0, cap] summing to 1."""
    g = np.arange(0.0, cap + 1e-9, step)
    mesh = np.stack(np.meshgrid(*([g] * (n - 1)), indexing="ij"), axis=-1).reshape(-1, n - 1)
    last = 1.0 - mesh.sum(axis=1)
    keep = (last >= -1e-12) & (last <= cap + 1e-12)
    return np.column_stack([mesh[keep], np.clip(last[keep], 0.0, None)])


def _correlated_cov(rho: float = 0.98) -> pd.DataFrame:
    sd = np.array([0.15, 0.2, 0.25, 0.18, 0.3])
    corr = np.full((5, 5), rho)
    np.fill_diagonal(corr, 1.0)
    return _cov_frame(corr * np.outer(sd, sd))


def test_max_diversification_finds_the_interior_optimum_of_highly_correlated_assets():
    cov = _correlated_cov()
    c = cov.to_numpy()
    sd = np.sqrt(np.diag(c))
    grid = _grid_weights(5, 0.3, 0.01)
    grid_dr = (grid @ sd) / np.sqrt(np.einsum("ij,jk,ik->i", grid, c, grid))
    w = opt.max_diversification(cov, max_weight=0.3)
    assert w.sum() == pytest.approx(1.0, abs=1e-10)
    assert (w <= 0.3 + 1e-10).all() and (w >= -1e-12).all()
    assert diversification_ratio(w, cov) >= float(grid_dr.max()) - 1e-12


@pytest.mark.parametrize("cap", [1.0, 0.3])
def test_max_sharpe_with_highly_correlated_assets_beats_a_dense_grid(cap):
    cov = _correlated_cov(0.95)
    c = cov.to_numpy()
    mu = pd.Series([0.05, 0.07, 0.09, 0.06, 0.1], index=cov.index)
    rf = 0.01
    grid = _grid_weights(5, cap, 0.02)
    grid_sh = (grid @ mu.to_numpy() - rf) / np.sqrt(np.einsum("ij,jk,ik->i", grid, c, grid))
    w = opt.max_sharpe(mu, cov, rf=rf, max_weight=cap)
    sh = (float(w @ mu) - rf) / math.sqrt(_var(w, cov))
    assert sh >= float(grid_sh.max()) - 1e-12
    assert w.sum() == pytest.approx(1.0, abs=1e-10) and (w <= cap + 1e-10).all()


def _near_singular_cov() -> pd.DataFrame:
    rng = np.random.default_rng(9)
    x = rng.normal(size=(300, 4)) * 0.01
    x[:, 3] = 0.5 * x[:, 0] + 0.5 * x[:, 1] + rng.normal(size=300) * 1e-7
    return _cov_frame(np.cov(x.T) * 252)


@pytest.mark.parametrize("lo, cap", [(0.0, 1.0), (0.0, 0.35), (0.1, 0.4)])
def test_optimisers_on_a_near_singular_covariance(lo, cap):
    cov = _near_singular_cov()
    c = cov.to_numpy()
    mu = pd.Series([0.05, 0.08, 0.06, 0.065], index=cov.index)
    rng = np.random.default_rng(2)
    cand = opt._project_rows(rng.dirichlet(np.ones(4) * 0.6, size=5_000), lo, cap)
    cand = np.vstack([cand, _grid_weights(4, 1.0, 0.02)])
    cand = cand[((cand >= lo - 1e-12) & (cand <= cap + 1e-12)).all(axis=1)]
    var = np.einsum("ij,jk,ik->i", cand, c, cand)
    mv = opt.min_variance(cov, max_weight=cap, min_weight=lo)
    ms = opt.max_sharpe(mu, cov, max_weight=cap, min_weight=lo)
    md = opt.max_diversification(cov, max_weight=cap, min_weight=lo)
    for w in (mv, ms, md):
        assert w.sum() == pytest.approx(1.0, abs=1e-8)
        assert (w >= lo - 1e-8).all() and (w <= cap + 1e-8).all()
    assert _var(mv, cov) <= float(var.min()) * (1 + 1e-9)
    sh = (float(ms @ mu)) / math.sqrt(_var(ms, cov))
    assert sh >= float(((cand @ mu.to_numpy()) / np.sqrt(var)).max()) - 1e-9
    sd = np.sqrt(np.diag(c))
    assert diversification_ratio(md, cov) >= float(((cand @ sd) / np.sqrt(var)).max()) - 1e-9


def test_efficient_frontier_covers_the_interior_and_contains_the_max_sharpe_mix():
    cov = _correlated_cov(0.95)
    mu = pd.Series([0.05, 0.07, 0.09, 0.06, 0.1], index=cov.index)
    fr = opt.efficient_frontier(mu, cov, points=20, max_weight=0.3)
    assert len(fr) >= 15
    gaps = np.diff(fr["expected_return"].to_numpy())
    span = fr["expected_return"].iloc[-1] - fr["expected_return"].iloc[0]
    assert gaps.max() <= span / 10
    w = opt.max_sharpe(mu, cov, max_weight=0.3)
    best = float(w @ mu) / math.sqrt(_var(w, cov))
    assert fr["sharpe"].max() <= best + 1e-9
    assert fr["sharpe"].max() >= best - 0.01


def test_optimisers_are_deterministic():
    cov = _random_cov(np.random.default_rng(4), 6)
    mu = pd.Series(np.linspace(0.03, 0.1, 6), index=cov.index)
    for fn in (lambda: opt.min_variance(cov, max_weight=0.3),
               lambda: opt.risk_parity(cov, max_weight=0.3),
               lambda: opt.max_diversification(cov, max_weight=0.3),
               lambda: opt.max_sharpe(mu, cov, max_weight=0.3)):
        pd.testing.assert_series_equal(fn(), fn())


def test_random_portfolios_are_feasible_and_reproducible():
    rng = np.random.default_rng(1)
    cov = _random_cov(rng, 4)
    mu = pd.Series(0.05, index=cov.index)
    a = opt.random_portfolios(mu, cov, n=500, seed=3, max_weight=0.3)
    b = opt.random_portfolios(mu, cov, n=500, seed=3, max_weight=0.3)
    pd.testing.assert_frame_equal(a, b)
    w = a[list(cov.index)].to_numpy()
    np.testing.assert_allclose(w.sum(axis=1), 1.0, atol=1e-9)
    assert (w <= 0.3 + 1e-9).all()


# --------------------------------------------------------------------------- estimates


def _lw_reference(x: np.ndarray) -> float:
    """Ledoit-Wolf (2004) constant-correlation intensity written with explicit loops."""
    t, n = x.shape
    x = x - x.mean(axis=0)
    s = x.T @ x / t
    sd = np.sqrt(np.diag(s))
    rbar = sum(s[i, j] / (sd[i] * sd[j]) for i in range(n) for j in range(n) if i != j) / (n * (n - 1))
    f = np.array([[s[i, i] if i == j else rbar * sd[i] * sd[j] for j in range(n)] for i in range(n)])
    pi = 0.0
    for i in range(n):
        for j in range(n):
            pi += np.mean((x[:, i] * x[:, j] - s[i, j]) ** 2)
    rho = sum(np.mean((x[:, i] ** 2 - s[i, i]) ** 2) for i in range(n))
    for i in range(n):
        for j in range(n):
            if i == j:
                continue
            th_ii = np.mean((x[:, i] ** 2 - s[i, i]) * (x[:, i] * x[:, j] - s[i, j]))
            th_jj = np.mean((x[:, j] ** 2 - s[j, j]) * (x[:, i] * x[:, j] - s[i, j]))
            rho += rbar / 2 * (np.sqrt(s[j, j] / s[i, i]) * th_ii + np.sqrt(s[i, i] / s[j, j]) * th_jj)
    gamma = np.sum((f - s) ** 2)
    return float(min(1.0, max(0.0, (pi - rho) / gamma / t)))


@pytest.mark.parametrize("seed, t", [(0, 40), (1, 120), (2, 500)])
def test_ledoit_wolf_intensity_matches_reference_and_is_bounded(seed, t):
    rng = _prices(np.random.default_rng(seed), t + 1, 4)
    rets = rng.pct_change(fill_method=None).iloc[1:]
    delta = opt.ledoit_wolf_shrinkage(rets)
    assert 0.0 <= delta <= 1.0
    assert delta == pytest.approx(_lw_reference(rets.to_numpy()), abs=1e-10)


def test_covariance_sample_and_forced_zero_shrinkage_agree():
    rets = _prices(np.random.default_rng(4), 300, 3).pct_change(fill_method=None).iloc[1:]
    sample = opt.covariance(rets, method="sample")
    pd.testing.assert_frame_equal(sample, rets.cov() * 252)
    zero = opt.covariance(rets, method="ledoit_wolf", shrinkage=0.0)
    np.testing.assert_allclose(zero.to_numpy(), sample.to_numpy(), rtol=1e-14)
    full = opt.covariance(rets, shrinkage=1.0).to_numpy()
    np.testing.assert_allclose(np.diag(full), np.diag(sample.to_numpy()))
    sd = np.sqrt(np.diag(full))
    corr = full / np.outer(sd, sd)
    off = corr[~np.eye(3, dtype=bool)]
    np.testing.assert_allclose(off, off[0])
    lw = opt.covariance(rets)
    assert 0.0 <= lw.attrs["shrinkage"] <= 1.0
    with pytest.raises(ValueError, match="sconosciuta"):
        opt.covariance(rets, method="robusta")


def test_expected_returns_shrunk_halfway_to_the_cross_sectional_mean():
    idx = pd.date_range("2024-01-01", periods=4, freq="B")
    rets = pd.DataFrame({"A": [0.01] * 4, "B": [0.03] * 4}, index=idx)
    mean = opt.expected_returns(rets, method="mean", ppy=100)
    np.testing.assert_allclose(mean.to_numpy(), [1.0, 3.0])
    shrunk = opt.expected_returns(rets, ppy=100)
    np.testing.assert_allclose(shrunk.to_numpy(), [1.5, 2.5])


# --------------------------------------------------------------------------- fast evaluation


@pytest.mark.parametrize("every", [5, 21, None])
def test_fast_mix_equity_matches_the_frictionless_engine(every):
    px = _prices(np.random.default_rng(8), 130, 3)
    w = np.array([0.5, 0.3, 0.15])
    rets = px.pct_change(fill_method=None).iloc[1:]
    fast = opt.fast_mix_equity(rets, w, rebalance_every=every)
    rows = range(0, len(px), every) if every else [0]
    targets = pd.DataFrame([w] * len(rows), index=px.index[list(rows)], columns=px.columns)
    res = simulate(px, targets, initial=1.0, costs=TradingCosts.none(), lag=0)
    np.testing.assert_allclose(fast.to_numpy(), (res.twr / res.twr.iloc[0]).iloc[1:].to_numpy(),
                               rtol=1e-11)


# --------------------------------------------------------------------------- combination search


def test_search_uses_no_test_data_for_weights():
    rng = np.random.default_rng(11)
    px = _prices(rng, 700, 5)
    a = opt.search_combinations(px, 3, method="min_variance", split=0.6)
    cut = int(round((len(px) - 1) * 0.6))
    bumped = px.copy()
    bumped.iloc[cut + 1:] = bumped.iloc[cut + 1:] * rng.uniform(0.5, 1.5, size=(len(px) - cut - 1, 5))
    b = opt.search_combinations(bumped, 3, method="min_variance", split=0.6)
    rows_a = {tuple(r["assets"]): r for r in a["rows"]}
    rows_b = {tuple(r["assets"]): r for r in b["rows"]}
    assert rows_a.keys() == rows_b.keys()
    for key, ra in rows_a.items():
        rb = rows_b[key]
        assert ra["weights"] == rb["weights"]
        assert ra["train"] == rb["train"]
    assert any(rows_a[k]["test"] != rows_b[k]["test"] for k in rows_a)
    assert a["split"]["train_end"] == b["split"]["train_end"]


@pytest.mark.parametrize("method", ["max_sharpe", "risk_parity", "inverse_volatility"])
def test_search_split_boundary_is_exact(method):
    px = _prices(np.random.default_rng(15), 500, 4)
    res = opt.search_combinations(px, 2, method=method, split=0.5)
    s = res["split"]["train_rows"]
    assert res["split"]["train_end"] == px.index[s].date().isoformat()
    assert res["split"]["test_start"] == px.index[s + 1].date().isoformat()
    last_train = px.copy()
    last_train.iloc[s] = last_train.iloc[s] * np.array([1.3, 0.8, 1.1, 0.9])
    moved = opt.search_combinations(last_train, 2, method=method, split=0.5)
    assert any(a["train"] != b["train"] for a, b in zip(res["rows"], moved["rows"], strict=True))
    row = [r for r in res["rows"] if r["assets"] == ["T0", "T1"]][0]
    test = px.pct_change(fill_method=None).iloc[1:].iloc[s:][["T0", "T1"]]
    w = np.array([row["weights"]["T0"], row["weights"]["T1"]])
    eq = opt.fast_mix_equity(test, w)
    full = pd.concat([pd.Series([1.0], index=[px.index[s]]), eq])
    assert row["test"]["total_return"] == pytest.approx(full.iloc[-1] - 1.0, abs=2e-6)


def test_walk_forward_trades_the_day_after_each_decision():
    px = _prices(np.random.default_rng(23), 600, 3)
    res = opt.walk_forward(px, "min_variance", lookback=200, rebalance="quarterly",
                           costs=TradingCosts.none())
    first = pd.Timestamp(res["weights_history"]["dates"][0])
    assert res["start"] == first.date().isoformat()
    eq = res["equity"]
    assert eq["values"][0] == pytest.approx(1.0)
    i = px.index.get_loc(first)
    bumped = px.copy()
    bumped.iloc[i + 1:] = bumped.iloc[i + 1:] * 1.5
    again = opt.walk_forward(bumped, "min_variance", lookback=200, rebalance="quarterly",
                             costs=TradingCosts.none())
    assert again["weights_history"]["data"]["T0"][0] == res["weights_history"]["data"]["T0"][0]
    assert again["equity"]["values"][1] == pytest.approx(1.0)


def test_search_respects_max_combos_must_include_and_seed():
    px = _prices(np.random.default_rng(12), 300, 12)
    calls = []
    res = opt.search_combinations(px, 4, max_combos=40, seed=5, must_include=["T3"],
                                  progress=lambda d, t: calls.append((d, t)))
    assert res["total_combinations"] == math.comb(11, 3)
    assert res["evaluated"] == 40 and res["sampled"]
    assert all("T3" in r["assets"] and len(r["assets"]) == 4 for r in res["rows"])
    assert len({tuple(r["assets"]) for r in res["rows"]}) == 40
    again = opt.search_combinations(px, 4, max_combos=40, seed=5, must_include=["T3"])
    assert [r["assets"] for r in res["rows"]] == [r["assets"] for r in again["rows"]]
    other = opt.search_combinations(px, 4, max_combos=40, seed=6, must_include=["T3"])
    assert {tuple(r["assets"]) for r in other["rows"]} != {tuple(r["assets"]) for r in res["rows"]}
    assert calls and calls[-1][0] == calls[-1][1]
    assert all(d <= t for d, t in calls)
    json.dumps(res, allow_nan=False)


def test_search_enumerates_everything_when_small_and_reports_the_verdict():
    px = _prices(np.random.default_rng(13), 400, 6)
    res = opt.search_combinations(px, (2, 3), metric="cagr")
    assert res["evaluated"] == res["total_combinations"] == math.comb(6, 2) + math.comb(6, 3)
    assert not res["sampled"]
    ranks = sorted(r["rank_train"] for r in res["rows"])
    assert ranks[0] == 1
    assert res["rows"][0]["rank_train"] == 1
    assert res["best_train"]["assets"] == res["rows"][0]["assets"]
    assert len(res["baseline"]["assets"]) == 6
    assert -1.0 <= res["rank_correlation"] <= 1.0
    tr = np.array([r["train"]["cagr"] for r in res["rows"]])
    te = np.array([r["test"]["cagr"] for r in res["rows"]])
    rank_tr = pd.Series(tr).rank().to_numpy()
    rank_te = pd.Series(te).rank().to_numpy()
    assert res["rank_correlation"] == pytest.approx(np.corrcoef(rank_tr, rank_te)[0, 1], abs=1e-6)
    v = res["verdict"]
    assert "Dei 10 migliori in addestramento" in v and "pesi uguali" in v
    assert res["top10_in_top_quarter"] <= 10
    sub = [r for r in res["rows"] if r["assets"] == ["T0", "T1"]][0]
    rets = px.pct_change(fill_method=None).iloc[1:]
    train = rets.iloc[: res["split"]["train_rows"]]
    eq = opt.fast_mix_equity(train[["T0", "T1"]], np.array([0.5, 0.5]))
    full = pd.concat([pd.Series([1.0], index=[px.index[0]]), eq])
    from tradingagents.quant import metrics as qm
    assert sub["train"]["cagr"] == pytest.approx(qm.cagr(full), abs=2e-6)
    assert sub["train"]["sharpe"] == pytest.approx(qm.sharpe(qm.simple_returns(full)), abs=2e-6)
    assert sub["train"]["max_drawdown"] == pytest.approx(qm.max_drawdown(full), abs=2e-6)


@pytest.mark.parametrize("metric", list(opt.METRICS))
def test_search_verdict_reads_correctly_for_every_metric(metric):
    px = _prices(np.random.default_rng(16), 300, 4)
    res = opt.search_combinations(px, 2, metric=metric)
    v = res["verdict"]
    assert "un volatilità" not in v and "un calo" not in v and "nan" not in v.lower()
    assert opt.METRICS[metric]["label"] in v
    assert "pesi uguali" in v


def test_search_rejects_bad_requests():
    px = _prices(np.random.default_rng(14), 200, 4)
    with pytest.raises(ValueError, match="Metrica"):
        opt.search_combinations(px, 2, metric="fortuna")
    with pytest.raises(ValueError, match="obbligatori"):
        opt.search_combinations(px, 2, must_include=["ZZZ"])
    with pytest.raises(ValueError, match="non si arriva"):
        opt.search_combinations(px, 2, max_weight=0.4)
    with pytest.raises(ValueError, match="tra 1 e 4"):
        opt.search_combinations(px, 5)


def test_unrank_walks_every_combination_in_order():
    combos = list(itertools.combinations(range(6), 3))
    assert [tuple(opt._unrank(i, 6, 3)) for i in range(len(combos))] == combos


# --------------------------------------------------------------------------- walk-forward


def test_walk_forward_has_no_look_ahead():
    rng = np.random.default_rng(21)
    px = _prices(rng, 900, 4)
    a = opt.walk_forward(px, "min_variance", lookback=250, rebalance="quarterly")
    dates = a["weights_history"]["dates"]
    assert len(dates) >= 3
    cut = pd.Timestamp(dates[1])
    bumped = px.copy()
    after = bumped.index > cut
    bumped.loc[after] = bumped.loc[after] * rng.uniform(0.6, 1.4, size=(int(after.sum()), 4))
    b = opt.walk_forward(bumped, "min_variance", lookback=250, rebalance="quarterly")
    wa, wb = a["weights_history"], b["weights_history"]
    assert wa["dates"] == wb["dates"]
    for col in wa["columns"]:
        assert wa["data"][col][:2] == wb["data"][col][:2]
        assert wa["data"][col][2:] != wb["data"][col][2:]
    ea, eb = a["equity"], b["equity"]
    upto = [i for i, d in enumerate(ea["dates"]) if pd.Timestamp(d) <= cut]
    assert [ea["values"][i] for i in upto] == [eb["values"][i] for i in upto]


def test_walk_forward_reports_the_equal_weight_baseline_with_costs():
    px = _prices(np.random.default_rng(22), 700, 3)
    res = opt.walk_forward(px, "equal_weight", lookback=200, rebalance="quarterly")
    assert res["metrics"]["cagr"] == pytest.approx(res["baseline"]["metrics"]["cagr"], abs=1e-12)
    assert res["metrics"]["fees"] > 0
    first_decision = pd.Timestamp(res["weights_history"]["dates"][0])
    assert px.index.get_loc(first_decision) >= 200
    assert res["skipped"] >= 1
    assert "Sharpe" in res["verdict"]
    assert res["baseline"]["weights_history"]["dates"] == res["weights_history"]["dates"]
    json.dumps(res, allow_nan=False)
    free = opt.walk_forward(px, "risk_parity", lookback=200, rebalance="monthly",
                            costs=TradingCosts.none())
    assert free["metrics"]["fees"] == 0
    with pytest.raises(ValueError, match="troppo corta"):
        opt.walk_forward(px.iloc[:150], "min_variance", lookback=200)


# --------------------------------------------------------------------------- optimise


@pytest.mark.parametrize("method", list(opt.METHODS))
def test_optimise_every_method_is_json_safe_and_labelled(method):
    px = _prices(np.random.default_rng(31), 800, 4)
    res = opt.optimise(px, method, max_weight=0.5)
    json.dumps(res, allow_nan=False)
    assert sum(res["weights"].values()) == pytest.approx(1.0, abs=1e-5)
    assert max(res["weights"].values()) <= 0.5 + 1e-6
    assert sum(res["risk_contributions"].values()) == pytest.approx(1.0, abs=1e-5)
    assert res["out_of_sample"] is not None and res["out_of_sample"]["text"]
    assert res["is_estimate"] is True
    has_mu_note = any("input più debole" in n for n in res["notes"])
    assert has_mu_note == opt.METHODS[method]["needs_expected_returns"]
    assert opt.METHODS[method]["label"] and opt.METHODS[method]["description"]


def test_optimise_lookback_and_short_history():
    px = _prices(np.random.default_rng(32), 300, 3)
    res = opt.optimise(px, "min_variance", lookback=60)
    assert res["window"]["rows"] == 61
    assert res["out_of_sample"] is None
    assert any("meno di un anno" in n.lower() for n in res["notes"])
    with pytest.raises(ValueError, match="Metodo sconosciuto"):
        opt.optimise(px, "oracolo")


def test_close_sharpe_ratios_are_reported_as_a_tie():
    assert opt._sharpe_compare(1.019, 1.017) == "tie"
    assert opt._sharpe_compare(1.2, 1.0) == "better"
    assert opt._sharpe_compare(0.8, 1.0) == "worse"
    assert opt._sharpe_compare(float("nan"), 1.0) == "unknown"
