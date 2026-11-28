"""Test di F5 e dei controlli C1/C2 (research/swing_f5_controls.py, docs/PREREG_SWING.md 2.6, 2.7, 6.4, 10.6).

Solo dati SINTETICI costruiti a mano: nessuna rete, nessun broker, nessun LLM, nessun dato reale.
I numeri attesi sono calcolati a mano nei commenti, non con il codice sotto test.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from research import (
    swing_engine as se,
    swing_f1_f2 as f12,
    swing_f3_f4 as f34,
    swing_f5_controls as f5,
    swing_stats as ss,
)

ZERO = se.SwingCosts({g: se.GroupCost(0.0, 0.0, 0.0, 0.0) for g in ("G1", "G2", "G3", "G4")})
BASE = se.make_costs("base")
PREREG = Path(__file__).resolve().parents[1] / "docs" / "PREREG_SWING.md"

# --------------------------------------------------------------------------------------
# Mercato sintetico "a trend", costruito a mano
# --------------------------------------------------------------------------------------
#
# Ogni titolo sale a rampa da 100 a 400 per 289 sedute (indici 0..288), poi negli ultimi 11 giorni
# passa per i tre nodi  C[289] = 400,  C[294] = b,  C[299] = c  (interpolazione lineare).
# Alla seduta t = 299:   L = 5  ->  c / b - 1      L = 10  ->  c / 400 - 1.
# La SMA200 a t vale circa 310, quindi chiude sopra il trend chi ha c >= 370 e sotto GGG (c = 150).

T_IDX = 299
N_AFTER = 9  # barre dopo t: 300..308
SPECS = {  # ticker: (b, c)
    "AAA": (400.0, 390.0),  # m5 = -2,5%      m10 = -2,5%
    "BBB": (440.0, 396.0),  # m5 = -10%       m10 = -1%
    "CCC": (380.0, 380.0),  # m5 = 0          m10 = -5%
    "DDD": (390.0, 370.0),  # m5 = -5,128%    m10 = -7,5%
    "EEE": (405.0, 400.0),  # m5 = -1,235%    m10 = 0
    "FFF": (450.0, 410.0),  # m5 = -8,889%    m10 = +2,5%
    "GGG": (400.0, 150.0),  # crollo: sotto la SMA200, escluso dal filtro di trend
    "HHH": (400.0, 410.0),  # m5 = +2,5%      m10 = +2,5% (pari a FFF)
}
# Insiemi obiettivo attesi per ciascuna configurazione (ordine: dal peggiore).
M5_ORDER = ["BBB", "FFF", "DDD", "AAA", "EEE", "CCC", "HHH"]  # GGG escluso dal trend
M10_ORDER = ["DDD", "CCC", "AAA", "BBB", "EEE", "FFF", "HHH"]  # FFF = HHH: decide l'alfabeto
EXPECTED = {
    "F5-1": M5_ORDER[:3], "F5-2": M5_ORDER[:3], "F5-3": M5_ORDER[:5], "F5-4": M5_ORDER[:5],
    "F5-5": M10_ORDER[:3], "F5-6": M10_ORDER[:3], "F5-7": M10_ORDER[:5], "F5-8": M10_ORDER[:5],
}


def trend_path(b: float, c: float, n_after: int = N_AFTER) -> np.ndarray:
    p = np.empty(T_IDX + 1 + n_after)
    p[:289] = 100.0 + 300.0 * np.arange(289) / 288.0  # 100 ... 400
    p[289:T_IDX + 1] = np.interp(np.arange(289, T_IDX + 1), [289, 294, 299], [400.0, b, c])
    p[T_IDX + 1:] = c
    return p


def frame_from_path(p: np.ndarray, open_after: float = 1.0) -> pd.DataFrame:
    """Open = Close fino a t; dopo t l'apertura vale ``open_after`` x Close (cosi' l'ingresso si vede)."""
    idx = pd.bdate_range("2005-01-03", periods=len(p))
    o = p.copy()
    o[T_IDX + 1:] = p[T_IDX + 1:] * open_after
    df = pd.DataFrame({"Open": o, "High": np.maximum(o, p), "Low": np.minimum(o, p), "Close": p,
                       "Volume": 1e9}, index=idx)
    return df


def trend_frames(tickers=None) -> dict[str, pd.DataFrame]:
    return {tk: frame_from_path(trend_path(*SPECS[tk])) for tk in (tickers or SPECS)}


def frames_at_t(rule: f5.F5Rule, raw: dict[str, pd.DataFrame]):
    """Frame preparati e tagliati a t, come li consegna il motore (solo righe <= t)."""
    date = next(iter(raw.values())).index[T_IDX]
    return {tk: rule.prepare(df, {}).loc[:date] for tk, df in raw.items()}, date


# --------------------------------------------------------------------------------------
# Griglia: 8 configurazioni, ID unici, identiche al prereg (2.6, 2.8)
# --------------------------------------------------------------------------------------


def test_there_are_eight_f5_configurations_with_the_preregistered_ids():
    cfgs = f5.all_configs()
    ids = [c.config_id for c in cfgs]
    assert len(cfgs) == 8 and len(set(ids)) == 8
    assert ids == [f"F5-{i}" for i in range(1, 9)]
    assert all(c.family == "F5" and c.mode == "rebalance" for c in cfgs)


def test_grid_matches_the_table_of_section_2_6_by_hand():
    table = {  # (L, k, H) scritti a mano dal prereg 2.6
        "F5-1": (5, 3, 5), "F5-2": (5, 3, 10), "F5-3": (5, 5, 5), "F5-4": (5, 5, 10),
        "F5-5": (10, 3, 5), "F5-6": (10, 3, 10), "F5-7": (10, 5, 5), "F5-8": (10, 5, 10),
    }
    got = {c.config_id: (c.params["L"], c.params["k"], c.params["H"]) for c in f5.all_configs()}
    assert got == table


def test_grid_equals_the_frozen_prereg_document():
    rows = {}
    for line in PREREG.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\|\s*(F5-\d)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*$", line)
        if m:
            rows[m.group(1)] = tuple(int(x) for x in m.groups()[1:])
    assert len(rows) == 8
    got = {c.config_id: (c.params["L"], c.params["k"], c.params["H"]) for c in f5.all_configs()}
    assert got == rows


def test_controls_are_not_trials_and_make_rule_rejects_unknown_ids():
    assert f5.COUNTS_AS_TRIAL is False
    assert f5.make_rule("F5-4").params == {"L": 5, "k": 5, "H": 10}
    with pytest.raises(KeyError):
        f5.make_rule("F5-9")
    with pytest.raises(ValueError):
        f5.F5Rule("x", 0, 3, 5)


def test_default_universe_is_the_closed_g1_list_and_offsets_follow_3_6():
    # il prereg dice n = 50 ma la lista chiusa di 1.1 ha 51 nomi: si usa la lista, come il motore
    assert tuple(se.G1_TICKERS) == f5.U_S and len(f5.U_S) == 51
    assert all(c.universe == frozenset(se.G1_TICKERS) for c in f5.all_configs())
    assert f5.offsets_for(5) == (0, 1, 2, 3, 4) and f5.offsets_for(10) == (0, 2, 4, 6, 8)
    with pytest.raises(ValueError):
        f5.offsets_for(7)


# --------------------------------------------------------------------------------------
# Insieme-bersaglio (2.6)
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("config_id", [f"F5-{i}" for i in range(1, 9)])
def test_every_variant_produces_the_expected_target_set(config_id):
    rule = f5.make_rule(config_id, universe=None)
    frames, date = frames_at_t(rule, trend_frames())
    assert rule.target_set(frames, date) == EXPECTED[config_id]


def test_below_trend_stock_is_excluded_even_with_the_worst_reversal():
    rule = f5.make_rule("F5-3", universe=None)  # k = 5
    frames, date = frames_at_t(rule, trend_frames())
    last = frames["GGG"].iloc[-1]
    assert last["Close"] < last["sma200"] and last["mom5"] == pytest.approx(150.0 / 400.0 - 1.0)
    assert "GGG" not in rule.target_set(frames, date)


def test_fewer_than_k_in_trend_gives_a_shorter_set_and_never_fills_up():
    rule = f5.make_rule("F5-1", universe=None)  # k = 3
    frames, date = frames_at_t(rule, trend_frames(["GGG", "HHH", "AAA"]))
    assert rule.target_set(frames, date) == ["AAA", "HHH"]  # AAA -2,5% prima di HHH +2,5%
    frames, date = frames_at_t(rule, trend_frames(["GGG"]))
    assert rule.target_set(frames, date) == []


def test_ties_are_broken_alphabetically():
    raw = trend_frames(["BBB", "AAA"])
    twin = trend_path(450.0, 360.0)  # m5 = -20%: due titoli identici, i peggiori
    raw["ZZZ"], raw["YYY"] = frame_from_path(twin), frame_from_path(twin)
    rule = f5.make_rule("F5-1", universe=None)
    frames, date = frames_at_t(rule, raw)
    assert rule.target_set(frames, date) == ["YYY", "ZZZ", "BBB"]


def test_instruments_without_a_bar_on_the_date_are_not_ranked():
    rule = f5.make_rule("F5-1", universe=None)
    frames, date = frames_at_t(rule, trend_frames())
    frames["BBB"] = frames["BBB"].iloc[:-1]  # l'ultima barra e' di ieri: niente decisioni su dati vecchi
    assert "BBB" not in rule.target_set(frames, date)


def test_universe_filter_keeps_out_tickers_outside_u_s():
    rule = f5.make_rule("F5-1", universe={"AAA", "CCC", "HHH"})
    frames, date = frames_at_t(rule, trend_frames())
    assert rule.target_set(frames, date) == ["AAA", "CCC", "HHH"]  # BBB, FFF, DDD sarebbero i peggiori
    spy_like = f5.make_rule("F5-1")  # universo U_S: nessun ticker sintetico ne fa parte
    assert spy_like.target_set(frames, date) == []


def test_f5_has_no_per_instrument_signals_no_rule_exit_and_no_stop():
    rule = f5.make_rule("F5-1", universe=None)
    frames, date = frames_at_t(rule, trend_frames())
    assert rule.entries(frames, date) == [] and rule.exit_flag(frames["AAA"].iloc[-1], 7) is None


# --------------------------------------------------------------------------------------
# Nessun lookahead (3.1, audit 1)
# --------------------------------------------------------------------------------------


def random_market(n=330, tickers=("AAA", "BBB", "CCC", "DDD", "EEE", "FFF"), seed=5):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2005-01-03", periods=n)
    data = {}
    for tk in tickers:
        c = 100 * np.cumprod(1 + rng.normal(0.0006, 0.015, n))
        o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.003, n))
        h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.004, n)))
        lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.004, n)))
        data[tk] = pd.DataFrame({"Open": o, "High": h, "Low": lo, "Close": c, "Volume": 1e9}, index=idx)
    aux = {"SPY": pd.Series(100 * np.cumprod(1 + rng.normal(0.0003, 0.01, n)), index=idx)}
    return data, aux, dict.fromkeys(tickers, "G1")


def truncated(data, aux, date):
    return ({k: v.loc[v.index <= date] for k, v in data.items()},
            {k: v.loc[v.index <= date] for k, v in aux.items()})


def test_prepared_columns_are_causal():
    raw = trend_frames(["AAA", "BBB"])
    for cfg in f5.all_configs(universe=None):
        for df in raw.values():
            full = cfg.prepare(df, {})
            for n in (260, 280, 300):
                cut = cfg.prepare(df.iloc[:n], {})
                pd.testing.assert_frame_equal(full.iloc[:n], cut)


def test_truncation_test_target_sets_are_identical_with_and_without_the_future():
    data, aux, grp = random_market()
    dates = list(data["AAA"].index[260:330:3])
    non_trivial = 0
    for cfg in f5.all_configs(universe=None):
        for d in dates:
            full = se.snapshot_signals(data, aux, grp, cfg, d)
            d2, a2 = truncated(data, aux, d)
            assert full == se.snapshot_signals(d2, a2, grp, cfg, d)
            non_trivial += len(full["target"])
    assert non_trivial > 0  # ci sono insiemi-bersaglio veri da confrontare


class LookaheadF5(f5.F5Rule):
    """Controllo negativo: il rendimento guarda la chiusura di domani. Il test deve accorgersene."""

    def prepare(self, ohlcv, aux):
        out = super().prepare(ohlcv, aux)
        lb = int(self.params["L"])
        out[self._mom_col] = out["Close"].shift(-1) / out["Close"].shift(lb - 1) - 1.0
        return out


def test_truncation_harness_detects_a_variant_that_looks_ahead():
    data, aux, grp = random_market(seed=8)
    bad = LookaheadF5("F5-1", 5, 3, 5)
    diffs = 0
    for d in data["AAA"].index[260:300:3]:
        d2, a2 = truncated(data, aux, d)
        if se.snapshot_signals(data, aux, grp, bad, d) != se.snapshot_signals(d2, a2, grp, bad, d):
            diffs += 1
    assert diffs > 0


# --------------------------------------------------------------------------------------
# Esecuzione nel motore: ordine al ribilanciamento, ingresso all'apertura successiva (3.1, 3.6)
# --------------------------------------------------------------------------------------


def trend_market(extra_spy=True):
    data = trend_frames()
    grp = dict.fromkeys(data, "G1")
    if extra_spy:  # SPY crolla del 20% in 5 sedute: sarebbe il peggiore se non fosse fuori da U_S
        data["SPY"] = frame_from_path(trend_path(450.0, 360.0), 1.02)
        grp["SPY"] = "G3"
    for tk in SPECS:
        data[tk] = frame_from_path(trend_path(*SPECS[tk]), 1.02)
    return data, grp


def simulate(config_id, end_i, K=5):
    data, grp = trend_market()
    idx = data["AAA"].index
    rule = f5.make_rule(config_id, universe=set(SPECS))
    return se.simulate_swing(data, {}, grp, rule, ZERO, start=str(idx[T_IDX].date()),
                             end=str(idx[end_i].date()), max_positions=K)


def test_entry_is_at_the_next_open_after_the_rebalance_close_never_at_the_signal_close():
    res = simulate("F5-1", T_IDX + 4)  # sedute t..t+4, un solo ribilanciamento (i = 0)
    t = res.trades
    assert sorted(t["ticker"]) == sorted(EXPECTED["F5-1"]) and res.excluded == {}
    idx = res.calendar
    assert (t["signal_date"] == idx[0]).all() and (t["entry_date"] == idx[1]).all()
    assert (t["entry_idx"] == 1).all() and (t["reason"] == "fine periodo").all()
    for _, r in t.iterrows():
        c = SPECS[r["ticker"]][1]
        assert r["ref_entry"] == pytest.approx(1.02 * c)  # apertura di t+1, non la chiusura di t
        assert r["ref_entry"] != pytest.approx(c)
    assert "SPY" not in set(t["ticker"])  # fuori da U_S, anche se sarebbe il peggiore


def test_entry_order_follows_the_rank_and_fills_all_five_slots_for_k_equal_five():
    res = simulate("F5-3", T_IDX + 4)
    t = res.trades.sort_values("priority")
    assert list(t["ticker"]) == EXPECTED["F5-3"] and list(t["priority"]) == [0.0, 1.0, 2.0, 3.0, 4.0]


def test_h_equal_five_rebalances_after_five_sessions_and_h_equal_ten_does_not():
    # Dopo t i prezzi sono piatti: alla seduta 5 (t+5) m5 = 0 per tutti, il peggiore e' l'alfabeto
    # tra i titoli in trend, cioe' AAA, BBB, CCC. FFF e DDD escono e AAA e CCC entrano (BBB resta).
    res5 = simulate("F5-1", T_IDX + 6)
    out = res5.trades[res5.trades["reason"] == "ribilanciamento"]
    assert sorted(out["ticker"]) == ["DDD", "FFF"] and (out["exit_idx"] == 6).all()
    late = res5.trades[res5.trades["entry_idx"] == 6]
    assert sorted(late["ticker"]) == ["AAA", "CCC"]
    b = res5.trades[res5.trades["ticker"] == "BBB"]
    assert len(b) == 1 and b.iloc[0]["reason"] == "fine periodo"  # tenuto, nessun costo di rotazione
    res10 = simulate("F5-2", T_IDX + 6)
    assert "ribilanciamento" not in set(res10.trades["reason"])
    assert sorted(res10.trades["ticker"]) == sorted(EXPECTED["F5-2"])


def test_same_inputs_give_identical_runs():
    a, b = simulate("F5-1", T_IDX + 6), simulate("F5-1", T_IDX + 6)
    pd.testing.assert_frame_equal(a.trades, b.trades)
    pd.testing.assert_frame_equal(a.daily, b.daily)


# --------------------------------------------------------------------------------------
# C1 (6.4, 10.6)
# --------------------------------------------------------------------------------------


def test_c1_seed_key_follows_section_10_6():
    assert f5.c1_seed_key("F5-1", "addestramento") == (1, 5, 1, 1)
    assert f5.c1_seed_key("F5-3", "convalida") == (1, 5, 3, 2)
    assert f5.c1_seed_key("F5-6", "addestramento+convalida") == (1, 5, 6, 3)
    assert f5.c1_seed_key("F5-8", "holdout") == (1, 5, 8, 4)
    with pytest.raises(KeyError):
        f5.c1_seed_key("F4-1", "holdout")
    with pytest.raises(KeyError):
        f5.c1_seed_key("F5-1", "riscaldamento")


T600 = 600
CAL = pd.bdate_range("2010-01-04", periods=T600)


def hand_result(rows, size_eur=200.0):
    cols = ["ticker", "group", "entry_idx", "exit_idx", "exit_type", "ret_net"]
    meta = {"config_id": "F5-1", "block": "addestramento", "size_eur": size_eur, "capital_eur": 1000.0}
    return se.SwingResult(
        trades=pd.DataFrame(rows, columns=cols),
        daily=pd.DataFrame({"exposure_eur": [0.0]}), rejected=pd.DataFrame(), calendar=CAL, meta=meta,
    )


def ramp_bars():
    """Open_i = 100 + i, Close_i = Open_i: il rendimento di un trade si legge dall'indice."""
    o = 100.0 + np.arange(T600)
    return pd.DataFrame({"Open": o, "High": o, "Low": o, "Close": o, "Volume": 1e9}, index=CAL)


def test_c1_keeps_the_hold_duration_and_uses_the_shared_shift_and_seed():
    res = hand_result([("X", "G1", 100, 103, "apertura", 0.0)])  # tenuta di 3 sedute
    out = f5.c1_control(res, {"X": ramp_bars()}, ZERO)
    S = np.arange(252, T600 - 252 + 1)
    expect = np.random.default_rng(np.random.SeedSequence([20261127, 1, 5, 1, 1])).choice(
        S, size=len(S), replace=False)
    np.testing.assert_array_equal(out["shifts"], expect)  # seme (1, 5, 1, 1) e una sola chiamata
    for s, m in zip(out["shifts"], out["m_shifts"], strict=True):
        e2 = (100 + int(s)) % T600
        if e2 + 3 > T600 - 1:  # il trade spostato scavalcherebbe la fine del blocco: scartato
            assert np.isnan(m)
        else:  # apertura e2 -> apertura e2 + 3: (100 + e2 + 3) / (100 + e2) - 1
            assert m == pytest.approx((100.0 + e2 + 3) / (100.0 + e2) - 1.0)


@pytest.fixture(scope="module")
def sim_800():
    # ticker G1 veri: il C2 di run_controls accetta solo l'universo U_S
    data, aux, grp = random_market(
        n=900, tickers=("AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "JPM", "XOM"), seed=17)
    idx = data["AAPL"].index
    rule = f5.make_rule("F5-1", universe=None)
    res = se.simulate_swing(data, aux, grp, rule, BASE, start=str(idx[260].date()), end=str(idx[-1].date()),
                            block="addestramento")
    return res, data, grp


def test_c1_on_a_real_f5_run_is_deterministic_and_keyed_by_the_seed(sim_800):
    res, data, _ = sim_800
    assert len(res.trades) > 50 and len(res.calendar) == 640
    a = f5.c1_control(res, data, BASE)
    b = f5.c1_control(res, data, BASE)
    np.testing.assert_array_equal(a["shifts"], b["shifts"])
    np.testing.assert_array_equal(a["m_shifts"], b["m_shifts"])  # NaN uguali nella stessa posizione
    assert a["p"] == b["p"] and a["R"] == b["R"] == 137  # |S| = 640 - 504 + 1
    assert a["m_real"] == pytest.approx(float(res.trades["ret_net"].mean()))
    other_block = f5.c1_control(res, data, BASE, block="convalida")  # seme (1, 5, 1, 2)
    assert not np.array_equal(a["shifts"], other_block["shifts"])
    assert sorted(a["shifts"]) == sorted(other_block["shifts"])  # stesso insieme S, ordine diverso
    other_cfg = ss.c1_shift_test(res.trades, res.calendar, data, BASE, (1, 5, 2, 1))
    assert not np.array_equal(a["shifts"], other_cfg["shifts"])
    assert 0.0 < a["p"] <= 1.0 and 0.0 <= a["discarded_share"] < 1.0


# --------------------------------------------------------------------------------------
# C2 (2.7): compra e tieni a pesi uguali, a pari esposizione media
# --------------------------------------------------------------------------------------


def c2_fixture():
    """3 strumenti G1 veri (il C2 accetta solo l'universo dichiarato), 10 giorni. 260 barre di riscaldamento piatte: ammissibili da subito (252)."""
    cal = pd.bdate_range("2010-03-29", periods=10)  # 31/03 = indice 2 = ultima seduta di marzo
    warm = pd.bdate_range(end=pd.Timestamp("2010-03-26"), periods=260)
    paths = {  # chiusure dei 10 giorni
        "AAPL": [100, 100, 100, 110, 110, 121, 121, 121, 121, 121],
        "MSFT": [200, 200, 200, 200, 220, 220, 220, 220, 198, 198],
        "KO": [10, 10, 10, 9, 9, 9, 9.9, 9.9, 9.9, 9.9],
    }
    data = {}
    for tk, p in paths.items():
        closes = np.r_[np.full(260, float(p[0])), np.asarray(p, dtype=float)]
        idx = warm.append(cal)
        data[tk] = pd.DataFrame({"Open": closes, "High": closes, "Low": closes, "Close": closes,
                                 "Volume": 1e9}, index=idx)
    res = se.SwingResult(
        trades=pd.DataFrame(), rejected=pd.DataFrame(), calendar=cal,
        daily=pd.DataFrame({"exposure_eur": np.full(10, 600.0)}),  # e = 0,6
        meta={"config_id": "F5-1", "block": "addestramento", "size_eur": 200.0, "capital_eur": 1000.0},
    )
    return res, data, dict.fromkeys(paths, "G1")


def test_c2_by_hand_three_instruments_ten_days_equal_exposure():
    # Primo fine mese = 31/03 (indice 2): pesi 1/3 sulle chiusure del giorno 2 (AAPL 100, MSFT 200, KO 10).
    # Valore del portafoglio V_j = (AAPL_j/100 + MSFT_j/200 + KO_j/10) / 3:
    #   V2 = 3.00/3   V3 = 3.00/3   V4 = 3.10/3   V5 = 3.21/3   V6 = 3.30/3   V7 = 3.30/3   V8 = 3.19/3   V9 = 3.19/3
    # Rendimento del giorno j = V_j / V_{j-1} - 1 (pesi alla deriva, nessun costo); giorni 0-2 senza posizioni.
    v = {2: 3.00, 3: 3.00, 4: 3.10, 5: 3.21, 6: 3.30, 7: 3.30, 8: 3.19, 9: 3.19}
    base = [0.0, 0.0, 0.0] + [v[j] / v[j - 1] - 1.0 for j in range(3, 10)]
    res, data, grp = c2_fixture()
    plain = se.c2_equal_weight_returns(data, grp, res.calendar, sorted(data), "U_S")
    np.testing.assert_allclose(plain.to_numpy(), base, atol=1e-12)
    out = f5.c2_matched_exposure(res, data, grp)  # x ē = 0,6
    np.testing.assert_allclose(out.to_numpy(), np.array(base) * 0.6, atol=1e-12)
    assert out.iloc[:3].abs().sum() == 0.0 and out.index.equals(res.calendar)
    # controllo a mano di due giorni: giorno 4 = (+0,0333...) x 0,6 e giorno 8 = (3,19/3,30 - 1) x 0,6
    assert out.iloc[4] == pytest.approx(0.6 * (3.10 / 3.00 - 1.0))
    assert out.iloc[8] == pytest.approx(0.6 * (3.19 / 3.30 - 1.0))


def test_c2_universe_is_g1_only_and_exposure_helpers():
    grp = {"AAA": "G1", "SPY": "G3", "XLK": "G2", "BBB": "G1"}
    assert f5.c2_universe(grp) == ["AAA", "BBB"]
    assert f5.c2_universe(grp, ["SPY", "BBB"]) == ["BBB"]
    daily = pd.DataFrame({"exposure_eur": [0.0, 200.0, 400.0, 600.0]})
    assert f5.mean_exposure(daily) == pytest.approx(0.3)
    s = pd.Series([0.01, -0.02])
    np.testing.assert_allclose(f5.c2_equal_exposure_returns(s, 0.5).to_numpy(), [0.005, -0.01])
    with pytest.raises(ValueError):
        f5.c2_equal_exposure_returns(s, float("nan"))


def test_c2_ignores_tickers_outside_u_s_by_default():
    res, data, grp = c2_fixture()
    data["SPY"] = data["AAPL"] * 0.5 + 1.0  # un G3 con andamento diverso: non deve entrare in C2
    data["SPY"]["Volume"] = 1e9
    grp = {**grp, "SPY": "G3"}
    with_spy = f5.c2_matched_exposure(res, data, grp)
    without = f5.c2_matched_exposure(res, {k: v for k, v in data.items() if k != "SPY"}, grp)
    np.testing.assert_allclose(with_spy.to_numpy(), without.to_numpy(), atol=1e-15)


def test_run_controls_returns_c1_and_c2_and_marks_them_as_non_trials(sim_800):
    res, data, grp = sim_800
    out = f5.run_controls(res, data, grp, BASE)
    assert out["counts_as_trial"] is False and 0.0 < out["c1"]["p"] <= 1.0
    c2 = out["c2_equal_exposure"]
    assert c2.index.equals(res.calendar) and np.isfinite(c2.to_numpy()).all()


# --------------------------------------------------------------------------------------
# Vincoli di progetto
# --------------------------------------------------------------------------------------


def test_no_broker_import_in_the_f5_module():
    src = Path(f5.__file__).read_text(encoding="utf-8")
    assert "tradingagents.broker" not in src and "from tradingagents import broker" not in src


# --------------------------------------------------------------------------------------
# A3: parametri sovrascrivibili di F5 (8.4, vicini a +-20%)
# --------------------------------------------------------------------------------------


def expected_target(raw, lookback, k, sma_window=200):
    """Insieme obiettivo calcolato in modo indipendente dalla regola (solo pandas/numpy)."""
    rows = []
    for tk, df in raw.items():
        c = df["Close"].iloc[: T_IDX + 1]
        if c.iloc[-1] > c.iloc[-sma_window:].mean():
            rows.append((c.iloc[-1] / c.iloc[-1 - lookback] - 1.0, tk))
    return [tk for _, tk in sorted(rows)[:k]]


def test_make_rule_without_override_equals_the_plain_constructor():
    for cid, lookback, k, hold in f5.F5_GRID:
        a = f5.make_rule(cid)
        b = f5.F5Rule(cid, lookback, k, hold, f5.U_S)
        assert a.params == b.params == {"L": lookback, "k": k, "H": hold}
        assert a.universe == b.universe and a.sma_window == 200 and a.config_id == cid


def test_overrides_keep_config_id_and_show_in_params_only_when_they_differ():
    r = f5.make_rule("F5-3", L=4, k=4, H=6)
    assert r.config_id == "F5-3" and r.params == {"L": 4, "k": 4, "H": 6}
    assert f5.make_rule("F5-3", sma_window=240).params == {"L": 5, "k": 5, "H": 5, "sma_window": 240}
    assert f5.make_rule("F5-3", L=5, k=5, H=5, sma_window=200).params == f5.make_rule("F5-3").params
    assert len(f5.all_configs()) == 8  # gli override non sono prove
    assert f5.make_rule("F5-1", universe=None, L=4).universe is None


def test_unknown_or_invalid_overrides_are_rejected():
    with pytest.raises(ValueError, match="override sconosciuti"):
        f5.make_rule("F5-1", stop_mult=3.0)
    for bad in ({"L": 0}, {"k": 0}, {"H": 0}, {"sma_window": 0}, {"L": 4.5}, {"sma_window": 160.5}):
        with pytest.raises(ValueError):
            f5.make_rule("F5-1", **bad)
    with pytest.raises(KeyError):
        f5.make_rule("F5-9", L=4)


@pytest.mark.parametrize(("cid", "lookbacks"), [("F5-1", (4, 5, 6)), ("F5-5", (8, 10, 12))])
def test_lookback_and_k_overrides_follow_the_independent_ranking(cid, lookbacks):
    raw = trend_frames()
    k0 = {c: kk for c, _l, kk, _h in f5.F5_GRID}[cid]
    seen = set()
    for lookback in lookbacks:
        for k in (k0 - 1, k0, k0 + 1):
            rule = f5.make_rule(cid, universe=None, L=lookback, k=k)
            frames, date = frames_at_t(rule, raw)
            got = rule.target_set(frames, date)
            assert got == expected_target(raw, lookback, k), (lookback, k)
            seen.add(tuple(got))
        # il ritorno a L sedute e' proprio quello richiesto (percorsi sintetici lineari a tratti:
        # a L vicini l'ordine dei titoli puo' restare lo stesso)
        c = raw["BBB"]["Close"]
        assert frames["BBB"][f"mom{lookback}"].iloc[-1] == pytest.approx(
            c.iloc[T_IDX] / c.iloc[T_IDX - lookback] - 1.0)
    assert len(seen) >= 3  # k diversi danno insiemi diversi: l'override agisce davvero


def test_sma_window_override_changes_the_trend_filter():
    raw = trend_frames()
    results = {}
    for window in (40, 160, 200, 240):
        rule = f5.make_rule("F5-3", universe=None, sma_window=window)
        frames, date = frames_at_t(rule, raw)
        results[window] = rule.target_set(frames, date)
        assert results[window] == expected_target(raw, 5, 5, sma_window=window), window
        assert frames["AAA"].iloc[-1]["sma200"] == pytest.approx(
            raw["AAA"]["Close"].iloc[T_IDX - window + 1: T_IDX + 1].mean())  # nome colonna fisso
    assert results[200] == EXPECTED["F5-3"]
    assert results[40] != results[200]  # una finestra molto corta fa uscire dal trend titoli oggi sopra
    assert "GGG" not in results[160] and "GGG" not in results[240]


# --------------------------------------------------------------------------------------
# Trasversale alle 40 prove: default invariati (A3) e universo di ogni regola (B1)
# --------------------------------------------------------------------------------------

# Impronte dei segnali di TUTTE le 40 configurazioni su un mercato sintetico (seme fisso), calcolate
# col codice PRIMA di A3/B1 (cioe' senza override e con F3/F4 su un universo di soli ETF): ogni
# configurazione deve restare identica. Formato: (impronta sha256, numero di segnali).
GOLDEN_SIGNALS = {
    "F1-1": ("220f09af307db777", 22), "F1-2": ("6e6724d311d8a65b", 32),
    "F1-3": ("220f09af307db777", 22), "F1-4": ("6e6724d311d8a65b", 32),
    "F1-5": ("62f6e1f8d65bbcff", 17), "F1-6": ("7f32d882c97c4b74", 27),
    "F1-7": ("62f6e1f8d65bbcff", 17), "F1-8": ("7f32d882c97c4b74", 27),
    "F2-1": ("2dc4b0f1fb4c00b2", 92), "F2-2": ("2dc4b0f1fb4c00b2", 92),
    "F2-3": ("b5c2c893093d3fa4", 92), "F2-4": ("b5c2c893093d3fa4", 92),
    "F2-5": ("717804c7d5d55cea", 65), "F2-6": ("717804c7d5d55cea", 65),
    "F2-7": ("026c9de415180c25", 65), "F2-8": ("026c9de415180c25", 65),
    "F3-1": ("bf6b2b9c14f46dc9", 38), "F3-2": ("bf6b2b9c14f46dc9", 38),
    "F3-3": ("5be786a00be2433b", 51), "F3-4": ("5be786a00be2433b", 51),
    "F3-5": ("d9ca7b8a8e2d1c87", 33), "F3-6": ("d9ca7b8a8e2d1c87", 33),
    "F3-7": ("f00e846c737114cb", 45), "F3-8": ("f00e846c737114cb", 45),
    "F4-1": ("6e403164fde1040f", 276), "F4-2": ("6e403164fde1040f", 276),
    "F4-3": ("ecc6135b219ba4bf", 344), "F4-4": ("ecc6135b219ba4bf", 344),
    "F4-5": ("9ae31e9d45e8ad01", 288), "F4-6": ("9ae31e9d45e8ad01", 288),
    "F4-7": ("4c2c0bc3bc296ef9", 381), "F4-8": ("4c2c0bc3bc296ef9", 381),
    "F5-1": ("1cfa33332af63123", 215), "F5-2": ("1cfa33332af63123", 215),
    "F5-3": ("1cfa33332af63123", 215), "F5-4": ("1cfa33332af63123", 215),
    "F5-5": ("94e3e31f9a88191b", 215), "F5-6": ("94e3e31f9a88191b", 215),
    "F5-7": ("94e3e31f9a88191b", 215), "F5-8": ("94e3e31f9a88191b", 215),
}
SYN_GROUPS = {"G1": ("AAPL", "MSFT", "NVDA"), "G2": ("XLK", "XLF", "XLE"),
              "G3": ("SPY", "QQQ", "TLT"), "G4": ("CSPX.L",)}


def syn_market(seed=17, n=700, with_g1_g4=True):
    """Passeggiate casuali su ticker veri di G1..G4 (i G1 e G4 si possono togliere)."""
    idx = pd.bdate_range("2005-01-03", periods=n)
    rng = np.random.default_rng(seed)
    data = {}
    for g, tks in SYN_GROUPS.items():
        if not with_g1_g4 and g in ("G1", "G4"):
            continue  # NB: toglierli cambia il flusso del generatore casuale: e' un altro mercato
        for tk in tks:
            c = 100.0 * np.cumprod(1.0 + rng.normal(0.0005, 0.013, n))
            o = np.r_[c[0], c[:-1]] * (1.0 + rng.normal(0.0, 0.004, n))
            h = np.maximum(o, c) * (1.0 + np.abs(rng.normal(0.0, 0.004, n)))
            lo = np.minimum(o, c) * (1.0 - np.abs(rng.normal(0.0, 0.004, n)))
            data[tk] = pd.DataFrame(
                {"Open": o, "High": h, "Low": lo, "Close": c, "Volume": 1e9}, index=idx)
    vix = pd.Series(20.0 + rng.normal(0.0, 5.0, n), index=idx)
    return data, {"VIX": vix, "SPY": data["SPY"]["Close"]}, idx


def signal_digest(rule, data, aux, dates):
    """(impronta, numero di segnali, ticker comparsi) con la stessa logica del motore: frame
    preparati e tagliati a t, entries ordinate per (priorita', ticker) oppure insieme obiettivo."""
    prep = {tk: rule.prepare(df, aux) for tk, df in data.items()}
    rows, seen = [], set()
    for d in dates:
        frames = {tk: p.loc[:d] for tk, p in prep.items()}
        if rule.mode == "rebalance":
            ent, tgt = [], list(rule.target_set(frames, d))
        else:
            ent = sorted(rule.entries(frames, d), key=lambda e: (e[1], e[0]))
            tgt = []
        seen |= {e[0] for e in ent} | set(tgt)
        rows.append([str(d.date()),
                     [[tk, round(float(p), 9), None if sl is None else round(float(sl), 9)]
                      for tk, p, sl in ent], tgt])
    n = sum(len(r[1]) + len(r[2]) for r in rows)
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:16], n, seen


def all_40_rules():
    return [*f12.all_configs(), *f34.all_rules(), *f5.all_configs()]


def _expected_universe(rule):
    g = se.GROUP_TICKERS
    if rule.family == "F1":
        return set(g["G1"]) if rule.params["universe"] == "U_S" else set(g["G2"]) | set(g["G3"])
    if rule.family == "F2":
        return set(g["G1"]) | set(g["G2"]) | set(g["G3"])
    if rule.family in ("F3", "F4"):
        return set(g["G2"]) | set(g["G3"])
    return set(g["G1"])  # F5


def test_forty_configurations_keep_default_params_and_signals_identical_to_before_a3_b1():
    rules = all_40_rules()
    ids = [r.config_id for r in rules]
    assert len(rules) == 40 and len(set(ids)) == 40 and ids == list(GOLDEN_SIGNALS)
    # i parametri di default sono quelli del prereg: nessuna chiave in piu' per le regole senza override
    for r in rules:
        extra = set(r.params) - {"trigger", "exit", "H", "universe", "N", "m", "v", "trend", "L", "k"}
        assert not extra, (r.config_id, extra)
    # impronte dei segnali sul mercato completo (G1 e G4 compresi) e, per F3/F4, su soli ETF
    full, full_aux, idx = syn_market()
    etf, etf_aux, _ = syn_market(with_g1_g4=False)
    dates = list(idx[300:700:4])
    for r in rules:
        data, aux = (etf, etf_aux) if r.family in ("F3", "F4") else (full, full_aux)
        digest, n, _seen = signal_digest(r, data, aux, dates)
        assert (digest, n) == GOLDEN_SIGNALS[r.config_id], r.config_id
        assert n > 0


def test_every_one_of_the_forty_rules_trades_only_its_own_universe_with_the_full_snapshot():
    full, aux, idx = syn_market()
    dates = list(idx[300:700:4])
    for r in all_40_rules():
        _digest, n, seen = signal_digest(r, full, aux, dates)
        assert n > 0 and seen, r.config_id
        assert seen <= _expected_universe(r), (r.config_id, sorted(seen - _expected_universe(r)))
    # F3 e F4: lo snapshot completo da' le stesse decisioni dei soli ETF (G1 e G4 non contano)
    onlye = {tk: df for tk, df in full.items() if tk in set(f34.UNIVERSE_E)}
    assert set(onlye) == {"XLK", "XLF", "XLE", "SPY", "QQQ", "TLT"}
    for r in f34.all_rules():
        assert signal_digest(r, full, aux, dates)[:2] == signal_digest(r, onlye, aux, dates)[:2]
