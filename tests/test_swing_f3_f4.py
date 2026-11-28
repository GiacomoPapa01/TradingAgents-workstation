"""Test di F3 e F4 (research/swing_f3_f4.py, docs/PREREG_SWING.md sezioni 2.1, 2.4, 2.5, 3.6, 10.5).

Solo dati SINTETICI costruiti a mano: nessuna rete, nessun broker, nessun LLM, nessun dato reale.
Ogni serie parte con 260 barre di riscaldamento (il filtro di ammissibilita' chiede 252 barre
valide) seguite da un segmento di ``n`` sedute; ``Env.d(i)`` = i-esima seduta del segmento = indice
di calendario i del blocco. Ogni test cita la regola del prereg che copre.
"""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from research import swing_engine as se, swing_f3_f4 as f

N_WARM = 260
ZERO = se.SwingCosts({g: se.GroupCost(0.0, 0.0, 0.0, 0.0) for g in ("G1", "G2", "G3", "G4")})


# --------------------------------------------------------------------------------------
# Costruzione dei dati
# --------------------------------------------------------------------------------------


class Env:
    def __init__(self, n, n_warm=N_WARM):
        self.n, self.n_warm = n, n_warm
        self.idx = pd.bdate_range("2005-01-03", periods=n_warm + n)

    def d(self, i):
        return self.idx[self.n_warm + i]

    @property
    def start(self):
        return str(self.d(0).date())

    @property
    def end(self):
        return str(self.d(self.n - 1).date())

    def seg_index(self, date):
        return self.idx.get_loc(date) - self.n_warm

    def frame(self, closes, flat_bars=False):
        """``closes`` = chiusure del solo segmento; il riscaldamento e' piatto a 100.

        Barre con range +-1 attorno alla chiusura (Open = Close), cosi' l'ATR e' > 0; con
        ``flat_bars`` O=H=L=C (per F4, che non usa l'ATR).
        """
        assert len(closes) == self.n
        c = np.array([100.0] * self.n_warm + list(closes))
        w = 0.0 if flat_bars else 1.0
        df = pd.DataFrame(
            {"Open": c, "High": c + w, "Low": c - w, "Close": c, "Volume": 1e9}, index=self.idx
        )
        return df

    def vix(self, spikes=None, base=20.0, drop=()):
        v = pd.Series(base, index=self.idx, dtype=float)
        for i, x in (spikes or {}).items():
            v.loc[self.d(i)] = x
        return v.drop(index=[self.d(i) for i in drop])


def hold(closes, n):
    """Prolunga ``closes`` fino a ``n`` valori ripetendo l'ultimo."""
    return list(closes) + [closes[-1]] * (n - len(closes))


def f3_closes(n, tail):
    """100 fino all'indice 16 compreso, poi ``tail`` (indici 17..20), poi piatto."""
    return hold([100.0] * 17 + list(tail), n)


T_IDX = 20  # seduta del segnale negli scenari F3
# AAA: 5 sedute: ret5 = 96/100 - 1 = -0,04 ; BBB: -0,10 ; CCC: pareggia il minimo, non e' un nuovo minimo
AAA_TAIL, BBB_TAIL, CCC_TAIL = (99, 98, 97, 96), (97, 95, 93, 90), (99, 98, 97, 97)


def f3_market(env, spy_up=True, vix=None, extra=None):
    n = env.n
    spy = [101.0 if spy_up else 99.0] * n
    closes = {
        "AAA": f3_closes(n, AAA_TAIL), "BBB": f3_closes(n, BBB_TAIL), "CCC": f3_closes(n, CCC_TAIL),
        **(extra or {}),
    }
    data = {"SPY": env.frame(spy)}
    groups = {"SPY": "G3"}
    for tk, cl in closes.items():
        data[tk], groups[tk] = env.frame(cl), "G2"
    aux = {"VIX": vix if vix is not None else env.vix(), "SPY": data["SPY"]["Close"]}
    return data, aux, groups


def mk(config_id, **override):
    """Regola SENZA filtro di universo: serve ai test con ticker sintetici (AAA, BBB, ...).

    I test B1 piu' sotto usano invece ``f.make_rule`` con l'universo predefinito (U_E).
    """
    return f.make_rule(config_id, universe=None, **override)


def signals_at(rule, data, aux, groups, date):
    return se.snapshot_signals(data, aux, groups, rule, date)


def prepared_frames(rule, data, aux, date):
    """prepare() poi taglio a ``date`` (come fa il motore), senza ammissibilita'."""
    return {tk: rule.prepare(df, aux).loc[:date] for tk, df in data.items()}


# --------------------------------------------------------------------------------------
# Elenco delle configurazioni (2.4, 2.5, 2.8)
# --------------------------------------------------------------------------------------

PREREG_F3 = {  # ID -> (v, filtro di trend, H), copiato a mano dalla tabella 2.4
    "F3-1": (0.05, "SPY>SMA200", 5), "F3-2": (0.05, "SPY>SMA200", 10),
    "F3-3": (0.05, "nessuno", 5), "F3-4": (0.05, "nessuno", 10),
    "F3-5": (0.10, "SPY>SMA200", 5), "F3-6": (0.10, "SPY>SMA200", 10),
    "F3-7": (0.10, "nessuno", 5), "F3-8": (0.10, "nessuno", 10),
}
PREREG_F4 = {  # ID -> (L, k, H), copiato a mano dalla tabella 2.5
    "F4-1": (20, 3, 5), "F4-2": (20, 3, 10), "F4-3": (20, 5, 5), "F4-4": (20, 5, 10),
    "F4-5": (60, 3, 5), "F4-6": (60, 3, 10), "F4-7": (60, 5, 5), "F4-8": (60, 5, 10),
}


def test_all_configs_are_8_plus_8_with_unique_ids_equal_to_the_prereg():
    cfgs = f.all_configs()
    ids = [c["config_id"] for c in cfgs]
    assert len(cfgs) == 16 and len(set(ids)) == 16
    assert ids == [*PREREG_F3, *PREREG_F4]  # nell'ordine del prereg
    assert [c["family"] for c in cfgs] == ["F3"] * 8 + ["F4"] * 8
    for c in cfgs:
        if c["family"] == "F3":
            v, trend, h = PREREG_F3[c["config_id"]]
            assert c["params"] == {"v": v, "trend": trend, "H": h}
        else:
            lb, k, h = PREREG_F4[c["config_id"]]
            assert c["params"] == {"L": lb, "k": k, "H": h}  # nessun parametro in piu'


def test_all_rules_expose_the_engine_protocol_and_matching_params():
    rules = f.all_rules(universe=None)
    assert [r.config_id for r in rules] == [c["config_id"] for c in f.all_configs()]
    for r in rules:
        assert r.family in ("F3", "F4") and r.mode == ("signal" if r.family == "F3" else "rebalance")
        for name in ("prepare", "entries", "exit_flag", "target_set"):
            assert callable(getattr(r, name))
        assert dict(r.params) == next(
            c["params"] for c in f.all_configs() if c["config_id"] == r.config_id
        )
    with pytest.raises(KeyError):
        mk("F3-9")


def test_universe_is_u_e_27_etf_of_g2_and_g3():
    assert len(f.UNIVERSE_E) == 27 and len(set(f.UNIVERSE_E)) == 27
    assert set(f.UNIVERSE_E) == set(se.G2_TICKERS) | set(se.G3_TICKERS)


# --------------------------------------------------------------------------------------
# F3: entrata (2.4)
# --------------------------------------------------------------------------------------

ALL_F3 = set(PREREG_F3)
NO_TREND = {c for c, (_, t, _) in PREREG_F3.items() if t == "nessuno"}
V5 = {c for c, (v, _, _) in PREREG_F3.items() if v == 0.05}
# Con VIX = 20 per 19 sedute e VIX_t = x, SMA10 comprende x: SMA10 = 18 + 0,1 x.
#   v = 5%:  x >= 18 x 1,05 / (1 - 0,105) = 21,117    v = 10%: x >= 18 x 1,10 / (1 - 0,11) = 22,247
SCENARIOS = [
    # (VIX_t, SPY sopra SMA200?, varianti che devono scattare)
    (20.5, True, set()),
    (21.5, True, V5),  # supera la soglia al 5%, non quella al 10%
    (23.0, True, ALL_F3),
    (23.0, False, NO_TREND),  # senza trend SPY solo le varianti senza filtro
    (21.5, False, NO_TREND & V5),
    (20.5, False, set()),
]


@pytest.mark.parametrize(("vix_t", "spy_up", "expected"), SCENARIOS)
def test_f3_each_variant_fires_exactly_when_all_conditions_hold(vix_t, spy_up, expected):
    env = Env(40)
    data, aux, groups = f3_market(env, spy_up=spy_up, vix=env.vix({T_IDX: vix_t}))
    fired = set()
    for cid in PREREG_F3:
        rule = mk(cid)
        ent = signals_at(rule, data, aux, groups, env.d(T_IDX))["entries"]
        if ent:
            fired.add(cid)
            # BBB (-10%) precede AAA (-4%): priorita' crescente = calo a 5 sedute piu' forte per primo
            assert [e[0] for e in ent] == ["BBB", "AAA"]
            assert ent[0][1] == pytest.approx(-0.10) and ent[1][1] == pytest.approx(-0.04)
            assert all(e[2] is not None and e[2] > 0 for e in ent)
    assert fired == expected  # CCC (pareggio del minimo) non compare mai: il confronto e' stretto


def test_f3_requires_a_strict_five_session_low():
    env = Env(40)
    data, aux, groups = f3_market(env, vix=env.vix({T_IDX: 23.0}))
    ent = signals_at(mk("F3-3"), data, aux, groups, env.d(T_IDX))["entries"]
    assert "CCC" not in {e[0] for e in ent}  # 97 non e' < min(100, 99, 98, 97)
    # un solo tick in meno e' un nuovo minimo
    data["CCC"] = env.frame(f3_closes(env.n, (99, 98, 97, 96.9)))
    ent = signals_at(mk("F3-3"), data, aux, groups, env.d(T_IDX))["entries"]
    assert "CCC" in {e[0] for e in ent}
    # il minimo si guarda sulle sole 4 sedute precedenti: il 90 alla seduta 15 e' fuori finestra
    older = hold([100.0] * 15 + [90.0, 97.0, 98.0, 99.0, 100.0, 96.5], env.n)
    data["CCC"] = env.frame(older)
    ent = signals_at(mk("F3-3"), data, aux, groups, env.d(T_IDX))["entries"]
    assert "CCC" in {e[0] for e in ent}  # 96,5 < min(97, 98, 99, 100)


def test_f3_stop_is_three_atr14_over_close_for_every_variant():
    env = Env(40)
    # chiusure che scendono di 0,1 al giorno: TR = 2 sempre (range +-1, salto <= 1) => ATR14 = 2
    gentle = hold([100.0] * 17 + [99.9, 99.8, 99.7, 99.6], env.n)
    data = {"SPY": env.frame([101.0] * env.n), "AAA": env.frame(gentle)}
    groups = {"SPY": "G3", "AAA": "G2"}
    aux = {"VIX": env.vix({T_IDX: 23.0}), "SPY": data["SPY"]["Close"]}
    for cid in PREREG_F3:
        ent = signals_at(mk(cid), data, aux, groups, env.d(T_IDX))["entries"]
        assert [e[0] for e in ent] == ["AAA"]
        assert ent[0][2] == pytest.approx(3.0 * 2.0 / 99.6)  # m x ATR14_t / Close_t, m = 3 fisso
        assert ent[0][1] == pytest.approx(99.6 / 100.0 - 1.0)
    atr = se.atr_wilder(data["AAA"]["High"], data["AAA"]["Low"], data["AAA"]["Close"], 14)
    assert atr.loc[env.d(T_IDX)] == pytest.approx(2.0)


def test_f3_ties_on_priority_are_listed_in_ticker_order():
    env = Env(40)
    twin = f3_closes(env.n, AAA_TAIL)
    data, aux, groups = f3_market(env, vix=env.vix({T_IDX: 23.0}), extra={"ZZZ": twin})
    rule = mk("F3-3")
    reversed_frames = dict(reversed(list(prepared_frames(rule, data, aux, env.d(T_IDX)).items())))
    ent = rule.entries(reversed_frames, env.d(T_IDX))
    assert [e[0] for e in ent] == ["BBB", "AAA", "ZZZ"]  # AAA e ZZZ pari: ordine alfabetico


def test_f3_vix_enters_as_last_value_on_or_before_t():
    env = Env(40)
    # il VIX non ha la seduta t (festivo): vale l'ultimo valore <= t, cioe' quello di t-1
    hot_before = env.vix({T_IDX - 1: 23.0}, drop=(T_IDX,))
    data, aux, groups = f3_market(env, vix=hot_before)
    # SMA10 a t-1 = 20,3 ; 23 >= 1,10 x 20,3 = 22,33: scattano tutte le varianti senza filtro
    # e (SPY sopra la SMA200) anche quelle con filtro
    for cid in PREREG_F3:
        assert signals_at(mk(cid), data, aux, groups, env.d(T_IDX))["entries"]
    # un valore caldo DOPO t, con t freddo, non cambia nulla
    cold_then_hot = env.vix({T_IDX + 1: 40.0, T_IDX + 2: 40.0})
    data, aux, groups = f3_market(env, vix=cold_then_hot)
    for cid in PREREG_F3:
        assert not signals_at(mk(cid), data, aux, groups, env.d(T_IDX))["entries"]


def test_f3_missing_inputs_mean_no_entry():
    env = Env(40)
    # SMA200 dell'SPY non definita (serie SPY di 150 barre): i filtri di trend bloccano, gli altri no
    data, aux, groups = f3_market(env, vix=env.vix({T_IDX: 23.0}))
    aux["SPY"] = aux["SPY"].iloc[-150:]
    for cid, (_, trend, _) in PREREG_F3.items():
        ent = signals_at(mk(cid), data, aux, groups, env.d(T_IDX))["entries"]
        assert bool(ent) == (trend == "nessuno")
    # VIX che parte dopo t: nessun valore <= t, nessun segnale
    late = env.vix({T_IDX: 23.0}).loc[env.d(T_IDX + 1):]
    data, aux, groups = f3_market(env, vix=late)
    for cid in PREREG_F3:
        assert not signals_at(mk(cid), data, aux, groups, env.d(T_IDX))["entries"]
    # serie ausiliaria assente: errore esplicito e non un silenzio
    with pytest.raises(KeyError, match="VIX"):
        mk("F3-3").prepare(data["AAA"], {})
    with pytest.raises(KeyError, match="SPY"):
        mk("F3-1").prepare(data["AAA"], {"VIX": late})


# --------------------------------------------------------------------------------------
# F3: uscita a tempo e simulazione (2.1, 3.1, 3.3)
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(("cid", "h"), [("F3-1", 5), ("F3-2", 10), ("F3-3", 5), ("F3-8", 10)])
def test_f3_exit_flag_is_time_only_after_h_closes(cid, h):
    rule = mk(cid)
    row = pd.Series({"Close": 100.0})
    assert rule.exit_flag(row, h - 1) is None
    assert rule.exit_flag(row, h) == "tempo"
    assert rule.exit_flag(row, h + 3) == "tempo"
    assert rule.target_set({}, pd.Timestamp("2010-01-04")) == []


@pytest.mark.parametrize(("cid", "h"), [("F3-1", 5), ("F3-2", 10)])
def test_f3_simulated_trade_enters_at_next_open_and_exits_h_closes_later(cid, h):
    env = Env(40)
    data, aux, groups = f3_market(env, vix=env.vix({T_IDX: 23.0}))
    rule = mk(cid)
    res = se.simulate_swing(data, aux, groups, rule, ZERO, start=env.start, end=env.end)
    a = res.trades[res.trades["ticker"] == "AAA"]
    assert len(a) == 1
    t = a.iloc[0]
    assert t["signal_date"] == env.d(T_IDX) and t["entry_idx"] == T_IDX + 1
    assert t["bars_held"] == h and t["exit_idx"] == T_IDX + 1 + h  # vendita all'apertura dopo la H-esima chiusura
    assert t["reason"] == "tempo" and t["exit_type"] == "apertura"
    assert t["sl_pct"] == pytest.approx(expected_stop(data["AAA"], env.d(T_IDX)))


def expected_stop(df, date):
    atr = se.atr_wilder(df["High"], df["Low"], df["Close"], 14)
    return 3.0 * atr.loc[date] / df.loc[date, "Close"]


def test_f3_gap_below_the_stop_cancels_the_order():
    env = Env(40)
    data, aux, groups = f3_market(env, vix=env.vix({T_IDX: 23.0}))
    gap = data["AAA"].copy()
    gap.loc[env.d(T_IDX + 1), ["Open", "High", "Low", "Close"]] = [80.0, 81.0, 79.0, 80.0]
    data["AAA"] = gap  # Open = 80 < 96 x (1 - sl): salto in apertura (3.3)
    res = se.simulate_swing(data, aux, groups, mk("F3-1"), ZERO, start=env.start,
                            end=env.end)
    assert "AAA" not in set(res.trades["ticker"])
    assert ((res.rejected["ticker"] == "AAA") & (res.rejected["reason"] == "salto in apertura")).any()


# --------------------------------------------------------------------------------------
# F4: insieme obiettivo (2.5)
# --------------------------------------------------------------------------------------

T4 = 80
GROWTH = {  # crescita giornaliera costante dal primo giorno del segmento
    "AAA": 0.005, "EEE": 0.002, "FFF": 0.003, "GGG": 0.001, "HHH": 0.004, "III": 0.0025,
    "JJJ": 0.0025,
}


def f4_closes(env):
    cl = {tk: [100.0 * (1.0 + g) ** (i + 1) for i in range(env.n)] for tk, g in GROWTH.items()}
    # BBB: piatto fino a 69, poi +1% al giorno (momentum a 20 sedute alto, a 60 basso)
    cl["BBB"] = [100.0 if i < 70 else 100.0 * 1.01 ** (i - 69) for i in range(env.n)]
    cl["CCC"] = [100.0 * 0.998 ** (i + 1) for i in range(env.n)]  # sempre in calo
    cl["DDD"] = [100.0] * env.n  # momentum esattamente 0
    return cl


def f4_market(env, closes):
    data = {"SPY": env.frame([100.0] * env.n, flat_bars=True)}
    groups = {"SPY": "G3"}
    for tk, cl in closes.items():
        data[tk], groups[tk] = env.frame(cl, flat_bars=True), "G2"
    return data, groups


def mom(cl, t, lb):
    return cl[t] / cl[t - lb] - 1.0


# Ordine atteso alla seduta 80 (valori a mano nel commento del test):
#   L=20: BBB 11,57% > AAA 10,49% > HHH 8,32% > FFF 6,18% > III = JJJ 5,12% > EEE 4,08% > GGG 2,02%
#   L=60: AAA 34,89% > HHH 27,09% > FFF 19,69% > III = JJJ 16,16% > EEE 12,74% > BBB 11,57% > GGG 6,18%
#   CCC (in calo) e DDD (momentum 0) e SPY (piatto) sono sempre esclusi dal filtro assoluto "> 0".
EXPECTED_ORDER = {
    20: ["BBB", "AAA", "HHH", "FFF", "III", "JJJ", "EEE", "GGG"],
    60: ["AAA", "HHH", "FFF", "III", "JJJ", "EEE", "BBB", "GGG"],
}


@pytest.mark.parametrize(("cid", "lb", "k", "_h"), [(c, *v) for c, v in PREREG_F4.items()])
def test_f4_target_is_the_top_k_by_momentum_with_positive_filter(cid, lb, k, _h):
    env = Env(100)
    closes = f4_closes(env)
    data, groups = f4_market(env, closes)
    # l'ordine a mano coincide con quello calcolato in modo indipendente dalle liste
    ranked = sorted((tk for tk in closes if mom(closes[tk], T4, lb) > 0),
                    key=lambda tk: (-mom(closes[tk], T4, lb), tk))
    assert ranked == EXPECTED_ORDER[lb]
    out = signals_at(mk(cid), data, {}, groups, env.d(T4))
    assert out["entries"] == []
    assert out["target"] == EXPECTED_ORDER[lb][:k]
    assert not {"CCC", "DDD", "SPY"} & set(out["target"])


def test_f4_tie_at_the_cut_is_broken_alphabetically_whatever_the_dict_order():
    env = Env(100)
    data, groups = f4_market(env, f4_closes(env))
    rule = mk("F4-3")  # L=20, k=5: il quinto posto e' tra III e JJJ, pari
    frames = prepared_frames(rule, data, {}, env.d(T4))
    shuffled = dict(reversed(list(frames.items())))
    assert rule.target_set(shuffled, env.d(T4)) == ["BBB", "AAA", "HHH", "FFF", "III"]
    assert rule.target_set(frames, env.d(T4)) == ["BBB", "AAA", "HHH", "FFF", "III"]


def test_f4_fewer_positive_than_k_leaves_the_slots_empty():
    env = Env(100)
    cl = {"AAA": f4_closes(env)["AAA"], "CCC": f4_closes(env)["CCC"], "DDD": [100.0] * env.n}
    data, groups = f4_market(env, cl)
    out = signals_at(mk("F4-3"), data, {}, groups, env.d(T4))  # k = 5
    assert out["target"] == ["AAA"]
    cl_all_down = {"CCC": cl["CCC"]}
    data, groups = f4_market(env, cl_all_down)
    assert signals_at(mk("F4-3"), data, {}, groups, env.d(T4))["target"] == []


def test_f4_momentum_is_close_over_close_l_sessions_ago_minus_one():
    env = Env(100)
    cl = f4_closes(env)["BBB"]
    data, _ = f4_market(env, {"BBB": cl})
    for lb in (20, 60):
        out = mk("F4-1" if lb == 20 else "F4-5").prepare(data["BBB"], {})
        got = out.loc[env.d(T4), "mom"]
        assert got == pytest.approx(cl[T4] / cl[T4 - lb] - 1.0)


# --------------------------------------------------------------------------------------
# F4: calendario di ribilanciamento e flusso con il motore (3.6, 2.5)
# --------------------------------------------------------------------------------------


class Recorder(f.F4Rule):
    """Come F4Rule ma registra le sedute in cui il motore interroga ``target_set``."""

    def __init__(self, config_id, lb, k, h):
        super().__init__(config_id, lb, k, h, universe=None)
        self.dates = []

    def target_set(self, frames, date):
        self.dates.append(date)
        return super().target_set(frames, date)


def rotation_market(env):
    c12 = 100.0 * 1.01 ** 13
    aaa = [100.0 * 1.01 ** (i + 1) if i <= 12 else c12 * 0.97 ** (i - 12) for i in range(env.n)]
    bbb = [100.0 * 0.99 ** (i + 1) for i in range(env.n)]
    return f4_market(env, {"AAA": aaa, "BBB": bbb})


@pytest.mark.parametrize(
    ("cid", "offset"),
    [("F4-1", 0), ("F4-1", 2), ("F4-1", 4), ("F4-2", 0), ("F4-2", 4), ("F4-2", 8)],
)
def test_f4_engine_queries_the_target_only_on_days_j_minus_o_multiple_of_h(cid, offset):
    env = Env(40)
    data, groups = rotation_market(env)
    lb, k, h = PREREG_F4[cid]
    rule = Recorder(cid, lb, k, h)
    se.simulate_swing(data, {}, groups, rule, ZERO, start=env.start, end=env.end,
                      rebalance_offset=offset)
    got = sorted({env.seg_index(d) for d in rule.dates})
    # l'ultima seduta del blocco (39) chiude le posizioni e non ribilancia
    assert got == [j for j in range(env.n - 1) if (j - offset) % h == 0]


def test_f4_trade_flow_holds_the_winner_and_rotates_out_on_the_rebalance_day():
    env = Env(40)
    data, groups = rotation_market(env)
    rule = mk("F4-1")  # L=20, k=3, H=5
    res = se.simulate_swing(data, {}, groups, rule, ZERO, start=env.start, end=env.end)
    assert set(res.trades["ticker"]) == {"AAA"}  # BBB (in calo) e SPY (piatto) non entrano mai
    assert len(res.trades) == 1  # AAA resta nell'insieme alle ribilanciate 5, 10, 15: nessuna rotazione
    t = res.trades.iloc[0]
    # ribilanciamento 0: ordine alla chiusura 0, acquisto all'apertura 1; a 20 il momentum a 20
    # sedute e' negativo (-11,7%): uscita segnata alla chiusura 20, venduto all'apertura 21
    assert (t["entry_idx"], t["exit_idx"], t["reason"]) == (1, 21, "ribilanciamento")
    assert t["sl_pct"] != t["sl_pct"]  # NaN: nessuno stop in F4

    res2 = se.simulate_swing(data, {}, groups, rule, ZERO, start=env.start, end=env.end,
                             rebalance_offset=2)
    t2 = res2.trades.iloc[0]
    # sfasamento 2: ribilanciate 2, 7, 12, 17...; entra all'apertura 3, a 17 il momentum e' -2,3%
    assert (t2["entry_idx"], t2["exit_idx"], t2["reason"]) == (3, 18, "ribilanciamento")
    assert (res2.trades["offset"] == 2).all()


def test_f4_has_no_stop_and_never_looks_at_entries():
    env = Env(40)
    data, groups = rotation_market(env)
    rule = mk("F4-1")
    assert rule.entries({}, env.d(0)) == [] and rule.exit_flag(pd.Series(dtype=float), 9) is None
    res = se.simulate_swing(data, {}, groups, rule, ZERO, start=env.start, end=env.end)
    assert res.trades["sl_pct"].isna().all()


# --------------------------------------------------------------------------------------
# Nessun lookahead (3.1, 10.5, audit 1)
# --------------------------------------------------------------------------------------


def random_market(env, seed, tickers=("AAA", "BBB", "CCC")):
    rng = np.random.default_rng(seed)
    n = len(env.idx)
    data, groups = {}, {}
    for tk in ("SPY", *tickers):
        c = 100.0 * np.exp(np.cumsum(rng.normal(0.0002, 0.01, n)))
        o = np.concatenate([[c[0]], c[:-1]])
        u = rng.uniform(0.0, 0.005, (2, n))
        df = pd.DataFrame(
            {"Open": o, "High": np.maximum(o, c) * (1 + u[0]), "Low": np.minimum(o, c) * (1 - u[1]),
             "Close": c, "Volume": 1e9}, index=env.idx)
        data[tk], groups[tk] = df, ("G3" if tk == "SPY" else "G2")
    vix = pd.Series(20.0 + rng.normal(0.0, 3.0, n), index=env.idx)
    return data, {"VIX": vix, "SPY": data["SPY"]["Close"]}, groups


def truncated(data, aux, date):
    return ({k: v.loc[v.index <= date] for k, v in data.items()},
            {k: v.loc[v.index <= date] for k, v in aux.items()})


def test_truncating_data_at_t_does_not_change_the_decision_at_t_for_all_16_configs():
    env = Env(100)
    data, aux, groups = random_market(env, seed=7)
    dates = [env.d(i) for i in range(5, 100, 9)]
    n_f3 = n_f4 = 0
    for rule in f.all_rules(universe=None):
        for d in dates:
            full = signals_at(rule, data, aux, groups, d)
            d2, a2 = truncated(data, aux, d)
            cut = signals_at(rule, d2, a2, groups, d)
            assert full == cut, (rule.config_id, d)
            n_f3 += len(full["entries"])
            n_f4 += len(full["target"])
    assert n_f3 > 0 and n_f4 > 0  # il confronto non e' vuoto


def test_changing_bars_and_vix_after_t_does_not_change_the_decision_at_t():
    env = Env(100)
    data, aux, groups = random_market(env, seed=11)
    rng = np.random.default_rng(5)
    dates = [env.d(i) for i in range(10, 95, 12)]
    n_signals = 0
    for d in dates:
        data2 = {k: v.copy() for k, v in data.items()}
        aux2 = {k: v.copy() for k, v in aux.items()}
        for v in data2.values():
            mask = v.index > d
            scale = rng.uniform(0.5, 1.5, (int(mask.sum()), 1))
            v.loc[mask, se.OHLC] = v.loc[mask, se.OHLC].to_numpy() * scale
            v.loc[mask, "High"] = v.loc[mask, se.OHLC].max(axis=1)
            v.loc[mask, "Low"] = v.loc[mask, se.OHLC].min(axis=1)
        aux2["SPY"] = data2["SPY"]["Close"]
        aux2["VIX"] = aux["VIX"].copy()
        aux2["VIX"].loc[aux2["VIX"].index > d] = rng.uniform(10.0, 60.0, int((aux2["VIX"].index > d).sum()))
        for rule in f.all_rules(universe=None):
            a = signals_at(rule, data, aux, groups, d)
            b = signals_at(rule, data2, aux2, groups, d)
            assert a == b, (rule.config_id, d)
            n_signals += len(a["entries"]) + len(a["target"])
    assert n_signals > 0


def test_f3_prepared_columns_at_t_depend_only_on_rows_up_to_t():
    env = Env(150)
    data, aux, _ = random_market(env, seed=3)
    rule = mk("F3-1")
    full = rule.prepare(data["AAA"], aux)
    for i in (20, 70, 120):
        d = env.d(i)
        d2, a2 = truncated(data, aux, d)
        cut = rule.prepare(d2["AAA"], a2)
        pd.testing.assert_series_equal(full.loc[d], cut.loc[d], check_names=False)
    rule4 = mk("F4-5")
    full4 = rule4.prepare(data["AAA"], {})
    cut4 = rule4.prepare(data["AAA"].loc[: env.d(60)], {})
    assert full4.loc[env.d(60), "mom"] == cut4.loc[env.d(60), "mom"]
    assert full4.index.equals(data["AAA"].index)  # prepare non cambia l'indice (10.2)


# --------------------------------------------------------------------------------------
# B1: F3 e F4 filtrano da sole l'universo U_E (1.1), come F1, F2 e F5
# --------------------------------------------------------------------------------------

FORBIDDEN = {"AAPL", "NVDA", "CSPX.L", "IWDA.AS"}  # azioni G1 e UCITS G4 con segnali fortissimi


def test_default_rules_carry_the_u_e_filter():
    assert f.make_rule("F3-1").universe == frozenset(f.UNIVERSE_E)
    assert f.make_rule("F4-1").universe == frozenset(f.UNIVERSE_E)
    for rule in (*f.all_rules(), f.make_rule("F3-8"), f.make_rule("F4-8")):
        assert rule.universe == frozenset(f.UNIVERSE_E) and rule.universe_name == "U_E"
        assert len(rule.universe) == 27
    # la sola via per togliere il filtro e' dichiararlo (universe=None, per i ticker sintetici)
    assert mk("F3-1").universe is None and mk("F4-1").universe is None


def f3_mixed_market(env, x_vix=23.0):
    """ETF XLK (calo moderato) piu' G1 e G4 con cali molto piu' forti: priorita' migliore."""
    tails = {
        "XLK": (AAA_TAIL, "G2"), "AAPL": (BBB_TAIL, "G1"), "NVDA": ((95, 90, 85, 80), "G1"),
        "CSPX.L": (BBB_TAIL, "G4"), "IWDA.AS": ((95, 90, 85, 80), "G4"),
    }
    data = {"SPY": env.frame([101.0] * env.n)}
    groups = {"SPY": "G3"}
    for tk, (tail, grp) in tails.items():
        data[tk], groups[tk] = env.frame(f3_closes(env.n, tail)), grp
    aux = {"VIX": env.vix({T_IDX: x_vix}), "SPY": data["SPY"]["Close"]}
    return data, aux, groups


@pytest.mark.parametrize("cid", list(PREREG_F3))
def test_f3_never_enters_g1_stocks_or_g4_ucits_with_the_full_snapshot(cid):
    env = Env(40)
    data, aux, groups = f3_mixed_market(env)
    ent = signals_at(f.make_rule(cid), data, aux, groups, env.d(T_IDX))["entries"]
    assert [e[0] for e in ent] == ["XLK"]  # AAPL, NVDA, CSPX.L, IWDA.AS hanno segnali piu' forti
    # controllo positivo: senza filtro gli stessi dati li farebbero entrare, e per primi
    free = signals_at(mk(cid), data, aux, groups, env.d(T_IDX))["entries"]
    assert {e[0] for e in free} >= FORBIDDEN
    assert free[0][0] in FORBIDDEN


def f4_mixed_market(env):
    growth = {"XLK": (0.003, "G2"), "QQQ": (0.002, "G3"), "AAPL": (0.010, "G1"),
              "NVDA": (0.008, "G1"), "CSPX.L": (0.009, "G4"), "IWDA.AS": (0.007, "G4")}
    data = {"SPY": env.frame([100.0] * env.n, flat_bars=True)}
    groups = {"SPY": "G3"}
    for tk, (g, grp) in growth.items():
        cl = [100.0 * (1.0 + g) ** (i + 1) for i in range(env.n)]
        data[tk], groups[tk] = env.frame(cl, flat_bars=True), grp
    return data, groups


@pytest.mark.parametrize(("cid", "k"), [(c, v[1]) for c, v in PREREG_F4.items()])
def test_f4_never_rotates_into_g1_stocks_or_g4_ucits_with_the_full_snapshot(cid, k):
    env = Env(100)
    data, groups = f4_mixed_market(env)
    target = signals_at(f.make_rule(cid), data, {}, groups, env.d(T4))["target"]
    assert target == ["XLK", "QQQ"]  # SPY piatto (momentum 0) escluso dal filtro assoluto
    free = signals_at(mk(cid), data, {}, groups, env.d(T4))["target"]
    assert set(free) <= FORBIDDEN | {"XLK", "QQQ"} and free[0] == "AAPL" and len(free) == k
    assert FORBIDDEN & set(free)


def test_universe_filter_is_inside_the_rule_not_in_the_caller():
    # Chiamata diretta con frame gia' preparati che contengono G1 e G4: la regola li scarta da sola.
    env = Env(100)
    data, groups = f4_mixed_market(env)
    r4 = f.make_rule("F4-3")
    frames4 = prepared_frames(r4, data, {}, env.d(T4))
    assert r4.target_set(frames4, env.d(T4)) == ["XLK", "QQQ"]
    env3 = Env(40)
    data3, aux3, _ = f3_mixed_market(env3)
    r3 = f.make_rule("F3-3")
    frames3 = prepared_frames(r3, data3, aux3, env3.d(T_IDX))
    assert {e[0] for e in r3.entries(frames3, env3.d(T_IDX))} == {"XLK"}


def trade_tickers(rule, data, aux, groups, env):
    res = se.simulate_swing(data, aux, groups, rule, se.make_costs("base"), start=env.start,
                            end=env.end)
    return set(res.trades["ticker"])


def test_simulated_trades_stay_inside_u_e_for_all_16_configs():
    env3, env4 = Env(40), Env(100)
    d3, a3, g3 = f3_mixed_market(env3)
    d4, g4 = f4_mixed_market(env4)
    for rule in f.all_rules():
        data, aux, groups, env = (d3, a3, g3, env3) if rule.family == "F3" else (d4, {}, g4, env4)
        got = trade_tickers(rule, data, aux, groups, env)
        assert got and got <= set(f.UNIVERSE_E), rule.config_id
    # controllo positivo: senza filtro il registro dei trade contiene G1 (F4) e G1/G4 (F3)
    assert trade_tickers(mk("F4-1"), d4, {}, g4, env4) & FORBIDDEN
    assert trade_tickers(mk("F3-3"), d3, a3, g3, env3) & FORBIDDEN


# --------------------------------------------------------------------------------------
# A3: parametri sovrascrivibili (8.4, vicini a +-20%), default identici al prereg
# --------------------------------------------------------------------------------------

PREREG_DOC = Path(__file__).resolve().parents[1] / "docs" / "PREREG_SWING.md"
TREND_FROM_DOC = {"SPY: Close > SMA200": f.TREND_SPY, "nessuno": f.TREND_NONE}


def _prereg_rows(pattern):
    rows = {}
    for line in PREREG_DOC.read_text(encoding="utf-8").splitlines():
        m = re.match(pattern, line)
        if m:
            rows[m.group(1)] = m.groups()[1:]
    return rows


def test_grid_equals_the_frozen_prereg_document_for_f3_and_f4():
    f3 = _prereg_rows(
        r"^\|\s*(F3-\d)\s*\|\s*(\d+)%\s*\|\s*(SPY: Close > SMA200|nessuno)\s*\|\s*(\d+)\s*\|\s*$"
    )
    f4 = _prereg_rows(r"^\|\s*(F4-\d)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*$")
    assert len(f3) == 8 and len(f4) == 8
    got = {c["config_id"]: c["params"] for c in f.all_configs()}
    for cid, (v, trend, h) in f3.items():
        # nessun parametro in piu' in params: gli override non toccano i default
        assert got[cid] == {"v": int(v) / 100.0, "trend": TREND_FROM_DOC[trend], "H": int(h)}
    for cid, (lb, k, h) in f4.items():
        assert got[cid] == {"L": int(lb), "k": int(k), "H": int(h)}


def test_make_rule_without_override_equals_the_plain_constructor():
    for cid, v, trend, h in f.F3_GRID:
        a, b = f.make_rule(cid), f.F3Rule(cid, v, trend, h)
        assert a.params == b.params and a.config_id == cid
        assert (a.vix_sma, a.low_window, a.spy_sma, a.stop_mult, a.atr_n) == (10, 5, 200, 3.0, 14)
    for cid, lb, k, h in f.F4_GRID:
        a, b = f.make_rule(cid), f.F4Rule(cid, lb, k, h)
        assert a.params == b.params and a.config_id == cid


def test_overrides_keep_config_id_and_show_in_params_only_when_they_differ():
    r = f.make_rule("F3-1", v=0.04, H=4, stop_mult=2.4)
    assert r.config_id == "F3-1" and r.family == "F3"
    assert r.params == {"v": 0.04, "trend": f.TREND_SPY, "H": 4, "stop_mult": 2.4}
    # un override uguale al valore del prereg non cambia nulla
    same = f.make_rule("F3-1", v=0.05, H=5, stop_mult=3.0, atr_n=14, vix_sma=10, spy_sma=200,
                       low_window=5)
    assert same.params == f.make_rule("F3-1").params
    r4 = f.make_rule("F4-5", L=48, k=2, H=4)
    assert r4.config_id == "F4-5" and r4.params == {"L": 48, "k": 2, "H": 4}
    # le funzioni "all_*" non conoscono override: restano le 16 prove
    assert f.all_configs()[0]["params"] == {"v": 0.05, "trend": f.TREND_SPY, "H": 5}
    assert len(f.all_rules()) == 16


def test_unknown_or_invalid_overrides_are_rejected():
    with pytest.raises(ValueError, match="override sconosciuti"):
        f.make_rule("F3-1", L=20)
    with pytest.raises(ValueError, match="override sconosciuti"):
        f.make_rule("F4-1", stop_mult=3.0)
    with pytest.raises(ValueError):
        f.make_rule("F3-1", v=0.0)
    with pytest.raises(ValueError):
        f.make_rule("F3-1", H=0)
    with pytest.raises(ValueError):
        f.make_rule("F3-1", H=4.5)
    with pytest.raises(ValueError):
        f.make_rule("F3-1", low_window=1)  # una finestra del minimo serve almeno di 2 sedute
    with pytest.raises(ValueError):
        f.make_rule("F4-1", k=0)
    with pytest.raises(KeyError):
        f.make_rule("F3-9", v=0.04)


def test_n_session_low_with_five_equals_the_engine_five_day_low():
    rng = np.random.default_rng(1)
    close = pd.Series(100.0 + np.cumsum(rng.normal(0.0, 1.0, 400)))
    pd.testing.assert_series_equal(f.n_session_low(close, 5), se.five_day_low(close))


def test_f3_stop_multiplier_override_scales_the_stop():
    env = Env(40)
    gentle = hold([100.0] * 17 + [99.9, 99.8, 99.7, 99.6], env.n)
    data = {"SPY": env.frame([101.0] * env.n), "AAA": env.frame(gentle)}
    groups = {"SPY": "G3", "AAA": "G2"}
    aux = {"VIX": env.vix({T_IDX: 23.0}), "SPY": data["SPY"]["Close"]}
    for mult in (2.4, 3.0, 3.6):
        ent = signals_at(mk("F3-3", stop_mult=mult), data, aux, groups, env.d(T_IDX))["entries"]
        assert ent[0][2] == pytest.approx(mult * 2.0 / 99.6)  # ATR14 = 2, calcolato a mano


def test_f3_atr_period_override_changes_the_atr_used_by_the_stop():
    env = Env(40)
    gentle = env.frame(hold([100.0] * 17 + [99.9, 99.8, 99.7, 99.6], env.n))
    wide = gentle.copy()
    for i in range(14, 21):  # le ultime sedute prima del segnale hanno un range molto piu' largo
        wide.loc[env.d(i), "High"] += 4.0
    data = {"SPY": env.frame([101.0] * env.n), "AAA": wide}
    groups = {"SPY": "G3", "AAA": "G2"}
    aux = {"VIX": env.vix({T_IDX: 23.0}), "SPY": data["SPY"]["Close"]}
    got = {}
    for n in (11, 14, 17):
        ent = signals_at(mk("F3-3", atr_n=n), data, aux, groups, env.d(T_IDX))["entries"]
        atr = se.atr_wilder(wide["High"], wide["Low"], wide["Close"], n).loc[env.d(T_IDX)]
        assert ent[0][2] == pytest.approx(3.0 * atr / 99.6)
        got[n] = ent[0][2]
    assert len(set(got.values())) == 3  # i tre periodi danno tre stop diversi


def test_f3_vix_sma_window_override_moves_the_threshold():
    env = Env(40)
    # VIX = 20 per 19 sedute e VIX_t = x: SMA_n = 20 - (20 - x) / n. Con v = 5% scatta se
    # x >= 1,05 SMA_n; a mano: n=10 -> 21,117; n=12 -> 21,096; n=8 -> 21,150; n=5 -> 21,266.
    def fires(x, **ov):
        data, aux, groups = f3_market(env, vix=env.vix({T_IDX: x}))
        return bool(signals_at(mk("F3-3", **ov), data, aux, groups, env.d(T_IDX))["entries"])

    assert fires(21.2) and fires(21.2, vix_sma=8) and fires(21.2, vix_sma=12)
    assert not fires(21.2, vix_sma=5)  # soglia 21,266
    assert not fires(21.1) and fires(21.1, vix_sma=12)  # 21,096 <= 21,1 < 21,117
    assert not fires(21.1, vix_sma=8)  # 21,150


def test_f3_low_window_override_changes_how_far_back_the_minimum_looks():
    env = Env(40)
    # t-4 = 95 (indice 16), poi 99, 98, 97, 96: 96 non e' un minimo a 5 sedute (non batte 95),
    # e' un minimo a 4 sedute (batte 97, 98, 99) e non lo e' a 6.
    closes = hold([100.0] * 16 + [95.0, 99.0, 98.0, 97.0, 96.0], env.n)
    data = {"SPY": env.frame([101.0] * env.n), "AAA": env.frame(closes)}
    groups = {"SPY": "G3", "AAA": "G2"}
    aux = {"VIX": env.vix({T_IDX: 23.0}), "SPY": data["SPY"]["Close"]}

    def fires(**ov):
        return bool(signals_at(mk("F3-3", **ov), data, aux, groups, env.d(T_IDX))["entries"])

    assert not fires() and fires(low_window=4) and not fires(low_window=6)


def test_f3_v_and_h_overrides():
    env = Env(40)

    def fires(cid, x, **ov):
        data, aux, groups = f3_market(env, vix=env.vix({T_IDX: x}))
        return bool(signals_at(mk(cid, **ov), data, aux, groups, env.d(T_IDX))["entries"])

    # v = 5%: x >= 21,117 ; 4%: 20,893 ; 6%: 21,342 ; v = 10%: 22,247 ; 8%: 21,794 ; 12%: 22,703
    assert fires("F3-3", 21.2) and fires("F3-3", 21.0, v=0.04) and not fires("F3-3", 21.0)
    assert not fires("F3-3", 21.2, v=0.06)
    assert fires("F3-7", 22.0, v=0.08) and not fires("F3-7", 22.0)
    assert not fires("F3-7", 22.0, v=0.12)
    for h in (4, 6):  # H 5 -> 4, 6
        r = mk("F3-1", H=h)
        row = pd.Series({"Close": 100.0})
        assert r.params["H"] == h and r.exit_flag(row, h - 1) is None
        assert r.exit_flag(row, h) == "tempo"


def test_f3_spy_sma_window_override_changes_the_trend_filter():
    env = Env(40)
    # SPY (serie ausiliaria) alla seduta t: ultime 100 barre = 100 (Close_t = 100), le 60 prima = 110,
    # le piu' vecchie = 0. SMA160 = (100 x 100 + 60 x 110) / 160 = 103,75 > 100 (filtro negativo);
    # SMA200 = 16.600 / 200 = 83 e SMA240 = 16.600 / 240 = 69,2 < 100 (filtro positivo).
    pos_t = env.n_warm + T_IDX
    vals = np.zeros(len(env.idx))
    vals[pos_t - 99: pos_t + 1] = 100.0
    vals[pos_t - 159: pos_t - 99] = 110.0
    vals[pos_t + 1:] = 100.0
    data, aux, groups = f3_market(env, vix=env.vix({T_IDX: 23.0}))
    aux["SPY"] = pd.Series(vals, index=env.idx)

    def fires(cid, **ov):
        return bool(signals_at(mk(cid, **ov), data, aux, groups, env.d(T_IDX))["entries"])

    assert fires("F3-1") and fires("F3-1", spy_sma=240) and not fires("F3-1", spy_sma=160)
    assert fires("F3-3", spy_sma=160)  # senza filtro di trend la finestra non conta


@pytest.mark.parametrize(("cid", "lb"), [("F4-1", 20), ("F4-5", 60)])
def test_f4_lookback_and_k_overrides(cid, lb):
    env = Env(100)
    closes = f4_closes(env)
    data, groups = f4_market(env, closes)
    base_k = PREREG_F4[cid][1]
    for lookback in (round(lb * 0.8), lb, round(lb * 1.2)):
        rule = mk(cid, L=lookback)
        got = signals_at(rule, data, {}, groups, env.d(T4))["target"]
        ranked = sorted((tk for tk in closes if mom(closes[tk], T4, lookback) > 0),
                        key=lambda tk: (-mom(closes[tk], T4, lookback), tk))
        assert got == ranked[:base_k] and rule.params["L"] == lookback
        assert rule.prepare(data["BBB"], {}).loc[env.d(T4), "mom"] == pytest.approx(
            mom(closes["BBB"], T4, lookback))
    for k in (base_k - 1, base_k + 1):
        got = signals_at(mk(cid, k=k), data, {}, groups, env.d(T4))["target"]
        assert got == EXPECTED_ORDER[lb][:k]
    assert mk(cid, H=4).params["H"] == 4  # il passo lo applica il motore tramite params["H"]
