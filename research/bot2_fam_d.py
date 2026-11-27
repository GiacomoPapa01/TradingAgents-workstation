"""Famiglia D della ricerca "bot 2": volatility targeting e parita' di rischio con leva fino a 3.

Protocollo `docs/PREREG_BOT2.md` (versione 1.0, sezione 4.3, congelato), 8 configurazioni D1-D8, tutte
mensili. Solo backtest su dati storici: nessun LLM, nessun broker, nessun ordine, nessuna rete.
Il nucleo comune e' `research/bot2_core.py` (non modificato).

* D1-D4, volatility targeting su US: ``vol_t = std(r_US ultimi W giorni fino a t, ddof=1) * sqrt(252)``,
  ``l_t = min(3, sigma*/vol_t)``; pesi = ``core.exposure_weights(l_t, "US")``.
* D5-D8, parita' di rischio su US, INTL e BOND: ``w_i = (1/vol_i) / sum_j (1/vol_j)``,
  ``vol_p = std(sum_i w_i r_i,tau ultimi W giorni, ddof=1) * sqrt(252)``, ``g = min(3, sigma*/vol_p)``;
  pesi = ``core.basket_weights(g, w)``, cioe' esposizione ``g * w_i`` sull'attivo i.

Convenzioni (sezione 3): decisione alla chiusura del giorno t con dati fino a t compreso (la finestra
di W rendimenti va dalla riga i-W+1 alla riga i), esecuzione alla chiusura di t+1 (``lag=1``), una
riga di pesi a ogni giorno di decisione (anche se non cambia), simulazione continua dal 1998-01-02.
I giorni di decisione sono quelli del nucleo (``decision_rows``): ultimo giorno di borsa del mese
o, per le varianti di P4, il 3o, 7o, 11o, 15o. Si decide solo dalla riga W in poi (servono W rendimenti).

Scelte che il protocollo non fissa (riportate anche nel rapporto della fase 2b):

* piano minimo alla volatilita' nella leva: ``sigma*/max(vol, 1e-12)``, cosi' con volatilita' nulla la
  leva e' il tetto 3 e non c'e' divisione per zero;
* nella parita' di rischio la deviazione standard giornaliera di ogni attivo ha un minimo di 1e-6, come
  nell'implementazione del 27/11 (``strategies.inverse_vol``), cosi' i pesi base w_i coincidono.

Uso::

    import sys; from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import bot2_fam_d as fam
    targets = fam.build_family_d(data, sc)       # {"D1": DataFrame di pesi, ...}
    runs = fam.run_family(data, sc)              # {"D1": core.Run, ...}  (NON eseguire la griglia reale
                                                 # prima della fase 3)
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bot2_core as core  # noqa: E402

__all__ = ["CONFIGS", "Config", "EXEC_LAG", "FAMILY_IDS", "IDENTICAL_TO_27_11", "MAX_LEVEL",
           "build_config", "build_family_d", "run_family"]

MAX_LEVEL = 3.0                     # esposizione massima (sezione 4.3)
EXEC_LAG = 1                        # esecuzione alla chiusura di t+1 (sezione 3)
ANNUALISE = math.sqrt(252)
VOL_FLOOR = 1e-12                   # piano alla volatilita' nella formula della leva
DAILY_STD_FLOOR = 1e-6              # piano della deviazione standard giornaliera nei pesi 1/vol (come il 27/11)
IDENTICAL_TO_27_11: tuple[str, ...] = ()    # sezione 4.6: nessuna delle 8 coincide con una prova del 27/11


@dataclass(frozen=True)
class Config:
    """Una riga della tabella 4.3: regola, finestra W in giorni e volatilita' obiettivo sigma*."""

    id: str
    rule: str          # "vol_target" (D1-D4) oppure "risk_parity" (D5-D8)
    window: int
    sigma: float


CONFIGS: dict[str, Config] = {c.id: c for c in (
    Config("D1", "vol_target", 21, 0.15), Config("D2", "vol_target", 21, 0.25),
    Config("D3", "vol_target", 63, 0.15), Config("D4", "vol_target", 63, 0.25),
    Config("D5", "risk_parity", 63, 0.10), Config("D6", "risk_parity", 63, 0.15),
    Config("D7", "risk_parity", 126, 0.10), Config("D8", "risk_parity", 126, 0.15),
)}
FAMILY_IDS: tuple[str, ...] = tuple(CONFIGS)


def _level(sigma: float, vol: float) -> float:
    """``min(3, sigma*/vol)`` con piano alla volatilita': con vol quasi nulla vale il tetto 3."""
    return float(min(MAX_LEVEL, sigma / max(vol, VOL_FLOOR)))


def _row(cfg: Config, window_returns: np.ndarray) -> pd.Series:
    """Pesi obiettivo di una configurazione dai W rendimenti (righe) degli attivi US, INTL, BOND."""
    if not np.isfinite(window_returns).all():
        raise ValueError("rendimenti non finiti nella finestra di volatilita'")
    if cfg.rule == "vol_target":
        vol = float(window_returns[:, 0].std(ddof=1)) * ANNUALISE
        return core.exposure_weights(_level(cfg.sigma, vol), "US")
    daily = np.maximum(window_returns.std(axis=0, ddof=1), DAILY_STD_FLOOR)
    inv = 1.0 / daily                                 # 1/vol_i (l'annualizzazione si semplifica)
    w = inv / inv.sum()
    vol_p = float((window_returns @ w).std(ddof=1)) * ANNUALISE
    return core.basket_weights(_level(cfg.sigma, vol_p), dict(zip(core.ASSET_NAMES, w.tolist(), strict=True)))


def _check_nth(nth: int | None) -> None:
    if nth not in core.DECISION_DAYS:
        raise ValueError(f"giorno di decisione {nth!r} non previsto dal protocollo: {core.DECISION_DAYS}")


def build_family_d(data: core.Data, sc: core.Scenario, nth: int | None = None
                   ) -> dict[str, pd.DataFrame]:
    """Pesi obiettivo di D1-D8: ``{id: DataFrame}`` con le 10 colonne del nucleo, una riga per ogni
    giorno di decisione con almeno W rendimenti alle spalle.

    ``nth`` e' None (ultimo giorno di borsa del mese) oppure 3, 7, 11, 15 (varianti di P4). ``sc``
    non cambia i pesi (la volatilita' e' quella dei sottostanti, non degli strumenti a leva): serve a
    ``run_family``. Le stime usano solo i rendimenti fino al giorno di decisione compreso.
    """
    return {cid: build_config(cid, data, nth) for cid in CONFIGS}


def build_config(cid: str, data: core.Data, nth: int | None = None) -> pd.DataFrame:
    """Pesi obiettivo di una sola configurazione (vedi ``build_family_d``)."""
    _check_nth(nth)
    cfg = CONFIGS[cid]
    table = data.table
    returns = table[list(core.ASSET_NAMES)].pct_change().to_numpy(dtype=float)   # riga 0: NaN, mai usata
    rows = core.decision_rows(table.index, nth)
    picked = {}
    for i in rows[rows >= cfg.window]:
        w = _row(cfg, returns[i - cfg.window + 1: i + 1])
        picked[table.index[int(i)]] = {k: float(v) for k, v in w.items()}
    # senza nessun giorno di decisione (tabella troncata troppo presto) la tabella e' vuota
    if not picked:
        return pd.DataFrame(columns=core.INSTRUMENTS, index=pd.DatetimeIndex([]), dtype=float)
    return core.targets_frame(picked)


def run_family(data: core.Data, sc: core.Scenario, nth: int | None = None) -> dict[str, core.Run]:
    """Simulazione continua (dal 1998-01-02, ``lag=1``) di D1-D8 con il motore del nucleo."""
    targets = build_family_d(data, sc, nth)
    inst = data.instruments(sc)
    empty = [cid for cid, t in targets.items() if t.empty]
    if empty:
        raise ValueError(f"nessun giorno di decisione con abbastanza rendimenti per {empty}")
    return {cid: core.simulate_targets(inst, t, start=core.SIM_START, lag=EXEC_LAG)
            for cid, t in targets.items()}
