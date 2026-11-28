"""Statistiche della sezione 6 di docs/PREREG_SWING.md: funzioni pure, determinate dal seme.

Sharpe deflazionato (6.2), bootstrap stazionario (10.6), reality check max-t e SPA (6.3),
PSR dell'holdout (6.5), test circolare contro C1 (6.4). Nessun dato reale, nessuna rete.
Il seme e' ``seed_key = (scopo, famiglia, configurazione, blocco)``: il prefisso 20261127 lo
aggiunge ``swing_engine.make_rng`` (10.6).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from statistics import NormalDist
from typing import Any

import numpy as np
import pandas as pd

from research.swing_engine import (
    HOLDOUT_START,
    N_TRIALS,
    SwingCosts,
    aligned_bars,
    make_rng,
    require_holdout_open,
    trade_economics,
)

EULER_GAMMA = 0.5772156649
_N01 = NormalDist()
BARTLETT_LAGS = 20  # 6.2: la tenuta massima
SENSITIVITY_N = 54  # 2.8: sola sensibilita' informativa del DSR (le 40 + Bollinger + swing del 21/11)


class TrialCountError(ValueError):
    """A2: la correzione per test multipli non ha ricevuto TUTTE le N = 40 prove."""


def _require_all_trials(n_trials: int, count: int, what: str) -> None:
    """Rifiuta N != 40 e un numero di serie diverso da N (nessuna scorciatoia con le 5 scelte)."""
    if int(n_trials) != N_TRIALS:
        raise TrialCountError(f"{what}: N = {n_trials}, la correzione decisiva usa N = {N_TRIALS} (2.8)")
    if count != N_TRIALS:
        raise TrialCountError(
            f"{what}: ricevute {count} serie, servono tutte e {N_TRIALS} le configurazioni (6.2, 6.3)")


def _phi(x: float) -> float:
    return _N01.cdf(x)


def expected_max_sr_factor(n: int) -> float:
    """(1-γ) Φ⁻¹(1-1/N) + γ Φ⁻¹(1-1/(N e)): 2,19 con N = 40 e 2,31 con N = 54."""
    return ((1.0 - EULER_GAMMA) * _N01.inv_cdf(1.0 - 1.0 / n)
            + EULER_GAMMA * _N01.inv_cdf(1.0 - 1.0 / (n * math.e)))


def autocorr(d: np.ndarray, lag: int) -> float:
    """Autocorrelazione campionaria: Σ (d_t - m)(d_{t+j} - m) / Σ (d_t - m)²."""
    x = np.asarray(d, dtype=float) - np.mean(d)
    den = float(x @ x)
    if den == 0.0 or lag >= len(x):
        return 0.0
    return float(x[:-lag] @ x[lag:]) / den


def variance_inflation(d: np.ndarray, lags: int = BARTLETT_LAGS) -> float:
    """VIF = max(1, 1 + 2 Σ_{j=1..20} (1 - j/21) ρ_j) (finestra di Bartlett)."""
    s = sum((1.0 - j / (lags + 1)) * autocorr(d, j) for j in range(1, lags + 1))
    return max(1.0, 1.0 + 2.0 * s)


def moments(d: np.ndarray) -> tuple[float, float]:
    """Asimmetria γ3 e curtosi γ4 (NON in eccesso: normale = 3), momenti campionari non corretti.

    AMBIGUITA 6.2: il prereg non dice se i momenti siano corretti per il bias; si usano quelli
    semplici (m3 / m2^1.5 e m4 / m2²), senza correzioni di campione.
    """
    x = np.asarray(d, dtype=float)
    c = x - x.mean()
    m2 = float(np.mean(c**2))
    if m2 == 0.0:
        return 0.0, 3.0
    return float(np.mean(c**3)) / m2**1.5, float(np.mean(c**4)) / m2**2


def _psr_z(sr: float, sr_bench: float, t_eff: float, g3: float, g4: float) -> float:
    den = 1.0 - g3 * sr + (g4 - 1.0) / 4.0 * sr**2
    if den <= 0.0 or t_eff <= 1.0:
        return math.nan
    return (sr - sr_bench) * math.sqrt(t_eff - 1.0) / math.sqrt(den)


def deflated_sharpe(d: Sequence[float] | np.ndarray, sr_trials: Sequence[float] | np.ndarray,
                    N: int = N_TRIALS, *, sensitivity_N: int | None = None) -> dict[str, Any]:
    """DSR (Bailey e Lopez de Prado 2014) sulla serie d, come in 6.2. Tutto in unita' giornaliere.

    A2: ``sr_trials`` deve contenere gli SR giornalieri di TUTTE le N = 40 configurazioni dello
    stesso blocco (varianza con ddof=1) e ``N`` deve valere 40, altrimenti ``TrialCountError``: mai
    le sole 5 scelte per famiglia. ``sensitivity_N`` (solo 54) aggiunge al risultato la chiave
    ``sensitivity`` con SR0 e DSR calcolati con quel N, senza cambiare gli esiti decisivi.
    """
    srt = np.asarray(sr_trials, dtype=float).ravel()
    _require_all_trials(N, len(srt), "deflated_sharpe")
    if not np.all(np.isfinite(srt)):
        raise TrialCountError("deflated_sharpe: gli SR delle prove devono essere tutti finiti")
    if sensitivity_N is not None and int(sensitivity_N) != SENSITIVITY_N:
        raise ValueError(f"sensitivity_N ammesso solo {SENSITIVITY_N}")
    x = np.asarray(d, dtype=float)
    T = len(x)
    sd = float(x.std(ddof=1))
    sr = float(x.mean() / sd) if sd > 0 else math.nan
    v = float(np.var(srt, ddof=1))
    sr0 = math.sqrt(v) * expected_max_sr_factor(N)
    vif = variance_inflation(x)
    t_eff = T / vif
    g3, g4 = moments(x)
    z = _psr_z(sr, sr0, t_eff, g3, g4)
    out = {
        "sr": sr, "sr0": sr0, "var_trials": v, "vif": vif, "t_eff": t_eff, "skew": g3,
        "kurt": g4, "z": z, "dsr": _phi(z) if z == z else math.nan, "T": T, "N": int(N),
    }
    if sensitivity_N is not None:
        sr0_s = math.sqrt(v) * expected_max_sr_factor(int(sensitivity_N))
        z_s = _psr_z(sr, sr0_s, t_eff, g3, g4)
        out["sensitivity"] = {"N": int(sensitivity_N), "sr0": sr0_s, "z": z_s,
                              "dsr": _phi(z_s) if z_s == z_s else math.nan}
    return out


def probabilistic_sharpe(r: Sequence[float] | np.ndarray) -> dict[str, Any]:
    """PSR dell'holdout (6.5): P(SR > 0) sulla serie assoluta r, con T_eff come in 6.2."""
    x = np.asarray(r, dtype=float)
    sd = float(x.std(ddof=1))
    sr = float(x.mean() / sd) if sd > 0 else math.nan
    vif = variance_inflation(x)
    t_eff = len(x) / vif
    g3, g4 = moments(x)
    z = _psr_z(sr, 0.0, t_eff, g3, g4)
    return {"sr": sr, "vif": vif, "t_eff": t_eff, "z": z,
            "psr": _phi(z) if z == z else math.nan}


# --------------------------------------------------------------------------------------
# Bootstrap stazionario, reality check, SPA (6.3, 10.6)
# --------------------------------------------------------------------------------------


def stationary_bootstrap_indices(T: int, B: int, L: float, seed_key: Sequence[int]) -> np.ndarray:
    """Indici (B, T) del bootstrap stazionario di Politis e Romano con blocco medio L.

    Per b = 0..B-1: ``starts = rng.integers(0, T, size=T)`` e poi ``u = rng.random(size=T)``;
    i_0 = starts[0]; per j >= 1: i_j = starts[j] se u[j] < 1/L, altrimenti (i_{j-1} + 1) mod T.
    La ricorrenza e' calcolata in modo vettoriale (identica a quella sequenziale).
    """
    rng = make_rng(seed_key)
    out = np.empty((B, T), dtype=np.int32)
    j = np.arange(T)
    p = 1.0 / L
    for b in range(B):
        starts = rng.integers(0, T, size=T)
        u = rng.random(size=T)
        reset = u < p
        reset[0] = True
        last = np.maximum.accumulate(np.where(reset, j, 0))
        out[b] = (starts[last] + (j - last)) % T
    return out


def _bootstrap_means(D: np.ndarray, idx: np.ndarray) -> np.ndarray:
    """Medie ricampionate (B, K) di D (K, T) sugli stessi indici per tutte le serie."""
    out = np.empty((idx.shape[0], D.shape[0]))
    for b in range(idx.shape[0]):
        out[b] = D[:, idx[b]].mean(axis=1)
    return out


def reality_check(D: np.ndarray, B: int = 2000, L: float = 20, seed_key: Sequence[int] = (2, 0, 0, 3),
                  alpha: float = 0.05, N: int = N_TRIALS) -> dict[str, Any]:
    """Reality check max-t a passo singolo (White 2000) e SPA consistente (Hansen 2005).

    ``D`` e' (K, T): una riga per configurazione, la serie d = r - w x r_SPY di 6.1. Stessi
    indici per tutte le righe. A2: ``N`` deve valere 40 e ``D`` deve avere TUTTE le 40 righe (K = 40,
    tutte finite), altrimenti ``TrialCountError``: il max-t e lo SPA non si fanno sulle 5 scelte. Si ha ω_k² = (1/B) Σ_b (√T (d̄*_kb - d̄_k))², t_k = √T d̄_k / ω_k.
    ``significant[k]`` vale t_k > quantile (1-alpha) di M*_b = max_k √T (d̄*_kb - d̄_k) / ω_k.
    ``p_spa`` e' la quota di T*_b >= T_SPA.

    AMBIGUITA 6.3: il quantile e' quello lineare di numpy (``np.quantile``); se ω_k = 0 (serie
    costante) si pone t_k = 0 e il termine non entra nei massimi.
    """
    D = np.asarray(D, dtype=float)
    if D.ndim != 2:
        raise ValueError("D deve essere (K, T)")
    K, T = D.shape
    _require_all_trials(N, K, "reality_check")
    if not np.all(np.isfinite(D)):
        raise TrialCountError("reality_check: le 40 serie devono essere tutte finite e della stessa durata")
    idx = stationary_bootstrap_indices(T, B, L, seed_key)
    dbar = D.mean(axis=1)
    star = _bootstrap_means(D, idx)  # (B, K)
    sq = math.sqrt(T)
    dev = sq * (star - dbar)
    omega = np.sqrt((dev**2).mean(axis=0))
    ok = omega > 0
    safe = np.where(ok, omega, 1.0)
    t_k = np.where(ok, sq * dbar / safe, 0.0)
    m_star = np.where(ok, dev / safe, -np.inf).max(axis=1)
    crit = float(np.quantile(m_star, 1.0 - alpha))
    thr = -(omega / sq) * math.sqrt(2.0 * math.log(math.log(T))) if T > 15 else np.full(K, -np.inf)
    keep = dbar >= thr
    z_star = star - dbar * keep
    t_star = np.maximum(0.0, np.where(ok, sq * z_star / safe, -np.inf).max(axis=1))
    t_spa = max(0.0, float(t_k.max()))
    return {
        "t": t_k, "omega": omega, "dbar": dbar, "crit_maxt": crit,
        "significant": t_k > crit, "p_maxt": float(np.mean(m_star >= t_k.max())),
        "t_spa": t_spa, "p_spa": float(np.mean(t_star >= t_spa)), "B": B, "L": L, "T": T, "K": K,
    }


# --------------------------------------------------------------------------------------
# Test circolare contro C1 (6.4)
# --------------------------------------------------------------------------------------


def c1_shift_test(
    trades: pd.DataFrame,
    calendar: pd.DatetimeIndex,
    data: Mapping[str, pd.DataFrame],
    costs: SwingCosts,
    seed_key: Sequence[int],
    *,
    size_eur: float = 200.0,
    max_shifts: int = 1000,
    min_shift: int = 252,
) -> dict[str, Any]:
    """C1: si sposta in blocco il registro dei trade di s sedute (algoritmo esatto di 6.4).

    S = {252, ..., T - 252}; R = min(1000, |S|) spostamenti senza ripetizione con una sola
    chiamata ``rng.choice(S, size=R, replace=False)``. Il trade (e, x) diventa e' = (e+s) mod T,
    x' = e' + (x - e); si scarta se x' > T-1 o se lo strumento non ha barra valida in e' o x'.
    Ingresso all'Open di e'; uscita all'Open di x' se "apertura", alla Close se "intraday" o
    "fine_blocco". Costi con la stessa formula e P = ``size_eur``.

    ``p = (1 + #{m(s) >= m_reale}) / (R + 1)`` con m = rendimento netto medio dei trade tenuti.
    Se per un s non resta nessun trade, m(s) e' NaN e non conta come >= m_reale (AMBIGUITA 6.4).
    ``data``: CSV grezzi o frame di ``clean_frame``. ``calendar``: le date del blocco.
    """
    T = len(calendar)
    if T and pd.Timestamp(calendar[-1]) >= HOLDOUT_START:  # M1: lo stesso cancello di simulate_swing
        require_holdout_open(None, {tk: data[tk] for tk in sorted(trades["ticker"].unique())})
    S = np.arange(min_shift, T - min_shift + 1)
    if len(S) == 0:
        raise ValueError(f"calendario troppo corto per C1: T={T} < {2 * min_shift}")
    R = min(int(max_shifts), len(S))
    rng = make_rng(seed_key)
    shifts = rng.choice(S, size=R, replace=False)

    n = len(trades)
    if n == 0:
        raise ValueError("registro dei trade vuoto")
    tks = sorted(trades["ticker"].unique())
    groups = dict(zip(trades["ticker"], trades["group"], strict=True))
    bars = aligned_bars({tk: data[tk] for tk in tks}, groups, calendar)
    t_idx = {tk: k for k, tk in enumerate(tks)}
    O = np.vstack([bars[tk]["open"] for tk in tks])  # noqa: E741
    C = np.vstack([bars[tk]["close"] for tk in tks])
    has = np.vstack([bars[tk]["has"] for tk in tks])
    row = np.array([t_idx[tk] for tk in trades["ticker"]])
    e = trades["entry_idx"].to_numpy(dtype=np.int64)
    x = trades["exit_idx"].to_numpy(dtype=np.int64)
    at_open = (trades["exit_type"] == "apertura").to_numpy()
    sides = np.array([costs.side(g, tk) for g, tk in
                      zip(trades["group"], trades["ticker"], strict=True)])
    sp, sl, fe, fx = sides[:, 0], sides[:, 1], sides[:, 2], sides[:, 3]

    m_real = float(trades["ret_net"].mean())
    m = np.full(R, np.nan)
    discarded = np.zeros(R)
    for k, s in enumerate(shifts):
        e2 = (e + s) % T
        x2 = e2 + (x - e)
        inside = x2 <= T - 1
        x2c = np.minimum(x2, T - 1)
        keep = inside & has[row, e2] & has[row, x2c]
        discarded[k] = 1.0 - keep.mean()
        if not keep.any():
            continue
        ref_in = O[row, e2][keep]
        ref_out = np.where(at_open, O[row, x2c], C[row, x2c])[keep]
        ec = trade_economics(size_eur, ref_in, ref_out, sp[keep], sl[keep], fe[keep], fx[keep])
        m[k] = float(np.mean(ec["pnl"] / size_eur))
    p = (1.0 + float(np.sum(m >= m_real))) / (R + 1.0)
    share = float(discarded.mean())
    return {
        "m_real": m_real, "m_shifts": m, "shifts": shifts, "p": p, "R": R, "T": T,
        "discarded_share": share, "discarded_by_shift": discarded, "flag_discard_over_10pct": share > 0.10,
    }


def truncation_dates(calendar: pd.DatetimeIndex, seed_key: Sequence[int], n: int = 200,
                     min_index: int = 0) -> list[pd.Timestamp]:
    """Date del test di troncamento (audit 1, scopo 3): n date casuali con seme fisso."""
    rng = make_rng(seed_key)
    pool = np.arange(min_index, len(calendar))
    pick = rng.choice(pool, size=min(n, len(pool)), replace=False)
    return [calendar[int(i)] for i in sorted(pick)]
