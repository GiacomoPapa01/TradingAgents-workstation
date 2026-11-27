"""Nucleo comune della ricerca "bot 2" (protocollo `docs/PREREG_BOT2.md`, versione 1.1).

Solo backtest su dati storici: nessun LLM, nessun broker, nessun ordine, nessuna rete. Questo modulo
e' usato da tutte le famiglie (A, B, D, E, H), che stanno in file separati `research/bot2_*.py`.
Riusa senza modificarle le funzioni di `research/robustezza_strategie.py` (assemblaggio dei dati,
indice dei T-bill, ``window_targets``, ``ensemble_targets``, bootstrap) e il motore
`tradingagents.quant.engine.simulate`.

Come importarlo da un altro file di `research/`::

    import sys; from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import bot2_core as core

Interfaccia, in sintesi (le sezioni sono quelle del protocollo):

* dati (2): ``load_snapshot(holdout=False)`` -> ``Data``; ``build_instruments(table, scenario)``
  -> ``Instruments`` (US1-3, INTL1-3, BOND1-3, TBILL); ``Scenario(model="M1"|"M2", stress=False)``.
* regole (3): ``decision_dates(index, nth=None)``, ``exposure_weights(level, asset)``,
  ``basket_weights(g, weights)``, ``targets_frame(rows)``, ``complete_targets(df)``,
  ``legacy_to_core(df)`` (colonne US/INTL/BOND di ``robustezza_strategie`` -> US1/INTL1/BOND1).
* simulazione (3, 2.3-2.5): ``simulate_targets(instruments, targets, ...)`` -> ``Run``.
* confronto (6, 13): ``compare(r, market, scenario, start, end)``, ``metrics(r, market)``,
  ``run_activity(run, ...)``.
* walk-forward (5): ``walk_forward_family(runs, market, scenario)``, ``p5_check``, ``p6_check``.
* sharpe deflazionato (7): ``monthly_active``, ``deflated_sharpe``, ``dsr_report``, ``n_eff_from_corr``.
* controlli (12): ``check_construction_controls(data)``.
* uscite (0, 13): ``protocol_sha256``, ``write_output``, ``canonical_hash``.
* holdout (10): ``load_snapshot(holdout=True)`` e' l'UNICA via per leggere dati dopo il 2019-12-31:
  controlla le finaliste scritte da ``write_finalists`` e crea ``bot2_holdout.json`` in modo
  esclusivo nel momento della lettura. ``Data``, ``build_instruments`` e ``simulate_targets``
  rifiutano comunque date dopo il 2019-12-31 se i dati non vengono da li'.

Convenzione sulle finestre: una finestra e' un insieme di **giorni di rendimento**; la sua base e' la
chiusura del giorno di borsa precedente. Una simulazione parte dalla chiusura del 1998-01-02 (prima
riga) e il suo primo giorno di rendimento e' quello dopo: il confronto con i benchmark usa sempre
gli stessi giorni di rendimento.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tradingagents import paths  # noqa: E402
from tradingagents.quant import strategies as st  # noqa: E402
from tradingagents.quant.costs import TradingCosts  # noqa: E402
from tradingagents.quant.engine import SimResult, simulate as engine_simulate  # noqa: E402


def _load_robustezza():
    """Carica `research/robustezza_strategie.py` dal suo file (research/ non e' un pacchetto)."""
    name = "robustezza_strategie"
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().with_name("robustezza_strategie.py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


rs = _load_robustezza()

# Riesportati senza modifiche (sezioni 4.6 e 7 del protocollo).
ensemble_targets = rs.ensemble_targets
block_bootstrap_sharpe_diff = rs.block_bootstrap_sharpe_diff
tbill_index = rs.tbill_index

__all__ = [
    "ASSET_NAMES", "BASE_END", "C_BASE", "C_CFD_BASE", "CC_THRESHOLDS", "DECISION_DAYS", "Data",
    "HoldoutRefused", "INSTRUMENTS", "Instruments", "LEVEL", "M_BASE", "Market", "N_TRIALS", "RISKY",
    "Run", "S_BASE", "SIM_START", "STRESS_FACTOR", "Scenario", "SnapshotHashError", "VALID_END",
    "VALID_START", "WalkForward", "assemble_table", "basket_weights", "benchmark_a", "benchmark_b",
    "DSR_LEVEL", "MAX_FINALISTS", "cfd_notional", "write_finalists",
    "block_bootstrap_sharpe_diff", "build_data", "build_instruments", "canonical_hash",
    "check_construction_controls", "check_holdout_access", "compare", "complete_targets", "cagr",
    "decision_dates", "decision_rows", "deflated_sharpe", "dsr_report", "ensemble_targets",
    "exposure_weights", "gross_exposure", "legacy_to_core", "load_snapshot", "market_of", "metrics",
    "monthly_active", "n_eff_from_corr", "p5_blocks", "p5_check", "p6_check", "protocol_sha256",
    "longest_underwater_months", "monthly_compound", "run_activity", "simulate_targets", "targets_frame", "walk_forward_family",
    "write_holdout_marker", "write_output",
]

# --------------------------------------------------------------------------- costanti (sezioni 0, 2, 5, 7, 10)

PROTOCOL_PATH = ROOT / "docs" / "PREREG_BOT2.md"
SNAPSHOT_NAME = "prezzi_ricerca_20261125.csv"
SNAPSHOT_SHA256 = "41da67d4f7f9099c57df4465c76548f7ecc3648983f4fd5cc412a7722945f6db"
FINALISTE_NAME = "bot2_finaliste.json"
HOLDOUT_NAME = "bot2_holdout.json"
FINALISTE_HASH_KEY = "protocol_sha256"      # chiave del JSON delle finaliste con l'hash del protocollo
FINALISTE_DIGEST_KEY = "finalists_digest"   # hash canonico di lista + hash del protocollo: lo mette solo write_finalists
DSR_LEVEL = 0.95                            # sezione 7: una finalista ha DSR >= 0,95
MAX_FINALISTS = 2                           # sezione 8
RAW_COLUMNS = ["US", "INTL", "BOND", "IRX"]

BASE_END = "2019-12-31"                     # ultimo giorno leggibile senza holdout
SIM_START = "1998-01-02"                    # prima riga di ogni simulazione
TRAIN_END = "2002-12-31"
VALID_START = "2003-01-02"
VALID_END = "2019-12-31"
HOLDOUT_START = "2020-01-02"
FIRST_TEST_YEAR, LAST_VALID_YEAR = 2003, 2019

ASSET_NAMES = ("US", "INTL", "BOND")
LEVELS = (1, 2, 3)
RISKY = [f"{a}{k}" for a in ASSET_NAMES for k in LEVELS]
INSTRUMENTS = [*RISKY, "TBILL"]
LEVEL = {f"{a}{k}": k for a in ASSET_NAMES for k in LEVELS} | {"TBILL": 0}
UNDERLYING = {f"{a}{k}": a for a in ASSET_NAMES for k in LEVELS}
DECISION_DAYS = (None, 3, 7, 11, 15)        # base (fine mese) e 3o, 7o, 11o, 15o giorno di borsa

C_BASE, S_BASE, M_BASE, C_CFD_BASE = 0.0015, 0.0100, 0.0468, 0.0003
STRESS_FACTOR = 1.3
INITIAL = 10_000.0
RUIN_PRICE = 1e-12                          # il motore vuole prezzi positivi
N_TRIALS = 78
N_EFF_FLOOR = 10
EMC = 0.5772156649
SEED_TESTS = 20261127

# Soglie del test 10 (sezione 12), condizione G1.
CC_THRESHOLDS = {
    "cc1_k_min": 1.98, "cc1_k_max": 2.02, "cc1_d_b_pt": 0.10,
    "cc2_k_tol": 0.001, "cc2_d_a_pt": 0.02, "cc3_identity": 1e-12,
}


class SnapshotHashError(RuntimeError):
    """L'istantanea dei prezzi non ha l'hash del protocollo (sezione 0.3)."""


class HoldoutRefused(RuntimeError):
    """Accesso ai dati dopo il 2019-12-31 rifiutato (sezione 10)."""


# --------------------------------------------------------------------------- hash e file di uscita


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def protocol_sha256(path: Path | str | None = None) -> str:
    """SHA-256 del file del protocollo, calcolato al volo (sezione 0.1)."""
    return _sha256_bytes(Path(path or PROTOCOL_PATH).read_bytes())


def canonical_hash(obj) -> str:
    """Hash del JSON canonico (chiavi ordinate, float finiti) di un risultato: test di determinismo."""
    text = json.dumps(rs._jsonable(obj), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return _sha256_bytes(text.encode("utf-8"))


def _dump_json(path: Path, body: dict, mode: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, mode, encoding="utf-8") as fh:
        fh.write(json.dumps(body, indent=1, sort_keys=True, ensure_ascii=False))


def write_output(path: Path | str, payload: dict, *, protocol_path: Path | str | None = None,
                 snapshot_sha: str = SNAPSHOT_SHA256, overwrite: bool = True) -> dict:
    """Scrive ``payload`` in JSON con gli hash del protocollo e dell'istantanea (sezione 13).

    Aggiunge ``protocol_sha256`` e ``snapshot_sha256`` (non c'e' nessuna data: uscita deterministica).
    Restituisce il dizionario scritto. Rifiuta il nome ``bot2_finaliste.json``: quel file lo scrive
    solo ``write_finalists`` (``HoldoutRefused``).
    """
    path = Path(path)
    if path.name == FINALISTE_NAME:
        raise HoldoutRefused(f"{FINALISTE_NAME} si scrive solo con write_finalists, non con write_output")
    body = dict(rs._jsonable(payload))
    body["protocol_sha256"] = protocol_sha256(protocol_path)
    body["snapshot_sha256"] = snapshot_sha
    _dump_json(path, body, "w" if overwrite else "x")
    return body


# --------------------------------------------------------------------------- accesso ai dati e holdout (2, 10)

# Autorizzazione interna: la dà solo ``load_snapshot(holdout=True)``, dopo i controlli e dopo aver
# creato ``bot2_holdout.json``. Nessun altro file di ``research/bot2_*.py`` deve nominarla
# (lo verifica un test statico). Non e' una difesa contro codice ostile: e' una barriera contro gli errori.
_HOLDOUT_GRANT = object()


def _folder(folder: Path | str | None) -> Path:
    return Path(folder) if folder is not None else paths.home() / "ricerca"


def _validate_finalists(entries) -> None:
    """Da 1 a ``MAX_FINALISTS`` voci, ciascuna con famiglia, configurazione congelata e DSR >= 0,95,
    famiglie tutte diverse. ``HoldoutRefused`` altrimenti."""
    if not isinstance(entries, list) or not entries:
        raise HoldoutRefused("holdout rifiutato: nessuna finalista (lista vuota o assente)")
    if len(entries) > MAX_FINALISTS:
        raise HoldoutRefused(f"holdout rifiutato: {len(entries)} finaliste, al massimo {MAX_FINALISTS}")
    seen = set()
    for e in entries:
        if not isinstance(e, dict):
            raise HoldoutRefused("holdout rifiutato: una finalista non e' un oggetto")
        fam, cfg, dsr = e.get("family"), e.get("frozen_config"), e.get("dsr")
        if not (isinstance(fam, str) and fam.strip() and isinstance(cfg, str) and cfg.strip()):
            raise HoldoutRefused("holdout rifiutato: ogni finalista vuole famiglia e configurazione congelata")
        if isinstance(dsr, bool) or not isinstance(dsr, int | float) or not math.isfinite(dsr) \
                or dsr < DSR_LEVEL:
            raise HoldoutRefused(f"holdout rifiutato: la finalista {fam} non ha DSR >= {DSR_LEVEL}")
        if fam in seen:
            raise HoldoutRefused(f"holdout rifiutato: la famiglia {fam} compare due volte tra le finaliste")
        seen.add(fam)


def _finalists_digest(entries: list, protocol_hash: str) -> str:
    return canonical_hash({"finalists": entries, FINALISTE_HASH_KEY: protocol_hash})


def write_finalists(finalists: list[dict], folder: Path | str | None = None,
                    protocol_path: Path | str | None = None) -> dict:
    """Scrive ``bot2_finaliste.json`` UNA volta sola (sezione 9-10). Unico modo valido per aprire l'holdout.

    ``finalists``: da 1 a 2 voci ``{"family", "frozen_config", "dsr", ...}`` con DSR >= 0,95 e famiglie
    diverse (stesso formato di ``bot2_run``). Una lista vuota si rifiuta: senza finaliste l'holdout
    non si apre (regola 9.1). L'hash del protocollo si calcola dal file; ``finalists_digest`` e' l'hash
    canonico di lista e hash del protocollo, e ``check_holdout_access`` lo verifica. Se il file esiste
    gia' si rifiuta (``HoldoutRefused``) e non si tocca.
    """
    if not isinstance(finalists, list | tuple):
        raise HoldoutRefused("holdout rifiutato: le finaliste devono essere una lista")
    entries = rs._jsonable(list(finalists))
    _validate_finalists(entries)
    folder = _folder(folder)
    protocol_hash = protocol_sha256(protocol_path)
    body = {"finalists": entries, FINALISTE_HASH_KEY: protocol_hash, "snapshot_sha256": SNAPSHOT_SHA256,
            FINALISTE_DIGEST_KEY: _finalists_digest(entries, protocol_hash), "written_by": "write_finalists"}
    try:
        _dump_json(folder / FINALISTE_NAME, body, "x")
    except FileExistsError as exc:
        raise HoldoutRefused(f"esiste gia' {folder / FINALISTE_NAME}: le finaliste non si riscrivono") from exc
    return body


def check_holdout_access(folder: Path | str | None = None, protocol_path: Path | str | None = None
                         ) -> None:
    """Solleva ``HoldoutRefused`` se manca ``bot2_finaliste.json``, se non e' leggibile, se l'hash del
    protocollo scritto li' non e' quello del file attuale, se non contiene da 1 a 2 finaliste valide
    scritte da ``write_finalists`` (campo ``finalists_digest``), o se esiste gia' ``bot2_holdout.json``
    (sezione 10)."""
    folder = _folder(folder)
    finalists = folder / FINALISTE_NAME
    if not finalists.is_file():
        raise HoldoutRefused(f"holdout rifiutato: manca {finalists}")
    try:
        body = json.loads(finalists.read_text(encoding="utf-8"))
        if not isinstance(body, dict):
            raise ValueError("non e' un oggetto JSON")
    except (OSError, ValueError) as exc:
        raise HoldoutRefused(f"holdout rifiutato: {FINALISTE_NAME} illeggibile ({exc})") from exc
    written = body.get(FINALISTE_HASH_KEY)
    if written != protocol_sha256(protocol_path):
        raise HoldoutRefused("holdout rifiutato: l'hash del protocollo in "
                             f"{FINALISTE_NAME} non e' quello del file attuale")
    entries = body.get("finalists")
    _validate_finalists(entries)
    if body.get(FINALISTE_DIGEST_KEY) != _finalists_digest(entries, written):
        raise HoldoutRefused(f"holdout rifiutato: {FINALISTE_NAME} non e' quello scritto da write_finalists "
                             "(impronta delle finaliste diversa)")
    if (folder / HOLDOUT_NAME).exists():
        raise HoldoutRefused(f"holdout rifiutato: esiste gia' {folder / HOLDOUT_NAME}")


def write_holdout_marker(info: dict, folder: Path | str | None = None,
                         protocol_path: Path | str | None = None) -> dict:
    """Crea ``bot2_holdout.json`` (con data e ora) in modo ESCLUSIVO: se esiste gia' si rifiuta.

    Lo chiama ``load_snapshot(holdout=True)`` nel momento in cui apre l'holdout, non a fine giro: un
    giro interrotto brucia comunque l'unica lettura. I risultati del giro vanno in un altro file.
    """
    from datetime import datetime

    folder = _folder(folder)
    body = dict(info, opened_at=datetime.now().astimezone().isoformat(timespec="seconds"))
    try:
        return write_output(folder / HOLDOUT_NAME, body, protocol_path=protocol_path, overwrite=False)
    except FileExistsError as exc:
        raise HoldoutRefused(f"holdout rifiutato: esiste gia' {folder / HOLDOUT_NAME}") from exc


def assemble_table(raw: pd.DataFrame) -> pd.DataFrame:
    """Tabella comune (sezione 2.2): giorni di borsa di US, INTL/BOND/IRX riempiti in avanti al massimo
    5 giorni, righe prima della prima data di ogni serie scartate. Copia di
    ``robustezza_strategie.assemble`` che conserva anche ``IRX``; colonne US, INTL, BOND, IRX, TBILL."""
    us = raw["US"].dropna()
    frame = pd.DataFrame({"US": us})
    for c in ("INTL", "BOND", "IRX"):
        s = raw[c].dropna()
        frame[c] = s.reindex(s.index.union(us.index)).ffill(limit=5).reindex(us.index)
        frame.loc[frame.index < s.index[0], c] = np.nan
    frame = frame.dropna()
    frame["TBILL"] = rs.tbill_index(frame["IRX"])
    return frame[["US", "INTL", "BOND", "IRX", "TBILL"]]


@dataclass(frozen=True)
class Data:
    """Dati caricati: ``table`` (US, INTL, BOND, IRX, TBILL dal 1996-04-29) e se include l'holdout.

    Vale per tutte le famiglie, anche con ``Data`` costruita a mano: nessuna data dopo il 2019-12-31
    senza ``holdout`` (``HoldoutRefused``) e ``holdout=True`` solo con l'autorizzazione che da'
    ``load_snapshot``. ``grant`` e' quell'autorizzazione: non va passata da fuori del nucleo.
    """

    table: pd.DataFrame
    holdout: bool
    snapshot_sha256: str | None = None
    raw: pd.DataFrame | None = field(default=None, repr=False)   # righe grezze (gia' tagliate)
    grant: object = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if self.holdout and self.grant is not _HOLDOUT_GRANT:
            raise HoldoutRefused("holdout=True senza autorizzazione: i dati dopo il 2019-12-31 "
                                 "si leggono solo con load_snapshot(holdout=True) (sezione 10)")
        if not self.holdout:
            for frame in (self.table, self.raw):
                if frame is not None and len(frame) and frame.index.max() > pd.Timestamp(BASE_END):
                    raise HoldoutRefused("la tabella contiene date dopo il 2019-12-31 senza accesso "
                                         "all'holdout (sezione 10)")

    @property
    def market(self) -> Market:
        return market_of(self.table)

    def instruments(self, scenario: Scenario | None = None) -> Instruments:
        return build_instruments(self.table, scenario or Scenario(), _grant=self.grant)


def build_data(raw: pd.DataFrame, *, holdout: bool = False, snapshot_sha256: str | None = None,
               _grant: object = None) -> Data:
    """Da una tabella grezza (colonne US, INTL, BOND, IRX) a ``Data``, tagliando al 2019-12-31 se
    ``holdout`` e' falso. Il taglio avviene PRIMA di qualunque calcolo. ``holdout=True`` e'
    rifiutato (``HoldoutRefused``) senza l'autorizzazione interna ``_grant`` di ``load_snapshot``."""
    if list(raw.columns) != RAW_COLUMNS:
        raise ValueError(f"colonne attese {RAW_COLUMNS}, trovate {list(raw.columns)}")
    if holdout and _grant is not _HOLDOUT_GRANT:
        raise HoldoutRefused("build_data(holdout=True) senza autorizzazione: usare "
                             "load_snapshot(holdout=True) (sezione 10)")
    if not holdout:
        raw = raw.loc[: pd.Timestamp(BASE_END)]
    return Data(assemble_table(raw), holdout, snapshot_sha256, raw, _grant if holdout else None)


def load_snapshot(holdout: bool = False, *, folder: Path | str | None = None,
                  name: str = SNAPSHOT_NAME, expected_sha256: str = SNAPSHOT_SHA256,
                  protocol_path: Path | str | None = None) -> Data:
    """Legge l'istantanea, verifica l'hash e restituisce i dati fino al 2019-12-31.

    Con ``holdout=True`` restituisce anche le righe successive, ma solo se ``bot2_finaliste.json`` e'
    valido (``check_holdout_access``) e NON esiste ``bot2_holdout.json``. Dopo i controlli e la verifica
    dell'hash dell'istantanea, ``bot2_holdout.json`` si crea in modo esclusivo PRIMA di leggere
    i dati: l'holdout si legge una volta sola, anche se il giro poi si interrompe.
    ``folder``, ``name``, ``expected_sha256`` e ``protocol_path`` servono ai test (file temporanei).
    """
    folder = _folder(folder)
    if holdout:
        check_holdout_access(folder, protocol_path)
    blob = (folder / name).read_bytes()
    got = _sha256_bytes(blob)
    if got != expected_sha256:
        raise SnapshotHashError(f"hash dell'istantanea {got} diverso da {expected_sha256}")
    if holdout:
        write_holdout_marker({"stato": "holdout aperto: dati dopo il 2019-12-31 letti"}, folder,
                             protocol_path)
    raw = pd.read_csv(io.BytesIO(blob), index_col=0, parse_dates=True)
    raw.index = pd.DatetimeIndex(raw.index)
    return build_data(raw, holdout=holdout, snapshot_sha256=got,
                      _grant=_HOLDOUT_GRANT if holdout else None)


# --------------------------------------------------------------------------- mercato e strumenti (2.2-2.5)


@dataclass(frozen=True)
class Scenario:
    """Modello di leva e costi (sezione 2.5). ``stress`` moltiplica c, s, m e c_cfd per 1,3 (rf no)."""

    model: str = "M1"
    stress: bool = False

    def __post_init__(self):
        if self.model not in ("M1", "M2"):
            raise ValueError("model deve essere 'M1' (ETF a leva) o 'M2' (CFD eToro)")

    @property
    def mult(self) -> float:
        return STRESS_FACTOR if self.stress else 1.0

    @property
    def c(self) -> float:
        return C_BASE * self.mult

    @property
    def s(self) -> float:
        return S_BASE * self.mult

    @property
    def m(self) -> float:
        return M_BASE * self.mult

    @property
    def c_cfd(self) -> float:
        return C_CFD_BASE * self.mult

    def side_cost(self, instrument: str) -> float:
        """Costo per lato, in frazione del valore scambiato dello strumento (TBILL gratis).
        M1: c su ogni strumento non TBILL. M2: c sui livelli 1 (ETF reali), k*c_cfd sui CFD."""
        k = LEVEL[instrument]
        if k == 0:
            return 0.0
        if self.model == "M1" or k == 1:
            return self.c
        return k * self.c_cfd


@dataclass(frozen=True)
class Market:
    """Rendimenti giornalieri del mercato sulla tabella comune (la prima riga ha rendimento 0)."""

    index: pd.DatetimeIndex
    r: pd.DataFrame          # colonne US, INTL, BOND
    rf: pd.Series            # TBILL_t / TBILL_{t-1} - 1
    irx_prev: pd.Series      # IRX_{t-1}, in percento
    dd: pd.Series            # giorni di calendario dalla riga precedente

    def base_before(self, day: pd.Timestamp) -> pd.Timestamp:
        """Chiusura del giorno di borsa precedente a ``day``."""
        pos = self.index.get_loc(day)
        if pos < 1:
            raise ValueError("il primo giorno della tabella non ha un giorno precedente")
        return self.index[pos - 1]


def market_of(table: pd.DataFrame) -> Market:
    idx = table.index
    r = table[list(ASSET_NAMES)].pct_change().fillna(0.0)
    rf = table["TBILL"].pct_change().fillna(0.0)
    irx_prev = table["IRX"].shift(1).bfill()
    dd = pd.Series(np.r_[1.0, np.diff(idx.values).astype("timedelta64[s]").astype(float) / 86_400.0],
                   index=idx)
    return Market(idx, r, rf, irx_prev, dd)


@dataclass(frozen=True)
class Instruments:
    """Serie dei 10 strumenti (US1-3, INTL1-3, BOND1-3, TBILL), valore 1 alla prima riga.

    ``prices`` e' pronto per il motore (rovina: prezzo fermo a 1e-12). ``drag`` e' il costo di
    finanziamento giornaliero della leva (frazione del valore dello strumento). ``ruin`` mappa lo
    strumento alla data della rovina (fattore del giorno <= 0). In M2 TBILL e' costante a 1.
    """

    prices: pd.DataFrame
    drag: pd.DataFrame
    ruin: dict
    scenario: Scenario
    grant: object = field(default=None, repr=False, compare=False)   # autorizzazione dell'holdout (interna)


def _refuse_late_dates(last, grant: object, what: str) -> None:
    """Difesa in profondita': date dopo il 2019-12-31 solo con l'autorizzazione di ``load_snapshot``."""
    if last is not None and last > pd.Timestamp(BASE_END) and grant is not _HOLDOUT_GRANT:
        raise HoldoutRefused(f"{what} contiene date dopo il 2019-12-31 senza accesso all'holdout "
                             "(sezione 10)")


def build_instruments(table: pd.DataFrame, scenario: Scenario | None = None, *,
                      _grant: object = None) -> Instruments:
    """Costruisce i 10 strumenti dalla tabella comune (sezioni 2.3 e 2.4).

    M1: ``P_k,t = P_k,t-1 * max(0, 1 + k r - (k-1)(rf + s dd/365))``.
    M2: ``max(0, 1 + k r - k (IRX_{t-1}/100 + m) dd/365 - c_cfd k (k-1) |r| / (1 + k r))``.
    La leva si riazzera ogni giorno; una rovina e' assorbente. Rifiuta tabelle con date dopo il
    2019-12-31 se non vengono da ``Data`` autorizzata (``HoldoutRefused``).
    """
    _refuse_late_dates(table.index.max() if len(table) else None, _grant, "la tabella")
    sc = scenario or Scenario()
    mk = market_of(table)
    prices = {"TBILL": table["TBILL"] if sc.model == "M1" else pd.Series(1.0, index=table.index)}
    drag, ruin = {}, {}
    for a in ASSET_NAMES:
        r = mk.r[a].to_numpy()
        prices[f"{a}1"] = table[a]
        for k in (2, 3):
            if sc.model == "M1":
                funding = (k - 1) * (mk.rf.to_numpy() + sc.s * mk.dd.to_numpy() / 365.0)
                factor = 1.0 + k * r - funding
                rebal = np.zeros_like(r)
            else:
                funding = k * (mk.irx_prev.to_numpy() / 100.0 + sc.m) * mk.dd.to_numpy() / 365.0
                base = 1.0 + k * r
                safe = np.where(base > 0, base, 1.0)
                rebal = sc.c_cfd * k * (k - 1) * np.abs(r) / safe
                factor = np.where(base > 0, base - funding - rebal, 0.0)
            factor = np.where(factor > 0, factor, 0.0)
            factor[0] = 1.0
            level = np.cumprod(factor)
            name = f"{a}{k}"
            dead = np.flatnonzero(level <= 0.0)
            if len(dead):
                ruin[name] = table.index[int(dead[0])]
            prices[name] = pd.Series(np.where(level > 0, level, RUIN_PRICE), index=table.index)
            drag[name] = pd.Series(np.r_[0.0, funding[1:]], index=table.index)
    px = pd.DataFrame(prices)[INSTRUMENTS]
    dr = pd.DataFrame(drag).reindex(columns=RISKY).fillna(0.0)
    for a in ASSET_NAMES:
        dr[f"{a}1"] = 0.0
    return Instruments(px, dr[RISKY], ruin, sc, _grant)


# --------------------------------------------------------------------------- regole: giorni e pesi (3)


def decision_rows(index: pd.DatetimeIndex, nth: int | None = None) -> np.ndarray:
    """Posizioni dei giorni di decisione mensili (sezione 3).

    ``nth=None``: ultimo giorno di borsa di ogni mese concluso (come ``st.period_ends``, ultima
    riga esclusa). ``nth=n``: n-esimo giorno di borsa del mese, o l'ultimo se il mese ne ha meno di n.
    L'ultimo mese della tabella, ancora aperto, e' incluso solo se ha gia' almeno n giorni: cosi'
    i giorni decisi non dipendono dalle righe successive.
    """
    if nth is None:
        return st.period_ends(index, "monthly")
    if int(nth) != nth or nth < 1:
        raise ValueError("nth deve essere un intero >= 1")
    key = index.year.to_numpy() * 100 + index.month.to_numpy()
    starts = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
    ends = np.r_[starts[1:], len(key)]
    rows = []
    for gi, (a, b) in enumerate(zip(starts, ends, strict=True)):
        if b - a >= nth:
            rows.append(a + nth - 1)
        elif gi < len(starts) - 1:
            rows.append(b - 1)
    return np.asarray(rows, dtype=int)


def decision_dates(index: pd.DatetimeIndex, nth: int | None = None) -> pd.DatetimeIndex:
    """Date dei giorni di decisione (vedi ``decision_rows``)."""
    return index[decision_rows(index, nth)]


def exposure_weights(level: float, asset: str = "US") -> pd.Series:
    """Pesi di capitale per l'esposizione continua ``level`` in [0, 3] su un attivo (tabella sez. 3).

    0<=l<=1: l in X1, 1-l in TBILL; 1<l<=2: 2-l in X1, l-1 in X2; 2<l<=3: 3-l in X2, l-2 in X3.
    """
    if asset not in ASSET_NAMES:
        raise ValueError(f"attivo sconosciuto: {asset}")
    if not -1e-12 <= level <= 3.0 + 1e-12:
        raise ValueError("l'esposizione deve stare in [0, 3]")
    level = min(max(float(level), 0.0), 3.0)
    w = pd.Series(0.0, index=INSTRUMENTS)
    if level <= 1.0:
        w[f"{asset}1"], w["TBILL"] = level, 1.0 - level
    elif level <= 2.0:
        w[f"{asset}1"], w[f"{asset}2"] = 2.0 - level, level - 1.0
    else:
        w[f"{asset}2"], w[f"{asset}3"] = 3.0 - level, level - 2.0
    return w


def basket_weights(g: float, weights: dict[str, float]) -> pd.Series:
    """Paniere con pesi base ``weights`` (somma 1): ogni attivo usa la riga di ``g`` moltiplicata
    per il proprio peso, cosi' l'esposizione dell'attivo i e' ``g * w_i``."""
    total = sum(weights.values())
    if abs(total - 1.0) > 1e-9:
        raise ValueError("i pesi base del paniere devono sommare a 1")
    out = pd.Series(0.0, index=INSTRUMENTS)
    for a, w in weights.items():
        out = out + w * exposure_weights(g, a)
    return out


def gross_exposure(weights: pd.DataFrame) -> pd.Series:
    """Esposizione lorda giornaliera: somma delle esposizioni degli attivi rischiosi (peso x leva)."""
    cols = [c for c in RISKY if c in weights.columns]
    return sum(weights[c] * LEVEL[c] for c in cols)


def complete_targets(targets: pd.DataFrame, tol: float = 1e-9) -> pd.DataFrame:
    """Tutte le 10 colonne, pesi >= 0 che sommano a 1: se manca TBILL e' il complemento.

    Solleva ``ValueError`` per colonne sconosciute, pesi negativi o non finiti, somma diversa da 1.
    """
    unknown = [c for c in targets.columns if c not in INSTRUMENTS]
    if unknown:
        raise ValueError(f"strumenti sconosciuti nei target: {unknown}")
    out = targets.reindex(columns=INSTRUMENTS).astype(float).fillna(0.0)
    if "TBILL" not in targets.columns:
        out["TBILL"] = 1.0 - out[RISKY].sum(axis=1)
    if not np.isfinite(out.to_numpy()).all():
        raise ValueError("pesi target non finiti")
    if (out.to_numpy() < -tol).any():
        raise ValueError("pesi target negativi (niente debito: la leva sta negli strumenti)")
    if (np.abs(out.sum(axis=1) - 1.0) > tol).any():
        raise ValueError("i pesi target devono sommare a 1")
    out = out.clip(lower=0.0)
    out.index.name = None
    return out


def targets_frame(rows: dict) -> pd.DataFrame:
    """Tabella dei target da ``{data: {strumento: peso}}`` (TBILL = complemento se omesso)."""
    if not rows:
        raise ValueError("nessuna riga di target")
    full = {}
    for d, w in rows.items():
        w = dict(w)
        if "TBILL" not in w:
            w["TBILL"] = 1.0 - sum(v for name, v in w.items() if name != "TBILL")
        full[pd.Timestamp(d)] = w
    return complete_targets(pd.DataFrame.from_dict(full, orient="index").sort_index())


def legacy_to_core(targets: pd.DataFrame) -> pd.DataFrame:
    """Target di ``robustezza_strategie`` (US, INTL, BOND, TBILL) -> nomi del nucleo (US1, ...)."""
    out = targets.rename(columns={"US": "US1", "INTL": "INTL1", "BOND": "BOND1"})
    return complete_targets(out)


# --------------------------------------------------------------------------- simulazione (3, 2.3-2.5)


@dataclass(frozen=True)
class _PctCosts(TradingCosts):
    """Costi del motore con una percentuale per ``kind`` (il motore ne conosce solo tre)."""

    pct_by_kind: tuple = (("stock", 0.0), ("etf", 0.0), ("crypto", 0.0))

    def per_side(self, kind: str) -> tuple[float, float]:
        return 0.0, dict(self.pct_by_kind)[kind]


def _engine_setup(sc: Scenario, cols: list[str]) -> tuple[_PctCosts, dict[str, str]]:
    """Trucco dei KINDS: il motore prezza per tipo di strumento. M1: non-TBILL "crypto" a c, TBILL
    "etf" gratis. M2 (TBILL tolto, la liquidita' e' il contante del motore a 0%): livello 1 "stock" a c,
    livello 2 "etf" a 2 c_cfd, livello 3 "crypto" a 3 c_cfd."""
    if sc.model == "M1":
        pct = (("stock", 0.0), ("etf", 0.0), ("crypto", sc.c))
        kinds = {c: ("etf" if c == "TBILL" else "crypto") for c in cols}
    else:
        pct = (("stock", sc.c), ("etf", 2 * sc.c_cfd), ("crypto", 3 * sc.c_cfd))
        kinds = {c: {1: "stock", 2: "etf", 3: "crypto"}[LEVEL[c]] for c in cols}
    return _PctCosts(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, pct), kinds


@dataclass
class Run:
    """Esito di una simulazione continua. ``returns`` sono i rendimenti giornalieri netti dal secondo
    giorno (il primo e' la chiusura di partenza); ``weights`` i pesi di fine giornata sui 10 strumenti
    (TBILL compreso, in M2 e' il contante); ``ruined`` e' vero se la configurazione ha tenuto uno
    strumento nel giorno della sua rovina (o dopo)."""

    result: SimResult
    returns: pd.Series
    weights: pd.DataFrame
    scenario: Scenario
    ruined: bool
    ruin_date: pd.Timestamp | None
    drag_instruments: Instruments = field(repr=False, default=None)

    @property
    def base_date(self) -> pd.Timestamp:
        return self.result.twr.index[0]


def simulate_targets(instruments: Instruments, targets: pd.DataFrame, *, start: str = SIM_START,
                     lag: int = 1, end: str | None = None, tax_rate: float = 0.0) -> Run:
    """Simula pesi obiettivo (decisione al giorno t, esecuzione alla chiusura di t+lag) col motore.

    ``lag`` deve essere >= 1. I target datati prima di ``start`` danno la posizione in vigore (datata
    ``start`` come ``window_targets``). Costi per lato su ogni variazione di peso come da
    ``instruments.scenario``; capitale iniziale 10.000, liquidita' del motore a 0%.
    """
    if int(lag) != lag or lag < 1:
        raise ValueError("il ritardo di esecuzione deve essere >= 1 barra")
    _refuse_late_dates(instruments.prices.index.max() if len(instruments.prices) else None,
                       instruments.grant, "gli strumenti")
    sc = instruments.scenario
    tg = complete_targets(targets)
    used = [c for c in INSTRUMENTS if (tg[c].to_numpy() != 0).any() or c == "TBILL"]
    if sc.model == "M2":
        used = [c for c in used if c != "TBILL"] or ["US1"]   # la liquidita' e' il contante del motore
    tg = tg[used]
    px = instruments.prices.loc[pd.Timestamp(start):, used]
    if end is not None:
        px = px.loc[: pd.Timestamp(end)]
    if len(px) < 3:
        raise ValueError("finestra di simulazione troppo corta")
    tw = rs.window_targets(tg, px.index[0])
    costs, kinds = _engine_setup(sc, used)
    res = engine_simulate(px, tw, initial=INITIAL, costs=costs, kinds=kinds, lag=int(lag),
                          tax_rate=tax_rate)
    returns = res.twr.pct_change().iloc[1:]
    w = res.weights.reindex(columns=INSTRUMENTS).fillna(0.0)
    if sc.model == "M2":
        w["TBILL"] = (1.0 - w[RISKY].sum(axis=1)).clip(lower=0.0)
    ruined, ruin_date = False, None
    for name, when in instruments.ruin.items():
        if name not in res.units.columns:
            continue
        units = res.units[name]
        pos = px.index.searchsorted(when)
        held = units.iloc[max(pos - 1, 0):]
        if len(units) and (held > 0).any():
            ruined = True
            ruin_date = when if ruin_date is None else min(ruin_date, when)
    if float(res.equity.iloc[-1]) <= 1e-6 * INITIAL:
        ruined = True
    return Run(res, returns, w, sc, ruined, ruin_date, instruments)


def run_activity(run: Run, start: str | None = None, end: str | None = None) -> dict:
    """Esecuzioni, costi e finanziamento della leva su una finestra, per anno (sezione 13).

    ``executions_py``: giorni con almeno un ordine su strumenti non TBILL, per anno.
    ``fees_py``: commissioni / NAV medio / anni. ``financing_py``: sum_t sum_i w_{i,t-1} drag_{i,t}
    / anni, in frazione del NAV (finanziamento implicito della leva, senza costi di negoziazione).
    ``gross_exposure``: media dell'esposizione lorda di fine giornata.
    """
    r = run.returns.loc[start:end]
    a, b = r.index[0], r.index[-1]
    years = (b - run.result.twr.index[run.result.twr.index < a][-1]).days / 365.25
    tr = run.result.trades
    tr = tr[(tr["ticker"] != "TBILL") & (tr["date"] >= a) & (tr["date"] <= b)] if len(tr) else tr
    eq = run.result.equity.loc[a:b]
    out = {
        "executions": int(tr["date"].nunique()) if len(tr) else 0,
        "fees": float(tr["fee"].sum()) if len(tr) else 0.0,
        "gross_exposure": float(gross_exposure(run.weights.loc[a:b]).mean()),
        "years": float(years),
    }
    out["executions_py"] = out["executions"] / years
    out["fees_py"] = out["fees"] / float(eq.mean()) / years
    out["financing_py"] = float("nan")
    if run.drag_instruments is not None:
        d = run.drag_instruments.drag.loc[a:b]
        w_prev = run.weights.shift(1).loc[a:b].reindex(columns=RISKY).fillna(0.0)
        out["financing_py"] = float((w_prev * d).to_numpy().sum() / years)
    return out


# --------------------------------------------------------------------------- benchmark e confronto (6)


def cagr(r: pd.Series | np.ndarray, days: float) -> float:
    """``exp(sum ln(1+r) * 365.25 / D) - 1`` con D i giorni di calendario della finestra."""
    x = np.asarray(r, dtype=float)
    if days <= 0 or len(x) == 0:
        return float("nan")
    if (1.0 + x <= 0).any():
        return -1.0
    return float(math.expm1(np.log1p(x).sum() * 365.25 / days))


def benchmark_a(r_us: pd.Series, scenario: Scenario) -> pd.Series:
    """S&P 500 TR comprato e tenuto: acquistato alla chiusura del giorno prima della finestra pagando
    ``c`` una sola volta (il motore compra ``N = cassa/(1+c)``), poi tenuto."""
    r = r_us.astype(float).copy()
    r.iloc[0] = (1.0 + r.iloc[0]) / (1.0 + scenario.c) - 1.0
    return r


def benchmark_b(r_us: pd.Series, mk: Market, scenario: Scenario, k: float) -> pd.Series:
    """S&P 500 a pari volatilita' con esposizione ``k`` riazzerata ogni giorno, senza costi di
    negoziazione (sezione 6, v1.1). M1: ``k r + (1-k) rf - max(k-1,0) s dd/365``. M2: ``k r - N(k)
    (IRX_{t-1}/100 + m) dd/365`` con liquidita' a 0 e ``N`` il nozionale CFD della mescola della
    sezione 3 (``cfd_notional``): lo stesso finanziamento della strategia a pari esposizione."""
    dd = mk.dd.reindex(r_us.index)
    if scenario.model == "M1":
        rf = mk.rf.reindex(r_us.index)
        return k * r_us + (1.0 - k) * rf - max(k - 1.0, 0.0) * scenario.s * dd / 365.0
    irx = mk.irx_prev.reindex(r_us.index)
    return k * r_us - cfd_notional(k) * (irx / 100.0 + scenario.m) * dd / 365.0


def cfd_notional(k: float) -> float:
    """Nozionale CFD (in frazione del capitale) della mescola della sezione 3 con esposizione ``k``:
    0 per k <= 1; ``2(k-1)`` (k-1 in US2, a leva 2) per 1 < k <= 2; ``k`` per k > 2. Continua in 1 e 2."""
    if k <= 1.0:
        return 0.0
    if k <= 2.0:
        return 2.0 * (k - 1.0)
    return float(k)


def compare(r_s: pd.Series, mk: Market, scenario: Scenario, start: str | None = None,
            end: str | None = None) -> dict:
    """Confronto della strategia con i benchmark (a) e (b) sugli stessi giorni (sezione 6).

    ``k`` e' calcolato sulla stessa finestra. Chiavi: ``k``, ``cagr_s``, ``cagr_a``, ``cagr_b``
    (frazioni), ``d_cagr_a_pt``, ``d_cagr_b_pt`` (punti percentuali), ``beats`` (entrambi > 0),
    ``base``, ``first``, ``last``, ``n``.
    """
    r = r_s.loc[start:end].astype(float)
    if len(r) < 3:
        raise ValueError("finestra troppo corta")
    base = mk.base_before(r.index[0])
    days = (r.index[-1] - base).days
    r_us = mk.r["US"].reindex(r.index)
    sd_us = float(r_us.std(ddof=1))
    k = float(r.std(ddof=1) / sd_us) if sd_us > 0 else float("nan")
    cs = cagr(r, days)
    ca = cagr(benchmark_a(r_us, scenario), days)
    cb = cagr(benchmark_b(r_us, mk, scenario, k), days)
    da, db = (cs - ca) * 100.0, (cs - cb) * 100.0
    return {"k": k, "cagr_s": cs, "cagr_a": ca, "cagr_b": cb, "d_cagr_a_pt": da, "d_cagr_b_pt": db,
            "beats": bool(da > 0 and db > 0), "base": str(base.date()),
            "first": str(r.index[0].date()), "last": str(r.index[-1].date()), "n": int(len(r))}


# --------------------------------------------------------------------------- metriche (13)


def longest_underwater_months(level: pd.Series) -> float:
    """Periodo piu' lungo dal massimo al primo giorno in cui il NAV lo riprende (o alla fine della
    finestra), in giorni / 30,44. ``level`` include la chiusura di base."""
    dates, vals = level.index, level.to_numpy(dtype=float)
    peak, peak_date, under, longest = vals[0], dates[0], False, 0
    for d, v in zip(dates[1:], vals[1:], strict=True):
        if v >= peak:
            if under:
                longest = max(longest, (d - peak_date).days)
            peak, peak_date, under = v, d, False
        else:
            under = True
    if under:
        longest = max(longest, (dates[-1] - peak_date).days)
    return longest / 30.44


def monthly_compound(r: pd.Series) -> pd.Series:
    """Rendimento composto per mese di calendario, indicizzato sull'ultimo giorno di rendimento del mese."""
    key = [r.index.year, r.index.month]
    out = (1.0 + r).groupby(key).prod() - 1.0
    out.index = pd.DatetimeIndex(r.index.to_series().groupby(key).max().to_numpy())
    return out


def metrics(r: pd.Series, mk: Market, start: str | None = None, end: str | None = None) -> dict:
    """CAGR, volatilita', Sharpe sui T-bill, calo massimo, mesi sott'acqua, peggior mese e giorno
    (sezione 13). Sharpe = mean(r - rf) / std(r - rf) * sqrt(252) con rf il rendimento giornaliero dei T-bill."""
    x = r.loc[start:end].astype(float)
    base = mk.base_before(x.index[0])
    level = pd.concat([pd.Series([1.0], index=[base]), (1.0 + x).cumprod()])
    ex = x - mk.rf.reindex(x.index)
    sd = float(ex.std(ddof=1))
    return {
        "cagr": cagr(x, (x.index[-1] - base).days),
        "vol": float(x.std(ddof=1) * math.sqrt(252)),
        "sharpe": float(ex.mean() / sd * math.sqrt(252)) if sd > 1e-15 else float("nan"),
        "max_dd": float((level / level.cummax() - 1.0).min()),
        "underwater_months": longest_underwater_months(level),
        "worst_month": float(monthly_compound(x).min()),
        "worst_day": float(x.min()),
        "n_days": int(len(x)),
    }


# --------------------------------------------------------------------------- walk-forward ancorato (5)


def _id_key(name: str) -> tuple:
    head = name.rstrip("0123456789")
    tail = name[len(head):]
    return (head, int(tail) if tail else 0, name)


@dataclass
class WalkForward:
    """Esito del walk-forward di una famiglia: ``returns`` giornalieri concatenati, scelta per anno,
    costo del cambio pagato il primo giorno dell'anno e punteggi (ΔCAGR_b, pt) usati per scegliere."""

    returns: pd.Series
    picks: dict
    switch_cost: dict
    scores: dict


def walk_forward_family(runs: dict[str, Run], mk: Market, scenario: Scenario,
                        first_year: int = FIRST_TEST_YEAR, last_year: int = LAST_VALID_YEAR
                        ) -> WalkForward:
    """Walk-forward ancorato (sezione 5): per ogni anno y si sceglie la configurazione con il
    ΔCAGR_b piu' alto sulla finestra (primo giorno di rendimento) -> (y-1)-12-31, k ricalcolato su
    quella finestra; parita': ID piu' basso. Quando la scelta cambia, il primo giorno dell'anno si
    toglie ``sum_i costo_i |w_nuova,i - w_vecchia,i|`` (pesi di fine anno precedente di ciascuna
    configurazione; con M1 il costo e' ``c`` su ogni strumento non TBILL)."""
    ids = sorted(runs, key=_id_key)
    cost_vec = pd.Series({i: scenario.side_cost(i) for i in INSTRUMENTS})
    pieces, picks, switch, scores, prev = [], {}, {}, {}, None
    for y in range(first_year, last_year + 1):
        cut = pd.Timestamp(f"{y}-01-01")
        end_train = cut - pd.Timedelta(days=1)
        row = {}
        for i in ids:
            d = compare(runs[i].returns, mk, scenario, None, end_train.strftime("%Y-%m-%d"))
            row[i] = d["d_cagr_b_pt"]
        scores[y] = row
        best, best_s = ids[0], -math.inf
        for i in ids:
            if np.isfinite(row[i]) and row[i] > best_s + 1e-12:
                best, best_s = i, row[i]
        year = runs[best].returns.loc[runs[best].returns.index.year == y].copy()
        paid = 0.0
        if prev is not None and best != prev and len(year):
            w_new = runs[best].weights.loc[runs[best].weights.index < cut].iloc[-1]
            w_old = runs[prev].weights.loc[runs[prev].weights.index < cut].iloc[-1]
            paid = float(((w_new - w_old).abs() * cost_vec).sum())
            year.iloc[0] -= paid
        pieces.append(year)
        picks[y], switch[y] = best, paid
        prev = best
    return WalkForward(pd.concat(pieces), picks, switch, scores)


def p5_blocks(days: pd.DatetimeIndex, n_blocks: int = 7) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Divide i giorni in ``n_blocks`` blocchi consecutivi: i primi n-1 di ``len // n``, l'ultimo
    prende il resto (4279 giorni -> 6 da 611 e uno da 613)."""
    size = len(days) // n_blocks
    out = []
    for b in range(n_blocks):
        a = b * size
        z = len(days) if b == n_blocks - 1 else (b + 1) * size
        out.append((days[a], days[z - 1]))
    return out


def p5_check(r: pd.Series, mk: Market, scenario: Scenario, n_blocks: int = 7, need: int = 5) -> dict:
    """P5: ΔCAGR_b > 0 in almeno ``need`` blocchi su ``n_blocks`` (k ricalcolato in ogni blocco).
    Riporta anche la quota di blocchi con rendimento assoluto positivo (non decide)."""
    blocks = []
    for a, z in p5_blocks(r.index, n_blocks):
        d = compare(r, mk, scenario, a, z)
        seg = r.loc[a:z]
        blocks.append({"first": d["first"], "last": d["last"], "n": d["n"], "k": d["k"],
                       "d_cagr_b_pt": d["d_cagr_b_pt"], "positive": bool(d["d_cagr_b_pt"] > 0),
                       "abs_positive": bool(float((1.0 + seg).prod()) > 1.0)})
    n_pos = sum(b["positive"] for b in blocks)
    return {"blocks": blocks, "n_positive": n_pos, "passes": bool(n_pos >= need),
            "abs_positive_share": sum(b["abs_positive"] for b in blocks) / len(blocks)}


def _yearly(r: pd.Series) -> pd.Series:
    return (1.0 + r).groupby(r.index.year).prod() - 1.0


def p6_check(r: pd.Series, mk: Market, scenario: Scenario, ruined: bool = False,
             first_year: int = FIRST_TEST_YEAR, last_year: int = LAST_VALID_YEAR) -> dict:
    """P6: (i) nessuna rovina; (ii) con ``a_y = ln(1+R_s,y) - ln(1+R_b,y)`` sugli anni, ``max a_y <=
    0,5 * sum a_y`` e ``sum a_y > 0``. Il benchmark (b) usa il k dell'intera finestra di ``r``."""
    r = r.loc[f"{first_year}-01-01": f"{last_year}-12-31"]
    k = float(r.std(ddof=1) / mk.r["US"].reindex(r.index).std(ddof=1))
    rb = benchmark_b(mk.r["US"].reindex(r.index), mk, scenario, k)
    a = np.log1p(_yearly(r)) - np.log1p(_yearly(rb))
    total = float(a.sum())
    ok_share = bool(total > 0 and float(a.max()) <= 0.5 * total)
    return {"no_ruin": bool(not ruined), "sum_a": total, "max_a": float(a.max()),
            "max_year": int(a.idxmax()), "share_ok": ok_share, "passes": bool((not ruined) and ok_share),
            "a_by_year": {int(y): float(v) for y, v in a.items()}}


# --------------------------------------------------------------------------- Sharpe deflazionato (7)


def monthly_active(r_s: pd.Series, mk: Market, scenario: Scenario) -> pd.Series:
    """Serie attiva mensile ``a_m = R_s,m - R_b,m`` (rendimenti composti per mese di calendario, il
    primo mese parte dalla chiusura di base). ``k`` e' calcolato su tutti i giorni di ``r_s``."""
    r_us = mk.r["US"].reindex(r_s.index)
    k = float(r_s.std(ddof=1) / r_us.std(ddof=1))
    rb = benchmark_b(r_us, mk, scenario, k)
    return monthly_compound(r_s) - monthly_compound(rb)


def n_eff_from_corr(rho: np.ndarray, floor: int = N_EFF_FLOOR, cap: int | None = None) -> int:
    """N effettivo = ``ceil(N^2 / sum_ij rho_ij^2)`` limitato a [``floor``, ``cap``] (cap = N)."""
    rho = np.asarray(rho, dtype=float)
    n = rho.shape[0]
    raw = n * n / float((rho ** 2).sum())
    return int(min(max(math.ceil(raw - 1e-9), floor), cap or n))


def _skew_kurt(a: np.ndarray) -> tuple[float, float]:
    d = a - a.mean()
    m2 = float((d ** 2).mean())
    return float((d ** 3).mean() / m2 ** 1.5), float((d ** 4).mean() / m2 ** 2)


def deflated_sharpe(a: np.ndarray, sr_trials: np.ndarray, n_eff: int) -> dict:
    """Sharpe deflazionato di Bailey e Lopez de Prado (sezione 7), forma chiusa.

    ``a``: serie attiva mensile da testare (T termini); ``sr_trials``: SR non annualizzati delle
    prove (per V, con ddof=1); ``n_eff``: N effettivo. ``skew`` e ``kurtosis`` sono quelle con
    bias (scipy ``bias=True``, ``fisher=False``), calcolate qui perche' scipy non e' nel venv.
    """
    a = np.asarray(a, dtype=float)
    t = len(a)
    sr = float(a.mean() / a.std(ddof=1))
    g3, g4 = _skew_kurt(a)
    v = float(np.var(np.asarray(sr_trials, dtype=float), ddof=1))
    nd = NormalDist()
    sr0 = math.sqrt(v) * ((1.0 - EMC) * nd.inv_cdf(1.0 - 1.0 / n_eff)
                          + EMC * nd.inv_cdf(1.0 - 1.0 / (n_eff * math.e)))
    denom = 1.0 - g3 * sr + (g4 - 1.0) / 4.0 * sr ** 2
    z = (sr - sr0) * math.sqrt(t - 1) / math.sqrt(denom) if denom > 0 else float("nan")
    return {"sr_hat": sr, "sr0": sr0, "dsr": float(nd.cdf(z)) if np.isfinite(z) else float("nan"),
            "n_eff": int(n_eff), "var_trials": v, "skew": g3, "kurtosis": g4, "T": t}


def dsr_report(a: pd.Series, trials_active: pd.DataFrame) -> dict:
    """DSR di una serie attiva ``a`` contro le prove ``trials_active`` (mesi x prove, una colonna per
    prova, stessi mesi di ``a``): N_eff dalla correlazione di Pearson, DSR e, solo informativo,
    il DSR con N = 78 senza riduzione."""
    if trials_active.isna().any().any():
        raise ValueError("le serie delle prove contengono valori mancanti")
    if len(trials_active) != len(a):
        raise ValueError("le prove devono avere gli stessi mesi della serie testata")
    x = trials_active.to_numpy(dtype=float)
    with np.errstate(all="ignore"):
        rho = np.corrcoef(x, rowvar=False)
    if not np.isfinite(rho).all():
        raise ValueError("correlazione non definita: una prova ha varianza nulla")
    sr = x.mean(axis=0) / x.std(axis=0, ddof=1)
    n_eff = n_eff_from_corr(rho, N_EFF_FLOOR, N_TRIALS)
    main = deflated_sharpe(a.to_numpy(), sr, n_eff)
    info = deflated_sharpe(a.to_numpy(), sr, N_TRIALS)
    main["dsr_n78_info"] = info["dsr"]
    main["n_trials"] = int(x.shape[1])
    return main


# --------------------------------------------------------------------------- controlli di costruzione (12, test 10)


def _hold_targets(index: pd.DatetimeIndex, rows: dict[str, float], rebalance: bool) -> pd.DataFrame:
    first = pd.DatetimeIndex(index[:1])
    dates = first.union(decision_dates(index, None)) if rebalance else first
    return targets_frame(dict.fromkeys(dates, rows))


def check_construction_controls(data: Data, scenario: Scenario | None = None) -> dict:
    """CC1, CC2 e CC3 sulla finestra 1998-01-02 -> 2019-12-31 e soglie del test 10 (condizione G1).

    * CC1: US2 comprato e tenuto: ``1,98 <= k <= 2,02`` e ``|ΔCAGR_b| <= 0,10`` pt.
    * CC2: US1 comprato e tenuto: ``|k - 1| <= 0,001`` e ``|ΔCAGR_a| <= 0,02`` pt.
    * CC3: 60/40 (US1 e BOND1) ribilanciato a fine mese; il protocollo non fissa soglie numeriche,
      qui si richiede k < 1 e che (b) sia uguale a ``k*US + (1-k)*TBILL`` ogni giorno (errore massimo
      < 1e-12), ricostruendo il portafoglio dai prezzi.
    Restituisce ``{"CC1": {...}, "CC2": {...}, "CC3": {...}, "G1": bool}``; ogni controllo ha
    ``pass`` e i numeri. Con M2 le soglie sono quelle del protocollo ma l'identita' di CC3 e' per M1.
    """
    sc = scenario or Scenario()
    inst = build_instruments(data.table, sc)
    mk = market_of(data.table)
    th = CC_THRESHOLDS
    end = min(pd.Timestamp(VALID_END), data.table.index[-1])
    idx = inst.prices.loc[SIM_START:end].index
    out = {}

    def one(rows: dict[str, float], rebalance: bool) -> tuple[Run, dict]:
        run = simulate_targets(inst, _hold_targets(idx, rows, rebalance), start=SIM_START,
                               end=end.strftime("%Y-%m-%d"))
        d = compare(run.returns, mk, sc)
        return run, d

    run1, d1 = one({"US2": 1.0}, False)
    out["CC1"] = {**d1, "ruined": run1.ruined,
                  "pass": bool(th["cc1_k_min"] <= d1["k"] <= th["cc1_k_max"]
                               and abs(d1["d_cagr_b_pt"]) <= th["cc1_d_b_pt"] and not run1.ruined)}
    run2, d2 = one({"US1": 1.0}, False)
    out["CC2"] = {**d2, "ruined": run2.ruined,
                  "pass": bool(abs(d2["k"] - 1.0) <= th["cc2_k_tol"]
                               and abs(d2["d_cagr_a_pt"]) <= th["cc2_d_a_pt"] and not run2.ruined)}
    run3, d3 = one({"US1": 0.6, "BOND1": 0.4}, True)
    r_us = mk.r["US"].reindex(run3.returns.index)
    err = float("nan")
    if sc.model == "M1" and d3["k"] < 1.0:
        mix = d3["k"] * data.table["US"] / data.table["US"].shift(1)
        by_price = (mix + (1.0 - d3["k"]) * data.table["TBILL"] / data.table["TBILL"].shift(1) - 1.0)
        err = float((benchmark_b(r_us, mk, sc, d3["k"]) - by_price.reindex(r_us.index)).abs().max())
    out["CC3"] = {**d3, "identity_max_err": err, "ruined": run3.ruined,
                  "pass": bool(d3["k"] < 1.0 and err < th["cc3_identity"] and not run3.ruined)}
    out["G1"] = bool(all(out[c]["pass"] for c in ("CC1", "CC2", "CC3")))
    out["thresholds"] = dict(th)
    return out
