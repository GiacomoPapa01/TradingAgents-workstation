"""The investor's profile: what this tool manages, how much risk he accepts, his limits.

Stored as one JSON file under the advisor directory. Reads are tolerant (a
missing or damaged file gives the defaults, a bad field falls back to its
default), writes are atomic and validated.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import math
import os
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tradingagents import paths
from tradingagents.market.symbols import normalise_ticker
from tradingagents.quant.costs import TradingCosts
from tradingagents.quant.util import to_jsonable

__all__ = [
    "RISK_LEVELS",
    "SUPPORTED_CURRENCIES",
    "InvestorProfile",
    "ProfileStore",
]

SUPPORTED_CURRENCIES = ("EUR", "USD", "GBP", "CHF")

# Equity share ranges follow the usual bands of Italian suitability questionnaires; the
# drawdown tolerances are roughly what a mix in the middle of the band lost in 2008-2009.
RISK_LEVELS: dict[str, dict] = {
    "prudente": {
        "label": "Prudente",
        "description": ("Vuoi soprattutto non perdere molto. Accetti rendimenti più bassi in "
                        "cambio di oscillazioni contenute: la parte in azioni resta minoritaria "
                        "e il resto sta in obbligazioni di qualità o liquidità."),
        "equity_share": (0.20, 0.40),
        "max_drawdown_tolerance": 0.15,
    },
    "bilanciato": {
        "label": "Bilanciato",
        "description": ("Cerchi una crescita del capitale nel tempo e accetti che in un anno "
                        "brutto il portafoglio perda un quarto del suo valore, sapendo che può "
                        "servire qualche anno per recuperare."),
        "equity_share": (0.40, 0.70),
        "max_drawdown_tolerance": 0.25,
    },
    "dinamico": {
        "label": "Dinamico",
        "description": ("Punti alla crescita su un orizzonte lungo e sopporti cali forti, anche "
                        "del 40%, senza vendere. Adatto solo se i soldi investiti non ti servono "
                        "per molti anni."),
        "equity_share": (0.70, 1.00),
        "max_drawdown_tolerance": 0.40,
    },
}

_COST_FIELDS = tuple(f.name for f in dataclasses.fields(TradingCosts))


# --------------------------------------------------------------------------- file helpers


def write_text_atomic(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` through a temporary file and ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=path.suffix, dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                # Windows refuses to replace a file another reader holds open for a moment.
                if attempt == 5:
                    raise
                time.sleep(0.05 * (attempt + 1))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_json_atomic(path: Path, obj: Any) -> None:
    """Atomic JSON write; NaN and infinities never reach the file."""
    write_text_atomic(path, json.dumps(to_jsonable(obj, digits=None), ensure_ascii=False,
                                       indent=1, allow_nan=False))


def read_json(path: Path) -> Any:
    """The parsed file, or ``None`` when it is missing or not valid JSON."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def advisor_root(root: str | os.PathLike | None) -> Path:
    """The advisor directory: ``root`` when given, else ``paths.advisor_dir()``."""
    return Path(root) if root is not None else paths.advisor_dir()


# --------------------------------------------------------------------------- the profile


def _as_float(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"Il campo {name} deve essere un numero.")
    try:
        out = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Il campo {name} deve essere un numero.") from exc
    if not math.isfinite(out):
        raise ValueError(f"Il campo {name} deve essere un numero valido.")
    return out


def _as_int(value: Any, name: str) -> int:
    out = _as_float(value, name)
    if out != int(out):
        raise ValueError(f"Il campo {name} deve essere un numero intero.")
    return int(out)


@dataclass
class InvestorProfile:
    """Who the advice is for: capital, horizon, risk level and personal limits."""

    name: str = ""
    base_currency: str = "EUR"
    capital: float = 1400.0                 # what this tool manages, in the base currency
    monthly_contribution: float = 0.0
    horizon_years: int = 10
    risk_level: str = "prudente"            # "prudente" | "bilanciato" | "dinamico"
    max_drawdown_tolerance: float = 0.15    # the fall from a peak the investor can sit through
    max_position_weight: float = 0.10       # one company
    max_fund_weight: float = 0.60           # one diversified fund
    min_positions: int = 6
    benchmark: str = "SWDA.MI"
    risk_free: float = 0.02
    tax_rate: float = 0.26                  # Italian capital-gains rate; an estimate, not tax advice
    costs: dict = field(default_factory=dict)   # overrides of TradingCosts fields
    notes: str = ""

    def validate(self) -> None:
        """Raise ``ValueError`` (Italian, every problem listed) when a field is out of range."""
        errors: list[str] = []

        def number(name: str, lo: float, hi: float, *, lo_open: bool = False) -> None:
            try:
                value = _as_float(getattr(self, name), name)
            except ValueError as exc:
                errors.append(str(exc))
                return
            too_low = value <= lo if lo_open else value < lo
            if too_low or value > hi:
                left = "(" if lo_open else "["
                errors.append(f"Il campo {name} vale {value:g}: deve stare in {left}{lo:g}; "
                              f"{hi:g}].")

        if not isinstance(self.name, str):
            errors.append("Il nome deve essere un testo.")
        if not isinstance(self.base_currency, str) or \
                self.base_currency.strip().upper() not in SUPPORTED_CURRENCIES:
            errors.append(f"Valuta di riferimento {self.base_currency!r} non supportata: usa una "
                          f"tra {', '.join(SUPPORTED_CURRENCIES)}.")
        number("capital", 0.0, 1e12)
        number("monthly_contribution", 0.0, 1e9)
        try:
            years = _as_int(self.horizon_years, "horizon_years")
            if not 1 <= years <= 50:
                errors.append(f"L'orizzonte è di {years} anni: deve stare tra 1 e 50.")
        except ValueError as exc:
            errors.append(str(exc))
        if self.risk_level not in RISK_LEVELS:
            errors.append(f"Livello di rischio {self.risk_level!r} sconosciuto: usa "
                          f"{', '.join(RISK_LEVELS)}.")
        number("max_drawdown_tolerance", 0.0, 0.9, lo_open=True)
        number("max_position_weight", 0.0, 1.0, lo_open=True)
        number("max_fund_weight", 0.0, 1.0, lo_open=True)
        try:
            n = _as_int(self.min_positions, "min_positions")
            if not 1 <= n <= 100:
                errors.append(f"Il numero minimo di posizioni è {n}: deve stare tra 1 e 100.")
        except ValueError as exc:
            errors.append(str(exc))
        try:
            normalise_ticker(self.benchmark)
        except ValueError as exc:
            errors.append(f"Benchmark: {exc}")
        number("risk_free", -0.05, 0.20)
        number("tax_rate", 0.0, 0.6)
        if not isinstance(self.costs, Mapping):
            errors.append("I costi devono essere un elenco di voci con il loro valore.")
        else:
            for key, value in self.costs.items():
                if key not in _COST_FIELDS:
                    errors.append(f"Voce di costo sconosciuta: {key!r} (ammesse: "
                                  f"{', '.join(_COST_FIELDS)}).")
                    continue
                try:
                    v = _as_float(value, key)
                    if v < 0:
                        errors.append(f"Il costo {key} non può essere negativo.")
                except ValueError as exc:
                    errors.append(str(exc))
        if not isinstance(self.notes, str):
            errors.append("Le note devono essere un testo.")
        if errors:
            raise ValueError("Profilo non valido: " + " ".join(errors))

    def trading_costs(self) -> TradingCosts:
        """The broker cost schedule with this profile's overrides applied."""
        overrides = {k: float(v) for k, v in (self.costs or {}).items() if k in _COST_FIELDS}
        return dataclasses.replace(TradingCosts(), **overrides)

    @property
    def risk(self) -> dict:
        """The entry of ``RISK_LEVELS`` for this profile (prudente when unknown)."""
        return RISK_LEVELS.get(self.risk_level, RISK_LEVELS["prudente"])

    def to_dict(self) -> dict:
        """JSON-safe dictionary of every field plus the risk level's label and ranges."""
        out = dataclasses.asdict(self)
        level = self.risk
        out["risk_label"] = level["label"]
        out["risk_description"] = level["description"]
        out["equity_share_range"] = list(level["equity_share"])
        out["suggested_max_drawdown_tolerance"] = level["max_drawdown_tolerance"]
        return to_jsonable(out)

    @classmethod
    def from_dict(cls, data: Mapping) -> InvestorProfile:
        """A profile from a mapping; unknown keys are ignored, values are coerced to their type.

        A value that cannot be read as the right type raises ``ValueError``
        (Italian); ranges are checked by :meth:`validate`.
        """
        if not isinstance(data, Mapping):
            raise ValueError("Il profilo deve essere un dizionario di campi.")
        kwargs: dict[str, Any] = {}
        for f in dataclasses.fields(cls):
            if f.name not in data:
                continue
            value = data[f.name]
            if f.name in ("name", "notes"):
                kwargs[f.name] = "" if value is None else str(value)
            elif f.name in ("base_currency", "risk_level", "benchmark"):
                text = "" if value is None else str(value).strip()
                kwargs[f.name] = text.lower() if f.name == "risk_level" else text.upper()
            elif f.name in ("horizon_years", "min_positions"):
                kwargs[f.name] = _as_int(value, f.name)
            elif f.name == "costs":
                if value is None:
                    kwargs[f.name] = {}
                elif not isinstance(value, Mapping):
                    raise ValueError("I costi devono essere un elenco di voci con il loro valore.")
                else:
                    kwargs[f.name] = {str(k): _as_float(v, str(k)) for k, v in value.items()}
            else:
                kwargs[f.name] = _as_float(value, f.name)
        return cls(**kwargs)


# --------------------------------------------------------------------------- the store


def _tolerant_profile(data: Any) -> InvestorProfile:
    """Every readable and valid field of ``data``; the defaults for the rest."""
    if not isinstance(data, Mapping):
        return InvestorProfile()
    good: dict[str, Any] = {}
    for f in dataclasses.fields(InvestorProfile):
        if f.name not in data:
            continue
        try:
            candidate = InvestorProfile.from_dict({**good, f.name: data[f.name]})
            candidate.validate()
        except (ValueError, TypeError):
            continue
        good[f.name] = data[f.name]
    try:
        return InvestorProfile.from_dict(good)
    except (ValueError, TypeError):
        return InvestorProfile()


class ProfileStore:
    """``<advisor dir>/profile.json``: the investor profile, written atomically."""

    FILENAME = "profile.json"

    def __init__(self, root: str | os.PathLike | None = None):
        self.root = advisor_root(root)
        self.path = self.root / self.FILENAME

    def load(self) -> InvestorProfile:
        """The saved profile; defaults when the file is missing, damaged or partly invalid."""
        return _tolerant_profile(read_json(self.path))

    def save(self, profile: InvestorProfile) -> InvestorProfile:
        """Validate and store ``profile``; returns it with the benchmark normalised."""
        profile.validate()
        clean = dataclasses.replace(
            profile,
            base_currency=profile.base_currency.strip().upper(),
            benchmark=normalise_ticker(profile.benchmark),
            horizon_years=int(profile.horizon_years),
            min_positions=int(profile.min_positions),
            costs={k: float(v) for k, v in profile.costs.items()},
        )
        write_json_atomic(self.path, dataclasses.asdict(clean))
        return clean
