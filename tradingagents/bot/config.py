"""Configuration of the demo bot (docs/BOT_SPEC.md sections 4, 7, 8 and 9).

The universe is fixed here. ``BotConfig`` can only *lower* the hard limits of
``quant.bot_risk`` (a higher value is an error). There is no real-money mode:
nothing in this package reads a flag, an argument or an environment variable
that would allow one.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from tradingagents import paths
from tradingagents.quant.bb_rule import RuleParams
from tradingagents.quant.bot_risk import HARD_MAX_POSITION_EUR, RiskLimits

ROME = ZoneInfo("Europe/Rome")
CONFIRM_WORD = "CONFERMO"
AUTOCONFIRM_VARIABLE = "BOT_DEMO_AUTOCONFERMA"
FX_YAHOO = "EURUSD=X"

# Entry cost per side above which the strategy was never judged (the stress scenario, spec 9.2).
HARD_MAX_ENTRY_COST = 0.0020
HARD_PROPOSAL_MAX_AGE_DAYS = 4

# EUR/USD sanity (BOT_SPEC 7.4): a rate outside the band, or far from the last accepted one, is a data
# error and never sizes an order. The ceiling per order does not depend on the rate input at all.
FX_MIN = 0.85
FX_MAX = 1.45
FX_MAX_JUMP = 0.03
FX_JUMP_VALID_DAYS = 7
FX_CROSS_MAX_GAP = 0.01  # Yahoo against eToro's own EUR/USD: more than 1% apart means one of them is wrong
HARD_ORDER_USD_CEILING = HARD_MAX_POSITION_EUR * FX_MAX  # 435 USD
RECOMMENDED_MAX_ORDER_USD = 400


class BotError(Exception):
    """A refusal or a failure of the bot, explained in Italian."""


def fx_problem(rate: object, *, previous: object = None, previous_day: str | date | None = None,
               today: date | None = None) -> str | None:
    """Why ``rate`` (USD per EUR) cannot be used to size or value orders, or ``None`` when it can.

    It must be a finite number inside ``FX_MIN..FX_MAX`` and, when the last accepted rate is known and
    at most ``FX_JUMP_VALID_DAYS`` days old, within ``FX_MAX_JUMP`` of it.
    """
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate <= 0:
        return "il cambio EUR/USD non è un numero valido"
    if not FX_MIN <= rate <= FX_MAX:
        return f"il cambio EUR/USD {rate:.4f} è fuori dall'intervallo credibile {FX_MIN}-{FX_MAX}"
    if (isinstance(previous, (int, float)) and not isinstance(previous, bool) and math.isfinite(previous)
            and previous > 0):
        try:
            age = ((today or date.today()) - date.fromisoformat(str(previous_day))).days if previous_day else None
        except ValueError:
            age = None
        if age is None or age <= FX_JUMP_VALID_DAYS:
            jump = abs(rate / previous - 1.0)
            if jump > FX_MAX_JUMP:
                return (f"il cambio EUR/USD {rate:.4f} si discosta del {jump:.1%} dall'ultimo accettato "
                        f"({previous:.4f}): oltre il {FX_MAX_JUMP:.0%} consentito, probabile errore nei dati")
    return None


def fx_cross(yahoo: object, etoro: object) -> tuple[float | None, str | None]:
    """The rate to size orders with, from Yahoo's EUR/USD and eToro's own quote: ``(rate, None)`` or ``(None, why)``.

    Both must be usable numbers in the credible band and less than 1% apart; eToro's quote missing is a
    refusal (a bad Yahoo print alone could size three orders above the cap). The LOWER of the two is
    returned: it gives the smaller dollar order and the larger euro exposure.
    """
    if fx_problem(yahoo) is not None:
        return None, fx_problem(yahoo)
    if isinstance(etoro, bool) or not isinstance(etoro, (int, float)) or not math.isfinite(etoro) or etoro <= 0:
        return None, "la quotazione EUR/USD di eToro non è disponibile: non posso controllare il cambio di Yahoo"
    if not FX_MIN <= etoro <= FX_MAX:
        return None, f"la quotazione EUR/USD di eToro {etoro:.4f} è fuori dall'intervallo credibile {FX_MIN}-{FX_MAX}"
    gap = abs(yahoo / etoro - 1.0)
    if gap > FX_CROSS_MAX_GAP:
        return None, (f"il cambio EUR/USD di Yahoo {yahoo:.4f} e quello di eToro {etoro:.4f} differiscono del "
                      f"{gap:.1%}, oltre il {FX_CROSS_MAX_GAP:.0%} consentito: uno dei due è sbagliato")
    return float(min(yahoo, etoro)), None


@dataclass(frozen=True)
class Instrument:
    yahoo: str
    etoro_symbol: str
    instrument_id: int
    currency: str


UNIVERSE: tuple[Instrument, ...] = (
    Instrument("IWDA.AS", "IWDA.NV", 15518, "EUR"),
    Instrument("CSPX.L", "CSPX.L", 3434, "USD"),
    Instrument("CNDX.L", "CNDX.L", 8015, "USD"),
    Instrument("EIMI.L", "EIMI.L", 15435, "USD"),
    Instrument("EXS1.DE", "DAXEX.DE", 3401, "EUR"),
    Instrument("EXSA.DE", "SXXPIEX.DE", 3399, "EUR"),
    Instrument("IUSN.DE", "IUSN.DE", 10564, "EUR"),
    Instrument("VGWD.DE", "VGWD.DE", 10560, "EUR"),
    Instrument("IGLN.L", "IGLN.L", 15440, "USD"),
    Instrument("EUNA.DE", "EUNA.DE", 10586, "EUR"),
    Instrument("XY4P.DE", "XY4P.DE", 10614, "EUR"),
)
BY_YAHOO: dict[str, Instrument] = {i.yahoo: i for i in UNIVERSE}
BY_ID: dict[int, Instrument] = {i.instrument_id: i for i in UNIVERSE}


def selection_paths() -> list[Path]:
    """Where the frozen backtest selection is: ``<bot dir>/selezione.json``."""
    return [paths.bot_dir() / "selezione.json"]


def load_rule_params(path: str | os.PathLike | None = None) -> RuleParams:
    """Rule parameters from the frozen selection ``<bot dir>/selezione.json`` (``params.bb_k`` and ``params.sl_atr``).

    Every other parameter keeps the default of ``bb_rule``. A missing or unreadable file is an
    error: the bot does not decide on parameters nobody chose blindly.
    """
    candidates = [Path(path)] if path is not None else selection_paths()
    found = next((p for p in candidates if p.is_file()), None)
    if found is None:
        where = " oppure ".join(str(p) for p in candidates)
        raise BotError(f"Manca la selezione dei parametri del backtest ({where}). Esegui prima "
                       "scripts/bot_backtest.py: senza parametri scelti sull'addestramento il bot non decide.")
    try:
        data = json.loads(found.read_text(encoding="utf-8"))
        params = data["params"]
        bb_k, sl_atr = float(params["bb_k"]), float(params["sl_atr"])
        return RuleParams(bb_k=bb_k, sl_atr=sl_atr)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise BotError(f"Non riesco a leggere la selezione dei parametri in {found} "
                       f"({type(exc).__name__}): servono params.bb_k e params.sl_atr.") from None


def autoconfirm_enabled(environ: Mapping[str, str] | None, desk_environment: str | None) -> bool:
    """Automatic confirmation: the variable is exactly "1" AND the account is the demo one."""
    env = os.environ if environ is None else environ
    return env.get(AUTOCONFIRM_VARIABLE) == "1" and desk_environment == "demo"


def _lowered(value: float, hard: float, name: str) -> None:
    ok = (not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
          and 0 < value <= hard)
    if not ok:
        raise ValueError(f"{name} deve essere tra 0 (escluso) e {hard:g}, il limite rigido "
                         f"(ricevuto {value!r}): i limiti si possono solo abbassare.")


@dataclass(frozen=True)
class BotConfig:
    limits: RiskLimits = field(default_factory=RiskLimits)
    params: RuleParams = field(default_factory=RuleParams)
    max_entry_cost: float = HARD_MAX_ENTRY_COST
    proposal_max_age_days: int = HARD_PROPOSAL_MAX_AGE_DAYS
    decision_not_before: time = time(19, 0)
    exec_start: time = time(9, 15)
    exec_end: time = time(10, 30)
    autoconfirm: bool = False

    def __post_init__(self) -> None:
        _lowered(self.max_entry_cost, HARD_MAX_ENTRY_COST, "max_entry_cost")
        _lowered(self.proposal_max_age_days, HARD_PROPOSAL_MAX_AGE_DAYS, "proposal_max_age_days")

    @property
    def fx_margin(self) -> float:
        return self.limits.fx_margin

    @classmethod
    def load(cls, environ: Mapping[str, str] | None = None, *, desk_environment: str | None = None,
             require_selection: bool = True) -> BotConfig:
        """Configuration for a run: frozen rule parameters, default limits, auto-confirm rule."""
        try:
            params = load_rule_params()
        except BotError:
            if require_selection:
                raise
            params = RuleParams()
        return cls(params=params, autoconfirm=autoconfirm_enabled(environ, desk_environment))


def decision_allowed(now: datetime, config: BotConfig | None = None) -> bool:
    """True from 19:00 Rome time (the bot never decides on a partial daily bar)."""
    limit = (config or BotConfig()).decision_not_before
    return now.astimezone(ROME).time() >= limit


def in_execution_window(now: datetime, config: BotConfig | None = None) -> bool:
    """True on a weekday between 09:15 and 10:30 Rome time."""
    cfg = config or BotConfig()
    local = now.astimezone(ROME)
    return local.weekday() < 5 and cfg.exec_start <= local.time() <= cfg.exec_end
