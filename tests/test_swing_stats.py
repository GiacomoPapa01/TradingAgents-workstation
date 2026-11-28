"""Test delle statistiche della ricerca swing (research/swing_stats.py, docs/PREREG_SWING.md sezione 6).

Solo dati SINTETICI piccoli e costruiti a mano, con esiti calcolati a mano o con un'implementazione
ingenua e indipendente (cicli espliciti). Nessuna rete, nessun broker, nessun LLM, nessun dato reale.
"""

from __future__ import annotations

import math
from statistics import NormalDist

import numpy as np
import pandas as pd
import pytest

from research import swing_engine as se, swing_stats as ss

PHI = NormalDist().cdf
HAND_D = np.array([0.011, -0.009, 0.011, -0.009])  # media 0,001; scarti +-0,01; T = 4
TRIALS40 = [-0.05] * 20 + [0.05] * 20  # gli SR giornalieri delle 40 prove (A2)


# --------------------------------------------------------------------------------------
# DSR (6.2)
# --------------------------------------------------------------------------------------


def test_expected_max_factor_matches_the_values_quoted_in_the_prereg():
    assert ss.expected_max_sr_factor(40) == pytest.approx(2.19, abs=0.005)
    assert ss.expected_max_sr_factor(54) == pytest.approx(2.31, abs=0.01)


def test_deflated_sharpe_by_hand_on_a_four_point_series():
    # SR = 0,001 / (0,01 sqrt(4/3)) = 0,0866; kurt = 1 e skew = 0 (due punti simmetrici);
    # rho_1..3 = -0,75, 0,5, -0,25 => VIF < 1 => 1 e T_eff = 4;
    # 40 prove: 20 con SR = -0,05 e 20 con SR = +0,05 => V (ddof=1) = 40 x 0,0025 / 39 = 0,0025641
    # => SR0 = sqrt(0,0025641) x 2,1895 = 0,11087;
    # z = (0,0866 - 0,11087) x sqrt(3) / sqrt(1) = -0,0420; DSR = Phi(z) = 0,483
    out = ss.deflated_sharpe(HAND_D, TRIALS40, N=40)
    assert out["sr"] == pytest.approx(0.001 / (0.01 * math.sqrt(4 / 3)))
    assert out["var_trials"] == pytest.approx(0.1 / 39)
    assert out["vif"] == 1.0 and out["t_eff"] == 4.0 and out["T"] == 4 and out["N"] == 40
    assert out["skew"] == pytest.approx(0.0, abs=1e-12) and out["kurt"] == pytest.approx(1.0)
    assert out["sr0"] == pytest.approx(0.110869, abs=1e-4)
    assert out["z"] == pytest.approx(-0.04203, abs=5e-4)
    assert out["dsr"] == pytest.approx(0.4832, abs=1e-3)


def test_autocorrelation_inflation_matches_a_naive_loop_implementation():
    rng = np.random.default_rng(3)
    e = rng.normal(0, 0.01, 600)
    d = np.zeros(600)
    for t in range(1, 600):  # AR(1) con rho = 0,4: VIF atteso > 1
        d[t] = 0.4 * d[t - 1] + e[t]
    d += 0.0003
    m = sum(d) / len(d)
    den = sum((x - m) ** 2 for x in d)
    naive = 1.0
    for j in range(1, 21):
        rho = sum((d[t] - m) * (d[t + j] - m) for t in range(len(d) - j)) / den
        naive += 2.0 * (1.0 - j / 21.0) * rho
    assert naive > 1.5
    assert ss.variance_inflation(d) == pytest.approx(max(1.0, naive), rel=1e-12)
    out = ss.deflated_sharpe(d, rng.normal(0, 0.01, 40), N=40)
    assert out["t_eff"] == pytest.approx(600 / naive)


def test_variance_inflation_never_below_one_for_negative_autocorrelation():
    alt = np.tile([0.01, -0.01], 100) + 0.0005
    assert ss.autocorr(alt, 1) < -0.9 and ss.variance_inflation(alt) == 1.0


def test_dsr_is_high_for_a_strong_effect_and_low_when_trials_are_noisy():
    rng = np.random.default_rng(1)
    d = rng.normal(0.0012, 0.01, 3500)  # SR giornaliero ~ 0,12 (annuo ~ 1,9)
    calm = ss.deflated_sharpe(d, rng.normal(0.0, 0.01, 40), N=40)  # V piccola: SR0 ~ 0,02
    wild = ss.deflated_sharpe(d, rng.normal(0.0, 0.08, 40), N=40)  # V grande: SR0 ~ 0,17
    assert calm["dsr"] > 0.99 and wild["dsr"] < 0.5
    trials = rng.normal(0, 0.03, 40)
    sens = ss.deflated_sharpe(d, trials, N=40, sensitivity_N=54)
    base = ss.deflated_sharpe(d, trials, N=40)
    assert sens["sr0"] == base["sr0"] and sens["dsr"] == base["dsr"]  # gli esiti decisivi non cambiano
    assert sens["sensitivity"]["N"] == 54 and sens["sensitivity"]["sr0"] > base["sr0"]  # 2,31 > 2,19


def test_dsr_handles_flat_series_without_crashing():
    out = ss.deflated_sharpe(np.zeros(50), TRIALS40, N=40)
    assert math.isnan(out["dsr"])


def test_probabilistic_sharpe_by_hand():
    out = ss.probabilistic_sharpe(HAND_D)  # z = SR sqrt(T_eff - 1) = 0,0866 x 1,732 = 0,15
    assert out["z"] == pytest.approx(0.15, abs=1e-6)
    assert out["psr"] == pytest.approx(PHI(0.15))


# --------------------------------------------------------------------------------------
# Bootstrap stazionario (10.6)
# --------------------------------------------------------------------------------------


def naive_bootstrap(T, B, L, key):
    rng = np.random.default_rng(np.random.SeedSequence([20261127, *key]))
    out = []
    for _ in range(B):
        starts = rng.integers(0, T, size=T)
        u = rng.random(size=T)
        idx = [int(starts[0])]
        for j in range(1, T):
            idx.append(int(starts[j]) if u[j] < 1.0 / L else (idx[-1] + 1) % T)
        out.append(idx)
    return np.array(out)


def test_stationary_bootstrap_matches_the_sequential_algorithm_exactly():
    got = ss.stationary_bootstrap_indices(50, 7, 5, (2, 0, 0, 3))
    np.testing.assert_array_equal(got, naive_bootstrap(50, 7, 5, (2, 0, 0, 3)))
    assert got.shape == (7, 50) and got.min() >= 0 and got.max() < 50


def test_stationary_bootstrap_is_deterministic_and_seed_sensitive():
    a = ss.stationary_bootstrap_indices(80, 5, 20, (2, 0, 0, 3))
    b = ss.stationary_bootstrap_indices(80, 5, 20, (2, 0, 0, 3))
    c = ss.stationary_bootstrap_indices(80, 5, 20, (2, 0, 0, 1))
    np.testing.assert_array_equal(a, b)
    assert not np.array_equal(a, c)


def test_stationary_bootstrap_mean_block_length_is_about_L():
    idx = ss.stationary_bootstrap_indices(2000, 20, 20, (2, 0, 0, 3)).astype(np.int64)
    cont = ((idx[:, 1:] - idx[:, :-1]) % 2000 == 1)  # continua il blocco: 1 - 1/L (+ casi a caso)
    assert cont.mean() == pytest.approx(1 - 1 / 20, abs=0.01)


# --------------------------------------------------------------------------------------
# Reality check e SPA (6.3)
# --------------------------------------------------------------------------------------


def planted(K=40, T=400, effect=0.0, seed=5):
    rng = np.random.default_rng(seed)
    D = rng.normal(0.0, 0.01, (K, T))
    D[0] += effect
    return D


def test_reality_check_finds_a_planted_effect_and_spa_agrees():
    rc = ss.reality_check(planted(effect=0.003), B=300, L=20, seed_key=(2, 0, 0, 3))
    assert rc["significant"][0] and not rc["significant"][1:].any()
    assert rc["p_spa"] <= 0.05 and rc["t"][0] > rc["crit_maxt"]


def test_reality_check_does_not_reject_pure_noise_and_is_deterministic():
    D = planted(effect=0.0, seed=17)
    a = ss.reality_check(D, B=300, L=20, seed_key=(2, 0, 0, 3))
    b = ss.reality_check(D, B=300, L=20, seed_key=(2, 0, 0, 3))
    assert not a["significant"].any() and a["p_spa"] > 0.05
    assert a["p_spa"] == b["p_spa"] and a["crit_maxt"] == b["crit_maxt"]
    np.testing.assert_array_equal(a["t"], b["t"])


def test_reality_check_statistics_follow_the_formulas_of_6_3():
    D = planted(K=40, T=120, effect=0.001, seed=9)
    key, B, L = (2, 0, 0, 3), 50, 10
    rc = ss.reality_check(D, B=B, L=L, seed_key=key)
    idx = naive_bootstrap(120, B, L, key)
    dbar = D.mean(axis=1)
    star = np.array([[D[k, i].mean() for k in range(40)] for i in idx])  # (B, K)
    omega = np.sqrt(np.mean((math.sqrt(120) * (star - dbar)) ** 2, axis=0))
    t = math.sqrt(120) * dbar / omega
    m_star = (math.sqrt(120) * (star - dbar) / omega).max(axis=1)
    np.testing.assert_allclose(rc["omega"], omega, rtol=1e-12)
    np.testing.assert_allclose(rc["t"], t, rtol=1e-12)
    assert rc["crit_maxt"] == pytest.approx(np.quantile(m_star, 0.95))
    keep = dbar >= -(omega / math.sqrt(120)) * math.sqrt(2 * math.log(math.log(120)))
    z = star - dbar * keep
    t_star = np.maximum(0.0, (math.sqrt(120) * z / omega).max(axis=1))
    assert rc["p_spa"] == pytest.approx(np.mean(t_star >= max(0.0, t.max())))


def test_reality_check_tolerates_a_constant_series():
    D = planted(K=40, T=100)
    D[2] = 0.0
    rc = ss.reality_check(D, B=40, L=10, seed_key=(2, 0, 0, 3))
    assert rc["t"][2] == 0.0 and not rc["significant"][2]


# --------------------------------------------------------------------------------------
# C1: spostamenti circolari (6.4)
# --------------------------------------------------------------------------------------

T600 = 600
CAL = pd.bdate_range("2010-01-04", periods=T600)
ZERO = se.SwingCosts({g: se.GroupCost(0.0, 0.0, 0.0, 0.0) for g in ("G1", "G2", "G3", "G4")})


def bars(open_, close_=None):
    close_ = open_ if close_ is None else close_
    o = np.asarray(open_, dtype=float)
    c = np.asarray(close_, dtype=float)
    return pd.DataFrame({"Open": o, "High": np.maximum(o, c), "Low": np.minimum(o, c), "Close": c,
                         "Volume": 1e9}, index=CAL)


def reg(rows):
    cols = ["ticker", "group", "entry_idx", "exit_idx", "exit_type", "ret_net"]
    return pd.DataFrame(rows, columns=cols)


def step_series(jump_at=101, lo=100.0, hi=110.0):
    px = np.full(T600, lo)
    px[jump_at:] = hi
    return px


def test_c1_candidate_shifts_follow_the_prereg_on_a_600_session_calendar():
    data = {"X": bars(step_series())}
    trades = reg([("X", "G3", 100, 103, "apertura", 0.1)])
    out = ss.c1_shift_test(trades, CAL, data, ZERO, (1, 1, 1, 3))
    S = np.arange(252, 349)  # {252, ..., T - 252}: 97 valori
    assert out["R"] == 97 and len(out["shifts"]) == 97
    assert sorted(out["shifts"].tolist()) == S.tolist()  # senza ripetizione: tutti i 97
    expect = np.random.default_rng(np.random.SeedSequence([20261127, 1, 1, 1, 3])).choice(
        S, size=97, replace=False)
    np.testing.assert_array_equal(out["shifts"], expect)  # una sola chiamata rng.choice


def test_c1_real_trade_catching_a_jump_beats_every_shift():
    data = {"X": bars(step_series())}
    trades = reg([("X", "G3", 100, 103, "apertura", 0.1)])  # Open 100 -> Open 110 (+10%)
    out = ss.c1_shift_test(trades, CAL, data, ZERO, (1, 1, 1, 3))
    assert out["m_real"] == pytest.approx(0.1)
    assert np.allclose(out["m_shifts"], 0.0)  # dopo lo scalino il prezzo e' piatto
    assert out["p"] == pytest.approx(1.0 / 98.0)  # (1 + 0) / (R + 1)
    assert out["discarded_share"] == 0.0 and not out["flag_discard_over_10pct"]


def test_c1_flat_prices_give_p_equal_one_and_ties_count_as_at_least_as_good():
    data = {"X": bars(np.full(T600, 100.0))}
    trades = reg([("X", "G3", 100, 103, "apertura", 0.0)])
    out = ss.c1_shift_test(trades, CAL, data, ZERO, (1, 1, 1, 3))
    assert out["p"] == pytest.approx(1.0)  # (1 + 97) / 98


def test_c1_is_deterministic_and_seed_dependent_only_through_the_shift_draw():
    data = {"X": bars(step_series())}
    trades = reg([("X", "G3", 100, 103, "apertura", 0.1)])
    a = ss.c1_shift_test(trades, CAL, data, ZERO, (1, 2, 3, 3))
    b = ss.c1_shift_test(trades, CAL, data, ZERO, (1, 2, 3, 3))
    c = ss.c1_shift_test(trades, CAL, data, ZERO, (1, 2, 4, 3))
    np.testing.assert_array_equal(a["shifts"], b["shifts"])
    assert not np.array_equal(a["shifts"], c["shifts"]) and a["p"] == b["p"]


def test_c1_exit_type_decides_between_open_and_close_of_the_exit_day():
    data = {"X": bars(np.full(T600, 100.0), np.full(T600, 101.0))}  # chiude sempre l'1% sopra l'apertura
    open_exit = ss.c1_shift_test(reg([("X", "G3", 100, 103, "apertura", 0.0)]), CAL, data, ZERO, (1, 1, 1, 3))
    stop_exit = ss.c1_shift_test(reg([("X", "G3", 100, 103, "intraday", 0.0)]), CAL, data, ZERO, (1, 1, 1, 3))
    end_exit = ss.c1_shift_test(reg([("X", "G3", 100, 103, "fine_blocco", 0.0)]), CAL, data, ZERO, (1, 1, 1, 3))
    assert np.allclose(open_exit["m_shifts"], 0.0)
    assert np.allclose(stop_exit["m_shifts"], 0.01) and np.allclose(end_exit["m_shifts"], 0.01)


def test_c1_applies_costs_with_the_engine_formula():
    costs = se.make_costs("base")
    data = {"X": bars(np.full(T600, 100.0))}
    trades = reg([("X", "G1", 100, 103, "apertura", 0.0)])
    out = ss.c1_shift_test(trades, CAL, data, costs, (1, 1, 1, 3))
    s, q, f, fx = costs.side("G1", "X")
    expect = se.trade_economics(200.0, 100.0, 100.0, s, q, f, fx)["pnl"] / 200.0
    assert expect == pytest.approx(-0.019082, abs=2e-5)
    assert np.allclose(out["m_shifts"], expect)


def test_c1_discards_trades_that_cross_the_block_end_or_lack_a_bar():
    px = step_series()
    # trade lungo 200 sedute (e = 100, x = 300): con e' in [352, 448] sfora il blocco quando e' + 200 > 599
    trades = reg([("X", "G3", 100, 300, "apertura", 0.0)])
    out = ss.c1_shift_test(trades, CAL, {"X": bars(px)}, ZERO, (1, 1, 1, 3))
    expected = np.array([(((100 + s) % T600) + 200 > T600 - 1) for s in out["shifts"]], dtype=float)
    np.testing.assert_allclose(out["discarded_by_shift"], expected)
    assert 0.0 < out["discarded_share"] < 1.0 and np.isnan(out["m_shifts"][expected == 1.0]).all()
    # una barra mancante a e' scarta il trade spostato su quel s
    df = bars(px)
    t2 = reg([("X", "G3", 100, 103, "apertura", 0.1)])
    base = ss.c1_shift_test(t2, CAL, {"X": df}, ZERO, (1, 1, 1, 3))
    s0 = int(base["shifts"][0])
    holes = df.drop(index=CAL[100 + s0])
    out2 = ss.c1_shift_test(t2, CAL, {"X": holes}, ZERO, (1, 1, 1, 3))
    hole = 100 + s0  # la barra manca sia come ingresso (s0) sia come uscita (s0 - 3)
    expect = np.array([hole in ((100 + s) % T600, (100 + s) % T600 + 3) for s in out2["shifts"]], dtype=float)
    np.testing.assert_allclose(out2["discarded_by_shift"], expect)
    assert out2["discarded_by_shift"][0] == 1.0 and expect.sum() >= 1


def test_c1_flags_when_more_than_ten_percent_is_discarded():
    trades = reg([("X", "G3", 100, 340, "apertura", 0.0)])  # e' in [352, 448]: sfora quasi sempre
    out = ss.c1_shift_test(trades, CAL, {"X": bars(np.full(T600, 100.0))}, ZERO, (1, 1, 1, 3))
    assert out["flag_discard_over_10pct"] and out["discarded_share"] > 0.8
    ok = ss.c1_shift_test(reg([("X", "G3", 100, 103, "apertura", 0.0)]), CAL,
                          {"X": bars(np.full(T600, 100.0))}, ZERO, (1, 1, 1, 3))
    assert not ok["flag_discard_over_10pct"]


def test_c1_rejects_too_short_calendars_and_empty_registries():
    short = CAL[:400]
    df = bars(np.full(T600, 100.0)).loc[short]
    with pytest.raises(ValueError, match="troppo corto"):
        ss.c1_shift_test(reg([("X", "G3", 10, 13, "apertura", 0.0)]), short, {"X": df}, ZERO, (1, 1, 1, 3))
    with pytest.raises(ValueError, match="vuoto"):
        ss.c1_shift_test(reg([]), CAL, {}, ZERO, (1, 1, 1, 3))


def test_c1_keeps_the_concurrency_of_trades_by_shifting_all_of_them_together():
    # due trade in giorni vicini: con uno spostamento in blocco restano a distanza costante
    data = {"X": bars(step_series()), "Y": bars(step_series())}
    trades = reg([("X", "G3", 100, 103, "apertura", 0.1), ("Y", "G3", 101, 104, "apertura", 0.0)])
    out = ss.c1_shift_test(trades, CAL, data, ZERO, (1, 1, 1, 3))
    assert out["m_real"] == pytest.approx(0.05)
    assert np.allclose(out["m_shifts"], 0.0) and out["R"] == 97


# --------------------------------------------------------------------------------------
# Date del test di troncamento (10.6, scopo 3)
# --------------------------------------------------------------------------------------


def test_truncation_dates_are_seeded_unique_and_sorted():
    a = ss.truncation_dates(CAL, (3, 1, 1, 3), 200, min_index=252)
    b = ss.truncation_dates(CAL, (3, 1, 1, 3), 200, min_index=252)
    c = ss.truncation_dates(CAL, (3, 2, 1, 3), 200, min_index=252)
    assert a == b and a != c and len(set(a)) == 200 and a == sorted(a) and a[0] >= CAL[252]


# --------------------------------------------------------------------------------------
# A2: la correzione per test multipli vuole TUTTE le 40 prove (2.8, 6.2, 6.3)
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("k", [1, 5, 39, 41, 54])
def test_deflated_sharpe_refuses_a_trial_count_other_than_forty(k):
    d = np.random.default_rng(0).normal(0.0005, 0.01, 300)
    with pytest.raises(ss.TrialCountError, match="serie"):
        ss.deflated_sharpe(d, np.zeros(k) + np.linspace(-0.05, 0.05, k), N=40)


@pytest.mark.parametrize("n", [5, 39, 54])
def test_deflated_sharpe_refuses_n_other_than_forty_even_with_forty_series(n):
    d = np.random.default_rng(0).normal(0.0005, 0.01, 300)
    with pytest.raises(ss.TrialCountError, match="N ="):
        ss.deflated_sharpe(d, TRIALS40, N=n)  # il 54 e' solo ``sensitivity_N``


def test_deflated_sharpe_refuses_non_finite_trials_and_a_wrong_sensitivity():
    d = np.random.default_rng(0).normal(0.0005, 0.01, 300)
    bad = np.array(TRIALS40, dtype=float)
    bad[3] = np.nan
    with pytest.raises(ss.TrialCountError, match="finiti"):
        ss.deflated_sharpe(d, bad, N=40)
    with pytest.raises(ValueError, match="sensitivity_N"):
        ss.deflated_sharpe(d, TRIALS40, N=40, sensitivity_N=45)


@pytest.mark.parametrize("k", [1, 5, 10, 39, 41])
def test_reality_check_and_spa_refuse_fewer_or_more_than_forty_series(k):
    D = planted(K=k, T=200, effect=0.003)
    with pytest.raises(ss.TrialCountError, match="serie"):
        ss.reality_check(D, B=20, L=20, seed_key=(2, 0, 0, 3))


def test_reality_check_refuses_n_other_than_forty_and_non_finite_series():
    D = planted(K=40, T=200)
    with pytest.raises(ss.TrialCountError, match="N ="):
        ss.reality_check(D, B=20, L=20, seed_key=(2, 0, 0, 3), N=5)
    D[4, 7] = np.nan
    with pytest.raises(ss.TrialCountError, match="finite"):
        ss.reality_check(D, B=20, L=20, seed_key=(2, 0, 0, 3))


def test_forty_noise_series_pass_max_t_spa_and_dsr_rarely_under_the_null():
    """Sotto H0 (40 serie di puro rumore) la migliore passa i test deflazionati di rado.

    Seme fisso, 100 ripetizioni piccole (T = 500, B = 200). Il reality check del prereg non e' esatto
    (REVISIONE L7: circa 7-8% con la scelta della migliore), quindi si chiede solo che sia prudente:
    max-t e SPA insieme <= 15%, DSR >= 0,95 <= 5%. Con le sole 5 scelte la funzione non parte.
    """
    rng = np.random.default_rng(20261127)
    reps, rc_pass, dsr_pass = 100, 0, 0
    for _ in range(reps):
        D = rng.normal(0.0, 0.01, (40, 500))
        sr = D.mean(axis=1) / D.std(axis=1, ddof=1)
        best = int(np.argmax(sr))
        rc = ss.reality_check(D, B=200, L=20, seed_key=(2, 0, 0, 3))
        rc_pass += bool(rc["significant"][best] and rc["p_spa"] <= 0.05)
        dsr_pass += ss.deflated_sharpe(D[best], sr, N=40)["dsr"] >= 0.95
    assert rc_pass / reps <= 0.15
    assert dsr_pass / reps <= 0.05
