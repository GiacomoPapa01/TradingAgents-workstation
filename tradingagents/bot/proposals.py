"""Order proposals and the proposals file (docs/BOT_SPEC.md sections 9.2 and 10).

The evening run writes ``<bot dir>/proposte-YYYY-MM-DD.json``; the morning run reads it back.
Because the file can be edited by hand, ``validate`` re-checks every proposal against the
universe, the hard limits and the rule clamps: a hand-edited file can never widen anything.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from tradingagents import paths
from tradingagents.bot.config import BY_ID, BotConfig, BotError
from tradingagents.bot.state import atomic_write_text

KINDS = ("acquisto", "vendita")
_FILE_RE = re.compile(r"^proposte-(\d{4}-\d{2}-\d{2})\.json$")


class ProposalError(BotError):
    """A proposal that is malformed or outside the limits."""


def make_id(kind: str, signal_date: date, ticker: str, position_id: int | None = None) -> str:
    tag = "A" if kind == "acquisto" else "V"
    suffix = f"-{position_id}" if position_id else ""
    return f"{signal_date.isoformat()}-{tag}-{ticker}{suffix}"


@dataclass(frozen=True)
class Proposal:
    id: str
    kind: str
    ticker: str  # Yahoo series, e.g. "CSPX.L"
    instrument_id: int
    etoro_symbol: str
    signal_date: date
    signal_close: float
    size_eur: float
    sl_pct: float | None = None
    tp_pct: float | None = None
    position_id: int | None = None
    reason: str = ""

    def to_dict(self) -> dict:
        data = asdict(self)
        data["signal_date"] = self.signal_date.isoformat()
        return data

    @classmethod
    def from_dict(cls, data: Any) -> Proposal:
        if not isinstance(data, dict):
            raise ProposalError("Una proposta non è un oggetto JSON.")
        try:
            return cls(
                id=str(data["id"]), kind=str(data["kind"]), ticker=str(data["ticker"]),
                instrument_id=data["instrument_id"], etoro_symbol=str(data["etoro_symbol"]),
                signal_date=date.fromisoformat(str(data["signal_date"])),
                signal_close=data["signal_close"], size_eur=data["size_eur"],
                sl_pct=data.get("sl_pct"), tp_pct=data.get("tp_pct"),
                position_id=data.get("position_id"), reason=str(data.get("reason") or ""))
        except (KeyError, ValueError, TypeError) as exc:
            raise ProposalError(f"Proposta incompleta o illeggibile ({type(exc).__name__}).") from None


def _is_number(value: Any) -> bool:
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(float(value)))


def validate(proposal: Proposal, config: BotConfig, *, today: date) -> None:
    """Raise ``ProposalError`` unless the proposal is inside every limit. Nothing is repaired."""
    p, lim, rule = proposal, config.limits, config.params
    if p.kind not in KINDS:
        raise ProposalError(f"Tipo di proposta sconosciuto: {p.kind!r}.")
    if not isinstance(p.signal_date, date):
        raise ProposalError("La data del segnale non è una data.")
    if p.id != make_id(p.kind, p.signal_date, p.ticker, p.position_id if p.kind == "vendita" else None):
        raise ProposalError(f"L'identificativo {p.id!r} non corrisponde alla proposta.")
    instrument = BY_ID.get(p.instrument_id) if isinstance(p.instrument_id, int) else None
    if (instrument is None or isinstance(p.instrument_id, bool) or instrument.yahoo != p.ticker
            or instrument.etoro_symbol != p.etoro_symbol):
        raise ProposalError(f"{p.ticker} ({p.etoro_symbol}, {p.instrument_id}) non è nell'universo del bot.")
    age = (today - p.signal_date).days
    if age < 0:
        raise ProposalError("La data del segnale è nel futuro.")
    if age > config.proposal_max_age_days:
        raise ProposalError(f"La proposta è scaduta: segnale del {p.signal_date}, valida al massimo "
                            f"{config.proposal_max_age_days} giorni.")
    if not (_is_number(p.signal_close) and p.signal_close > 0):
        raise ProposalError("Il prezzo del segnale non è un numero positivo.")
    if p.kind == "acquisto":
        if p.position_id is not None:
            raise ProposalError("Un acquisto non può indicare una posizione.")
        if not _is_number(p.size_eur) or not lim.min_order_eur <= p.size_eur <= lim.max_position_eur:
            raise ProposalError(f"L'importo {p.size_eur!r} € è fuori dai limiti: tra {lim.min_order_eur:g} "
                                f"e {lim.max_position_eur:g} €.")
        if not _is_number(p.sl_pct) or not rule.sl_min <= p.sl_pct <= rule.sl_max:
            raise ProposalError(f"Lo stop loss {p.sl_pct!r} è fuori dai limiti {rule.sl_min:.1%}-{rule.sl_max:.1%}.")
        if not _is_number(p.tp_pct) or not rule.tp_min <= p.tp_pct <= rule.tp_max:
            raise ProposalError(f"Il take profit {p.tp_pct!r} è fuori dai limiti {rule.tp_min:.1%}-{rule.tp_max:.1%}.")
    else:
        if isinstance(p.position_id, bool) or not isinstance(p.position_id, int) or p.position_id <= 0:
            raise ProposalError("Una vendita deve indicare il numero della posizione del bot.")
        if not _is_number(p.size_eur) or p.size_eur < 0:
            raise ProposalError("L'importo indicativo di una vendita non è valido.")


# ---------------------------------------------------------------------------
# the file
# ---------------------------------------------------------------------------


def proposals_path(day: date) -> Path:
    return paths.bot_dir() / f"proposte-{day.isoformat()}.json"


def write_proposals(day: date, proposals: list[Proposal], *, now: datetime | None = None,
                    notes: list[str] | None = None) -> Path:
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    body = {"version": 1, "signal_date": day.isoformat(), "created_utc": stamp,
            "notes": list(notes or []), "proposals": [p.to_dict() for p in proposals]}
    target = proposals_path(day)
    atomic_write_text(target, json.dumps(body, ensure_ascii=False, indent=2))
    return target


def read_proposals(path: Path) -> tuple[list[Proposal], list[str]]:
    """Parse a proposals file: the readable proposals and one message per unreadable one."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProposalError(f"Non riesco a leggere {path} ({type(exc).__name__}).") from None
    items = data.get("proposals") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ProposalError(f"{path} non contiene l'elenco delle proposte.")
    parsed, errors = [], []
    for item in items:
        try:
            parsed.append(Proposal.from_dict(item))
        except ProposalError as exc:
            errors.append(str(exc))
    return parsed, errors


def proposal_files(today: date, *, lookback_days: int) -> list[tuple[date, Path]]:
    """Proposals files dated within ``lookback_days`` before ``today`` (or today), oldest first."""
    base = paths.bot_dir()
    found = []
    if base.is_dir():
        for file in base.iterdir():
            match = _FILE_RE.match(file.name)
            if not match:
                continue
            try:
                day = date.fromisoformat(match.group(1))
            except ValueError:
                continue
            if 0 <= (today - day).days <= lookback_days:
                found.append((day, file))
    return sorted(found)
