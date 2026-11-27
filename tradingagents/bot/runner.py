"""The four commands of the demo bot (docs/BOT_SPEC.md sections 3, 8, 9 and 10).

``decidi``   evening, after 19:00 Rome time: fresh data -> rule -> risk -> proposals file. Sends nothing.
``esegui``   morning, 09:15-10:30 Rome time: proposals -> previews -> CONFERMO -> demo account.
``stato``    what the bot holds, its exposure and its breaker.
``riattiva`` releases the circuit breaker after the word RIATTIVA.

This module never touches the broker and never holds an order desk: everything that reaches eToro
goes through ``DemoExecutor`` (which builds the desk itself). The commands that write the state
(``decidi``, ``esegui``, ``riattiva``) hold the run lock for their whole run.
"""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pandas as pd

from tradingagents.bot.config import (
    BY_ID,
    BY_YAHOO,
    CONFIRM_WORD,
    ROME,
    BotConfig,
    BotError,
    fx_cross,
    in_execution_window,
)
from tradingagents.bot.executor import (
    DemoExecutor,
    ExecContext,
    Previewed,
    SendResult,
)
from tradingagents.bot.journal import Journal
from tradingagents.bot.lock import RunLock
from tradingagents.bot.market_data import (
    FetchFn,
    check_decision_time,
    check_eurusd,
    load_fx,
    load_market,
    normalize_frame,
    yahoo_fetch,
)
from tradingagents.bot.proposals import (
    Proposal,
    make_id,
    proposal_files,
    read_proposals,
    validate,
    write_proposals,
)
from tradingagents.bot.state import (
    BotState,
    StateStore,
    equity_eur,
    is_anomaly,
    latch_anomaly,
    live_exposure_eur,
    load_breaker,
)
from tradingagents.quant.bb_rule import BollingerRule
from tradingagents.quant.bot_risk import (
    HARD_MAX_POSITION_EUR,
    RESET_WORD,
    CircuitBreaker,
    RiskSelector,
)
from tradingagents.quant.trade_sim import BookView, Limits, OpenPosition

DeskFactory = Callable[[Mapping[str, str] | None], object]
Out = Callable[[str], None]

SERVER_EXIT_REASON = "chiusa da eToro (stop/target)"
SERVER_EXIT_ESTIMATED = "chiusa da eToro (stimato)"
DISCARD_WORD = "SCARTO"
# A skipped proposal is consumed (never previewed again) unless the cause may go away.
_NOT_FINAL = frozenset({"interruttore", "cambio", "broker", "mercato chiuso", "prezzo", "ordine in attesa"})
_LOOKBACK_FILES = 30
_FAILED_OUTCOMES = frozenset({"rejected", "canceled", "expired"})
_MATCH_SLACK = timedelta(seconds=120)
_MATCH_WINDOW = timedelta(minutes=10)
_MATCH_AMOUNT = 0.05


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _today(now: datetime) -> date:
    return now.astimezone(ROME).date()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _fx_to_eur(currency: str, eurusd: float | None) -> float | None:
    if currency == "EUR":
        return 1.0
    return 1.0 / eurusd if eurusd and eurusd > 0 else None


def _flt(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None:
        return default
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if out == out and abs(out) != float("inf") else default


def _utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        when = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when.astimezone(timezone.utc)


def _jw(journal: Journal, phase: str, event: str, **fields: Any) -> None:
    """A journal write that must never stop the state from being saved (after an order left)."""
    with contextlib.suppress(Exception):
        journal.write(phase, event, **fields)


def _latch(state: BotState, breaker: CircuitBreaker, journal: Journal, phase: str, reason: str,
           out: Out | None = None) -> CircuitBreaker:
    breaker = latch_anomaly(breaker, reason)
    _jw(journal, phase, "interruttore", motivo=breaker.reason, anomalia=True)
    if out is not None:
        out(f"  INTERRUTTORE ATTIVATO per anomalia: {reason}")
    return breaker


def _latch_start_problems(state: BotState, breaker: CircuitBreaker, journal: Journal, phase: str,
                          out: Out) -> CircuitBreaker:
    """A state file with invalid data, or orders that left without an outcome, latch an anomaly at once."""
    problems = [f"file di stato: {issue}" for issue in state.issues]
    if state.inflight or state.pending:
        names = ", ".join(str(e.get("proposal_id") or e.get("order_id") or "?")
                          for e in [*state.inflight, *state.pending])
        problems.append(f"ordini senza esito registrato ({names}): contano nell'esposizione finché non sono "
                        "risolti")
    for problem in problems:
        breaker = _latch(state, breaker, journal, phase, problem, out)
    return breaker


def _persist_breaker(state: BotState, breaker: CircuitBreaker) -> None:
    state.breaker = breaker.state()


# ---------------------------------------------------------------------------
# reconciliation
# ---------------------------------------------------------------------------


@dataclass
class Reconciliation:
    live_by_id: dict[int, dict] = field(default_factory=dict)
    closed: list[dict] = field(default_factory=list)
    anomalies: list[str] = field(default_factory=list)
    foreign: int = 0
    readable: bool = True


def _server_exit(pos: Mapping, frames: Mapping[str, pd.DataFrame] | None) -> tuple[float, str] | None:
    """(price, which level) at which the eToro server closed a position, or ``None`` when the bars do
    not prove that a level was touched (or there are no bars).

    With the bars since the entry: stop if the low touched it, else target if the high touched it
    (stop wins, as in the backtest).
    """
    stop, target = _flt(pos.get("sl_rate")), _flt(pos.get("tp_rate"))
    df = frames.get(pos.get("ticker")) if frames else None
    if df is None or not len(df):
        return None
    try:
        since = df[df.index >= pd.Timestamp(pos["entry_date"])]
    except (KeyError, ValueError, TypeError):
        return None
    if not len(since):
        return None
    if stop > 0 and bool((since["Low"] <= stop).any()):
        return stop, "stop"
    if target > 0 and bool((since["High"] >= target).any()):
        return target, "target"
    return None


def _record_exit(state: BotState, pos: dict, *, price: float | None, reason: str, pnl_eur: float | None,
                 estimated: bool, journal: Journal, phase: str, day: date, **extra) -> dict:
    """Remove ``pos`` from the state, book its result and tell the journal."""
    state.remove(pos["position_id"])
    if pnl_eur is not None:
        state.realized_pnl_eur += pnl_eur
    closed = {"position_id": pos["position_id"], "ticker": pos.get("ticker"), "date": day.isoformat(),
              "pnl_eur": pnl_eur}
    state.closed_unreported.append(closed)
    _jw(journal, phase, "uscita", id=pos.get("position_id"), ticker=pos.get("ticker"), motivo=reason,
        prezzo=price, risultato_eur=pnl_eur, stimato=estimated, **extra)
    return closed


def _new_position(entry: Mapping, row: Mapping, share: float, day: date) -> dict:
    """A state position from an order record (``entry``) and the row of eToro that came out of it."""
    rate = row.get("open_rate") if row.get("open_rate") is not None else row.get("avg_price")
    sent = _utc(entry.get("sent_utc"))
    entered = entry.get("entry_date") or (sent.astimezone(ROME).date() if sent else day).isoformat()
    return {
        "position_id": row["position_id"], "order_id": entry.get("order_id"), "ticker": entry.get("ticker"),
        "instrument_id": entry.get("instrument_id"), "etoro_symbol": entry.get("etoro_symbol"),
        "proposal_id": entry.get("proposal_id"), "entry_date": entered,
        "signal_date": entry.get("signal_date"),
        "open_rate": _flt(rate if rate is not None else entry.get("ask")),
        "units": row.get("units"), "cost_eur": _flt(entry.get("size_eur"), HARD_MAX_POSITION_EUR) * share,
        "sl_rate": _flt(entry.get("sl_rate")), "tp_rate": _flt(entry.get("tp_rate")),
        "sl_pct": entry.get("sl_pct"), "tp_pct": entry.get("tp_pct"), "bars_held": 1}


def _invested_usd(row: Mapping) -> float | None:
    value = row.get("invested_usd") if row.get("invested_usd") is not None else row.get("invested")
    out = _flt(value, -1.0)
    return out if out > 0 else None


def _adopt(state: BotState, entry: Mapping, rows: list[Mapping], day: date, *, partial: bool = False) -> list[int]:
    """Turn the eToro rows of an order into bot positions; the order's size is split by invested amount.

    ``partial``: the order filled only in part (status 5, final): the cost is the fraction of the order
    that was really invested (invested dollars over the order's dollars), never the whole size.
    """
    amounts = [_invested_usd(r) or 0.0 for r in rows]
    total = sum(amounts)
    target = _flt(entry.get("amount_usd"))
    fraction = min(1.0, total / target) if partial and target > 0 and total > 0 else 1.0
    ids = []
    for row, amount in zip(rows, amounts, strict=True):
        share = amount / total if total > 0 else 1.0 / len(rows)
        state.positions.append(_new_position(entry, row, share * fraction, day))
        ids.append(row["position_id"])
    return ids


def _row_matches(row: Mapping, entry: Mapping, known: set[int], *, partial: bool = False) -> bool:
    """Could this live position be the one an order record left behind? (all the rules must hold)

    Same instrument, a long position, not one the bot already has, not one that existed before the order
    was previewed, opened between 2 minutes before the send and 10 minutes after it, and invested for
    the order's amount within 5% (a partial fill: not more than the order). Anything unknown refuses.
    """
    pid = row.get("position_id")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid in known:
        return False
    if row.get("instrument_id") != entry.get("instrument_id") or row.get("is_buy") is False:
        return False
    if pid in {i for i in entry.get("existing_position_ids") or [] if isinstance(i, int)}:
        return False
    opened, sent = _utc(row.get("opened")), _utc(entry.get("sent_utc"))
    if opened is None or sent is None or not sent - _MATCH_SLACK <= opened <= sent + _MATCH_WINDOW:
        return False
    invested, target = _invested_usd(row), _flt(entry.get("amount_usd"))
    if invested is None or target <= 0:
        return False
    return invested <= target * (1 + _MATCH_AMOUNT) if partial else abs(invested / target - 1.0) <= _MATCH_AMOUNT


def _resolve_unsettled(executor: DemoExecutor, state: BotState, rows: list[Mapping], journal: Journal, *,
                       phase: str, day: date, result: Reconciliation, out: Out) -> None:
    """Try to settle, read only, the orders that left without a recorded outcome (BOT_SPEC 9.6).

    Pending orders: ask the desk for the order's status; filled or partially filled (both final) ->
    bot positions, rejected, canceled or expired -> removed, anything else stays. With an unreadable
    status the live positions are searched for one opened by that order number. In-flight orders have no
    number: a live position that satisfies ``_row_matches`` resolves a buy only when it is the only one.
    Whatever stays unresolved keeps counting in the exposure and keeps the anomaly.
    """
    known = {p["position_id"] for p in state.positions}
    for entry in list(state.pending):
        status = None
        if entry.get("order_id") or entry.get("request_id"):
            try:
                status = (executor.order_status(order_id=entry["order_id"]) if entry.get("order_id")
                          else executor.order_status(reference_id=entry["request_id"]))
            except BotError:
                status = None
        outcome = status.get("outcome") if isinstance(status, Mapping) else None
        found = [dict(r) for r in (status.get("positions") or []) if isinstance(r, Mapping)
                 and isinstance(r.get("position_id"), int)] if isinstance(status, Mapping) else []
        partial = outcome == "partially_filled" or entry.get("outcome") == "partially_filled"
        if outcome in ("filled", "partially_filled") and found:
            adopt = [r for r in found if r["position_id"] not in known]
        elif outcome in _FAILED_OUTCOMES:
            state.pending.remove(entry)
            _jw(journal, phase, "riconciliazione", ordine=entry.get("order_id"), esito=outcome,
                nota="ordine in attesa chiuso senza posizione: tolto dal registro")
            out(f"  Ordine {entry.get('order_id') or entry.get('request_id')} su {entry.get('ticker')}: "
                f"{outcome}, nessuna posizione. Tolto dalle attese.")
            continue
        elif outcome in (None, "unknown", "filled", "partially_filled") and entry.get("order_id"):
            adopt = [r for r in rows if r.get("order_id") == entry["order_id"]
                     and _row_matches(r, entry, known, partial=partial)]
        else:
            adopt = []
        if adopt:
            ids = _adopt(state, entry, adopt, day, partial=partial)
            known.update(ids)
            state.pending.remove(entry)
            _jw(journal, phase, "riconciliazione", ordine=entry.get("order_id"), esito=outcome or "filled",
                posizioni_adottate=ids, nota="ordine in attesa risolto: posizione del bot")
            out(f"  Ordine {entry.get('order_id')} su {entry.get('ticker')} risolto: posizione {ids} del bot.")
        else:
            result.anomalies.append(f"l'ordine {entry.get('order_id') or entry.get('request_id') or '?'} su "
                                    f"{entry.get('ticker')} non è ancora risolto ({outcome or 'stato illeggibile'}): "
                                    "continua a contare nell'esposizione")
    for entry in list(state.inflight):
        if entry.get("kind") == "vendita":
            if entry.get("position_id") in {r.get("position_id") for r in rows}:
                state.inflight.remove(entry)
                _jw(journal, phase, "riconciliazione", id=entry.get("proposal_id"),
                    nota="chiusura in volo: la posizione è ancora aperta, la chiusura non risulta partita")
                out(f"  Chiusura della posizione {entry.get('position_id')}: la posizione è ancora aperta.")
            else:
                result.anomalies.append(f"la chiusura della posizione {entry.get('position_id')} era in corso "
                                        "e la posizione non risulta più su eToro: verifica a mano")
            continue
        fresh = [r for r in rows if _row_matches(r, entry, known)]
        if len(fresh) == 1:
            ids = _adopt(state, entry, fresh, day)
            known.update(ids)
            state.inflight.remove(entry)
            _jw(journal, phase, "riconciliazione", id=entry.get("proposal_id"), posizioni_adottate=ids,
                nota="ordine in volo risolto con l'unica posizione compatibile (strumento, orario, importo)")
            out(f"  Ordine in volo {entry.get('proposal_id')}: trovata la posizione {ids} su eToro, la seguo.")
        else:
            why = ("nessuna posizione compatibile per strumento, orario e importo" if not fresh
                   else f"{len(fresh)} posizioni compatibili, non so quale")
            result.anomalies.append(f"l'ordine {entry.get('proposal_id') or '?'} su {entry.get('ticker')} era in "
                                    f"volo senza esito ({why} su eToro): continua a contare nell'esposizione")


def reconcile(executor: DemoExecutor, state: BotState, journal: Journal, *, phase: str, day: date,
              eurusd: float | None, frames: Mapping[str, pd.DataFrame] | None = None,
              out: Out = print) -> Reconciliation:
    """Compare the state with the demo account (BOT_SPEC 9.6). Only the bot's own positions count.

    A bot position that is missing from the account is booked as closed by the server ("estimated")
    only when exactly one is missing, the list of positions is readable and not empty, and the market
    bars since the entry show that the stop or the target was touched. In every other case it stays in
    the state (still counted in the exposure) and an anomaly is reported: absence alone proves nothing.
    """
    live = executor.positions()
    raw_rows = live.get("positions")
    readable = isinstance(raw_rows, list) and live.get("positions_readable", True) is not False
    rows = [r for r in raw_rows if isinstance(r, Mapping)] if isinstance(raw_rows, list) else []
    result = Reconciliation(live_by_id={r["position_id"]: dict(r) for r in rows if r.get("position_id")},
                            readable=readable)
    rate = eurusd or state.last_eurusd
    _resolve_unsettled(executor, state, rows, journal, phase=phase, day=day, result=result, out=out)
    missing = []
    for pos in list(state.positions):
        row = result.live_by_id.get(pos["position_id"])
        if row is None:
            missing.append(pos)
        elif row.get("instrument_id") != pos.get("instrument_id"):
            result.anomalies.append(f"registro e eToro non concordano sullo strumento della posizione "
                                    f"{pos['position_id']} ({pos.get('ticker')})")
    blanket = None
    if missing and (not readable or not result.live_by_id):
        blanket = "l'elenco delle posizioni di eToro è vuoto o illeggibile"
    elif len(missing) > 1:
        blanket = f"{len(missing)} posizioni del bot mancano insieme"
    for pos in missing:
        found = None if blanket else _server_exit(pos, frames)
        if found is None:
            if blanket:
                why = blanket
            elif not frames or pos.get("ticker") not in frames:
                why = "senza barre di mercato non posso dire se stop o target sono stati toccati"
            else:
                why = "le barre dall'ingresso non hanno toccato né lo stop né il target"
            result.anomalies.append(f"la posizione {pos['position_id']} su {pos.get('ticker')} non risulta più su "
                                    f"eToro ma {why}: non la registro come chiusa e la conto ancora "
                                    "nell'esposizione")
            continue
        price, level = found
        fx = _fx_to_eur(BY_ID[pos["instrument_id"]].currency, rate) if pos.get("instrument_id") in BY_ID else None
        units, open_rate = pos.get("units"), pos.get("open_rate")
        pnl = (float(units) * (price - float(open_rate)) * fx
               if fx is not None and units is not None and open_rate is not None else None)
        result.closed.append(_record_exit(
            state, pos, price=price, reason=SERVER_EXIT_ESTIMATED, pnl_eur=pnl, estimated=True,
            journal=journal, phase=phase, day=day, prezzo_stimato_da=level))
        out(f"  Posizione {pos['position_id']} su {pos.get('ticker')}: chiusa da eToro "
            f"(stop o target), uscita stimata al livello di {level} {price:g}.")
    mine = {p["position_id"] for p in state.positions}
    foreign = [r for r in rows if r.get("position_id") not in mine]
    result.foreign = len(foreign)
    in_universe = [{"position_id": r.get("position_id"), "symbol": r.get("symbol")}
                   for r in foreign if r.get("instrument_id") in BY_ID]
    _jw(journal, "riconciliazione", "riconciliazione", posizioni_etoro=len(rows), posizioni_bot=len(mine),
        chiuse_da_etoro=[c["position_id"] for c in result.closed], estranee=result.foreign,
        estranee_nell_universo=in_universe, anomalie=result.anomalies)
    if in_universe:
        out(f"  Avviso: {len(in_universe)} posizioni su strumenti dell'universo non sono del bot "
            "(non nel suo registro): le ignoro.")
    return result


# ---------------------------------------------------------------------------
# decidi (evening)
# ---------------------------------------------------------------------------


def decidi(*, now: datetime | None = None, fetch: FetchFn | None = None,
           desk_factory: DeskFactory | None = None, environ: Mapping[str, str] | None = None,
           config: BotConfig | None = None, journal: Journal | None = None, store: StateStore | None = None,
           out: Out = print) -> int:
    """Evening decision: writes the proposals file and the journal. Sends nothing, ever."""
    now = now or datetime.now(ROME)
    env = os.environ if environ is None else environ
    journal = journal or Journal()
    check_decision_time(now)
    config = config or BotConfig.load(env, require_selection=True)
    with RunLock(command="decidi"):
        return _decidi(now=now, fetch=fetch, desk_factory=desk_factory, env=env, config=config,
                       journal=journal, store=store or StateStore(), out=out)


def _decidi(*, now: datetime, fetch: FetchFn | None, desk_factory: DeskFactory | None,
            env: Mapping[str, str], config: BotConfig, journal: Journal, store: StateStore, out: Out) -> int:
    lim = config.limits
    day = _today(now)
    ts = pd.Timestamp(day)
    state = store.load()
    breaker = load_breaker(state, lim)
    out(f"Decisione serale del {day} (nessun ordine verrà inviato).")
    breaker = _latch_start_problems(state, breaker, journal, "sera", out)

    market = load_market(now, fetch, config=config)
    eurusd = check_eurusd(market.eurusd_last, previous=state.last_eurusd, previous_day=state.last_eurusd_date,
                          today=day)
    if market.missing:
        out(f"  Dati mancanti per: {', '.join(market.missing)} (nessun candidato su questi).")

    # reconcile with the demo account when one is configured (read only)
    live_by_id: dict[int, dict] = {}
    anomalies: list[str] = []
    yahoo_rate = eurusd
    executor = None
    try:
        executor = DemoExecutor.from_env(env, journal, config=config, phase="riconciliazione",
                                         desk_factory=desk_factory)
        if executor is None:
            out("  Nessun conto eToro collegato: salto la riconciliazione.")
    except BotError as exc:
        _jw(journal, "riconciliazione", "errore", messaggio=str(exc))
        out(f"  Avviso: riconciliazione con il conto demo non fatta ({exc})")
    if executor is not None:
        etoro_fx = executor.etoro_eurusd()
        if etoro_fx is not None:  # eToro's own rate: a disagreement means one of the two is wrong
            eurusd, problem = fx_cross(yahoo_rate, etoro_fx)
            if problem is not None or eurusd is None:
                raise BotError(f"Cambio EUR/USD scartato: {problem}.")
        try:
            rec = reconcile(executor, state, journal, phase="riconciliazione", day=day, eurusd=eurusd,
                            frames=market.frames, out=out)
            live_by_id, anomalies = rec.live_by_id, rec.anomalies
        except BotError as exc:
            _jw(journal, "riconciliazione", "errore", messaggio=str(exc))
            out(f"  Avviso: riconciliazione con il conto demo non fatta ({exc})")
    for reason in anomalies:
        breaker = _latch(state, breaker, journal, "sera", reason)

    rule = BollingerRule(config.params)
    prepared = {sym: rule.prepare(df) for sym, df in market.frames.items()}
    today_missing = sorted(sym for sym, df in prepared.items() if df.index[-1] != ts)
    if today_missing:
        journal.write("sera", "scartato", tickers=today_missing, motivo="nessuna barra di oggi")
        out(f"  Nessuna barra di oggi per {len(today_missing)} strumenti (festivi o dati non ancora pubblicati).")

    proposals: list[Proposal] = []

    # exits of the bot's positions
    open_positions: list[OpenPosition] = []
    sell_tickers: set[str] = set()
    for pos in state.positions:
        df = prepared.get(pos["ticker"])
        entry = pd.Timestamp(pos["entry_date"])
        if df is None or ts not in df.index:
            journal.write("sera", "scartato", ticker=pos["ticker"], motivo="nessuna barra di oggi: uscita non valutata")
            bars = int(pos.get("bars_held") or 0)
        else:
            bars = int(((df.index >= entry) & (df.index <= ts)).sum())
            pos["bars_held"] = bars
        open_pos = OpenPosition(
            ticker=pos["ticker"], signal_date=pd.Timestamp(pos["signal_date"]), entry_date=entry,
            fill=_flt(pos.get("open_rate")), units=_flt(pos.get("units")), cost_eur=_flt(pos.get("cost_eur")),
            fee_in_eur=0.0, slippage_in_eur=0.0, sl_price=_flt(pos.get("sl_rate")), tp_price=_flt(pos.get("tp_rate")),
            sl_pct=_flt(pos.get("sl_pct")), tp_pct=_flt(pos.get("tp_pct")), bars_held=bars)
        open_positions.append(open_pos)
        if df is None or ts not in df.index:
            continue
        why = rule.exit_reason(df.loc[ts], open_pos)
        if why:
            sell_tickers.add(pos["ticker"])
            inst = BY_YAHOO[pos["ticker"]]
            proposals.append(Proposal(
                id=make_id("vendita", day, pos["ticker"], pos["position_id"]), kind="vendita",
                ticker=pos["ticker"], instrument_id=inst.instrument_id, etoro_symbol=inst.etoro_symbol,
                signal_date=day, signal_close=float(df.loc[ts, "Close"]), size_eur=_flt(pos.get("cost_eur")),
                position_id=pos["position_id"], reason=why))
    if is_anomaly(breaker):
        if proposals:
            journal.write("sera", "scartato", motivo="interruttore per anomalia: nessuna vendita proposta",
                          tickers=sorted(sell_tickers))
        proposals, sell_tickers = [], set()
    for prop in proposals:
        journal.write("sera", "proposta", id=prop.id, tipo=prop.kind, ticker=prop.ticker,
                      position_id=prop.position_id, motivo=prop.reason, chiusura=prop.signal_close)

    # candidates for instruments the bot does not hold (nor has an order in flight on)
    reserved = state.reserved_buys()
    reserved_eur = state.reserved_eur()
    held = {p["ticker"] for p in state.positions} | {str(e.get("ticker")) for e in reserved}
    candidates = []
    for cand in rule.candidates(prepared, ts):
        if cand.ticker in held:
            journal.write("sera", "scartato", ticker=cand.ticker, motivo="già in posizione")
            continue
        journal.write("sera", "candidato", ticker=cand.ticker, data=cand.date, chiusura=cand.close,
                      lower=cand.lower, mid=cand.mid, sigma=cand.sigma, atr=cand.atr, profondita=cand.depth,
                      sl_pct=cand.sl_pct, tp_pct=cand.tp_pct)
        candidates.append(cand)

    exposure = live_exposure_eur(state.positions, live_by_id, eurusd, config.fx_margin) + reserved_eur
    capital = equity_eur(state, live_by_id, eurusd, lim.budget_eur)
    reason = breaker.update(ts, capital, state.closed_unreported, exposure)
    state.closed_unreported = []
    if reason:
        journal.write("sera", "interruttore", motivo=reason, capitale_eur=capital, esposizione_eur=exposure,
                      anomalia=is_anomaly(breaker))
        out(f"  INTERRUTTORE ATTIVO: {reason}")

    buys: list[Proposal] = []
    if breaker.halted:
        for cand in candidates:
            journal.write("sera", "scartato", ticker=cand.ticker, motivo="interruttore", dettaglio=breaker.reason)
    elif candidates:
        book = BookView(
            date=ts, cash=max(capital - sum(_flt(p.get("cost_eur")) for p in state.positions) - reserved_eur, 0.0),
            equity=capital, exposure_eur=exposure, positions=tuple(open_positions),
            pending_exit=frozenset(sell_tickers), pending_entry=frozenset(str(e.get("ticker")) for e in reserved),
            pending_entry_eur=reserved_eur, frames={sym: df.loc[:ts] for sym, df in prepared.items()},
            fx={"EUR": 1.0, "USD": 1.0 / eurusd},
            limits=Limits(budget_eur=lim.budget_eur, max_positions=lim.max_positions,
                          max_position_eur=lim.max_position_eur, min_order_eur=lim.min_order_eur))
        orders, rejections = RiskSelector(lim).select(candidates, book, ts)
        for rej in rejections:
            journal.write("sera", "scartato", ticker=rej.ticker, motivo=rej.reason)
        by_ticker = {c.ticker: c for c in candidates}
        for order in orders:
            cand, inst = by_ticker[order.ticker], BY_YAHOO[order.ticker]
            prop = Proposal(
                id=make_id("acquisto", day, order.ticker), kind="acquisto", ticker=order.ticker,
                instrument_id=inst.instrument_id, etoro_symbol=inst.etoro_symbol, signal_date=day,
                signal_close=order.signal_close, size_eur=order.size_eur, sl_pct=order.sl_pct,
                tp_pct=order.tp_pct,
                reason=(f"Bollinger: chiusura {cand.close:.2f} sotto la banda inferiore {cand.lower:.2f} "
                        f"({cand.depth:.2f} sigma), sopra la media a 200 giorni"))
            validate(prop, config, today=day)
            buys.append(prop)
            journal.write("sera", "proposta", id=prop.id, tipo=prop.kind, ticker=prop.ticker,
                          importo_eur=prop.size_eur, cambio_usato=eurusd,
                          esposizione_prima_eur=exposure, esposizione_dopo_eur=exposure + prop.size_eur,
                          sl_pct=prop.sl_pct, tp_pct=prop.tp_pct)
            exposure += prop.size_eur
    proposals.extend(buys)

    notes = [f"cambio EUR/USD {eurusd:.4f}", f"capitale {capital:.2f} EUR"]
    path = write_proposals(day, proposals, now=now, notes=notes)
    state.last_decision_date = day.isoformat()
    state.last_eurusd = yahoo_rate
    state.last_eurusd_date = day.isoformat()
    _persist_breaker(state, breaker)
    store.save(state, today=day)
    sells_n = sum(1 for p in proposals if p.kind == "vendita")
    out(f"  Candidati: {len(candidates)}. Proposte: {len(buys)} acquisti e {sells_n} vendite -> {path}")
    for prop in proposals:
        what = (f"vendere {prop.ticker} (posizione {prop.position_id}, {prop.reason})" if prop.kind == "vendita"
                else f"comprare {prop.ticker} per {prop.size_eur:.0f} EUR (stop {prop.sl_pct:.2%}, "
                     f"target {prop.tp_pct:.2%})")
        out(f"    - {what}")
    if not proposals:
        out("    Nessuna proposta per domani.")
    out("  Domani mattina (09:15-10:30): python -m tradingagents.bot esegui")
    return 0


# ---------------------------------------------------------------------------
# esegui (morning)
# ---------------------------------------------------------------------------


def _mark(state: BotState, proposal_id: str, day: date, outcome: str, proposal: Proposal | None = None, *,
          sent: bool = False) -> None:
    state.processed[proposal_id] = {"date": day.isoformat(), "outcome": outcome,
                                    "ticker": proposal.ticker if proposal else None,
                                    "tipo": proposal.kind if proposal else None, "sent": sent}


def _collect_pending(state: BotState, config: BotConfig, journal: Journal, day: date, out: Out) -> list[Proposal]:
    """Proposals of the last days that are still to be processed; stale ones are consumed."""
    pending: list[Proposal] = []
    seen: set[str] = set()
    for _file_day, file in proposal_files(day, lookback_days=_LOOKBACK_FILES):
        try:
            parsed, errors = read_proposals(file)
        except BotError as exc:
            journal.write("mattina", "errore", file=file.name, messaggio=str(exc))
            out(f"  File di proposte illeggibile ({file.name}): lo ignoro.")
            continue
        for text in errors:
            journal.write("mattina", "scartato", file=file.name, motivo=f"proposta illeggibile: {text}")
        for prop in parsed:
            if prop.id in state.processed or prop.id in seen:
                continue
            seen.add(prop.id)
            if (day - prop.signal_date).days > config.proposal_max_age_days:
                _mark(state, prop.id, day, "scaduta", prop)
                journal.write("mattina", "scartato", id=prop.id, ticker=prop.ticker, motivo="proposta scaduta",
                              segnale=prop.signal_date)
                out(f"  Proposta scaduta ignorata: {prop.id}")
                continue
            pending.append(prop)
    return pending


def _interactive() -> bool:
    try:
        return bool(sys.stdin is not None and sys.stdin.isatty())
    except (ValueError, OSError):
        return False


def esegui(*, now: datetime | None = None, fetch: FetchFn | None = None,
           desk_factory: DeskFactory | None = None, environ: Mapping[str, str] | None = None,
           config: BotConfig | None = None, journal: Journal | None = None, store: StateStore | None = None,
           out: Out = print, input_fn: Callable[[str], str] | None = None, fuori_orario: bool = False,
           solo_anteprima: bool = False) -> int:
    """Morning run on the DEMO account: previews everything, asks for CONFERMO, sends one by one.

    ``input_fn`` is injectable for tests. Without it the confirmation is read from the terminal and
    only when stdin is interactive: a piped or redirected stdin cannot confirm an order (the automatic
    confirmation of the demo is the only other way, and it is checked again by the executor).
    """
    now = now or datetime.now(ROME)
    env = os.environ if environ is None else environ
    journal = journal or Journal()
    if not fuori_orario and not in_execution_window(now):
        raise BotError("L'esecuzione è prevista dal lunedì al venerdì tra le 09:15 e le 10:30 (ora italiana): "
                       "all'apertura lo spread è largo e a mercato chiuso lo stop si calcolerebbe su un prezzo "
                       "vecchio. Per una prova fuori orario sul demo usa --fuori-orario.")
    executor = DemoExecutor.from_env(env, journal, config=config, phase="mattina", desk_factory=desk_factory)
    if executor is None:
        raise BotError("eToro non è configurato: servono ETORO_API_KEY e ETORO_USER_KEY (conto demo) nel file .env.")
    executor.require_safe_order_cap()
    with RunLock(command="esegui"):
        return _esegui(executor, now=now, fetch=fetch, journal=journal, store=store or StateStore(), out=out,
                       input_fn=input_fn, solo_anteprima=solo_anteprima)


def _esegui(executor: DemoExecutor, *, now: datetime, fetch: FetchFn | None, journal: Journal,
            store: StateStore, out: Out, input_fn: Callable[[str], str] | None, solo_anteprima: bool) -> int:
    config = executor.config
    day = _today(now)
    state = store.load()
    breaker = load_breaker(state, config.limits)
    out(f"Esecuzione del {day} sul conto DEMO" + (" (solo anteprima)." if solo_anteprima else "."))
    breaker = _latch_start_problems(state, breaker, journal, "mattina", out)

    eurusd: float | None
    try:
        eurusd = check_eurusd(load_fx(now, fetch), previous=state.last_eurusd,
                              previous_day=state.last_eurusd_date, today=day)
    except BotError as exc:
        eurusd = None
        out(f"  Cambio EUR/USD non utilizzabile ({exc}): niente acquisti, le vendite restano possibili.")
        journal.write("mattina", "errore", messaggio=str(exc), fase="cambio")
    # eToro's own EUR/USD against Yahoo's: with no quote, or 1% apart, there are no buys at all
    etoro_fx = executor.etoro_eurusd()
    if eurusd is not None:
        _, problem = fx_cross(eurusd, etoro_fx)
        if problem is not None:
            out(f"  Cambio EUR/USD non verificato ({problem}): niente acquisti, le vendite restano possibili.")
            journal.write("mattina", "errore", messaggio=problem, fase="cambio")
            eurusd = None
    rec = reconcile(executor, state, journal, phase="mattina", day=day, eurusd=eurusd, out=out)
    for reason in rec.anomalies:
        breaker = _latch(state, breaker, journal, "mattina", reason)
    previous_rate, previous_day = state.last_eurusd, state.last_eurusd_date
    if eurusd is not None:
        state.last_eurusd, state.last_eurusd_date = eurusd, day.isoformat()
    _persist_breaker(state, breaker)
    store.save(state, today=day)

    pending = _collect_pending(state, config, journal, day, out)
    store.save(state, today=day)
    if not pending:
        out("  Nessuna proposta da eseguire.")
        return 0
    reserved = state.reserved_buys()
    ctx = ExecContext(bot_positions=state.by_id(), eurusd=eurusd, today=day,
                      halted_reason=breaker.reason if breaker.halted else None, anomaly=is_anomaly(breaker),
                      reserved_eur=state.reserved_eur(),
                      reserved_tickers=frozenset(str(e.get("ticker")) for e in reserved),
                      bought_today=state.bought_on(day), last_eurusd=previous_rate, last_eurusd_day=previous_day,
                      etoro_eurusd=etoro_fx)
    batch = executor.preview_all(pending, ctx)
    for skip in batch.skipped:
        if skip.rule not in _NOT_FINAL:
            _mark(state, skip.proposal.id, day, f"scartata ({skip.rule})", skip.proposal)
    store.save(state, today=day)
    for line in executor.describe(batch):
        out(line)
    if solo_anteprima:
        out("Solo anteprima: nessun ordine inviato.")
        return 0
    if not batch.previews:
        out("Niente da inviare.")
        return 0

    holder = {"breaker": breaker, "sent": False}

    def on_before_send(item: Previewed) -> None:
        # Recorded and saved BEFORE the order leaves: from here on, "not sent" can never be assumed.
        state.inflight.append(_inflight_record(item))
        _mark(state, item.proposal.id, day, "inviato", item.proposal, sent=True)
        store.save(state, today=day)
        holder["sent"] = True

    def on_result(item: Previewed, result: SendResult) -> None:
        try:
            _apply_result(state, holder, config, item, result, eurusd=eurusd, day=day, journal=journal, out=out)
        finally:
            store.save(state, today=day)

    if executor.autoconfirm_active():
        out("Conferma automatica attiva (solo demo): procedo senza chiedere.")
        typed = None
    else:
        if input_fn is None:
            if not _interactive():
                raise BotError("Per confermare gli ordini serve un terminale interattivo: con l'input da pipe o "
                               "da file il bot non invia nulla. Lancia 'esegui' da un terminale e scrivi "
                               f"{CONFIRM_WORD} a mano.")
            input_fn = input
        typed = input_fn(f"Scrivi {CONFIRM_WORD} per inviare {len(batch.previews)} ordini al conto demo "
                         "(qualunque altra cosa annulla): ")
    try:
        report = executor.send(batch.previews, typed=typed, on_result=on_result, on_before_send=on_before_send)
    except BotError as exc:
        if state.inflight or holder["sent"]:
            _abort_send(state, holder, store, journal, day, exc)
            out("ATTENZIONE: un ordine è partito e il registro potrebbe non essere aggiornato: controlla su eToro "
                "(Portafoglio e Ordini). Il bot lo ricorda come ordine in volo e si ferma al prossimo comando.")
        out(f"{exc}")
        return 1
    except BaseException as exc:
        # An exception or an interruption (Ctrl-C) after an order started to leave: latch, save, re-raise.
        _abort_send(state, holder, store, journal, day, exc)
        raise
    if report.aborted:
        out(report.aborted)
        return 1
    out(f"Fatto: {len(report.results)} ordini eseguiti sul conto demo.")
    return 0


def _abort_send(state: BotState, holder: dict, store: StateStore, journal: Journal, day: date,
                exc: BaseException) -> None:
    """Whatever stopped the send loop: remember it. An order in flight latches the anomaly."""
    name = type(exc).__name__
    if isinstance(exc, Exception) or state.inflight:
        _jw(journal, "mattina", "errore", messaggio=f"{name} durante l'invio", fase="invio")
        suffix = (" con un ordine in volo: potrebbe essere partito, verifica su eToro"
                  if state.inflight else "")
        holder["breaker"] = latch_anomaly(holder["breaker"], f"errore imprevisto durante l'invio ({name}){suffix}")
        _persist_breaker(state, holder["breaker"])
    with contextlib.suppress(Exception):
        store.save(state, today=day)


def _inflight_record(item: Previewed) -> dict:
    p, s = item.proposal, item.summary
    record = {"proposal_id": p.id, "kind": p.kind, "ticker": p.ticker, "instrument_id": p.instrument_id,
              "etoro_symbol": p.etoro_symbol, "size_eur": p.size_eur, "position_id": p.position_id,
              "sent_utc": _utcnow().isoformat(), "signal_date": p.signal_date.isoformat(),
              "sl_pct": p.sl_pct, "tp_pct": p.tp_pct}
    if p.kind == "acquisto":
        record.update(sl_rate=s.get("stop"), tp_rate=s.get("target"), ask=s.get("ask"),
                      amount_usd=s.get("importo_usd"), existing_position_ids=list(s.get("esistenti") or []))
    return record


def _apply_result(state: BotState, holder: dict, config: BotConfig, item: Previewed, result: SendResult, *,
                  eurusd: float | None, day: date, journal: Journal, out: Out) -> None:
    """Book one send result in the state: positions, P&L, consumed proposal, breaker."""
    p = item.proposal
    flight = next((e for e in state.inflight if e.get("proposal_id") == p.id), None)
    _book_result(state, holder, item, result, flight, eurusd=eurusd, day=day, journal=journal, out=out)
    # Only now, with the position (or the pending entry) in the state, the in-flight record can go: an
    # interruption anywhere above leaves it in place.
    state.inflight = [e for e in state.inflight if e.get("proposal_id") != p.id]


def _book_result(state: BotState, holder: dict, item: Previewed, result: SendResult, flight: dict | None, *,
                 eurusd: float | None, day: date, journal: Journal, out: Out) -> None:
    p = item.proposal
    if result.sent:
        _mark(state, p.id, day, result.outcome, p, sent=True)
    elif state.processed.get(p.id, {}).get("outcome") == "inviato":
        del state.processed[p.id]  # nothing left the desk: the proposal is still available
    out(f"  {p.kind} {p.ticker}: {result.message}")
    if result.anomaly:
        holder["breaker"] = latch_anomaly(holder["breaker"], f"esito incerto dell'ordine {p.id}: {result.message}")
        _jw(journal, "mattina", "interruttore", motivo=holder["breaker"].reason, anomalia=True)
        _persist_breaker(state, holder["breaker"])
        out("  INTERRUTTORE ATTIVATO per anomalia: verifica su eToro e poi 'riattiva'. Nessun reinvio.")
        if p.kind == "acquisto" and result.sent:
            # partial, pending or unknown: the order may still fill, so it keeps counting
            state.pending.append({
                **(flight or _inflight_record(item)), "order_id": result.order_id, "request_id": result.request_id,
                "outcome": result.outcome, "message": result.message})
    if not (result.ok and result.sent):
        return
    if p.kind == "acquisto":
        summary = item.summary
        rows = [r for r in result.positions if isinstance(r.get("position_id"), int)]
        entry = {**(flight or _inflight_record(item)), "order_id": result.order_id, "entry_date": day.isoformat(),
                 "sl_rate": summary["stop"], "tp_rate": summary["target"], "ask": summary["ask"]}
        _adopt(state, entry, rows, day)
    else:
        pos = state.find(p.position_id)
        if pos is None:
            return
        rate = eurusd or state.last_eurusd
        proceeds = result.proceeds
        estimated = proceeds is None
        if proceeds is None:
            proceeds = item.summary.get("valore_stimato_usd")
        pnl = proceeds / rate - float(pos["cost_eur"]) if proceeds is not None and rate else None
        price = next((c.get("rate") for c in result.closed if c.get("rate") is not None), None)
        _record_exit(state, pos, price=price, reason=p.reason or "uscita", pnl_eur=pnl, estimated=estimated,
                     journal=journal, phase="mattina", day=day, order_id=result.order_id)


# ---------------------------------------------------------------------------
# stato and riattiva
# ---------------------------------------------------------------------------


def stato(*, desk_factory: DeskFactory | None = None, environ: Mapping[str, str] | None = None,
          store: StateStore | None = None, journal: Journal | None = None, config: BotConfig | None = None,
          live: bool = False, out: Out = print) -> int:
    """What the bot holds. Reads the state file; with ``live`` also the demo account (read only)."""
    env = os.environ if environ is None else environ
    store = store or StateStore()
    journal = journal or Journal()
    config = config or BotConfig()
    state = store.load()
    breaker = load_breaker(state, config.limits)
    live_by_id: dict[int, dict] = {}
    if live:
        executor = DemoExecutor.from_env(env, journal, config=config, phase="riconciliazione",
                                         desk_factory=desk_factory)
        if executor is None:
            out("  Nessun conto eToro collegato: mostro solo il registro del bot.")
        else:
            live_by_id = {r["position_id"]: r for r in executor.positions().get("positions", [])
                          if r.get("position_id")}
    out("Stato del bot (solo conto demo)")
    out(f"  Posizioni del bot: {len(state.positions)}")
    for pos in state.positions:
        row = live_by_id.get(pos["position_id"])
        value = f", valore {row['value']:.2f} $" if row and row.get("value") is not None else ""
        out(f"    - {pos.get('ticker')} (posizione {pos['position_id']}): ingresso {pos.get('entry_date')}, "
            f"{pos.get('cost_eur', 0):.2f} EUR, stop {pos.get('sl_rate')}, target {pos.get('tp_rate')}, "
            f"{pos.get('bars_held', 0)} giorni{value}")
    for entry in state.inflight:
        out(f"    - ORDINE IN VOLO senza esito: {entry.get('kind')} {entry.get('ticker')} "
            f"({entry.get('size_eur')} EUR, inviato {entry.get('sent_utc')}): conta nell'esposizione")
    for entry in state.pending:
        out(f"    - ORDINE IN ATTESA: {entry.get('ticker')} ordine {entry.get('order_id')} "
            f"({entry.get('outcome')}, {entry.get('size_eur')} EUR): conta nell'esposizione")
    for issue in state.issues:
        out(f"  ATTENZIONE file di stato: {issue}")
    rate = state.last_eurusd
    exposure = (live_exposure_eur(state.positions, live_by_id, rate, config.fx_margin) if rate else sum(
        _flt(p.get("cost_eur")) for p in state.positions)) + state.reserved_eur()
    out(f"  Esposizione: {exposure:.2f} EUR su {config.limits.budget_eur:.0f} EUR")
    out(f"  Risultato realizzato: {state.realized_pnl_eur:+.2f} EUR")
    if breaker.halted:
        out(f"  Interruttore: ATTIVO - {breaker.reason}. Per sbloccarlo: python -m tradingagents.bot riattiva")
    else:
        out("  Interruttore: non attivo")
    out(f"  Ultima decisione serale: {state.last_decision_date or 'mai'}")
    return 0


CLOSED_WORD = "CHIUSA"
USER_CLOSE_REASON = "chiusura dichiarata dall'utente"


def _last_close(ticker: str, fetch: FetchFn | None, day: date) -> float | None:
    """Last daily close of ``ticker`` (Yahoo, read only), or ``None`` when it cannot be read."""
    try:
        got = (fetch or yahoo_fetch)([ticker], day - timedelta(days=10), day + timedelta(days=1))
        frame = got.get(ticker) if got else None
        if frame is None or not len(frame):
            return None
        close = normalize_frame(frame)["Close"]
        return float(close.iloc[-1]) if len(close) else None
    except Exception:  # noqa: BLE001  - a price that cannot be read only makes the estimate coarser
        return None


def _live_view(executor: DemoExecutor | None, out: Out) -> list[dict] | None:
    """The live positions of the demo account, or ``None`` when they cannot be read (or the list is
    unreadable): without a trustworthy list the bot never concludes that something is missing."""
    if executor is None:
        out("  Non posso leggere eToro (conto non collegato): niente verifiche in lettura.")
        return None
    try:
        live = executor.positions()
    except BotError as exc:
        out(f"  Non riesco a leggere le posizioni di eToro ({exc}).")
        return None
    rows = live.get("positions")
    if not isinstance(rows, list) or live.get("positions_readable", True) is False:
        out("  L'elenco delle posizioni di eToro è illeggibile: non posso fare verifiche.")
        return None
    return [dict(r) for r in rows if isinstance(r, Mapping)]


def _discard_unresolved(state: BotState, rows: list[dict] | None, journal: Journal, input_fn: Callable[[str], str],
                        out: Out) -> None:
    """One order record at a time: show what eToro holds on its instrument since its send, then ask."""
    known = {p["position_id"] for p in state.positions}
    for bucket in (state.inflight, state.pending):
        for entry in list(bucket):
            out(f"Ordine senza esito: {entry.get('kind', 'acquisto')} {entry.get('ticker')} "
                f"{entry.get('size_eur')} EUR, importo {entry.get('amount_usd')} $, inviato {entry.get('sent_utc')}, "
                f"ordine eToro {entry.get('order_id') or 'sconosciuto'}.")
            if rows is None:
                out("  Senza leggere eToro non posso verificare questo ordine: resta nel registro.")
                continue
            sent = _utc(entry.get("sent_utc"))
            after = [r for r in rows if r.get("instrument_id") == entry.get("instrument_id")
                     and (sent is None or _utc(r.get("opened")) is None
                          or _utc(r.get("opened")) >= sent - _MATCH_SLACK)]
            if after:
                out(f"  ATTENZIONE: su eToro ci sono {len(after)} posizioni su {entry.get('ticker')} aperte dopo "
                    "l'invio (o con data illeggibile):")
                for r in after:
                    out(f"    - posizione {r.get('position_id')}, aperta {r.get('opened')}, investito "
                        f"{r.get('invested')} $, ordine {r.get('order_id')}"
                        + (" (già nel registro del bot)" if r.get("position_id") in known else ""))
                out("  Se una di queste nasce da questo ordine, cancellarlo farebbe uscire la posizione dal "
                    "budget del bot: in quel caso lascialo.")
            else:
                out(f"  Su eToro non c'è nessuna posizione su {entry.get('ticker')} aperta dopo l'invio.")
            answer = input_fn(f"Scrivi {DISCARD_WORD} per cancellare QUESTO ordine dal registro (altro: resta): ")
            if answer == DISCARD_WORD:
                bucket.remove(entry)
                _jw(journal, "comando", "riconciliazione", cancellato=entry,
                    nota="ordine senza esito cancellato dall'utente dopo la verifica su eToro")
                out("  Ordine cancellato dal registro.")
            else:
                out("  L'ordine resta: al prossimo comando l'interruttore scatterà di nuovo.")


def _declare_closed(state: BotState, rows: list[dict] | None, journal: Journal, input_fn: Callable[[str], str],
                    out: Out, fetch: FetchFn | None, day: date) -> None:
    """A bot position that is not on eToro and cannot be proven closed: the user may declare it closed."""
    if rows is None or not rows:
        if state.positions:
            out("L'elenco delle posizioni di eToro è vuoto o non leggibile: non posso dire quali posizioni del "
                "bot mancano.")
        return
    live_ids = {r.get("position_id") for r in rows}
    for pos in [p for p in state.positions if p["position_id"] not in live_ids]:
        out(f"La posizione {pos['position_id']} su {pos.get('ticker')} ({_flt(pos.get('cost_eur')):.2f} EUR, "
            f"ingresso {pos.get('entry_date')}) non risulta più su eToro.")
        answer = input_fn(f"Scrivi {CLOSED_WORD} se l'hai chiusa tu o sai che è chiusa (altro: resta nel registro): ")
        if answer != CLOSED_WORD:
            out("  Resta nel registro e conta ancora nell'esposizione.")
            continue
        price = _last_close(pos.get("ticker"), fetch, day)
        source = "ultima chiusura"
        if price is None:
            price, source = _flt(pos.get("open_rate")), "prezzo d'ingresso (chiusura non leggibile)"
        inst = BY_ID.get(pos.get("instrument_id"))
        fx = _fx_to_eur(inst.currency, state.last_eurusd) if inst else None
        units, open_rate = pos.get("units"), pos.get("open_rate")
        pnl = (float(units) * (price - float(open_rate)) * fx
               if fx is not None and units is not None and open_rate is not None else None)
        _record_exit(state, pos, price=price, reason=USER_CLOSE_REASON, pnl_eur=pnl, estimated=True,
                     journal=journal, phase="comando", day=day, prezzo_stimato_da=source,
                     dichiarata_dall_utente=True)
        out(f"  Registrata come chiusa a mano: uscita stimata a {price:g} ({source}), risultato "
            + (f"{pnl:+.2f} EUR (stimato)." if pnl is not None else "non calcolabile."))


def riattiva(*, input_fn: Callable[[str], str] = input, store: StateStore | None = None,
             journal: Journal | None = None, config: BotConfig | None = None, out: Out = print,
             desk_factory: DeskFactory | None = None, environ: Mapping[str, str] | None = None,
             fetch: FetchFn | None = None, now: datetime | None = None) -> int:
    """Release the circuit breaker; only the exact word RIATTIVA works.

    After it, with a read-only look at the demo account: every order without a recorded outcome (in
    flight or pending) is shown with the positions eToro holds on its instrument since its send, one at a
    time, and is dropped only when the user types SCARTO for that record; every bot position that is not
    on eToro is shown and booked as closed by hand only when the user types CHIUSA for that position
    (exit estimated at the last close, flagged). Whatever is not confirmed stays and counts.
    """
    env = os.environ if environ is None else environ
    store = store or StateStore()
    journal = journal or Journal()
    config = config or BotConfig()
    day = _today(now or datetime.now(ROME))
    with RunLock(command="riattiva"):
        state = store.load()
        breaker = load_breaker(state, config.limits)
        if not breaker.halted and not state.unresolved():
            out("L'interruttore non è attivo: niente da riattivare.")
            return 0
        previous = breaker.reason
        out(f"L'interruttore è attivo: {previous}" if breaker.halted else "L'interruttore non è attivo.")
        out("Prima di riattivarlo controlla le posizioni su eToro. Le posizioni aperte restano protette dai loro "
            "stop e target.")
        typed = input_fn(f"Scrivi {RESET_WORD} per riattivare il bot: ")
        try:
            breaker.reset(typed)
        except ValueError as exc:
            out(f"{exc} L'interruttore resta attivo.")
            return 1
        if state.unresolved() or (previous and state.positions):
            executor = None
            try:
                executor = DemoExecutor.from_env(env, journal, config=config, phase="riconciliazione",
                                                 desk_factory=desk_factory)
            except BotError as exc:
                out(f"  {exc}")
            rows = _live_view(executor, out)
            _discard_unresolved(state, rows, journal, input_fn, out)
            _declare_closed(state, rows, journal, input_fn, out, fetch, day)
        _persist_breaker(state, breaker)
        store.save(state, today=day)
        _jw(journal, "comando", "riattivazione", motivo_precedente=previous)
        out("Interruttore riattivato.")
        return 0
