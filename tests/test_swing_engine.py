"""Test del motore swing (research/swing_engine.py, docs/PREREG_SWING.md sezioni 1.4, 1.5, 3, 4, 10).

Solo dati SINTETICI costruiti a mano: nessuna rete, nessun broker, nessun LLM, nessun dato reale.
Il filtro di ammissibilita' chiede 252 barre valide, quindi ogni serie parte con 260 barre piatte
di riscaldamento seguite da un segmento di poche barre scritte a mano (``Env.d(i)`` = data i-esima
del segmento = indice di calendario i del blocco). Ogni test cita la regola del prereg che copre.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from research import swing_engine as se, swing_stats as ss
from tradingagents.quant import trade_sim as ts

N_WARM = 260
ZERO = se.SwingCosts({g: se.GroupCost(0.0, 0.0, 0.0, 0.0) for g in ("G1", "G2", "G3", "G4")})
BASE = se.make_costs("base")


# --------------------------------------------------------------------------------------
# Costruzione dei dati
# --------------------------------------------------------------------------------------


def flat(n, p=100.0):
    return [(p, p, p, p)] * n


class Env:
    """Calendario sintetico: ``N_WARM`` barre di riscaldamento e ``n`` sedute di segmento."""

    def __init__(self, n, n_warm=N_WARM):
        self.n, self.n_warm = n, n_warm
        self.idx = pd.bdate_range("2005-01-03", periods=n_warm + n)

    def d(self, i):
        return self.idx[self.n_warm + i]

    def frame(self, rows, vol=1e9, drop=(), warm_price=100.0, listed_from=0):
        assert len(rows) == self.n
        allrows = flat(self.n_warm, warm_price) + list(rows)
        a = np.array(allrows, dtype=float)
        df = pd.DataFrame(a, columns=se.OHLC, index=self.idx)
        df["Volume"] = vol
        df = df.iloc[listed_from:]
        if drop:
            df = df.drop(index=[self.d(i) for i in drop])
        return df

    @property
    def start(self):
        return str(self.d(0).date())

    @property
    def end(self):
        return str(self.d(self.n - 1).date())

    def market(self, rows_by_ticker, groups=None, frame_kw=None):
        data = {"SPY": self.frame(flat(self.n))}
        grp = {"SPY": "G3"}
        for tk, rows in rows_by_ticker.items():
            data[tk] = self.frame(rows, **(frame_kw or {}).get(tk, {}))
            grp[tk] = (groups or {}).get(tk, "G1")
        return data, grp


class Scripted:
    """Regola giocattolo: segnali scritti a mano (indice di segmento -> lista di segnali)."""

    def __init__(self, env, signals=None, hold=3, family="F1", params=None, targets=None,
                 sma_exit_at=None):
        self.env, self.hold = env, hold
        self.family, self.config_id, self.params = family, f"toy-{family}", params or {}
        self.signals = {env.d(i): v for i, v in (signals or {}).items()}
        self.targets = {env.d(i): v for i, v in (targets or {}).items()}
        self.sma_exit_at = sma_exit_at
        self.seen: dict = {}

    def prepare(self, ohlcv, aux):
        return ohlcv.copy()

    def entries(self, frames, date):
        self.seen[date] = sorted(frames)
        return [(tk, pr, sl) for tk, pr, sl in self.signals.get(date, []) if tk in frames]

    def exit_flag(self, row, bars_held):
        if self.sma_exit_at is not None and bars_held >= self.sma_exit_at:
            return "sma5"
        return "tempo" if bars_held >= self.hold else None

    def target_set(self, frames, date):
        self.seen[date] = sorted(frames)
        return [tk for tk in self.targets.get(date, []) if tk in frames]


def run(env, rows_by_ticker, rule, costs=ZERO, groups=None, K=5, P=200.0, frame_kw=None, **kw):
    data, grp = env.market(rows_by_ticker, groups, frame_kw)
    return se.simulate_swing(data, {}, grp, rule, costs, start=env.start, end=env.end,
                             size_eur=P, max_positions=K, **kw)


# --------------------------------------------------------------------------------------
# 1.4 Ammissibilita' e 1.5 qualita' dei dati
# --------------------------------------------------------------------------------------


def test_universe_lists_are_closed():
    assert len(se.G2_TICKERS) == 11 and len(se.G3_TICKERS) == 16 and len(se.G4_TICKERS) == 11
    assert len(set(se.G1_TICKERS)) == len(se.G1_TICKERS)
    assert {"MA", "V", "AVGO", "TSLA", "META", "ABBV"} <= set(se.G1_TICKERS)
    assert set(se.G4_SPREAD) == set(se.G4_TICKERS)


def test_instrument_listed_after_2005_becomes_eligible_on_its_252nd_bar():
    env = Env(n=30)
    rule = Scripted(env)
    late = env.frame(flat(30), listed_from=env.n_warm - 100)  # 100 + 30 barre in tutto
    data, grp = env.market({"AAA": flat(30)})
    data["LATE"], grp["LATE"] = late, "G1"
    res = se.simulate_swing(data, {}, grp, rule, ZERO, start=env.start, end=env.end)
    assert res.calendar[0] == env.d(0)
    assert all("LATE" not in v for v in rule.seen.values())  # 130 barre < 252
    # con 252+ barre dall'inizio del segmento: ammissibile esattamente alla 252-esima barra valida
    env2 = Env(n=40)
    rule2 = Scripted(env2)
    data2, grp2 = env2.market({})
    data2["LATE"], grp2["LATE"] = env2.frame(flat(40), listed_from=env2.n_warm - 240), "G1"
    se.simulate_swing(data2, {}, grp2, rule2, ZERO, start=env2.start, end=env2.end)
    first = min(d for d, v in rule2.seen.items() if "LATE" in v)
    # 240 barre di riscaldamento + segmento: la barra numero 252 e' la dodicesima del segmento (indice 11)
    assert first == env2.d(11)


def test_dollar_volume_filter_applies_to_g1_g3_but_not_to_g4():
    env = Env(n=5)
    low_vol = 100_000.0  # 100 x 1e5 = 10 M$ < 20 M$
    data, grp = env.market({"STK": flat(5), "UCI": flat(5)}, groups={"UCI": "G4"},
                           frame_kw={"STK": {"vol": low_vol}, "UCI": {"vol": low_vol}})
    rule = Scripted(env)
    costs = se.SwingCosts(ZERO.by_group, {"UCI": 0.0})
    se.simulate_swing(data, {}, grp, rule, costs, start=env.start, end=env.end)
    seen = rule.seen[env.d(2)]
    assert "STK" not in seen and "UCI" in seen
    # e con 30 M$ di controvalore mediano lo stesso titolo e' ammissibile
    data["STK"] = env.frame(flat(5), vol=300_000.0)
    rule = Scripted(env)
    se.simulate_swing(data, {}, grp, rule, costs, start=env.start, end=env.end)
    assert "STK" in rule.seen[env.d(2)]


def test_ohlc_tolerance_small_inconsistency_is_corrected_large_is_invalid():
    idx = pd.bdate_range("2020-01-01", periods=3)
    df = pd.DataFrame(
        {"Open": [100.0, 100.0, 100.0], "High": [101.0, 101.0, 99.0], "Low": [99.0, 99.0, 99.0],
         "Close": [100.0, 100.0, 100.0], "Volume": [1e6, 1e6, 1e6]}, index=idx)
    df.loc[idx[0], "Low"] = 100.05  # 0,05% sopra min(Open, Close): si corregge
    df.loc[idx[1], "Low"] = 100.5  # 0,5%: non valida
    out = se.clean_frame(df, "G1")
    assert bool(out.loc[idx[0], "valid"]) and out.loc[idx[0], "Low"] == 100.0
    assert not out.loc[idx[1], "valid"] and out.loc[idx[1], "invalid_reason"] == "ohlc"
    assert not out.loc[idx[2], "valid"]  # High 99 < max(Open, Close) = 100 di oltre l'1%
    ok = out.loc[idx[0]]
    assert ok["Low"] <= min(ok["Open"], ok["Close"]) and ok["High"] >= max(ok["Open"], ok["Close"])


def test_invalid_bar_reasons_price_volume_and_flat_bars():
    idx = pd.bdate_range("2020-01-01", periods=4)
    df = pd.DataFrame({"Open": [10.0, 10.0, 0.0, 10.0], "High": [10.0] * 4, "Low": [10.0] * 4,
                       "Close": [10.0] * 4, "Volume": [0.0, 5.0, 5.0, np.nan]}, index=idx)
    g1 = se.clean_frame(df, "G1")
    assert list(g1["invalid_reason"]) == ["volume", "", "prezzo", "volume"]  # Volume = 0 o mancante
    g4 = se.clean_frame(df, "G4")
    # G4: nessun filtro sul solo volume; la barra piatta (O=H=L=C e Volume = 0) e' non valida
    assert list(g4["invalid_reason"]) == ["piatta", "", "prezzo", "piatta"]
    mov = df.copy()
    mov.loc[idx[0], "High"] = 11.0  # non piatta: Volume = 0 non basta per G4
    assert se.clean_frame(mov, "G4").loc[idx[0], "valid"]


def test_instrument_with_more_than_half_percent_invalid_bars_is_excluded_from_the_block():
    env = Env(n=250)
    bad = flat(250)
    bad_idx = [3, 40, 80, 120]  # 4 / 250 = 1,6% > 0,5%
    data, grp = env.market({"BAD": bad, "OK": flat(250)})
    data["BAD"] = data["BAD"].copy()
    data["BAD"].loc[[env.d(i) for i in bad_idx], "Volume"] = 0.0
    rule = Scripted(env, signals={5: [("BAD", 0.0, None), ("OK", 1.0, None)]})
    res = se.simulate_swing(data, {}, grp, rule, ZERO, start=env.start, end=env.end)
    assert "BAD" in res.excluded and "OK" not in res.excluded
    assert set(res.trades["ticker"]) == {"OK"}
    # con una sola barra non valida (0,4%) lo strumento resta
    data["BAD"] = env.frame(bad)
    data["BAD"].loc[env.d(7), "Volume"] = 0.0
    res = se.simulate_swing(data, {}, grp, Scripted(env), ZERO, start=env.start, end=env.end)
    assert res.excluded == {}


def test_g4_flat_bars_excluded_only_above_five_percent():
    idx = pd.bdate_range("2020-01-01", periods=100)
    base = pd.DataFrame({"Open": 10.0, "High": 10.5, "Low": 9.5, "Close": 10.0, "Volume": 1e3}, index=idx)
    flat_bars = base.copy()
    flat_bars.iloc[:4] = [10.0, 10.0, 10.0, 10.0, 0.0]  # 4% piatte
    q = se.block_quality({"X": se.clean_frame(flat_bars, "G4")}, {"X": "G4"}, idx[0], idx[-1])
    assert not q["X"]["excluded"] and q["X"]["n_flat"] == 4
    flat_bars.iloc[:6] = [10.0, 10.0, 10.0, 10.0, 0.0]  # 6%
    q = se.block_quality({"X": se.clean_frame(flat_bars, "G4")}, {"X": "G4"}, idx[0], idx[-1])
    assert q["X"]["excluded"]


def test_suspicious_jumps_flag_open_gap_with_calm_spy_and_big_close_moves():
    idx = pd.bdate_range("2020-01-01", periods=5)
    df = pd.DataFrame({"Open": [10, 10, 11.5, 10, 10.0], "High": 12.0, "Low": 9.0,
                       "Close": [10, 10, 11.5, 16.0, 10.0]}, index=idx)
    spy = pd.Series([100, 100, 100.5, 100.5, 100.0], index=idx)
    out = se.suspicious_jumps(df, spy)
    assert (idx[2], "salto_apertura") in set(zip(out["date"], out["kind"], strict=True))
    assert (idx[3], "salto_25") in set(zip(out["date"], out["kind"], strict=True))  # 11,5 -> 16: +39%


# --------------------------------------------------------------------------------------
# Indicatori (10.5)
# --------------------------------------------------------------------------------------


def test_rsi2_wilder_by_hand():
    close = pd.Series([10.0, 11.0, 10.0, 9.0, 10.0])
    rsi = se.rsi_wilder(close, 2)
    assert rsi.iloc[:2].isna().all()
    assert rsi.iloc[2] == pytest.approx(50.0)  # AU = AD = 0,5
    assert rsi.iloc[3] == pytest.approx(25.0)  # AU 0,25, AD 0,75
    assert rsi.iloc[4] == pytest.approx(62.5)  # AU 0,625, AD 0,375
    up = se.rsi_wilder(pd.Series([1.0, 2.0, 3.0, 4.0]), 2)
    assert up.iloc[3] == 100.0  # AD = 0 e AU > 0
    assert se.rsi_wilder(pd.Series([5.0, 5.0, 5.0, 5.0]), 2).iloc[3] == 50.0  # AU = AD = 0


def test_atr14_wilder_by_hand_and_first_bar_true_range():
    n = 20
    h = pd.Series([102.0] * n)
    lo = pd.Series([100.0] * n)
    c = pd.Series([101.0] * n)
    h.iloc[14] = 106.0  # TR = max(6, |106 - 101|, |100 - 101|) = 6
    atr = se.atr_wilder(h, lo, c, 14)
    assert atr.iloc[:13].isna().all()
    assert atr.iloc[13] == pytest.approx(2.0)  # media dei primi 14 TR
    assert atr.iloc[14] == pytest.approx((13 * 2.0 + 6.0) / 14)


def test_donchian_excludes_today_and_other_indicators():
    h = pd.Series([1.0, 2.0, 3.0, 2.0, 9.0])
    u = se.donchian_upper(h, 3)
    assert u.iloc[3] == 3.0 and u.iloc[4] == 3.0  # il 9 di oggi non entra nel canale
    assert se.sma(pd.Series([1.0, 2, 3, 4]), 3).iloc[3] == pytest.approx(3.0)
    c = pd.Series([5.0, 4.0, 3.0, 2.0, 3.0])
    assert list(se.three_down(c)) == [False, False, False, True, False]
    assert list(se.five_day_low(pd.Series([5.0, 6, 7, 8, 4, 9]))) == [False] * 4 + [True, False]
    assert se.momentum(pd.Series([100.0, 110.0, 121.0]), 2).iloc[2] == pytest.approx(0.21)


def test_wilder_averages_do_not_depend_on_the_block_start():
    rng = np.random.default_rng(3)
    c = pd.Series(100 + np.cumsum(rng.normal(0, 1, 300)))
    full = se.rsi_wilder(c, 2)
    assert full.iloc[150] == se.rsi_wilder(c.iloc[:151], 2).iloc[150]  # causale


def test_aux_asof_uses_last_value_not_after_t():
    vix = pd.Series([10.0, 20.0], index=pd.to_datetime(["2020-01-02", "2020-01-06"]))
    idx = pd.to_datetime(["2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07"])
    out = se.aux_asof(vix, idx)
    assert list(out) == [10.0, 10.0, 20.0, 20.0]


# --------------------------------------------------------------------------------------
# 3.1, 3.3: segnale a t, ingresso all'apertura di t+1, uscite, stop
# --------------------------------------------------------------------------------------


def seg(n=10, **over):
    rows = flat(n)
    for i, v in over.items():
        rows[int(i[1:])] = v
    return rows


def test_entry_is_at_next_open_never_at_signal_close_and_exit_at_open_after_hold():
    env = Env(10)
    rows = seg(d2=(100, 100, 100, 100), d3=(103, 104, 102, 103), d4=(103, 106, 103, 105),
               d5=(107, 108, 106, 107))
    rule = Scripted(env, signals={2: [("AAA", 0.0, None)]}, hold=2)
    res = run(env, {"AAA": rows}, rule)
    t = res.trades.iloc[0]
    assert t["signal_date"] == env.d(2) and t["entry_date"] == env.d(3)
    assert t["entry_date"] > t["signal_date"] and t["entry_idx"] == 3
    assert t["ref_entry"] == 103.0  # Open di t+1, non il Close 100 del segnale
    assert t["exit_date"] == env.d(5) and t["ref_exit"] == 107.0  # Open dopo la 2a chiusura
    assert (t["reason"], t["exit_type"], t["bars_held"]) == ("tempo", "apertura", 2)
    assert t["pnl_eur"] == pytest.approx(200 * (107 / 103 - 1))


def test_signal_never_produces_entry_on_or_before_signal_date_for_all_signal_days():
    env = Env(30)
    sig = {i: [("AAA", 0.0, None)] for i in range(0, 25, 4)}
    res = run(env, {"AAA": flat(30)}, Scripted(env, signals=sig, hold=2))
    assert len(res.trades) >= 3
    assert (res.trades["entry_date"] > res.trades["signal_date"]).all()
    assert (res.trades["entry_idx"] > res.calendar.get_indexer(res.trades["signal_date"])).all()


def test_entry_delay_two_enters_at_open_of_t_plus_two():
    env = Env(10)
    rows = seg(d3=(101, 101, 101, 101), d4=(102, 102, 102, 102))
    rule = Scripted(env, signals={2: [("AAA", 0.0, None)]}, hold=2)
    res = run(env, {"AAA": rows}, rule, entry_delay=2)
    t = res.trades.iloc[0]
    assert t["entry_date"] == env.d(4) and t["ref_entry"] == 102.0


def test_rule_exit_counts_only_from_two_closes_in_position():
    env = Env(12)
    rule = Scripted(env, signals={1: [("AAA", 0.0, None)]}, hold=1, sma_exit_at=1)
    res = run(env, {"AAA": flat(12)}, rule)
    t = res.trades.iloc[0]
    assert t["bars_held"] == 2 and t["exit_idx"] == t["entry_idx"] + 2  # hold = 1 viene ignorato


def test_no_new_signal_on_instrument_with_exit_flagged_same_close():
    env = Env(12)
    sig = {i: [("AAA", 0.0, None)] for i in range(12)}
    rule = Scripted(env, signals=sig, hold=2)
    res = run(env, {"AAA": flat(12)}, rule)
    # Con l'uscita segnata alla chiusura 2 lo strumento e' ancora "in posizione": nessun segnale
    # nasce alla chiusura 2 (ingresso a 3). Venduto all'apertura 3, il primo riacquisto possibile
    # e' il segnale alla chiusura 3, quindi ingresso all'apertura 4 (3.1 punto 3.4).
    t = res.trades.sort_values("entry_idx")
    assert list(t["entry_idx"][:2]) == [1, 4] and t.iloc[0]["exit_idx"] == 3
    assert t.iloc[1]["signal_date"] == env.d(3)


def test_stop_gap_open_below_stop_fills_at_open_whole_gap_is_paid():
    env = Env(10)
    rows = seg(d3=(100, 100, 100, 100), d4=(90, 91, 89, 90))  # apre sotto lo stop (95)
    rule = Scripted(env, signals={2: [("AAA", 0.0, 0.05)]}, hold=9)
    res = run(env, {"AAA": rows}, rule)
    t = res.trades.iloc[0]
    assert (t["reason"], t["exit_type"], t["exit_idx"]) == ("stop", "intraday", 4)
    assert t["ref_exit"] == 90.0 and t["pnl_eur"] == pytest.approx(200 * (90 / 100 - 1))


def test_stop_touched_inside_the_bar_fills_at_stop_price():
    env = Env(10)
    rows = seg(d3=(100, 100, 100, 100), d4=(99, 99, 94, 96))  # Low 94 <= stop 95, Open 99 sopra
    rule = Scripted(env, signals={2: [("AAA", 0.0, 0.05)]}, hold=9)
    t = run(env, {"AAA": rows}, rule).trades.iloc[0]
    assert (t["reason"], t["ref_exit"]) == ("stop", pytest.approx(95.0))
    assert t["exit_idx"] == 4


def test_stop_on_entry_day_uses_only_the_low_and_stop_is_from_the_fill_price():
    env = Env(10)
    rows = seg(d3=(100, 100, 94, 97))  # entra a 100, stop 95, Low 94: esce il giorno stesso
    t = run(env, {"AAA": rows}, Scripted(env, signals={2: [("AAA", 0.0, 0.05)]}, hold=9)).trades.iloc[0]
    assert t["exit_idx"] == t["entry_idx"] == 3 and t["ref_exit"] == pytest.approx(95.0)
    assert t["bars_held"] == 0


def test_stop_is_measured_from_executed_fill_with_costs():
    env = Env(10)
    rows = seg(d3=(100, 100, 100, 100), d4=(100, 100, 94.8, 99))
    costs = se.SwingCosts({**ZERO.by_group, "G1": se.GroupCost(0.0, 0.01, 0.0, 0.0)})
    rule = Scripted(env, signals={2: [("AAA", 0.0, 0.05)]}, hold=9)
    t = run(env, {"AAA": rows}, rule, costs=costs).trades.iloc[0]
    # fill 101 -> stop 95,95: Low 94,8 lo tocca; sul prezzo di riferimento Open 100 non sarebbe stato 95
    assert t["fill_entry"] == pytest.approx(101.0) and t["ref_exit"] == pytest.approx(101 * 0.95)


def test_entry_cancelled_when_open_is_already_beyond_the_stop():
    env = Env(10)
    rows = seg(d3=(94, 95, 93, 94))  # Open 94 <= 100 x 0,95
    res = run(env, {"AAA": rows}, Scripted(env, signals={2: [("AAA", 0.0, 0.05)]}))
    assert res.trades.empty
    assert list(res.rejected["reason"]) == ["salto in apertura"]
    # senza stop (F1, F4, F5) si compra comunque all'apertura, qualunque sia il salto
    res = run(env, {"AAA": rows}, Scripted(env, signals={2: [("AAA", 0.0, None)]}))
    assert len(res.trades) == 1 and res.trades.iloc[0]["ref_entry"] == 94.0


def test_missing_bar_on_entry_day_cancels_order_and_does_not_carry_it_over():
    env = Env(10)
    rule = Scripted(env, signals={2: [("AAA", 0.0, None)]}, hold=2)
    res = run(env, {"AAA": flat(10)}, rule, frame_kw={"AAA": {"drop": [3]}})
    assert res.trades.empty
    assert list(res.rejected["reason"]) == ["barra mancante"]
    assert res.rejected.iloc[0]["date"] == env.d(3)


def test_invalid_bar_on_entry_day_is_a_missing_bar():
    env = Env(250)  # una barra non valida su 250 = 0,4%: sotto la soglia di esclusione
    data, grp = env.market({"AAA": flat(250)})
    data["AAA"].loc[env.d(3), "Volume"] = 0.0  # G1: barra non valida
    res = se.simulate_swing(data, {}, grp, Scripted(env, signals={2: [("AAA", 0.0, None)]}), ZERO,
                            start=env.start, end=env.end)
    assert res.trades.empty and list(res.rejected["reason"]) == ["barra mancante"]


def test_pending_exit_executes_at_first_valid_open_after_missing_bar():
    env = Env(10)
    rule = Scripted(env, signals={1: [("AAA", 0.0, None)]}, hold=2)
    rows = seg(d5=(105, 105, 105, 105), d4=(104, 104, 104, 104))
    res = run(env, {"AAA": rows}, rule, frame_kw={"AAA": {"drop": [4]}})
    t = res.trades.iloc[0]
    assert t["entry_idx"] == 2 and t["reason"] == "tempo"
    assert t["exit_idx"] == 5 and t["ref_exit"] == 105.0  # il 4 manca: prima apertura valida


def test_stops_are_not_evaluated_on_invalid_bars():
    env = Env(250)
    rows = seg(250, d3=(100, 100, 100, 100), d4=(80, 80, 80, 80), d5=(100, 100, 100, 100))
    data, grp = env.market({"AAA": rows})
    data["AAA"].loc[env.d(4), "Volume"] = 0.0
    rule = Scripted(env, signals={2: [("AAA", 0.0, 0.05)]}, hold=999)
    res = se.simulate_swing(data, {}, grp, rule, ZERO, start=env.start, end=env.end)
    t = res.trades.iloc[0]
    assert t["reason"] == "fine periodo" and res.excluded == {}  # la barra a 80 non esiste: nessuno stop
    d = res.daily.set_index("date")
    assert d.loc[env.d(4), "exposure_eur"] == pytest.approx(200.0)  # valore dell'ultima chiusura valida


def test_block_end_closes_open_positions_at_close_paying_exit_costs():
    env = Env(6)
    rows = seg(6, d5=(100, 103, 100, 102))
    rule = Scripted(env, signals={3: [("AAA", 0.0, None)]}, hold=50)
    res = run(env, {"AAA": rows}, rule, costs=BASE)
    t = res.trades.iloc[0]
    assert t["open_at_end"] and t["reason"] == "fine periodo" and t["exit_type"] == "fine_blocco"
    assert t["exit_idx"] == 5 and t["ref_exit"] == 102.0
    assert t["fee_fixed_eur"] == pytest.approx(2 * 2.0 / 1.10)  # entrata e uscita
    assert res.daily["n_positions"].iloc[-1] == 1  # esposizione di fine seduta, prima della liquidazione
    assert res.daily["cash_eur"].iloc[-1] == pytest.approx(res.daily["equity_eur"].iloc[-1])


def test_first_signal_is_at_close_of_first_session_of_the_block():
    env = Env(8)
    rule = Scripted(env, signals={0: [("AAA", 0.0, None)]}, hold=2)
    res = run(env, {"AAA": flat(8)}, rule)
    assert res.trades.iloc[0]["signal_date"] == env.d(0) and res.trades.iloc[0]["entry_idx"] == 1


# --------------------------------------------------------------------------------------
# 3.2 Limiti del portafoglio
# --------------------------------------------------------------------------------------


def test_priority_decides_entries_and_alphabetical_order_breaks_ties():
    env = Env(10)
    sig = {2: [("CCC", 1.0, None), ("AAA", 2.0, None), ("BBB", 1.0, None)]}
    rule = Scripted(env, signals=sig, hold=2)
    res = run(env, {t: flat(10) for t in ["AAA", "BBB", "CCC"]}, rule, K=2)
    assert set(res.trades["ticker"]) == {"BBB", "CCC"}  # priorita' 1 (BBB prima di CCC), AAA fuori


def test_number_of_positions_never_exceeds_limit_and_one_position_per_ticker():
    env = Env(30)
    tks = [f"T{i:02d}" for i in range(8)]
    sig = {i: [(t, float(k), None) for k, t in enumerate(tks)] for i in range(0, 28, 2)}
    res = run(env, {t: flat(30) for t in tks}, Scripted(env, signals=sig, hold=4), K=3)
    assert res.daily["n_positions"].max() <= 3
    for _tk, g in res.trades.groupby("ticker"):
        g = g.sort_values("entry_idx")
        assert (g["entry_idx"].to_numpy()[1:] >= g["exit_idx"].to_numpy()[:-1]).all()


def test_fixed_notional_and_liquidity_reduction_of_the_last_position():
    env = Env(8)
    tks = ["A", "B", "C", "D", "E"]
    sig = {1: [(t, float(k), None) for k, t in enumerate(tks)]}
    res = run(env, {t: flat(8) for t in tks}, Scripted(env, signals=sig, hold=50), costs=BASE, K=5)
    notional = res.trades.sort_values("ticker")["notional_eur"].to_numpy()
    f_eur = 2.0 / 1.10
    assert list(notional[:4]) == [200.0] * 4
    assert notional[4] == pytest.approx(1000 - 4 * (200 + f_eur) - f_eur)  # (liquidita' - F) / (1 + f)


def test_order_refused_when_cash_gives_less_than_half_the_size():
    env = Env(8)
    tks = ["A", "B", "C", "D", "E", "F"]
    sig = {1: [(t, float(k), None) for k, t in enumerate(tks)]}
    res = run(env, {t: flat(8) for t in tks}, Scripted(env, signals=sig, hold=50), costs=BASE, K=6)
    assert len(res.trades) == 5
    assert list(res.rejected["reason"]) == ["liquidità"] and res.rejected.iloc[0]["ticker"] == "F"


def test_free_slots_use_exits_flagged_at_the_same_close():
    env = Env(14)
    # una posizione (hold = 2) con K = 1: l'uscita segnata libera il posto per il segnale dello stesso giorno
    sig = {1: [("AAA", 0.0, None)], 3: [("BBB", 0.0, None)]}
    res = run(env, {"AAA": flat(14), "BBB": flat(14)}, Scripted(env, signals=sig, hold=2), K=1)
    a, b = (res.trades[res.trades["ticker"] == t].iloc[0] for t in ("AAA", "BBB"))
    assert a["exit_idx"] == 4 and b["entry_idx"] == 4  # vendita e acquisto alla stessa apertura


# --------------------------------------------------------------------------------------
# F4/F5: ribilanciamento
# --------------------------------------------------------------------------------------


def test_rebalance_keeps_holdings_without_cost_and_swaps_only_the_difference():
    env = Env(16)
    tg = {0: ["AAA", "BBB"], 5: ["BBB", "CCC"], 10: ["BBB", "CCC"]}
    rule = Scripted(env, family="F4", params={"H": 5}, targets=tg)
    res = run(env, {t: flat(16) for t in ("AAA", "BBB", "CCC")}, rule, costs=BASE,
              groups=dict.fromkeys(("AAA", "BBB", "CCC"), "G2"))
    t = res.trades
    assert sorted(t["ticker"]) == ["AAA", "BBB", "CCC"]  # BBB: un solo trade, tenuto per tutto il blocco
    b = t[t["ticker"] == "BBB"].iloc[0]
    assert b["entry_idx"] == 1 and b["reason"] == "fine periodo"
    a = t[t["ticker"] == "AAA"].iloc[0]
    assert (a["entry_idx"], a["exit_idx"], a["reason"]) == (1, 6, "ribilanciamento")
    c = t[t["ticker"] == "CCC"].iloc[0]
    assert c["entry_idx"] == 6


def test_rebalance_offset_shifts_the_calendar_and_k_above_slots_buys_only_the_first_K():
    env = Env(16)
    tg = {2: ["AAA", "BBB", "CCC"]}
    rule = Scripted(env, family="F5", params={"H": 5}, targets=tg)
    res = run(env, {t: flat(16) for t in ("AAA", "BBB", "CCC")}, rule, K=2, rebalance_offset=2)
    assert set(res.trades["ticker"]) == {"AAA", "BBB"} and (res.trades["entry_idx"] == 3).all()
    assert (res.trades["offset"] == 2).all()
    # con offset 0 il giorno 2 non e' un giorno di ribilanciamento: nessun acquisto
    res0 = run(env, {t: flat(16) for t in ("AAA", "BBB", "CCC")}, rule, K=2, rebalance_offset=0)
    assert res0.trades.empty


def test_rebalance_exit_needs_two_closes_in_position():
    env = Env(14)
    tg = {0: ["AAA"], 1: [], 2: []}  # H = 1: ribilancia ogni seduta
    rule = Scripted(env, family="F4", params={"H": 1}, targets=tg)
    res = run(env, {"AAA": flat(14)}, rule)
    t = res.trades.iloc[0]
    # H = 1 e insieme obiettivo vuoto da subito: alla chiusura 1 c'e' una sola chiusura in posizione
    # (nessuna uscita); alla chiusura 2 ce ne sono due, si segna l'uscita e si vende all'apertura 3
    assert t["entry_idx"] == 1 and t["exit_idx"] == 3 and t["bars_held"] == 2
    assert t["reason"] == "ribilanciamento"


# --------------------------------------------------------------------------------------
# 4: costi
# --------------------------------------------------------------------------------------


def test_fixed_fee_per_side_with_200_eur_two_dollars_and_fx_110():
    assert se.make_costs("base").side("G1", "AAPL")[3] == pytest.approx(1.8182, abs=5e-5)
    env = Env(8)
    rule = Scripted(env, signals={1: [("AAA", 0.0, None)]}, hold=2)
    t = run(env, {"AAA": flat(8)}, rule, costs=BASE).trades.iloc[0]
    assert t["fee_fixed_eur"] == pytest.approx(2 * 1.8182, abs=1e-4)  # una per lato
    assert t["fee_pct_eur"] == 0.0


def test_costs_are_counted_on_both_sides_by_hand():
    env = Env(8)
    rule = Scripted(env, signals={1: [("AAA", 0.0, None)]}, hold=2)
    t = run(env, {"AAA": flat(8)}, rule, costs=BASE).trades.iloc[0]
    # prezzo piatto a 100, G1 base: s = 0,02%, q = 0,025%, F = 2 $ / 1,10
    fill_in = 100 * (1 + 0.0002 + 0.00025)
    units = 200 / fill_in
    proceeds = units * 100 * (1 - 0.0002 - 0.00025)
    fixed = 2 / 1.10
    pnl = proceeds - fixed - 200 - fixed
    assert t["units"] == pytest.approx(units) and t["fill_entry"] == pytest.approx(fill_in)
    assert t["fill_exit"] == pytest.approx(100 * (1 - 0.00045))
    assert t["pnl_eur"] == pytest.approx(pnl) and t["gross_pnl_eur"] == 0.0
    assert t["cost_total_eur"] == pytest.approx(-pnl)
    parts = t["spread_eur"] + t["slippage_eur"] + t["fee_pct_eur"] + t["fee_fixed_eur"]
    assert parts == pytest.approx(t["cost_total_eur"], abs=1e-12)
    assert t["spread_eur"] > 0 and t["slippage_eur"] > 0
    assert t["cost_total_eur"] / 200 == pytest.approx(0.019082, abs=2e-5)  # 1,91% a giro (4.4)


@pytest.mark.parametrize(
    "scenario, group, ticker, size, expected",
    [
        ("base", "G1", "AAPL", 200, 0.0191), ("base", "G1", "AAPL", 100, 0.0373),
        ("base", "G1", "AAPL", 400, 0.0100), ("base-1usd", "G1", "AAPL", 100, 0.0191),
        ("base-1usd", "G1", "AAPL", 200, 0.0100), ("stress", "G1", "AAPL", 200, 0.0248),
        ("ottimistico", "G1", "AAPL", 200, 0.0093), ("base", "G3", "SPY", 200, 0.0039),
        ("stress", "G3", "SPY", 200, 0.0051), ("ottimistico", "G3", "SPY", 200, 0.0032),
        ("base", "G4", "CSPX.L", 200, 0.0037), ("base", "G4", "EIMI.L", 200, 0.0044),
    ],
)
def test_round_trip_cost_matches_table_4_4(scenario, group, ticker, size, expected):
    s, q, f, fx = se.make_costs(scenario).side(group, ticker)
    ec = se.trade_economics(float(size), 100.0, 100.0, s, q, f, fx)
    assert ec["cost_total"] / size == pytest.approx(expected, abs=6e-5)


def test_scenario_parameters_follow_table_4_2():
    stress, opt = se.make_costs("stress"), se.make_costs("ottimistico")
    assert stress.side("G1", "X")[:3] == pytest.approx((0.00026, 0.000325, 0.0))
    assert stress.side("G1", "X")[3] == pytest.approx(2.6 / 1.10)
    assert stress.side("G2", "X")[2] == pytest.approx(0.00195)
    assert opt.side("G1", "X")[3] == pytest.approx(1.0 / 1.10) and opt.side("G2", "X")[2] == 0.0015
    assert opt.side("G4", "CSPX.L")[0] == pytest.approx(0.5 * 0.00011)
    assert stress.side("G4", "CSPX.L")[0] == pytest.approx(1.3 * 0.00011)
    assert opt.side("G4", "CSPX.L")[2] == 0.0 and opt.side("G4", "CSPX.L")[1] == 0.0
    with pytest.raises(ValueError):
        se.make_costs("cattivo")


def test_daily_costs_sum_to_trade_costs_and_equity_to_cumulative_pnl():
    env = Env(40)
    rng = np.random.default_rng(5)
    px = 100 * np.cumprod(1 + rng.normal(0, 0.01, 40))
    rows = [(p * 0.999, p * 1.005, p * 0.995, p) for p in px]
    sig = {i: [("AAA", 0.0, None), ("BBB", 1.0, 0.03)] for i in range(0, 38, 3)}
    res = run(env, {"AAA": rows, "BBB": rows[::-1]}, Scripted(env, signals=sig, hold=3), costs=BASE, K=2)
    assert len(res.trades) >= 6
    assert res.daily["costs_eur_day"].sum() == pytest.approx(res.trades["cost_total_eur"].sum(), abs=1e-9)
    final = res.daily["equity_eur"].iloc[-1]
    assert final == pytest.approx(1000 + res.trades["pnl_eur"].sum(), abs=1e-9)
    assert res.daily["r_t"].sum() * 1000 == pytest.approx(res.trades["pnl_eur"].sum(), abs=1e-9)
    assert res.daily["pnl_eur_day"].sum() == pytest.approx(final - 1000, abs=1e-9)


def test_size_thresholds_example_from_section_4_5():
    # g = 0,8% su un'azione, c_p = 0,045%: P*_0 = 512 EUR con $2 e 256 EUR con $1
    n = 10
    tr = pd.DataFrame({"ret_gross": [0.008] * n, "excess_ret": [0.0] * n, "cost_total_eur": [0.0] * n,
                       "notional_eur": [200.0] * n, "group": ["G1"] * n, "ticker": ["AAPL"] * n})
    out = se.size_thresholds(tr, se.make_costs("base"))
    assert out["c_p"] == pytest.approx(0.00045)
    assert out["P0_2usd"] == pytest.approx(512.0, abs=0.5)
    assert out["P0_1usd"] == pytest.approx(256.0, abs=0.3)
    assert out["Pexc_2usd"] is None  # x = 0 <= 2 c_p: nessuna dimensione conviene


# --------------------------------------------------------------------------------------
# Determinismo, nessun lookahead, test di troncamento (audit 1, 3)
# --------------------------------------------------------------------------------------


def random_market(env, seed=0, tickers=("AAA", "BBB", "CCC")):
    rng = np.random.default_rng(seed)
    n = len(env.idx)
    data, grp = {}, {}
    for _k, tk in enumerate((*tickers, "SPY")):
        c = 100 * np.cumprod(1 + rng.normal(0.0002, 0.012, n))
        o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.003, n))
        h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.004, n)))
        lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.004, n)))
        df = pd.DataFrame({"Open": o, "High": h, "Low": lo, "Close": c, "Volume": 1e9}, index=env.idx)
        data[tk], grp[tk] = df, ("G3" if tk == "SPY" else "G1")
    aux = {"VIX": pd.Series(20 + rng.normal(0, 3, n), index=env.idx)}
    return data, aux, grp


class RsiToy:
    """Regola con indicatori veri (RSI, ATR, SMA, VIX), per il test di troncamento e di determinismo."""

    family, config_id, params = "F1", "toy-rsi", {}

    def prepare(self, ohlcv, aux):
        out = ohlcv.copy()
        out["rsi2"] = se.rsi_wilder(out["Close"], 2)
        out["atr14"] = se.atr_wilder(out["High"], out["Low"], out["Close"], 14)
        out["sma50"] = se.sma(out["Close"], 50)
        out["vix"] = se.aux_asof(aux["VIX"], out.index)
        return out

    def entries(self, frames, date):
        res = []
        for tk, f in frames.items():
            r = f.iloc[-1]
            if r["rsi2"] < 35 and r["Close"] > r["sma50"] and r["vix"] > 15:
                res.append((tk, float(r["rsi2"]), float(2 * r["atr14"] / r["Close"])))
        return res

    def exit_flag(self, row, bars_held):
        return "tempo" if bars_held >= 4 else ("sma5" if row["Close"] > row["sma50"] * 1.05 else None)

    def target_set(self, frames, date):
        return []


class LookaheadToy(RsiToy):
    """Controllo negativo: guarda la chiusura di domani. Il test di troncamento deve accorgersene."""

    def prepare(self, ohlcv, aux):
        out = super().prepare(ohlcv, aux)
        out["fut"] = out["Close"].shift(-1)
        return out

    def entries(self, frames, date):
        return [(tk, 0.0, None) for tk, f in frames.items() if f.iloc[-1]["fut"] > f.iloc[-1]["Close"]]


def truncated(data, aux, date):
    d = {k: v.loc[v.index <= date] for k, v in data.items()}
    a = {k: v.loc[v.index <= date] for k, v in aux.items()}
    return d, a


def test_truncation_test_200_random_dates_signals_and_priorities_are_identical():
    env = Env(n=120)
    data, aux, grp = random_market(env, seed=11, tickers=("AAA", "BBB"))
    cal = data["SPY"].index
    dates = ss.truncation_dates(cal, (3, 1, 1, 3), 200, min_index=0)
    assert len(dates) == 200 and dates == ss.truncation_dates(cal, (3, 1, 1, 3), 200, min_index=0)
    rule, n_signals = RsiToy(), 0
    for d in dates:
        full = se.snapshot_signals(data, aux, grp, rule, d)
        d2, a2 = truncated(data, aux, d)
        cut = se.snapshot_signals(d2, a2, grp, rule, d)
        assert full == cut
        n_signals += len(full["entries"])
    assert n_signals > 0  # il test non e' banale: ci sono segnali da confrontare


def test_truncation_test_detects_a_rule_that_looks_ahead():
    env = Env(n=60)
    data, aux, grp = random_market(env, seed=2)
    rule, diffs = LookaheadToy(), 0
    for d in ss.truncation_dates(data["SPY"].index, (3, 1, 1, 3), 40, min_index=0)[:-1]:
        d2, a2 = truncated(data, aux, d)
        if se.snapshot_signals(data, aux, grp, rule, d) != se.snapshot_signals(d2, a2, grp, rule, d):
            diffs += 1
    assert diffs > 0


def test_changing_future_prices_does_not_change_past_decisions():
    env = Env(n=120)
    data, aux, grp = random_market(env, seed=21)
    fut = {k: v.copy() for k, v in data.items()}
    rng = np.random.default_rng(99)
    for _k, v in fut.items():
        mask = v.index > env.d(62)  # dal terzo giorno dopo il taglio in poi
        v.loc[mask, se.OHLC] = v.loc[mask, se.OHLC].to_numpy() * rng.uniform(0.7, 1.3, (mask.sum(), 1))
        v.loc[mask, "High"] = v.loc[mask, se.OHLC].max(axis=1)
        v.loc[mask, "Low"] = v.loc[mask, se.OHLC].min(axis=1)
    kw = {"start": env.start, "end": env.end}
    a = se.simulate_swing(data, aux, grp, RsiToy(), BASE, **kw)
    b = se.simulate_swing(fut, aux, grp, RsiToy(), BASE, **kw)
    cols = ["ticker", "signal_date", "entry_date", "ref_entry", "fill_entry", "priority", "sl_pct"]
    pa = a.trades[a.trades["entry_date"] <= env.d(62)][cols].reset_index(drop=True)
    pb = b.trades[b.trades["entry_date"] <= env.d(62)][cols].reset_index(drop=True)
    assert len(pa) > 0
    pd.testing.assert_frame_equal(pa, pb)
    # anche l'equity fino al giorno 62 compreso (nessuna posizione e' ancora toccata dai dati futuri
    # prima del 63: le uscite avvengono a prezzi <= 62 o a partire dal 63)
    assert a.daily["equity_eur"].iloc[:62].equals(b.daily["equity_eur"].iloc[:62])


def test_determinism_two_runs_give_identical_registries():
    env = Env(n=150)
    data, aux, grp = random_market(env, seed=4)
    kw = {"start": env.start, "end": env.end}
    a = se.simulate_swing(data, aux, grp, RsiToy(), BASE, **kw)
    b = se.simulate_swing(data, aux, grp, RsiToy(), BASE, **kw)
    assert len(a.trades) > 3
    pd.testing.assert_frame_equal(a.trades, b.trades)
    pd.testing.assert_frame_equal(a.daily, b.daily)
    pd.testing.assert_frame_equal(a.rejected, b.rejected)


def test_trade_registry_has_the_columns_of_section_10_3_in_order():
    env = Env(n=150)
    data, aux, grp = random_market(env, seed=4)
    res = se.simulate_swing(data, aux, grp, RsiToy(), BASE, start=env.start, end=env.end, block="x")
    assert list(res.trades.columns) == se.TRADE_COLUMNS
    assert se.TRADE_COLUMNS[:3] == ["config_id", "family", "block"] and se.TRADE_COLUMNS[-1] == "open_at_end"
    assert list(res.daily.columns) == ["date", "equity_eur", "cash_eur", "exposure_eur", "n_positions",
                                       "pnl_eur_day", "costs_eur_day", "r_t"]
    assert list(res.rejected.columns) == ["date", "ticker", "reason"]
    assert set(res.rejected["reason"]) <= set(se.REJECT_REASONS)
    assert set(res.trades["exit_type"]) <= {"apertura", "intraday", "fine_blocco"}
    assert set(res.trades["reason"]) <= {"tempo", "sma5", "ribilanciamento", "stop", "fine periodo"}
    assert (res.trades["block"] == "x").all()


# --------------------------------------------------------------------------------------
# Coerenza con trade_sim (10.8, punto 8)
# --------------------------------------------------------------------------------------


class _TsCand:
    def __init__(self, ticker, chg, close, date):
        self.ticker, self.chg, self.close, self.date = ticker, chg, close, date


class _TsRule:
    HOLD = 4

    def prepare(self, ohlcv):
        out = ohlcv.copy()
        out["chg"] = out["Close"].pct_change()
        return out

    def candidates(self, frames, date):
        return [_TsCand(tk, float(f["chg"].iloc[-1]), float(f["Close"].iloc[-1]), date)
                for tk, f in frames.items() if f["chg"].iloc[-1] < 0]

    def exit_reason(self, row, position):
        return "tempo" if position.bars_held >= self.HOLD else None


class _TsSelector:
    def __init__(self, k):
        self.k = k

    def select(self, candidates, book, date):
        free = self.k - (len(book.positions) - len(book.pending_exit)) - len(book.pending_entry)
        ranked = sorted(candidates, key=lambda c: (c.chg, c.ticker))[: max(free, 0)]
        return [ts.EntryOrder(c.ticker, date, c.close, 200.0, 0.99, 10.0, c.chg) for c in ranked], []


class _SwingChg:
    family, config_id, params = "F1", "chg", {}

    def prepare(self, ohlcv, aux):
        out = ohlcv.copy()
        out["chg"] = out["Close"].pct_change()
        return out

    def entries(self, frames, date):
        return [(tk, float(f["chg"].iloc[-1]), None) for tk, f in frames.items()
                if f["chg"].iloc[-1] < 0]

    def exit_flag(self, row, bars_held):
        return "tempo" if bars_held >= _TsRule.HOLD else None

    def target_set(self, frames, date):
        return []


def test_consistency_with_trade_sim_without_fixed_fee_and_missing_bars():
    env = Env(n=240)
    data, aux, grp = random_market(env, seed=8)
    fee, slip = 0.0015, 0.00025
    costs = se.SwingCosts({**ZERO.by_group, "G1": se.GroupCost(0.0, slip, fee, 0.0),
                           "G3": se.GroupCost(0.0, slip, fee, 0.0)})
    mine = se.simulate_swing(data, aux, grp, _SwingChg(), costs, start=env.start, end=env.end,
                             size_eur=200.0, max_positions=3)
    ref = ts.simulate(data, _TsRule(), _TsSelector(3), costs=ts.CostModel(fee, slip),
                      start=env.start, end=env.end, max_positions=3, max_position_eur=300.0,
                      min_order_eur=100.0)
    a = mine.trades.sort_values(["entry_date", "ticker"]).reset_index(drop=True)
    b = ref.trades.sort_values(["entry_date", "ticker"]).reset_index(drop=True)
    assert len(a) == len(b) and len(a) > 10
    for col in ("ticker", "signal_date", "entry_date", "exit_date", "reason", "open_at_end"):
        assert list(a[col]) == list(b[col]), col
    np.testing.assert_allclose(a["units"], b["units"], rtol=0, atol=1e-9)
    np.testing.assert_allclose(a["pnl_eur"], b["pnl_eur"], rtol=0, atol=1e-9)
    np.testing.assert_allclose(a["ret_net"], b["ret_net"], rtol=0, atol=1e-9)
    np.testing.assert_allclose(mine.daily["equity_eur"], ref.equity.to_numpy(), rtol=0, atol=1e-9)


# --------------------------------------------------------------------------------------
# Caricamento e holdout (audit 11, 13, 10.1)
# --------------------------------------------------------------------------------------


def write_snapshot(root, with_manifest=True, tweak=None):
    root.mkdir(parents=True, exist_ok=True)
    idx = pd.bdate_range("2019-11-01", "2020-03-31")
    files = {}
    for name in ("SPY", "AAA", "_VIX"):
        px = 100 + np.arange(len(idx), dtype=float)
        df = pd.DataFrame({"Date": idx.strftime("%Y-%m-%d"), "Open": px, "High": px + 1, "Low": px - 1,
                           "Close": px, "Volume": 1e9})
        if tweak:
            df = tweak(name, df)
        p = root / f"{name}.csv"
        df.to_csv(p, index=False, lineterminator="\n")
        files[name] = p
    if with_manifest:
        man = {"ticker": {k: {"sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                          for k, p in files.items()}}
        (root / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    return files


UNIVERSE = {"SPY": "G3", "AAA": "G1"}


def test_loader_cuts_at_2019_12_31_when_holdout_is_closed(tmp_path):
    write_snapshot(tmp_path)
    snap = se.load_snapshot(tmp_path, tickers=UNIVERSE, finalists_path=tmp_path / "finaliste.json")
    assert snap.data["SPY"].index.max() == pd.Timestamp("2019-12-31")
    assert snap.aux["VIX"].index.max() == pd.Timestamp("2019-12-31") and "SPY" in snap.aux


def test_loader_refuses_holdout_dates_without_flag_or_without_finalists_file(tmp_path):
    write_snapshot(tmp_path)
    fin = tmp_path / "finaliste.json"
    with pytest.raises(se.HoldoutLocked):
        se.load_snapshot(tmp_path, "2020-03-31", tickers=UNIVERSE, finalists_path=fin)
    with pytest.raises(se.HoldoutLocked):  # flag senza file
        se.load_snapshot(tmp_path, "2020-01-02", tickers=UNIVERSE, finalists_path=fin,
                         holdout_unlocked=True)
    fin.write_text("{}", encoding="utf-8")
    with pytest.raises(se.HoldoutLocked):  # file senza flag
        se.load_snapshot(tmp_path, "2020-01-02", tickers=UNIVERSE, finalists_path=fin)
    snap = se.load_snapshot(tmp_path, "2020-03-31", tickers=UNIVERSE, finalists_path=fin,
                            holdout_unlocked=True)
    assert snap.data["SPY"].index.max() == pd.Timestamp("2020-03-31")


def test_loader_never_returns_bars_after_the_last_allowed_day(tmp_path):
    write_snapshot(tmp_path)
    fin = tmp_path / "finaliste.json"
    fin.write_text("{}", encoding="utf-8")
    snap = se.load_snapshot(tmp_path, tickers=UNIVERSE, finalists_path=fin, holdout_unlocked=True,
                            aux_files={"VIX": "_VIX.csv"})
    assert snap.data["SPY"].index.max() <= se.LAST_BAR


def test_simulate_refuses_holdout_without_unlock():
    env = Env(5)
    data, grp = env.market({"AAA": flat(5)})
    with pytest.raises(se.HoldoutLocked):
        se.simulate_swing(data, {}, grp, Scripted(env), ZERO, start="2020-01-02", end="2020-06-30")


def test_loader_checks_manifest_sha256_header_and_dates(tmp_path):
    write_snapshot(tmp_path)
    (tmp_path / "AAA.csv").write_text((tmp_path / "AAA.csv").read_text() + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="sha256"):
        se.load_snapshot(tmp_path, tickers=UNIVERSE)

    def bad_header(name, df):
        return df.rename(columns={"Close": "Adj"}) if name == "AAA" else df

    write_snapshot(tmp_path / "b", with_manifest=False, tweak=bad_header)
    with pytest.raises(ValueError, match="intestazione"):
        se.load_snapshot(tmp_path / "b", tickers=UNIVERSE, verify=False)

    def dup_dates(name, df):
        return pd.concat([df, df.iloc[[3]]]).reset_index(drop=True) if name == "AAA" else df

    write_snapshot(tmp_path / "c", with_manifest=False, tweak=dup_dates)
    with pytest.raises(ValueError, match="duplicate"):
        se.load_snapshot(tmp_path / "c", tickers=UNIVERSE, verify=False)


def test_loader_g4_is_cut_at_last_common_bar(tmp_path):
    write_snapshot(tmp_path, with_manifest=False)
    (tmp_path / "ucits").mkdir()
    for name, last in (("U1.L", "2019-12-20"), ("U2.DE", "2019-12-27")):
        idx = pd.bdate_range("2019-11-01", last)
        px = np.full(len(idx), 50.0)
        pd.DataFrame({"Date": idx.strftime("%Y-%m-%d"), "Open": px, "High": px, "Low": px,
                      "Close": px, "Volume": 1.0}).to_csv(tmp_path / "ucits" / f"{name}.csv", index=False)
    snap = se.load_snapshot(tmp_path, tickers={**UNIVERSE, "U1.L": "G4", "U2.DE": "G4"}, verify=False)
    assert snap.g4_last_common == pd.Timestamp("2019-12-20")
    assert snap.data["U2.DE"].index.max() == pd.Timestamp("2019-12-20")


# --------------------------------------------------------------------------------------
# Metriche (sezione 7), benchmark, uscita su disco
# --------------------------------------------------------------------------------------


def test_pure_metrics_by_hand():
    assert se.sharpe([0.01, 0.03]) == pytest.approx(math.sqrt(252) * 0.02 / (0.02 / math.sqrt(2)))
    r = np.array([0.01, -0.01, 0.02, 0.0])
    assert se.sharpe(r) == pytest.approx(math.sqrt(252) * r.mean() / r.std(ddof=1))
    assert se.max_drawdown([100, 120, 90, 130, 117]) == pytest.approx(0.25)
    idx = pd.to_datetime(["2020-01-01", "2020-02-01", "2020-03-01", "2020-04-01", "2020-05-01"])
    uw = se.underwater(pd.Series([100.0, 90.0, 100.0, 95.0, 96.0], index=idx))
    # picco 100 (1/1), ritorno al picco il 1/3 (60 gg); nuovo picco 100 il 1/3, mai ripreso: fino al 1/5 (61 gg)
    assert uw["unrecovered"] and uw["longest_months"] == pytest.approx(61 / 30.44)
    assert uw["total_months"] == pytest.approx((60 + 61) / 30.44)
    eq = pd.Series([1010.0, 990.0, 1005.0], index=pd.to_datetime(["2020-01-31", "2020-02-29", "2020-03-31"]))
    assert se.worst_month(eq, 1000.0) == pytest.approx(-0.02)  # 990 - 1010 = -20 su 1000


def test_compute_metrics_on_a_simulated_run_is_consistent():
    env = Env(40)
    rng = np.random.default_rng(7)
    px = 100 * np.cumprod(1 + rng.normal(0.001, 0.01, 40))
    rows = [(p, p * 1.004, p * 0.996, p) for p in px]
    sig = {i: [("AAA", 0.0, None)] for i in range(0, 36, 3)}
    res = run(env, {"AAA": rows}, Scripted(env, signals=sig, hold=2), costs=BASE)
    m = se.compute_metrics(res)
    t = res.trades
    assert m["n_trades"] == len(t) and m["hit_rate"] == pytest.approx((t["pnl_eur"] > 0).mean())
    assert m["cost_total_eur"] == pytest.approx(t["cost_total_eur"].sum())
    assert m["return_annual"] == pytest.approx(252 * res.daily["r_t"].mean())
    assert 0.0 < m["time_in_market"] <= 1.0 and m["max_drawdown"] >= 0.0
    assert m["distinct_entry_weeks"] >= 1 and m["hold_median"] == 2
    json.dumps(se._jsonable(m))  # serializzabile


def test_benchmarks_equal_volatility_and_excess_series():
    env = Env(30)
    rng = np.random.default_rng(1)
    cal = pd.bdate_range("2010-01-04", periods=300)
    spy = pd.Series(100 * np.cumprod(1 + rng.normal(0, 0.01, 300)), index=cal)
    daily = pd.DataFrame({"date": cal, "r_t": 0.5 * spy.pct_change().fillna(0).to_numpy()
                          + rng.normal(0, 0.001, 300), "exposure_eur": 500.0})
    out = se.benchmarks(daily, spy, None)
    assert out["w_spy"] == pytest.approx(daily["r_t"].std(ddof=1) / spy.pct_change().fillna(0).std(ddof=1))
    d = out["d"]
    assert d.mean() == pytest.approx(daily["r_t"].mean() - out["w_spy"] * spy.pct_change().fillna(0).mean())
    assert out["exposure_mean"] == 0.5 and env.n == 30


def test_c2_equal_weight_rebalances_monthly_and_starts_after_eligibility():
    cal = pd.bdate_range("2010-01-04", periods=520)
    flat_df = pd.DataFrame({"Open": 10.0, "High": 10.0, "Low": 10.0, "Close": 10.0, "Volume": 1e9}, index=cal)
    up = flat_df * np.array([1, 1, 1, 1, 1.0])
    up["Close"] = 10.0 * 1.001 ** np.arange(520)
    up["Open"], up["High"], up["Low"] = up["Close"], up["Close"], up["Close"]
    data = {"UP": up, "FLAT": flat_df}
    r = se.c2_equal_weight_returns(data, {"UP": "G3", "FLAT": "G3"}, cal)
    assert r.iloc[:200].abs().sum() == 0.0  # prima di 252 barre ammissibili e del primo fine mese: fuori
    assert r.iloc[-1] == pytest.approx(0.5 * 0.001 / (1.0 + 0.0) * 1.0, rel=0.05)


def test_write_run_creates_files_and_ledger(tmp_path):
    env = Env(10)
    res = run(env, {"AAA": flat(10)}, Scripted(env, signals={1: [("AAA", 0.0, None)]}, hold=2), block="addestramento")
    ledger = tmp_path / "globale" / "registro_giri.jsonl"
    run_dir = se.new_run_dir(tmp_path / "giri", now=pd.Timestamp("2026-12-01 10:20:30").to_pydatetime())
    assert run_dir.name == "20261201-102030"
    paths = se.write_run(res, run_dir, ledger_path=ledger)
    assert paths["trades"].name == "trades_toy-F1_addestramento_base_P200_o0.csv"
    assert paths["daily"].name.startswith("daily_") and paths["metrics"].exists()
    back = pd.read_csv(paths["trades"])
    assert list(back.columns) == se.TRADE_COLUMNS and len(back) == len(res.trades)
    for p in (paths["ledger"], ledger):
        line = json.loads(p.read_text(encoding="utf-8").splitlines()[0])
        assert line["config_id"] == "toy-F1" and line["block"] == "addestramento"
    with pytest.raises(FileExistsError):
        se.new_run_dir(tmp_path / "giri", now=pd.Timestamp("2026-12-01 10:20:30").to_pydatetime())


def test_seeds_follow_section_10_6():
    a = se.make_rng((1, 2, 3, 4)).integers(0, 1000, 5)
    b = np.random.default_rng(np.random.SeedSequence([20261127, 1, 2, 3, 4])).integers(0, 1000, 5)
    assert list(a) == list(b)
    with pytest.raises(ValueError):
        se.make_rng((1, 2, 3))


def test_lazy_reexport_of_the_statistics_functions():
    assert se.deflated_sharpe is ss.deflated_sharpe and se.c1_shift_test is ss.c1_shift_test
    with pytest.raises(AttributeError):
        se.does_not_exist  # noqa: B018


def test_no_broker_import_in_the_research_modules():
    import research.swing_engine as eng
    import research.swing_stats as sts

    for mod in (eng, sts):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "tradingagents.broker" not in src and "from tradingagents import broker" not in src
