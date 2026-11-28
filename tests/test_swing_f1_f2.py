"""Test delle famiglie F1 e F2 (research/swing_f1_f2.py, docs/PREREG_SWING.md 2.1-2.3, 2.8, 3.1, 10.2, 10.5).

Solo dati SINTETICI costruiti a mano: nessuna rete, nessun broker, nessun LLM, nessun dato reale.
Ogni serie parte con 260 barre piatte a 100 (il filtro di ammissibilita' chiede 252 barre valide,
1.4) seguite da un segmento scritto a mano. ``D(i)`` = data della i-esima barra del segmento.
Si usano ticker veri (AAPL in G1 = U_S, XLK in G2 = U_E, SPY in G3 come calendario) perche' gli
universi delle famiglie sono insiemi di ticker fissi (1.1).
"""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from research import swing_engine as se, swing_f1_f2 as sf

N_WARM = 260
IDX_LEN = N_WARM + 120
IDX = pd.bdate_range("2005-01-03", periods=IDX_LEN)
ZERO = se.SwingCosts({g: se.GroupCost(0.0, 0.0, 0.0, 0.0) for g in ("G1", "G2", "G3", "G4")})
GROUPS = {"SPY": "G3", "AAPL": "G1", "MSFT": "G1", "XLK": "G2", "ZZZ": "G1"}

# Griglia del prereg scritta a mano, indipendente dal modulo (2.2 e 2.3).
F1_EXPECTED = [
    # id, trigger, uscita, H, universo
    ("F1-1", "rsi2", "sma5", 10, "U_S"),
    ("F1-2", "rsi2", "sma5", 10, "U_E"),
    ("F1-3", "rsi2", "tempo", 5, "U_S"),
    ("F1-4", "rsi2", "tempo", 5, "U_E"),
    ("F1-5", "3ribassi", "sma5", 10, "U_S"),
    ("F1-6", "3ribassi", "sma5", 10, "U_E"),
    ("F1-7", "3ribassi", "tempo", 5, "U_S"),
    ("F1-8", "3ribassi", "tempo", 5, "U_E"),
]
F2_EXPECTED = [
    # id, N, m, H
    ("F2-1", 20, 2.0, 10), ("F2-2", 20, 2.0, 20), ("F2-3", 20, 3.0, 10), ("F2-4", 20, 3.0, 20),
    ("F2-5", 55, 2.0, 10), ("F2-6", 55, 2.0, 20), ("F2-7", 55, 3.0, 10), ("F2-8", 55, 3.0, 20),
]


# --------------------------------------------------------------------------------------
# Costruzione dei dati
# --------------------------------------------------------------------------------------


def D(i: int) -> pd.Timestamp:
    """Data della i-esima seduta del segmento (indice di calendario i del blocco)."""
    return IDX[N_WARM + i]


def frame_from_rows(rows, vol=1e9, n_warm=N_WARM):
    """DataFrame OHLCV: ``n_warm`` barre piatte a 100 e poi le righe (O, H, L, C) del segmento."""
    allrows = [(100.0,) * 4] * n_warm + list(rows)
    df = pd.DataFrame(np.array(allrows, dtype=float), columns=se.OHLC,
                      index=IDX[: len(allrows)])
    df["Volume"] = vol
    return df


def rows_from_closes(closes, open_shift=0.0, first_prev=100.0):
    """Barre coerenti: Open = chiusura precedente + shift, High/Low = estremi di Open e Close."""
    rows, prev = [], first_prev
    for c in closes:
        o = prev + open_shift
        rows.append((o, max(o, c), min(o, c), float(c)))
        prev = c
    return rows


def market(seg_by_ticker, n_seg=None):
    """Mercato: SPY piatto come calendario + i ticker richiesti (tutti con la stessa lunghezza)."""
    n_seg = n_seg or max(len(v) for v in seg_by_ticker.values())
    data = {"SPY": frame_from_rows([(100.0,) * 4] * n_seg)}
    for tk, rows in seg_by_ticker.items():
        data[tk] = frame_from_rows(rows)
    return data, {tk: GROUPS[tk] for tk in data}


def signals(rule, data, grp, date, aux=None):
    return se.snapshot_signals(data, aux or {}, grp, rule, date)["entries"]


def rule_by_id(config_id):
    return next(r for r in sf.all_configs() if r.config_id == config_id)


def simulate(rule, data, grp, n_seg, **kw):
    return se.simulate_swing(data, {}, grp, rule, ZERO, start=str(D(0).date()),
                             end=str(D(n_seg - 1).date()), size_eur=200.0, max_positions=5, **kw)


# Segmento F1 progettato (closes). 12 barre a 120 dopo il salto da 100 (trend: Close > SMA200 ~ 101,3),
# poi tre ribassi.
SEG_RSI = [120.0] * 12 + [118.0, 115.0, 111.0, 112.0, 120.0] + [120.0] * 12


# --------------------------------------------------------------------------------------
# Configurazioni: numero, ID, griglia (2.2, 2.3, 2.8)
# --------------------------------------------------------------------------------------


def test_sixteen_configs_8_plus_8_unique_ids_in_prereg_order():
    cfgs = sf.all_configs()
    ids = [c.config_id for c in cfgs]
    assert len(cfgs) == 16
    assert ids == [f"F1-{i}" for i in range(1, 9)] + [f"F2-{i}" for i in range(1, 9)]
    assert len(set(ids)) == 16
    assert [c.family for c in cfgs] == ["F1"] * 8 + ["F2"] * 8
    assert all(c.mode == "signal" for c in cfgs)  # F1-F2 usano entries/exit_flag


def test_f1_grid_matches_prereg_table_exactly():
    cfgs = {c.config_id: c for c in sf.all_configs() if c.family == "F1"}
    assert len(sf.F1_GRID) == 8
    for cid, trigger, exit_kind, hold, universe in F1_EXPECTED:
        c = cfgs[cid]
        assert (c.trigger, c.exit_kind, c.hold, c.universe_name) == (trigger, exit_kind, hold,
                                                                       universe)
        assert c.params["H"] == hold and c.params["universe"] == universe
        assert set(c.params) == {"trigger", "exit", "H", "universe"}  # nessun parametro in piu'
    assert sf.RSI_THRESHOLD == 10.0 and sf.TREND_SMA == 200 and sf.EXIT_SMA == 5


def test_f2_grid_matches_prereg_table_exactly():
    cfgs = {c.config_id: c for c in sf.all_configs() if c.family == "F2"}
    assert len(sf.F2_GRID) == 8
    for cid, n, m, hold in F2_EXPECTED:
        c = cfgs[cid]
        assert (c.n, c.m, c.hold) == (n, m, hold)
        assert c.params == {"N": n, "m": m, "H": hold, "universe": "U_A"}
    assert sf.ATR_N == 14


def test_universes_follow_section_1_1():
    # Il prereg dice "50 azioni" e "77 strumenti", ma l'elenco chiuso di 1.1 ha 51 nomi (come il
    # motore): vale l'elenco, quindi 51 + 27 = 78.
    assert len(sf.U_S) == 51 and len(sf.U_E) == 27 and len(sf.U_A) == 78
    assert sf.U_S.isdisjoint(sf.U_E) and sf.U_A == sf.U_S | sf.U_E
    assert "AAPL" in sf.U_S and "XLK" in sf.U_E and "SPY" in sf.U_E
    assert "CSPX.L" not in sf.U_A  # G4 solo per la prova di trasferibilita'


def test_invalid_construction_is_rejected():
    with pytest.raises(ValueError):
        sf.F1Rule("x", "macd", "sma5", "U_S")
    with pytest.raises(ValueError):
        sf.F1Rule("x", "rsi2", "stop", "U_S")
    with pytest.raises(ValueError):
        sf.F1Rule("x", "rsi2", "sma5", "U_A")


# --------------------------------------------------------------------------------------
# F1: segnali attesi su serie progettate (2.2, 10.5)
# --------------------------------------------------------------------------------------


def test_f1_rsi_trigger_fires_on_the_designed_bar_with_hand_computed_rsi():
    data, grp = market({"AAPL": rows_from_closes(SEG_RSI)})
    rule = rule_by_id("F1-1")
    for i in range(12):
        assert signals(rule, data, grp, D(i)) == []  # barre piatte: RSI = 50
    # Dopo il salto +20 la media dei rialzi e' 10, poi si dimezza a ogni barra piatta (11 volte);
    # il calo di 2 da' AU = 10/2^12, AD = 1: RSI = 100 AU / (AU + AD) = 0,2435.
    au = 10.0 / 2**12
    expected_rsi = 100.0 * au / (au + 1.0)
    got = signals(rule, data, grp, D(12))
    assert [(tk, sl) for tk, _pr, sl in got] == [("AAPL", None)]  # F1: nessuno stop
    assert got[0][1] == pytest.approx(expected_rsi, rel=1e-9)
    assert got[0][1] < sf.RSI_THRESHOLD


def test_f1_rsi_threshold_is_strict_below_10():
    # Salto +20 (AU = 10), 3 barre piatte (AU = 1,25), poi un calo d: AU' = AU/2, AD' = d/2 e
    # RSI = 100 AU'/(AU' + AD') vale esattamente 10 per d = 9 AU = 11,25. Un calo appena piu'
    # grande da' RSI < 10 (segnale), appena piu' piccolo RSI > 10 (nessun segnale).
    d_exact = 9 * 10.0 / 2**3
    for scale, fires in ((1.001, True), (0.999, False)):
        seg = [120.0] * 4 + [120.0 - d_exact * scale]
        data, grp = market({"AAPL": rows_from_closes(seg)})
        rsi = float(se.rsi_wilder(data["AAPL"]["Close"], 2).loc[D(4)])
        assert (rsi < 10.0) is fires and abs(rsi - 10.0) < 0.1
        assert bool(signals(rule_by_id("F1-1"), data, grp, D(4))) is fires


def test_f1_trend_filter_blocks_signal_below_sma200():
    # Segmento in discesa sotto la SMA200 (~99): 3 ribassi e RSI bassissimo, ma Close < SMA200.
    seg = [90.0] * 12 + [89.0, 88.0, 87.0]
    data, grp = market({"AAPL": rows_from_closes(seg)})
    for cid in ("F1-1", "F1-5"):
        for i in range(len(seg)):
            assert signals(rule_by_id(cid), data, grp, D(i)) == [], (cid, i)
    # Il controllo positivo: stessa forma ma sopra la SMA200 da' segnale (vedi test sopra/sotto).
    seg_up = [120.0] * 12 + [119.0, 118.0, 117.0]
    data, grp = market({"AAPL": rows_from_closes(seg_up)})
    assert signals(rule_by_id("F1-5"), data, grp, D(14))


def test_f1_three_down_trigger_needs_three_strict_consecutive_lower_closes():
    base = [120.0] * 12
    cases = {
        "tre ribassi": (base + [119.0, 118.0, 117.0], True),
        "solo due ribassi": (base + [119.0, 118.0], False),
        "uguale interrompe": (base + [119.0, 119.0, 118.0], False),
        "rialzo in mezzo": (base + [119.0, 120.0, 118.0, 117.0], False),
        "quattro ribassi": (base + [119.0, 118.0, 117.0, 116.0], True),
    }
    for name, (seg, fires) in cases.items():
        data, grp = market({"AAPL": rows_from_closes(seg)})
        got = signals(rule_by_id("F1-5"), data, grp, D(len(seg) - 1))
        assert bool(got) is fires, name
    # Priorita' = calo percentuale a 3 giorni (C_t / C_{t-3} - 1): 117/120 - 1, negativo.
    data, grp = market({"AAPL": rows_from_closes(base + [119.0, 118.0, 117.0])})
    (tk, prio, sl), = signals(rule_by_id("F1-5"), data, grp, D(14))
    assert tk == "AAPL" and sl is None
    assert prio == pytest.approx(117.0 / 120.0 - 1.0)


def test_f1_priority_is_lowest_rsi_and_strongest_three_day_drop_first():
    # Due titoli, stessi segnali: MSFT cade di piu' di AAPL -> RSI piu' basso e calo a 3 giorni
    # piu' forte; deve avere priorita' numerica piu' bassa (= prima).
    seg_a = [120.0] * 12 + [119.0, 118.0, 117.0]
    seg_m = [120.0] * 12 + [118.0, 115.0, 111.0]
    data, grp = market({"AAPL": rows_from_closes(seg_a), "MSFT": rows_from_closes(seg_m)})
    for cid in ("F1-1", "F1-5"):
        got = sorted(signals(rule_by_id(cid), data, grp, D(14)), key=lambda e: (e[1], e[0]))
        assert [tk for tk, _p, _s in got] == ["MSFT", "AAPL"], cid
    # RSI: a D(14) MSFT ha RSI minore (verifica diretta del criterio)
    rsi = {tk: float(se.rsi_wilder(df["Close"], 2).loc[D(14)]) for tk, df in data.items()
           if tk in ("AAPL", "MSFT")}
    assert rsi["MSFT"] < rsi["AAPL"] < sf.RSI_THRESHOLD


def test_f1_universe_u_s_is_g1_and_u_e_is_g2_g3():
    seg = rows_from_closes(SEG_RSI)
    data, grp = market({"AAPL": seg, "XLK": seg, "ZZZ": seg})
    for cid, who in (("F1-1", "AAPL"), ("F1-2", "XLK"), ("F1-3", "AAPL"), ("F1-4", "XLK"),
                     ("F1-5", None), ("F1-6", None)):
        got = {tk for tk, _p, _s in signals(rule_by_id(cid), data, grp, D(12))}
        if who:
            assert got == {who}, cid  # ZZZ (fuori universo) non entra mai
        else:
            assert got == set()  # a D(12) c'e' un solo ribasso: 3 ribassi non scatta
    seg3 = rows_from_closes([120.0] * 12 + [119.0, 118.0, 117.0])
    data, grp = market({"AAPL": seg3, "XLK": seg3, "ZZZ": seg3})
    assert {t for t, _p, _s in signals(rule_by_id("F1-5"), data, grp, D(14))} == {"AAPL"}
    assert {t for t, _p, _s in signals(rule_by_id("F1-6"), data, grp, D(14))} == {"XLK"}
    assert {t for t, _p, _s in signals(rule_by_id("F1-7"), data, grp, D(14))} == {"AAPL"}
    assert {t for t, _p, _s in signals(rule_by_id("F1-8"), data, grp, D(14))} == {"XLK"}


# --------------------------------------------------------------------------------------
# F1: uscite (2.1, 2.2)
# --------------------------------------------------------------------------------------


def _row(close, sma5):
    return pd.Series({"Close": close, "sma5": sma5})


@pytest.mark.parametrize("cid", ["F1-1", "F1-2", "F1-5", "F1-6"])
def test_f1_sma5_exit_flag_close_above_sma5_or_after_10_closes(cid):
    r = rule_by_id(cid)
    assert r.exit_flag(_row(101.0, 100.0), 2) == "sma5"
    assert r.exit_flag(_row(100.0, 100.0), 2) is None  # confronto stretto
    assert r.exit_flag(_row(99.0, 100.0), 9) is None
    assert r.exit_flag(_row(99.0, 100.0), 10) == "tempo"  # al piu' tardi dopo 10 chiusure
    assert r.exit_flag(_row(float("nan"), float("nan")), 4) is None


@pytest.mark.parametrize("cid", ["F1-3", "F1-4", "F1-7", "F1-8"])
def test_f1_time_exit_flag_ignores_sma5_and_fires_at_5(cid):
    r = rule_by_id(cid)
    assert r.exit_flag(_row(150.0, 100.0), 4) is None  # Close > SMA5 non basta
    assert r.exit_flag(_row(99.0, 100.0), 5) == "tempo"
    assert r.exit_flag(_row(99.0, 100.0), 6) == "tempo"


def test_f1_sma5_exit_in_simulation_and_ten_close_cap():
    # Segnale a D(12) (118), entrata all'apertura di D(13). Chiusure in posizione: 115, 111, 112,
    # 120. A D(16) Close 120 > SMA5 (115,2): uscita all'apertura di D(17), dopo 4 chiusure.
    n = len(SEG_RSI)
    data, grp = market({"AAPL": rows_from_closes(SEG_RSI)})
    t = simulate(rule_by_id("F1-1"), data, grp, n).trades.iloc[0]
    assert (t["signal_date"], t["entry_date"]) == (D(12), D(13))
    assert (t["exit_date"], t["reason"], t["exit_type"], t["bars_held"]) == (
        D(17), "sma5", "apertura", 4)
    # Cap: chiusure sempre in calo (mai sopra la SMA5): uscita dopo 10 chiusure (vendita a D(23)).
    falling = [120.0] * 12 + [118.0 - 3.0 * k for k in range(16)]
    data, grp = market({"AAPL": rows_from_closes(falling)})
    t = simulate(rule_by_id("F1-1"), data, grp, len(falling)).trades.iloc[0]
    assert (t["entry_date"], t["exit_date"], t["reason"], t["bars_held"]) == (
        D(13), D(23), "tempo", 10)


def test_f1_rule_exit_not_before_two_closes_in_position():
    # Close > SMA5 gia' alla prima chiusura in posizione: l'uscita di regola conta da 2 chiusure
    # (2.1), quindi non si esce prima. Segnale a D(12) (118), D(13) chiude a 130 (> SMA5).
    seg = [120.0] * 12 + [118.0, 130.0, 131.0, 131.0, 131.0]
    data, grp = market({"AAPL": rows_from_closes(seg)})
    t = simulate(rule_by_id("F1-1"), data, grp, len(seg)).trades.iloc[0]
    assert t["entry_date"] == D(13) and t["bars_held"] >= 2
    assert t["exit_date"] == D(15)  # segnato alla 2a chiusura (D(14)), venduto all'apertura D(15)


# --------------------------------------------------------------------------------------
# F1: ingresso a t+1 per tutte le 8 varianti, tramite simulate_swing (3.1)
# --------------------------------------------------------------------------------------

# 3 ribassi a D(14); RSI(2) < 10 gia' a D(12) (119 dopo il salto).
SEG_BOTH = [120.0] * 12 + [119.0, 118.0, 117.0] + [117.0] * 3 + [121.0] * 12
SIGNAL_IDX = {"rsi2": 12, "3ribassi": 14}


@pytest.mark.parametrize(("cid", "trigger", "exit_kind", "hold", "universe"), F1_EXPECTED)
def test_f1_entry_is_next_open_after_signal_close(cid, trigger, exit_kind, hold, universe):
    rows = rows_from_closes(SEG_BOTH, open_shift=0.25)  # Open != Close precedente
    data, grp = market({"AAPL": rows, "XLK": rows})
    res = simulate(rule_by_id(cid), data, grp, len(SEG_BOTH))
    target = "AAPL" if universe == "U_S" else "XLK"
    assert set(res.trades["ticker"]) == {target}  # l'altro universo non negozia
    t = res.trades.iloc[0]
    s = SIGNAL_IDX[trigger]
    assert t["signal_date"] == D(s)
    assert t["entry_date"] == D(s + 1) and t["entry_idx"] == s + 1
    assert t["ref_entry"] == pytest.approx(SEG_BOTH[s] + 0.25)  # apertura di t+1, non Close_t
    assert t["ref_entry"] != SEG_BOTH[s]
    assert pd.isna(t["sl_pct"])  # F1: nessuno stop
    if exit_kind == "tempo":
        assert t["reason"] == "tempo" and t["bars_held"] == 5
        assert t["exit_idx"] - t["entry_idx"] == 5  # venduto all'apertura dopo la 5a chiusura
    else:
        assert t["reason"] in ("sma5", "tempo") and 2 <= t["bars_held"] <= 10


# --------------------------------------------------------------------------------------
# F2: rottura di Donchian (2.3, 10.5)
# --------------------------------------------------------------------------------------

FLAT = (100.0, 100.0, 100.0, 100.0)
# Barra di rottura: prev close 100, O 100, H 106, L 100, C 105. Tutti i TR precedenti sono 0,
# quindi ATR14 = 6/14 esatto; il canale (N=20 e N=55) e' 100.
BREAK = (100.0, 106.0, 100.0, 105.0)
ATR_BREAK = 6.0 / 14.0


def test_f2_breakout_signal_stop_and_priority_hand_computed():
    data, grp = market({"AAPL": [FLAT] * 5 + [BREAK] + [FLAT] * 3})
    for i in range(5):
        assert signals(rule_by_id("F2-1"), data, grp, D(i)) == []
    expected_prio = -(105.0 - 100.0) / ATR_BREAK  # segno cambiato: "dal valore piu' alto"
    for cid, m in (("F2-1", 2.0), ("F2-2", 2.0), ("F2-3", 3.0), ("F2-4", 3.0),
                   ("F2-5", 2.0), ("F2-6", 2.0), ("F2-7", 3.0), ("F2-8", 3.0)):
        (tk, prio, sl), = signals(rule_by_id(cid), data, grp, D(5))
        assert tk == "AAPL"
        assert prio == pytest.approx(expected_prio, rel=1e-9), cid
        assert sl == pytest.approx(m * ATR_BREAK / 105.0, rel=1e-9), cid  # 10.5: m ATR14 / Close


def test_f2_channel_excludes_todays_high_and_is_strict():
    # Close di oggi = massimo del canale (100): non e' una rottura (strettamente maggiore).
    data, grp = market({"AAPL": [FLAT] * 5 + [(100.0, 100.0, 90.0, 100.0)]})
    assert signals(rule_by_id("F2-1"), data, grp, D(5)) == []
    # High di oggi altissimo ma Close sotto il canale: il canale non include oggi, nessun segnale.
    data, grp = market({"AAPL": [FLAT] * 5 + [(100.0, 130.0, 95.0, 99.0)]})
    assert signals(rule_by_id("F2-1"), data, grp, D(5)) == []
    # Close 100.01 > 100: rottura (c'e' una barra con ATR > 0).
    data, grp = market({"AAPL": [FLAT] * 5 + [(100.0, 100.5, 99.5, 100.01)]})
    assert signals(rule_by_id("F2-1"), data, grp, D(5))


def test_f2_n20_vs_n55_use_different_channels():
    # Una barra a High 110 (e Close 100) 40 barre prima della rottura: dentro le ultime 55
    # ma fuori dalle ultime 20. Rottura a 105: valida per N=20 (canale 100), non per N=55 (110).
    n_pre = 40
    rows = [FLAT] * 5 + [(100.0, 110.0, 100.0, 100.0)] + [FLAT] * n_pre + [BREAK]
    data, grp = market({"AAPL": rows})
    t = len(rows) - 1
    for cid in ("F2-1", "F2-2", "F2-3", "F2-4"):
        assert signals(rule_by_id(cid), data, grp, D(t)), cid
    for cid in ("F2-5", "F2-6", "F2-7", "F2-8"):
        assert signals(rule_by_id(cid), data, grp, D(t)) == [], cid
    # e oltre i 55 giorni di distanza il massimo di 110 esce dal canale N=55.
    rows = [FLAT] * 5 + [(100.0, 110.0, 100.0, 100.0)] + [FLAT] * 55 + [BREAK]
    data, grp = market({"AAPL": rows})
    assert signals(rule_by_id("F2-5"), data, grp, D(len(rows) - 1))


def test_f2_priority_orders_by_breakout_strength_in_atr_units():
    strong = BREAK  # (105-100)/ATR con ATR = 6/14 -> 11,67
    weak = (100.0, 103.0, 100.0, 102.0)  # (102-100)/(3/14) = 9,33
    data, grp = market({"AAPL": [FLAT] * 5 + [weak], "MSFT": [FLAT] * 5 + [strong]})
    got = signals(rule_by_id("F2-1"), data, grp, D(5))  # snapshot_signals ordina per priorita'
    assert [tk for tk, _p, _s in got] == ["MSFT", "AAPL"]  # MSFT prima nonostante l'alfabeto
    assert got[0][1] == pytest.approx(-(5.0) / ATR_BREAK) and got[1][1] == pytest.approx(
        -2.0 / (3.0 / 14.0))


def test_f2_universe_is_u_a_and_no_trend_filter():
    # ZZZ non e' in U_A; XLK (G2) e AAPL (G1) si'. Nessun filtro di trend: la rottura vale anche
    # con la SMA200 sopra il prezzo (prima del segmento il titolo cade a 80).
    data, grp = market({"AAPL": [FLAT] * 5 + [BREAK], "XLK": [FLAT] * 5 + [BREAK],
                        "ZZZ": [FLAT] * 5 + [BREAK]})
    got = {t for t, _p, _s in signals(rule_by_id("F2-1"), data, grp, D(5))}
    assert got == {"AAPL", "XLK"}
    low = [(80.0, 80.0, 80.0, 80.0)] * 5 + [(80.0, 86.0, 80.0, 85.0)]
    data, grp = market({"AAPL": low})
    assert signals(rule_by_id("F2-1"), data, grp, D(5)) == []  # canale = 100 (barre di riscaldamento)


def test_f2_no_signal_when_atr_is_zero():
    # Nessuna barra con range: Close > canale ma ATR = 0 (stop nullo): niente segnale (A8).
    gap = (101.0, 101.0, 101.0, 101.0)  # TR = |H - Cprev| = 1 -> ATR > 0: segnale
    data, grp = market({"AAPL": [FLAT] * 5 + [gap]})
    assert signals(rule_by_id("F2-1"), data, grp, D(5))
    rows = frame_from_rows([FLAT] * 3).copy()
    prep = rule_by_id("F2-1").prepare(rows, {})
    assert (prep["atr14"].dropna() == 0).all() and not prep["f2_signal"].any()
    assert prep["f2_prio"].isna().all()  # niente divisione per zero: priorita' non definita


@pytest.mark.parametrize("cid", ["F2-1", "F2-2", "F2-3", "F2-4", "F2-5", "F2-6", "F2-7", "F2-8"])
def test_f2_exit_flag_is_time_only(cid):
    r = rule_by_id(cid)
    h = r.hold
    row = pd.Series({"Close": 1.0})
    assert r.exit_flag(row, h - 1) is None
    assert r.exit_flag(row, h) == "tempo" and r.exit_flag(row, h + 1) == "tempo"


def test_f2_entry_next_open_stop_level_and_time_exit_in_simulation():
    # Rottura a D(5), entrata all'apertura di D(6) a 105,5 (non alla chiusura 105).
    after = [(105.5, 106.0, 105.2, 105.8)] + [(105.8, 106.0, 105.5, 105.8)] * 14
    data, grp = market({"AAPL": [FLAT] * 5 + [BREAK] + after})
    n = 6 + len(after)
    t = simulate(rule_by_id("F2-1"), data, grp, n).trades.iloc[0]
    sl = 2.0 * ATR_BREAK / 105.0
    assert (t["signal_date"], t["entry_date"]) == (D(5), D(6))
    assert t["ref_entry"] == 105.5 and t["sl_pct"] == pytest.approx(sl)
    # Uscita a tempo dopo H = 10 chiusure: entrata D(6) = 1a chiusura, 10a a D(15), vendita a D(16).
    assert (t["exit_type"], t["reason"], t["bars_held"]) == ("apertura", "tempo", 10)
    assert t["exit_date"] == D(16)
    # Stesso ingresso con H = 20: la serie finisce a D(20), chiusura forzata di fine blocco.
    t20 = simulate(rule_by_id("F2-2"), data, grp, n).trades.iloc[0]
    assert t20["exit_type"] == "fine_blocco"


def test_f2_initial_stop_is_hit_intraday_at_the_stop_price():
    stop = 105.5 * (1.0 - 2.0 * ATR_BREAK / 105.0)  # fill = Open (costi nulli)
    # stop = 105,5 x (1 - 0,008163) = 104,64; D(6) ha Low 105,2 (sopra), D(7) ha Low 104,0 (sotto).
    after = [(105.5, 106.0, 105.2, 105.8), (105.8, 105.9, 104.0, 104.5)]
    after += [(104.5, 104.6, 104.4, 104.5)] * 5
    data, grp = market({"AAPL": [FLAT] * 5 + [BREAK] + after})
    t = simulate(rule_by_id("F2-1"), data, grp, 6 + len(after)).trades.iloc[0]
    assert t["exit_type"] == "intraday" and t["reason"] == "stop"
    assert t["exit_date"] == D(7) and t["ref_exit"] == pytest.approx(stop)
    assert 104.0 < stop < 105.2


# --------------------------------------------------------------------------------------
# Nessun lookahead; solo barre valide (3.1, audit 1, 10.8)
# --------------------------------------------------------------------------------------


def random_market(seed=7, n=IDX_LEN + 120):
    """Passeggiate casuali su 4 ticker (AAPL, MSFT in U_S; XLK e SPY in U_E), 380 barre."""
    idx = pd.bdate_range("2005-01-03", periods=n)
    rng = np.random.default_rng(seed)
    data = {}
    for tk in ("AAPL", "MSFT", "XLK", "SPY"):
        c = 100 * np.cumprod(1 + rng.normal(0.0006, 0.013, n))
        o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.004, n))
        h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.004, n)))
        lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.004, n)))
        data[tk] = pd.DataFrame({"Open": o, "High": h, "Low": lo, "Close": c, "Volume": 1e9},
                                index=idx)
    return data, {tk: GROUPS[tk] for tk in data}, idx


def truncated(data, date):
    return {k: v.loc[v.index <= date] for k, v in data.items()}


def test_truncation_test_signals_identical_with_full_and_cut_data_all_16_configs():
    data, grp, idx = random_market()
    dates = idx[300::9]
    n_by_config = {}
    for rule in sf.all_configs():
        for d in dates:
            full = se.snapshot_signals(data, {}, grp, rule, d)
            cut = se.snapshot_signals(truncated(data, d), {}, grp, rule, d)
            assert full == cut, (rule.config_id, d)
            n_by_config[rule.config_id] = n_by_config.get(rule.config_id, 0) + len(full["entries"])
    assert all(n_by_config[c.config_id] > 0 for c in sf.all_configs())  # test non banale


def test_changing_bars_after_t_does_not_change_the_signal_at_t():
    data, grp, idx = random_market(seed=3)
    t0 = idx[330]
    altered = {k: v.copy() for k, v in data.items()}
    rng = np.random.default_rng(5)
    for v in altered.values():
        mask = v.index > t0
        scale = rng.uniform(0.6, 1.5, (int(mask.sum()), 1))
        v.loc[mask, se.OHLC] = v.loc[mask, se.OHLC].to_numpy() * scale
        v.loc[mask, "High"] = v.loc[mask, se.OHLC].max(axis=1)
        v.loc[mask, "Low"] = v.loc[mask, se.OHLC].min(axis=1)
    n_signals = 0
    for rule in sf.all_configs():
        for d in idx[270:331:10]:
            a = se.snapshot_signals(data, {}, grp, rule, d)
            b = se.snapshot_signals(altered, {}, grp, rule, d)
            assert a == b, (rule.config_id, d)
            n_signals += len(a["entries"])
    assert n_signals > 0
    # e il controllo negativo: dopo t0 le serie alterate producono segnali diversi
    differs = any(
        se.snapshot_signals(data, {}, grp, r, d) != se.snapshot_signals(altered, {}, grp, r, d)
        for r in sf.all_configs() for d in idx[335::12]
    )
    assert differs


def test_prepare_is_causal_row_by_row_for_every_config():
    data, _grp, idx = random_market(seed=9)
    df = data["AAPL"]
    for rule in sf.all_configs():
        full = rule.prepare(df.copy(), {})
        for k in (270, 320, 370):
            part = rule.prepare(df.iloc[: k + 1].copy(), {})
            pd.testing.assert_frame_equal(full.iloc[: k + 1], part, check_exact=False)
        assert full.index.equals(df.index) and set(se.OHLCV) <= set(full.columns)
        assert "eligible" not in full.columns  # nome riservato al motore


def test_signal_uses_only_valid_bars_invalid_bar_is_ignored_by_indicators():
    # D(5) di AAPL e' una barra non valida (Volume 0 su G1, 1.5) con prezzi folli; la regola non
    # la vede: nessun segnale a D(6) e segnale a D(12) identico a quello della serie senza la barra.
    rows = rows_from_closes(SEG_RSI)
    poison = list(rows)
    poison[5] = (300.0, 300.0, 300.0, 300.0)
    rule = rule_by_id("F1-1")
    clean_data, grp = market({"AAPL": rows})
    bad = frame_from_rows(poison)
    bad.loc[D(5), "Volume"] = 0.0
    bad_data = {**clean_data, "AAPL": bad}
    good = frame_from_rows(poison)
    good_data = {**clean_data, "AAPL": good}
    assert signals(rule, bad_data, grp, D(6)) == []
    # Equivale esattamente alla serie con quella barra assente (la barra non valida non esiste).
    dropped = {**clean_data, "AAPL": frame_from_rows(rows).drop(index=D(5))}
    assert signals(rule, bad_data, grp, D(12)) == signals(rule, dropped, grp, D(12))
    assert signals(rule, bad_data, grp, D(12))
    # Controllo: con la stessa barra VALIDA il segnale a D(12) cambia (l'RSI e' piu' alto),
    # quindi il test distingue davvero le due situazioni.
    assert signals(rule, good_data, grp, D(12)) != signals(rule, bad_data, grp, D(12))
    # La barra del giorno stesso non valida: nessun segnale (la regola non vede strumenti senza
    # barra valida in t).
    bad2 = frame_from_rows(rows)
    bad2.loc[D(12), "Volume"] = 0.0
    assert signals(rule, {**clean_data, "AAPL": bad2}, grp, D(12)) == []


def test_f2_signal_uses_only_valid_bars_for_channel_and_atr():
    rows = [FLAT] * 5 + [BREAK]
    poison = list(rows)
    poison[2] = (100.0, 500.0, 100.0, 100.0)  # un High enorme nel canale: se fosse valido, niente rottura
    base, grp = market({"AAPL": rows})
    bad = frame_from_rows(poison)
    bad.loc[D(2), "Volume"] = 0.0
    good = frame_from_rows(poison)
    rule = rule_by_id("F2-1")
    dropped = {**base, "AAPL": frame_from_rows(rows).drop(index=D(2))}
    assert signals(rule, {**base, "AAPL": bad}, grp, D(5)) == signals(rule, dropped, grp, D(5))
    assert signals(rule, base, grp, D(5))
    assert signals(rule, {**base, "AAPL": good}, grp, D(5)) == []  # barra valida: canale = 500


# --------------------------------------------------------------------------------------
# A3: parametri sovrascrivibili (8.4, vicini a +-20%), default identici al prereg
# --------------------------------------------------------------------------------------

PREREG_DOC = Path(__file__).resolve().parents[1] / "docs" / "PREREG_SWING.md"


def _prereg_rows(pattern):
    rows = {}
    for line in PREREG_DOC.read_text(encoding="utf-8").splitlines():
        m = re.match(pattern, line)
        if m:
            rows[m.group(1)] = tuple(g.strip() for g in m.groups()[1:])
    return rows


def test_grid_equals_the_frozen_prereg_document_for_f1_and_f2():
    f1 = _prereg_rows(r"^\|\s*(F1-\d)\s*\|([^|]+)\|([^|]+)\|\s*(U_[SE])\s*\|\s*$")
    f2 = _prereg_rows(r"^\|\s*(F2-\d)\s*\|\s*(\d+)\s*\|\s*(\d,\d)\s*\|\s*(\d+)\s*\|\s*$")
    assert len(f1) == 8 and len(f2) == 8
    cfgs = {c.config_id: c for c in sf.all_configs()}
    for cid, (trigger, exit_txt, universe) in f1.items():
        c = cfgs[cid]
        assert (c.trigger == "rsi2") == (trigger == "RSI(2) < 10")
        assert (c.exit_kind == "sma5") == exit_txt.startswith("Close > SMA5")
        assert c.universe_name == universe
        # i testi di params sono quelli congelati e non hanno parametri in piu'
        assert c.params["trigger"] == ("RSI(2) < 10" if c.trigger == "rsi2" else "3 chiusure in calo")
        assert c.params["exit"] == ("Close > SMA5 o 10 chiusure" if c.exit_kind == "sma5" else "tempo")
        assert set(c.params) == {"trigger", "exit", "H", "universe"}
        assert c.params["H"] == (10 if c.exit_kind == "sma5" else 5)
    for cid, (n, m, h) in f2.items():
        assert cfgs[cid].params == {"N": int(n), "m": float(m.replace(",", ".")), "H": int(h),
                                    "universe": "U_A"}


def test_make_rule_without_override_equals_all_configs():
    cfgs = {c.config_id: c for c in sf.all_configs()}
    for cid, c in cfgs.items():
        r = sf.make_rule(cid)
        assert type(r) is type(c) and r.config_id == cid and r.params == c.params
        assert r.universe == c.universe
    with pytest.raises(KeyError):
        sf.make_rule("F1-9")


def test_overrides_keep_config_id_and_show_in_params_only_when_they_differ():
    r = sf.make_rule("F1-5", down_days=4, trend_sma=240, H=8)
    assert r.config_id == "F1-5" and r.family == "F1"
    assert r.params == {"trigger": "4 chiusure in calo", "exit": "Close > SMA5 o 8 chiusure",
                        "H": 8, "universe": "U_S", "down_days": 4, "trend_sma": 240}
    same = sf.make_rule("F1-5", down_days=3, trend_sma=200, exit_sma=5, rsi_threshold=10.0,
                        rsi_period=2, H=10)
    assert same.params == sf.make_rule("F1-5").params
    r2 = sf.make_rule("F2-6", N=44, m=2.4, H=16, atr_n=11)
    assert r2.config_id == "F2-6" and r2.params == {"N": 44, "m": 2.4, "H": 16, "universe": "U_A",
                                                    "atr_n": 11}
    assert len(sf.all_configs()) == 16  # gli override non sono prove


def test_unknown_or_invalid_overrides_are_rejected():
    with pytest.raises(ValueError, match="override sconosciuti"):
        sf.make_rule("F1-1", N=20)
    with pytest.raises(ValueError, match="override sconosciuti"):
        sf.make_rule("F2-1", trend_sma=200)
    for bad in ({"rsi_threshold": 0.0}, {"down_days": 0}, {"H": 4.5}, {"trend_sma": -1}):
        with pytest.raises(ValueError):
            sf.make_rule("F1-1", **bad)
    for bad in ({"m": 0.0}, {"N": 0}, {"atr_n": 0}, {"H": 0}):
        with pytest.raises(ValueError):
            sf.make_rule("F2-1", **bad)


def test_n_down_with_three_equals_the_engine_three_down():
    rng = np.random.default_rng(2)
    close = pd.Series(100.0 + np.cumsum(rng.normal(0.0, 1.0, 500)))
    pd.testing.assert_series_equal(sf.n_down(close, 3), se.three_down(close))
    assert sf.n_down(close, 2).sum() > sf.n_down(close, 3).sum() > sf.n_down(close, 4).sum() > 0


def test_f1_rsi_threshold_override_moves_the_cut():
    # Salto +20, 3 barre piatte, poi un calo d: RSI(d) = 62,5 / (0,625 + d/2) (vedi il test sopra).
    # d = 9 -> 12,20 ; 10,5 -> 10,64 ; 12 -> 9,43 ; 14 -> 8,20 ; 15 -> 7,69.
    seen = set()
    for d, expected_rsi in ((9.0, 12.20), (10.5, 10.64), (12.0, 9.43), (14.0, 8.20), (15.0, 7.69)):
        seg = [120.0] * 4 + [120.0 - d]
        data, grp = market({"AAPL": rows_from_closes(seg)})
        rsi = float(se.rsi_wilder(data["AAPL"]["Close"], 2).loc[D(4)])
        assert rsi == pytest.approx(expected_rsi, abs=0.01)
        for thr in (8.0, 10.0, 12.0):
            got = bool(signals(sf.make_rule("F1-1", rsi_threshold=thr), data, grp, D(4)))
            assert got is (rsi < thr), (d, thr)
            seen.add((thr, got))
    assert len(seen) == 6  # ogni soglia scatta in qualche caso e in qualche altro no


def test_f1_down_days_override_changes_the_number_of_required_drops():
    base = [120.0] * 12
    cases = {  # chiusure del segmento -> (2 ribassi, 3 ribassi, 4 ribassi)
        "due ribassi": (base + [119.0, 118.0], (True, False, False)),
        "tre ribassi": (base + [119.0, 118.0, 117.0], (True, True, False)),
        "quattro ribassi": (base + [119.0, 118.0, 117.0, 116.0], (True, True, True)),
        "uguale interrompe": (base + [119.0, 119.0, 118.0], (False, False, False)),
    }
    for name, (seg, expected) in cases.items():
        data, grp = market({"AAPL": rows_from_closes(seg)})
        got = tuple(
            bool(signals(sf.make_rule("F1-5", down_days=n), data, grp, D(len(seg) - 1)))
            for n in (2, 3, 4)
        )
        assert got == expected, name
    # priorita' = calo percentuale sulla stessa finestra: C_t / C_{t-n} - 1
    data, grp = market({"AAPL": rows_from_closes(base + [119.0, 118.0, 117.0, 116.0])})
    (_tk, prio, _sl), = signals(sf.make_rule("F1-5", down_days=4), data, grp, D(15))
    assert prio == pytest.approx(116.0 / 120.0 - 1.0)


def test_f1_sma_window_overrides_follow_the_independent_sma():
    # 100 barre a 200, poi 160 a 100 (riscaldamento), poi il segmento: a D(12) il Close e' 118 e
    # SMA160 ~ 101,6 e SMA200 ~ 115 (< 118: passano), SMA240 ~ 129 (> 118: blocca).
    rows = rows_from_closes(SEG_RSI)
    df = frame_from_rows(rows)
    df.iloc[:100, :4] = 200.0
    data = {"SPY": frame_from_rows([(100.0,) * 4] * len(rows)), "AAPL": df}
    grp = {tk: GROUPS[tk] for tk in data}
    close = df["Close"]
    for n, passes in ((160, True), (200, True), (240, False)):
        assert bool(close.loc[D(12)] > se.sma(close, n).loc[D(12)]) is passes
        r = sf.make_rule("F1-1", trend_sma=n)
        assert bool(signals(r, data, grp, D(12))) is passes
        assert r.params.get("trend_sma", 200) == n
    # SMA5 di uscita: la colonna usata da exit_flag e' calcolata con la finestra scelta
    for n in (4, 5, 6):
        prep = sf.make_rule("F1-1", exit_sma=n).prepare(df, {})
        pd.testing.assert_series_equal(prep["sma5"], se.sma(close, n), check_names=False)
    # periodo dell'RSI
    prep = sf.make_rule("F1-1", rsi_period=3).prepare(df, {})
    pd.testing.assert_series_equal(prep["rsi2"], se.rsi_wilder(close, 3), check_names=False)


def test_f1_hold_override_for_both_exit_kinds():
    for h in (8, 12):  # tetto 10 -> 8, 12
        r = sf.make_rule("F1-1", H=h)
        assert r.params["H"] == h and r.hold == h
        assert r.exit_flag(_row(99.0, 100.0), h - 1) is None
        assert r.exit_flag(_row(99.0, 100.0), h) == "tempo"
        assert r.exit_flag(_row(101.0, 100.0), 2) == "sma5"  # il confronto con la SMA5 resta
    for h in (4, 6):  # H 5 -> 4, 6
        r = sf.make_rule("F1-3", H=h)
        assert r.params["H"] == h and r.params["exit"] == "tempo"
        assert r.exit_flag(_row(150.0, 100.0), h - 1) is None
        assert r.exit_flag(_row(99.0, 100.0), h) == "tempo"


def test_f2_channel_length_override():
    spike = (100.0, 110.0, 100.0, 100.0)  # High 110 dentro il canale, Close 100
    for dist in (18, 20, 22, 30):
        rows = [FLAT] * 5 + [spike] + [FLAT] * (dist - 1) + [BREAK]
        data, grp = market({"AAPL": rows})
        t = len(rows) - 1
        got = tuple(bool(signals(sf.make_rule("F2-1", N=n), data, grp, D(t))) for n in (16, 20, 24))
        # lo spike dista ``dist`` barre da t: sta nel canale (High da t-N a t-1) se dist <= N,
        # e allora la rottura a 105 non c'e' (canale = 110)
        assert got == (dist > 16, dist > 20, dist > 24), dist


def test_f2_stop_multiplier_and_atr_period_overrides():
    data, grp = market({"AAPL": [FLAT] * 5 + [BREAK]})
    for m in (1.6, 2.0, 2.4):
        (_tk, _p, sl), = signals(sf.make_rule("F2-1", m=m), data, grp, D(5))
        assert sl == pytest.approx(m * ATR_BREAK / 105.0)
    for n in (11, 14, 17):  # solo il TR della barra di rottura e' diverso da zero: ATR_n = 6 / n
        (_tk, prio, sl), = signals(sf.make_rule("F2-1", atr_n=n), data, grp, D(5))
        assert sl == pytest.approx(2.0 * (6.0 / n) / 105.0)
        assert prio == pytest.approx(-5.0 / (6.0 / n))
    r = sf.make_rule("F2-1", H=8)
    assert r.exit_flag(pd.Series({"Close": 1.0}), 7) is None
    assert r.exit_flag(pd.Series({"Close": 1.0}), 8) == "tempo"
