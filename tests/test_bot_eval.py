"""Tests of the acceptance criteria and the backtest helpers (tradingagents/quant/bot_eval.py)."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from tradingagents.quant.bot_eval import (
    VERDICT_FAIL,
    VERDICT_NOT_READY,
    VERDICT_PASS,
    VixFilterRule,
    evaluate_criteria,
    percentile_of,
    random_probabilities,
    random_summary,
    verdict_of,
    vix_before,
)

# --------------------------------------------------------------------------------------
# A set of measurements that passes every criterion; tests change one thing at a time
# --------------------------------------------------------------------------------------


def good_period(**over):
    m = {
        "n_trades": 150, "excess_pct": 0.002, "cagr": 0.03, "market_cagr_matched": 0.02,
        "max_drawdown": 0.05, "profit_factor": 1.5, "pnl_eur": 80.0,
        "by_instrument": {f"T{i}": {"n_trades": 10, "pnl_eur": 5.0} for i in range(5)},
    }
    m.update(over)
    return m


def good_inputs(**over):
    kw = {
        "train": good_period(), "test": good_period(),
        "stress_train": good_period(pnl_eur=40.0), "stress_test": good_period(pnl_eur=40.0),
        "yearly_pnl": [10.0, -5.0, 20.0, 15.0, -10.0, 8.0, 12.0, 6.0, -3.0, 9.0],
        "random_percentile": 90.0,
        "grid_pnl": [10.0] * 9,
    }
    kw.update(over)
    return kw


def run(**over):
    return evaluate_criteria(**good_inputs(**over))


def crit(result, cid):
    return next(c for c in result["criteria"] if c["id"] == cid)


def passed(result, cid):
    return crit(result, cid)["passed"]


def test_all_good_is_pass_and_lists_every_criterion():
    r = run()
    assert [c["id"] for c in r["criteria"]] == ["1a", "1b", "2", "3", "4", "5", "6", "7", "8", "9"]
    assert r["verdict"] == VERDICT_PASS == "PASS"
    assert r["failed"] == []
    for c in r["criteria"]:
        assert c["passed"] is True
        assert c["description"] and c["threshold"] and isinstance(c["values"], dict)


# --------------------------------------------------------------------------------------
# Criterion 1a / 1b
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("value,expected", [(1e-9, True), (0.0, False), (-1e-9, False), (math.nan, False)])
def test_1a_excess_must_be_strictly_positive_in_train_and_test(value, expected):
    assert passed(run(train=good_period(excess_pct=value)), "1a") is expected
    assert passed(run(test=good_period(excess_pct=value)), "1a") is expected


def test_1a_reports_both_values():
    v = crit(run(train=good_period(excess_pct=0.01), test=good_period(excess_pct=0.02)), "1a")["values"]
    assert v == {"train": 0.01, "test": 0.02}


@pytest.mark.parametrize("cagr,market,expected", [
    (0.0301, 0.03, True), (0.03, 0.03, False), (0.0299, 0.03, False), (math.nan, 0.03, False),
    (0.01, math.nan, False),
])
def test_1b_bot_cagr_must_beat_matched_market_in_both_periods(cagr, market, expected):
    m = good_period(cagr=cagr, market_cagr_matched=market)
    assert passed(run(train=m), "1b") is expected
    assert passed(run(test=m), "1b") is expected


def test_1b_missing_market_figure_fails():
    m = good_period()
    del m["market_cagr_matched"]
    assert passed(run(test=m), "1b") is False


# --------------------------------------------------------------------------------------
# Criterion 2: yearly out-of-sample
# --------------------------------------------------------------------------------------


def yearly(positive, worst=-1.0, n=10, others=1.0):
    """``n`` years with ``positive`` of them positive; the worst is ``worst``."""
    v = [others] * positive + [worst] * 1 + [-0.5] * (n - positive - 1)
    return v


def test_2_six_positive_years_pass_five_fail():
    ok = [5.0] * 6 + [-1.0] * 4
    ko = [5.0] * 5 + [-1.0] * 5
    assert passed(run(yearly_pnl=ok), "2") is True
    assert passed(run(yearly_pnl=ko), "2") is False
    assert crit(run(yearly_pnl=ok), "2")["values"]["positive_years"] == 6
    assert crit(run(yearly_pnl=ok), "2")["values"]["n_years"] == 10


def test_2_zero_is_not_a_positive_year():
    assert passed(run(yearly_pnl=[5.0] * 5 + [0.0] + [-1.0] * 4), "2") is False


@pytest.mark.parametrize("worst,expected", [(-60.0, True), (-59.99, True), (-60.01, False)])
def test_2_worst_year_limit_is_minus_60_on_1000(worst, expected):
    years = [60.0] * 7 + [10.0, 10.0, worst]
    assert passed(run(yearly_pnl=years), "2") is expected


def test_2_worst_year_limit_scales_with_the_budget():
    years = [60.0] * 7 + [10.0, 10.0, -30.0]
    assert passed(run(yearly_pnl=years, budget_eur=500.0), "2") is True
    assert passed(run(yearly_pnl=years[:-1] + [-30.01], budget_eur=500.0), "2") is False


def test_2_sum_without_best_year_must_be_positive():
    years = [100.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, -10.0, -10.0, -10.0]  # the rest sums to -24
    r = run(yearly_pnl=years)
    assert crit(r, "2")["values"]["sum_without_best"] == pytest.approx(-24.0)
    assert passed(r, "2") is False


def test_2_sum_without_best_exactly_zero_fails_and_slightly_positive_passes():
    base = [50.0, 10.0, 10.0, 10.0, 10.0, 10.0, 10.0, -20.0, -20.0, -20.0]  # rest sums to 0
    assert crit(run(yearly_pnl=base), "2")["values"]["sum_without_best"] == pytest.approx(0.0)
    assert passed(run(yearly_pnl=base), "2") is False
    better = [50.0, 10.0, 10.0, 10.0, 10.0, 10.0, 10.0, -20.0, -20.0, -19.99]
    assert passed(run(yearly_pnl=better), "2") is True


def test_2_no_years_fails():
    r = run(yearly_pnl=[])
    assert passed(r, "2") is False
    assert crit(r, "2")["values"]["n_years"] == 0


# --------------------------------------------------------------------------------------
# Criteria 3-5
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("dd,expected", [(0.10, True), (0.0999, True), (0.1001, False), (math.nan, False)])
def test_3_drawdown_at_most_10_percent_in_each_period(dd, expected):
    assert passed(run(train=good_period(max_drawdown=dd)), "3") is expected
    assert passed(run(test=good_period(max_drawdown=dd)), "3") is expected


@pytest.mark.parametrize("n,expected", [(100, True), (99, False), (101, True), (0, False)])
def test_4_at_least_100_trades_in_each_period(n, expected):
    assert passed(run(train=good_period(n_trades=n)), "4") is expected
    assert passed(run(test=good_period(n_trades=n)), "4") is expected


def test_4_nan_trades_fail_and_report_zero():
    r = run(test=good_period(n_trades=math.nan))
    assert passed(r, "4") is False
    assert crit(r, "4")["values"]["test"] == 0


@pytest.mark.parametrize("pf,expected", [
    (1.3, True), (1.2999, False), (1.3001, True), (math.inf, True), (math.nan, False), (0.0, False),
])
def test_5_profit_factor_in_test_at_least_1_3(pf, expected):
    assert passed(run(test=good_period(profit_factor=pf)), "5") is expected


def test_5_looks_only_at_the_test_period():
    assert passed(run(train=good_period(profit_factor=0.5)), "5") is True


# --------------------------------------------------------------------------------------
# Criterion 6 and the percentile
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("pct,expected", [(75.0, True), (74.99, False), (100.0, True), (math.nan, False)])
def test_6_random_percentile_at_least_75(pct, expected):
    assert passed(run(random_percentile=pct), "6") is expected


def test_percentile_of_counts_ties_as_half():
    samples = [1.0, 2.0, 3.0, 4.0]
    assert percentile_of(2.5, samples) == pytest.approx(50.0)
    assert percentile_of(0.0, samples) == pytest.approx(0.0)
    assert percentile_of(5.0, samples) == pytest.approx(100.0)
    assert percentile_of(3.0, samples) == pytest.approx(100 * (2 + 0.5) / 4)
    assert percentile_of(3.0, [3.0, 3.0]) == pytest.approx(50.0)


def test_percentile_of_ignores_nan_samples_and_handles_empty():
    assert percentile_of(2.5, [1.0, math.nan, 2.0, 3.0, 4.0]) == pytest.approx(50.0)
    assert math.isnan(percentile_of(1.0, []))
    assert math.isnan(percentile_of(math.nan, [1.0, 2.0]))


def test_percentile_of_on_200_ranked_values():
    samples = list(range(200))
    assert percentile_of(149.5, samples) == pytest.approx(75.0)  # 150 of 200 below
    assert percentile_of(150, samples) == pytest.approx(100 * (150 + 0.5) / 200)


def test_random_summary_fields():
    s = random_summary([1.0, 2.0, 3.0, 4.0, 5.0])
    assert s["n"] == 5 and s["min"] == 1.0 and s["max"] == 5.0 and s["median"] == 3.0
    assert s["p75"] == pytest.approx(4.0) and s["p90"] == pytest.approx(4.6)
    assert random_summary([])["n"] == 0


# --------------------------------------------------------------------------------------
# Criterion 7: breadth
# --------------------------------------------------------------------------------------


def instruments(pos, neg, small=0):
    d = {f"P{i}": {"n_trades": 5, "pnl_eur": 1.0} for i in range(pos)}
    d.update({f"N{i}": {"n_trades": 5, "pnl_eur": -1.0} for i in range(neg)})
    d.update({f"S{i}": {"n_trades": 4, "pnl_eur": -50.0} for i in range(small)})
    return d


def test_7_sixty_percent_positive_passes_below_fails():
    assert passed(run(test=good_period(by_instrument=instruments(3, 2))), "7") is True   # 60%
    assert passed(run(test=good_period(by_instrument=instruments(5, 4))), "7") is False  # 55.6%
    assert passed(run(test=good_period(by_instrument=instruments(6, 4))), "7") is True   # 60%
    assert passed(run(test=good_period(by_instrument=instruments(2, 3))), "7") is False  # 40%


def test_7_instruments_with_fewer_than_5_trades_are_ignored():
    r = run(test=good_period(by_instrument=instruments(3, 2, small=6)))
    assert passed(r, "7") is True
    v = crit(r, "7")["values"]
    assert v["n_eligible"] == 5 and v["n_positive"] == 3 and v["share"] == pytest.approx(0.6)


def test_7_zero_pnl_is_not_positive():
    by = {f"Z{i}": {"n_trades": 6, "pnl_eur": 0.0} for i in range(5)}
    assert passed(run(test=good_period(by_instrument=by)), "7") is False


def test_7_no_instrument_with_5_trades_fails():
    assert passed(run(test=good_period(by_instrument={"A": {"n_trades": 4, "pnl_eur": 9.0}})), "7") is False
    assert passed(run(test=good_period(by_instrument={})), "7") is False


# --------------------------------------------------------------------------------------
# Criterion 8: grid robustness
# --------------------------------------------------------------------------------------


def test_8_at_least_6_of_9_grid_points_positive():
    assert passed(run(grid_pnl=[1.0] * 6 + [-1.0] * 3), "8") is True
    assert passed(run(grid_pnl=[1.0] * 5 + [-1.0] * 4), "8") is False
    assert passed(run(grid_pnl=[1.0] * 6 + [0.0] * 3), "8") is True
    assert passed(run(grid_pnl=[1.0] * 5 + [0.0] * 4), "8") is False  # zero is not positive
    assert passed(run(grid_pnl=[1.0] * 5 + [math.nan] * 4), "8") is False
    r = run(grid_pnl=[1.0] * 7 + [-1.0] * 2)
    assert crit(r, "8")["values"] == {"n_positive": 7, "n_points": 9}


# --------------------------------------------------------------------------------------
# Criterion 9: stress
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("pnl,expected", [(0.01, True), (0.0, False), (-0.01, False), (math.nan, False)])
def test_9_stress_pnl_positive_in_train_and_test(pnl, expected):
    assert passed(run(stress_train=good_period(pnl_eur=pnl)), "9") is expected
    assert passed(run(stress_test=good_period(pnl_eur=pnl)), "9") is expected


def test_9_uses_the_stress_inputs_not_the_judged_scenario():
    r = run(train=good_period(pnl_eur=-50.0), test=good_period(pnl_eur=-50.0))
    assert passed(r, "9") is True


# --------------------------------------------------------------------------------------
# Verdict
# --------------------------------------------------------------------------------------


def test_verdict_not_ready_when_only_9_fails():
    r = run(stress_test=good_period(pnl_eur=-1.0))
    assert r["failed"] == ["9"]
    assert r["verdict"] == VERDICT_NOT_READY == "NON PRONTO PER IL REALE"


@pytest.mark.parametrize("change,failing", [
    ({"train": good_period(excess_pct=-0.1)}, "1a"),
    ({"test": good_period(cagr=0.0)}, "1b"),
    ({"yearly_pnl": [1.0] * 5 + [-1.0] * 5}, "2"),
    ({"test": good_period(max_drawdown=0.2)}, "3"),
    ({"train": good_period(n_trades=10)}, "4"),
    ({"test": good_period(profit_factor=1.0)}, "5"),
    ({"random_percentile": 10.0}, "6"),
    ({"test": good_period(by_instrument=instruments(1, 4))}, "7"),
    ({"grid_pnl": [1.0] * 5 + [-1.0] * 4}, "8"),
])
def test_verdict_fail_when_any_of_1_to_8_fails(change, failing):
    r = run(**change)
    assert failing in r["failed"]
    assert r["verdict"] == VERDICT_FAIL == "FAIL"


def test_verdict_fail_wins_over_a_failed_9():
    r = run(random_percentile=10.0, stress_train=good_period(pnl_eur=-5.0))
    assert set(r["failed"]) == {"6", "9"}
    assert r["verdict"] == VERDICT_FAIL


def test_verdict_of_works_on_a_bare_list():
    mk = lambda cid, ok: {"id": cid, "passed": ok}  # noqa: E731
    ids = ["1a", "1b", "2", "3", "4", "5", "6", "7", "8"]
    assert verdict_of([mk(i, True) for i in ids] + [mk("9", True)]) == VERDICT_PASS
    assert verdict_of([mk(i, True) for i in ids] + [mk("9", False)]) == VERDICT_NOT_READY
    assert verdict_of([mk(i, i != "5") for i in ids] + [mk("9", True)]) == VERDICT_FAIL
    assert verdict_of([mk(i, True) for i in ids]) == VERDICT_NOT_READY  # no stress result: not proven


def test_empty_measurements_never_pass():
    r = evaluate_criteria(train={}, test={}, stress_train={}, stress_test={}, yearly_pnl=[],
                          random_percentile=math.nan, grid_pnl=[])
    assert r["verdict"] == VERDICT_FAIL
    assert all(not c["passed"] for c in r["criteria"])


# --------------------------------------------------------------------------------------
# Random-control probabilities
# --------------------------------------------------------------------------------------


def prepared_frame(bb, dip):
    idx = pd.bdate_range("2024-01-01", periods=len(bb))
    return pd.DataFrame({"bb_signal": bb, "dip_signal": dip}, index=idx)


def test_random_probabilities_are_the_ratio_in_the_window():
    f = prepared_frame([True, False, False, True, False, False, False, False],
                       [True, True, False, True, True, True, False, False])
    p = random_probabilities({"A": f}, f.index[0], f.index[-1])
    assert p["A"] == pytest.approx(2 / 5)


def test_random_probabilities_respect_the_window_and_cap_and_empty_pool():
    f = prepared_frame([True, True, False, False], [True, True, True, True])
    assert random_probabilities({"A": f}, f.index[2], f.index[3])["A"] == 0.0  # no raw signal there
    assert random_probabilities({"A": f}, f.index[0], f.index[1])["A"] == 1.0
    none = prepared_frame([False] * 4, [False] * 4)
    assert random_probabilities({"B": none}, none.index[0], none.index[-1])["B"] == 0.0
    odd = prepared_frame([True, True], [True, False])  # raw > eligible cannot exceed 1
    assert random_probabilities({"C": odd}, odd.index[0], odd.index[-1])["C"] == 1.0


# --------------------------------------------------------------------------------------
# VIX wrapper
# --------------------------------------------------------------------------------------


def vix_series():
    idx = pd.to_datetime(["2024-03-01", "2024-03-04", "2024-03-05", "2024-03-06"])
    return pd.Series([20.0, 35.0, 18.0, 40.0], index=idx)


def test_vix_before_is_strictly_before_the_date():
    v = vix_series()
    assert vix_before(v, "2024-03-05") == 35.0   # not the 18 of the same day
    assert vix_before(v, "2024-03-06") == 18.0
    assert vix_before(v, "2024-03-02") == 20.0   # weekend: last available date
    assert vix_before(v, "2024-03-07") == 40.0
    assert math.isnan(vix_before(v, "2024-03-01"))  # nothing earlier


def test_vix_before_ignores_nan_and_unsorted_input():
    idx = pd.to_datetime(["2024-03-04", "2024-03-01", "2024-03-05"])
    v = pd.Series([35.0, 20.0, np.nan], index=idx)
    assert vix_before(v, "2024-03-06") == 35.0


class _Rule:
    def __init__(self):
        self.calls = []

    def prepare(self, ohlcv):
        return ohlcv

    def candidates(self, frames, date):
        self.calls.append(date)
        return ["cand"]

    def exit_reason(self, row, position):
        return "media"


def test_vix_filter_blocks_only_when_the_previous_close_is_above_30():
    w = VixFilterRule(_Rule(), vix_series(), limit=30.0)
    d = pd.Timestamp
    assert w.candidates({}, d("2024-03-04")) == ["cand"]   # previous VIX 20
    assert w.candidates({}, d("2024-03-05")) == []         # previous VIX 35 (blocked)
    assert w.candidates({}, d("2024-03-06")) == ["cand"]   # previous VIX 18
    assert w.candidates({}, d("2024-03-07")) == []         # previous VIX 40
    assert w.candidates({}, d("2024-03-01")) == ["cand"]   # unknown VIX: not blocked
    assert w.blocked_days == {d("2024-03-05"), d("2024-03-07")}


def test_vix_filter_threshold_is_strict():
    idx = pd.to_datetime(["2024-03-01", "2024-03-04"])
    w = VixFilterRule(_Rule(), pd.Series([30.0, 30.01], index=idx), limit=30.0)
    assert w.candidates({}, pd.Timestamp("2024-03-04")) == ["cand"]  # previous 30.0 is not above
    assert w.candidates({}, pd.Timestamp("2024-03-05")) == []        # previous 30.01


def test_vix_filter_never_uses_the_value_of_the_decision_day():
    # the VIX of the decision day is 99 but is only known after the decision
    idx = pd.to_datetime(["2024-03-01", "2024-03-04"])
    w = VixFilterRule(_Rule(), pd.Series([10.0, 99.0], index=idx))
    assert w.candidates({}, pd.Timestamp("2024-03-04")) == ["cand"]
    # and a future spike does not matter either
    spike = pd.Series([10.0, 10.0, 99.0], index=pd.to_datetime(["2024-03-01", "2024-03-04", "2024-03-20"]))
    w2 = VixFilterRule(_Rule(), spike)
    assert w2.candidates({}, pd.Timestamp("2024-03-05")) == ["cand"]


def test_vix_filter_delegates_prepare_and_exit_and_skips_the_vix_lookup_without_candidates():
    inner = _Rule()
    w = VixFilterRule(inner, vix_series())
    df = pd.DataFrame({"Close": [1.0]})
    assert w.prepare(df) is df
    assert w.exit_reason(None, None) == "media"
    inner.candidates = lambda frames, date: []
    assert w.candidates({}, pd.Timestamp("2024-03-05")) == []
    assert w.blocked_days == set()
