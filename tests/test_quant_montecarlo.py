"""Monte Carlo paths and projections, checked against closed forms and plain loops."""

import json
import math
import time

import numpy as np
import pandas as pd
import pytest

from tradingagents.quant import montecarlo as mc


def _bdays(n, start="2015-01-01"):
    return pd.bdate_range(start, periods=n)


def _noise(n=1000, seed=3, drift=0.0004, vol=0.01):
    return pd.Series(np.random.default_rng(seed).normal(drift, vol, n), index=_bdays(n))


def _const(value, n=900):
    return pd.Series(value, index=_bdays(n))


def _monthly_const(value, n=60):
    return pd.Series(value, index=pd.date_range("2015-01-31", periods=n, freq="ME"))


def _plan(per_period, periods, initial, contribution_at):
    """Plain-loop reference: contribute at the start of the marked periods, then grow."""
    v = initial
    for t in range(periods):
        if contribution_at(t):
            v += contribution_at(t)
        v *= 1.0 + per_period
    return v


# --- bootstrap_paths ----------------------------------------------------------------------


@pytest.mark.unit
def test_bootstrap_shapes_and_values_come_from_the_sample():
    r = _noise(300)
    paths = mc.bootstrap_paths(r, 100, n_paths=50, block=10, seed=1)
    assert paths.shape == (50, 100)
    assert set(np.round(paths.ravel(), 12)) <= set(np.round(r.to_numpy(), 12))
    df = pd.DataFrame({"a": r, "b": 2 * r})
    cube = mc.bootstrap_paths(df, 40, n_paths=30, block=7, seed=1)
    assert cube.shape == (30, 40, 2)
    assert np.allclose(cube[..., 1], 2 * cube[..., 0])  # the same rows for every column


@pytest.mark.unit
def test_bootstrap_is_reproducible_and_seed_dependent():
    r = _noise(300)
    a = mc.bootstrap_paths(r, 60, n_paths=20, seed=5)
    b = mc.bootstrap_paths(r, 60, n_paths=20, seed=5)
    c = mc.bootstrap_paths(r, 60, n_paths=20, seed=6)
    assert np.array_equal(a, b) and not np.array_equal(a, c)


@pytest.mark.unit
def test_bootstrap_blocks_are_consecutive_and_wrap_around():
    r = pd.Series(np.arange(10.0), index=_bdays(10))
    paths = mc.bootstrap_paths(r, 12, n_paths=200, block=4, seed=2)
    steps = np.diff(paths, axis=1)
    for p in range(200):
        for k in range(12 - 1):
            if (k + 1) % 4:  # inside a block
                assert steps[p, k] in (1.0, -9.0)
    assert (steps == -9.0).any()  # at least one block wrapped past the end of the sample


@pytest.mark.unit
def test_bootstrap_blocks_keep_autocorrelation_better_than_single_draws():
    rng = np.random.default_rng(8)
    x = np.zeros(3000)
    for t in range(1, 3000):
        x[t] = 0.9 * x[t - 1] + rng.normal()
    r = pd.Series(x * 0.001, index=_bdays(3000))

    def lag1(paths):
        a, b = paths[:, :-1].ravel(), paths[:, 1:].ravel()
        return float(np.corrcoef(a, b)[0, 1])

    blocked = lag1(mc.bootstrap_paths(r, 400, n_paths=200, block=21, seed=1))
    single = lag1(mc.bootstrap_paths(r, 400, n_paths=200, block=1, seed=1))
    assert abs(single) < 0.05
    assert blocked > 0.7 > 0.05 > abs(single)


@pytest.mark.unit
def test_bootstrap_rejects_bad_arguments():
    r = _noise(50)
    with pytest.raises(ValueError, match="orizzonte"):
        mc.bootstrap_paths(r, 0)
    with pytest.raises(ValueError, match="blocco"):
        mc.bootstrap_paths(r, 10, block=0)
    with pytest.raises(ValueError, match="rendimenti"):
        mc.bootstrap_paths(pd.Series([np.nan, np.nan]), 10)


@pytest.mark.unit
def test_bootstrap_block_longer_than_the_sample_is_capped():
    r = _noise(15)
    assert mc.bootstrap_paths(r, 40, n_paths=5, block=100).shape == (5, 40)


# --- gbm_paths ----------------------------------------------------------------------------


@pytest.mark.unit
def test_gbm_paths_have_the_requested_mean_and_volatility():
    paths = mc.gbm_paths(0.08, 0.20, 252, n_paths=20_000, ppy=252, seed=4)
    assert paths.shape == (20_000, 252)
    assert paths.mean() * 252 == pytest.approx(0.08, abs=0.006)
    assert paths.std() * math.sqrt(252) == pytest.approx(0.20, abs=0.006)
    compounded = np.prod(1.0 + paths, axis=1)
    assert compounded.mean() == pytest.approx(math.exp(0.08), rel=0.01)


@pytest.mark.unit
def test_gbm_paths_are_reproducible_and_deterministic_without_volatility():
    a = mc.gbm_paths(0.05, 0.1, 30, n_paths=10, seed=1)
    assert np.array_equal(a, mc.gbm_paths(0.05, 0.1, 30, n_paths=10, seed=1))
    flat = mc.gbm_paths(0.05, 0.0, 30, n_paths=3, ppy=12)
    assert np.allclose(flat, math.exp(0.05 / 12) - 1.0)
    with pytest.raises(ValueError):
        mc.gbm_paths(0.05, -0.1, 30)


# --- project ------------------------------------------------------------------------------


@pytest.mark.unit
def test_project_with_zero_volatility_matches_the_compound_formula_monthly_data():
    g = 0.004
    out = mc.project(_monthly_const(g), years=3, initial=1000.0, monthly_contribution=100.0,
                     n_paths=20, seed=1)
    expected = _plan(g, 36, 1000.0, lambda t: 100.0)
    p = out["terminal"]["percentiles"]
    assert out["periods"] == 36
    assert p["p5"] == pytest.approx(expected) and p["p95"] == pytest.approx(expected)
    assert out["terminal"]["mean"] == pytest.approx(expected)
    assert out["invested_total"] == pytest.approx(1000.0 + 36 * 100.0)
    assert len(out["fan"]["dates"]) == 37 and out["fan"]["p50"][0] == 1000.0
    assert out["fan"]["p50"][-1] == pytest.approx(expected)
    assert out["fan"]["p50"][1] == pytest.approx((1000.0 + 100.0) * (1 + g))
    assert out["invested"][:3] == pytest.approx([1000.0, 1100.0, 1200.0])


@pytest.mark.unit
def test_project_daily_data_pays_twelve_contributions_a_year_at_month_starts():
    g = 0.0003
    out = mc.project(_const(g), years=2, initial=5000.0, monthly_contribution=250.0,
                     n_paths=10, seed=2)
    expected = _plan(g, 504, 5000.0, lambda t: 250.0 if t % 21 == 0 else 0.0)
    assert out["terminal"]["percentiles"]["p50"] == pytest.approx(expected)
    assert out["invested_total"] == pytest.approx(5000.0 + 24 * 250.0)
    assert len(out["fan"]["dates"]) == 25
    assert out["fan"]["dates"] == sorted(out["fan"]["dates"])


@pytest.mark.unit
def test_project_subtracts_the_fee_pro_rata_each_period():
    out = mc.project(_const(0.0004), years=1, initial=1000.0, n_paths=5, annual_fee=0.0252)
    expected = 1000.0 * (1 + 0.0004 - 0.0252 / 252) ** 252
    assert out["terminal"]["mean"] == pytest.approx(expected)
    assert out["annual_fee"] == 0.0252


@pytest.mark.unit
def test_project_annual_mean_recentres_the_sampled_returns():
    out = mc.project(_const(0.0004), years=1, initial=1000.0, n_paths=5, annual_mean=0.06)
    assert out["terminal"]["mean"] == pytest.approx(1000.0 * (1 + 0.06 / 252) ** 252)
    assert out["annual_mean_used"] == 0.06
    assert out["historical_mean"] == pytest.approx(0.0004 * 252)
    gbm = mc.project(_const(0.0004), years=1, initial=1000.0, n_paths=5, annual_mean=0.06,
                     method="gbm")
    assert gbm["terminal"]["mean"] == pytest.approx(1000.0 * math.exp(0.06), rel=1e-9)


@pytest.mark.unit
def test_project_annual_mean_moves_noisy_outcomes_in_the_right_direction():
    r = _noise(1500, vol=0.01)
    low = mc.project(r, years=5, n_paths=1500, seed=3, annual_mean=0.02)
    high = mc.project(r, years=5, n_paths=1500, seed=3, annual_mean=0.10)
    assert high["terminal"]["percentiles"]["p50"] > low["terminal"]["percentiles"]["p50"]
    # same seed, same shape: the gap is the compounding of the 8 points of mean
    ratio = high["terminal"]["percentiles"]["p50"] / low["terminal"]["percentiles"]["p50"]
    assert ratio == pytest.approx(math.exp(0.08 * 5), rel=0.02)


@pytest.mark.unit
def test_project_prob_loss_is_zero_for_gains_and_one_for_losses():
    up = mc.project(_const(0.0003), years=2, initial=1000.0, monthly_contribution=50.0, n_paths=20)
    down = mc.project(_const(-0.0005), years=2, initial=1000.0, monthly_contribution=50.0,
                      n_paths=20)
    flat = mc.project(_const(0.0), years=1, initial=1000.0, n_paths=20)
    assert up["prob_loss"] == 0.0 and down["prob_loss"] == 1.0
    assert flat["prob_loss"] == 0.0  # ending exactly at what was paid in is not a loss


@pytest.mark.unit
def test_project_prob_target_only_when_a_target_is_given():
    base = {"years": 1, "initial": 1000.0, "n_paths": 10}
    assert "prob_target" not in mc.project(_const(0.0004), **base)
    final = 1000.0 * 1.0004**252
    assert mc.project(_const(0.0004), target=final * 0.99, **base)["prob_target"] == 1.0
    assert mc.project(_const(0.0004), target=final * 1.01, **base)["prob_target"] == 0.0


@pytest.mark.unit
def test_project_percentiles_are_ordered_and_drawdowns_negative():
    out = mc.project(_noise(1500), years=5, monthly_contribution=100.0, n_paths=500, seed=7)
    fan = out["fan"]
    for i in range(len(fan["dates"])):
        values = [fan[k][i] for k in ("p5", "p25", "p50", "p75", "p95")]
        assert values == sorted(values)
    t = out["terminal"]["percentiles"]
    assert t["p5"] <= t["p25"] <= t["p50"] <= t["p75"] <= t["p95"]
    assert t["p5"] < t["p95"]
    dd = out["max_drawdown"]
    assert dd["p95"] <= dd["median"] <= 0.0
    assert 0.0 <= out["prob_loss"] <= 1.0
    assert out["fan"]["p50"][-1] == pytest.approx(t["p50"])


@pytest.mark.unit
def test_project_drawdown_is_measured_on_a_unit_index_so_contributions_do_not_hide_it():
    out = mc.project(_const(-0.001), years=1, initial=100.0, monthly_contribution=10_000.0,
                     n_paths=5)
    assert out["max_drawdown"]["median"] == pytest.approx(0.999**252 - 1.0, abs=1e-6)


@pytest.mark.unit
def test_project_is_reproducible_and_json_safe():
    r = _noise(1200)
    a = mc.project(r, years=3, monthly_contribution=50.0, n_paths=200, seed=4, target=20_000)
    b = mc.project(r, years=3, monthly_contribution=50.0, n_paths=200, seed=4, target=20_000)
    c = mc.project(r, years=3, monthly_contribution=50.0, n_paths=200, seed=5, target=20_000)
    assert a == b and a != c
    json.dumps(a, allow_nan=False)
    assert all(isinstance(d, str) for d in a["fan"]["dates"])
    assert a["label"].startswith("Stima")


@pytest.mark.unit
def test_project_assumptions_are_italian_sentences_that_state_the_method_and_limits():
    out = mc.project(_noise(1200), years=3, n_paths=100, block=10, annual_fee=0.002,
                     annual_mean=0.05)
    text = " ".join(out["assumptions"])
    assert isinstance(out["assumptions"], list) and len(out["assumptions"]) >= 5
    assert all(isinstance(s, str) and s.endswith(".") for s in out["assumptions"])
    assert "blocchi di 10" in text and "Periodo campione" in text
    assert "5,0%" in text and "scelto da te" in text
    assert "0,20%" in text
    assert "futuro può essere diverso" in text and "non una previsione" in text
    gbm = mc.project(_noise(1200), years=1, n_paths=10, method="gbm")
    assert "browniano" in " ".join(gbm["assumptions"])
    assert "storica del campione" in " ".join(gbm["assumptions"])


@pytest.mark.unit
def test_project_flags_a_high_historical_mean_but_not_a_prudent_one():
    hot = _const(0.001, 1000)  # 25% a year
    flagged = mc.project(hot, years=1, n_paths=5)
    assert any("molto alto" in w for w in flagged["warnings"])
    assert not mc.project(hot, years=1, n_paths=5, annual_mean=0.05)["warnings"]
    assert not mc.project(_const(0.0003, 1000), years=1, n_paths=5)["warnings"]
    short = mc.project(_const(0.0003, 300), years=1, n_paths=5)
    assert any("meno di tre anni" in w for w in short["warnings"])


@pytest.mark.unit
def test_project_rejects_unusable_input():
    r = _noise(500)
    with pytest.raises(ValueError, match="Metodo"):
        mc.project(r, method="magia")
    with pytest.raises(ValueError, match="almeno"):
        mc.project(r.iloc[:10])
    with pytest.raises(ValueError, match="anni"):
        mc.project(r, years=0)
    with pytest.raises(ValueError, match="negativi"):
        mc.project(r, initial=-1.0)


@pytest.mark.unit
def test_project_two_thousand_paths_over_ten_years_is_fast():
    r = _noise(1500)
    start = time.perf_counter()
    out = mc.project(r, years=10, monthly_contribution=200.0, n_paths=2000, seed=1)
    assert time.perf_counter() - start < 3.0
    assert out["periods"] == 2520 and len(out["fan"]["dates"]) == 121


# --- project_portfolio --------------------------------------------------------------------


@pytest.mark.unit
def test_project_portfolio_of_one_asset_equals_project():
    r = _noise(1200)
    df = pd.DataFrame({"A": r, "B": _noise(1200, seed=9)})
    solo = mc.project_portfolio(df, {"A": 1.0}, years=2, n_paths=100, seed=3)
    plain = mc.project(r, years=2, n_paths=100, seed=3)
    assert solo["terminal"] == plain["terminal"] and solo["fan"] == plain["fan"]


@pytest.mark.unit
def test_project_portfolio_uses_joint_draws_so_a_perfect_hedge_has_no_risk():
    a = _noise(1200, drift=0.0, vol=0.01)
    df = pd.DataFrame({"A": a, "B": -a})
    out = mc.project_portfolio(df, {"A": 0.5, "B": 0.5}, years=1, initial=1000.0, n_paths=50)
    assert out["terminal"]["percentiles"]["p5"] == pytest.approx(1000.0)
    assert out["terminal"]["percentiles"]["p95"] == pytest.approx(1000.0)
    assert out["max_drawdown"]["median"] == pytest.approx(0.0, abs=1e-12)


@pytest.mark.unit
def test_project_portfolio_is_the_weighted_sum_of_jointly_bootstrapped_paths():
    df = pd.DataFrame({"A": _noise(500, seed=1), "B": _noise(500, seed=2, vol=0.02)})
    w = np.array([0.7, 0.3])
    joint = mc.bootstrap_paths(df, 50, n_paths=40, block=10, seed=6) @ w
    alone = mc.bootstrap_paths(pd.Series(df.to_numpy() @ w, index=df.index), 50, n_paths=40,
                               block=10, seed=6)
    assert np.allclose(joint, alone)


@pytest.mark.unit
def test_project_portfolio_normalises_weights_and_reports_the_mix():
    df = pd.DataFrame({"A": _const(0.0004), "B": _const(0.0004)})
    big = mc.project_portfolio(df, {"A": 1.0, "B": 1.0}, years=1, initial=1000.0, n_paths=5)
    assert big["terminal"]["mean"] == pytest.approx(1000.0 * 1.0004**252)
    half = mc.project_portfolio(df, {"A": 0.5}, years=1, initial=1000.0, n_paths=5)
    assert half["terminal"]["mean"] == pytest.approx(1000.0 * (1 + 0.0002) ** 252)
    assert any("Composizione" in s and "liquidità" in s for s in half["assumptions"])
    assert any("A 100%" in s and "B 0%" not in s for s in
               mc.project_portfolio(df, {"A": 1.0, "B": 0.0}, n_paths=5)["assumptions"])
    json.dumps(half, allow_nan=False)


@pytest.mark.unit
def test_project_portfolio_rejects_bad_weights_and_arguments():
    df = pd.DataFrame({"A": _noise(300)})
    with pytest.raises(ValueError, match="Mancano"):
        mc.project_portfolio(df, {"Z": 1.0})
    with pytest.raises(ValueError, match="pesi"):
        mc.project_portfolio(df, {"A": 0.0})
    with pytest.raises(TypeError, match="riconosciuti"):
        mc.project_portfolio(df, {"A": 1.0}, bogus=1)


# --- review additions ---------------------------------------------------------------------


@pytest.mark.unit
def test_project_explains_that_the_typical_path_grows_less_than_the_mean():
    r = _noise(3000, seed=11, drift=0.0002, vol=0.015)
    out = mc.project(r, years=20, initial=10_000.0, n_paths=3000, seed=2, annual_mean=0.06)
    text = " ".join(out["assumptions"])
    assert "mediana" in text and "aritmetica" in text
    sigma = out["historical_volatility"]
    typical = math.exp(0.06 - 0.5 * sigma**2) - 1.0
    assert f"{typical * 100:.1f}%".replace(".", ",") in text
    realised = (out["terminal"]["percentiles"]["p50"] / 10_000.0) ** (1 / 20) - 1.0
    assert realised == pytest.approx(typical, abs=0.006)
    assert realised < 0.06


@pytest.mark.unit
def test_project_portfolio_rejects_weights_that_are_not_numbers():
    df = pd.DataFrame({"A": _noise(300), "B": _noise(300, seed=4)})
    with pytest.raises(ValueError, match="pesi"):
        mc.project_portfolio(df, {"A": float("nan"), "B": 0.5})
    with pytest.raises(ValueError, match="pesi"):
        mc.project_portfolio(df, {"A": float("inf")})
