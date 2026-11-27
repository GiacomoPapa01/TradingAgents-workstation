"""The only door from the bot to the broker (docs/BOT_SPEC.md sections 9.1 to 9.3).

``DemoExecutor`` is the single module of ``tradingagents.bot`` that imports ``tradingagents.broker``.
It works on an ``OrderDesk`` and only through its confirmation gate:

    preview (guards, one-time code valid 120 s) -> confirmation word -> submit (guards again)

Rules enforced here, on top of the guards of the desk:

* the desk must be the DEMO account, checked at construction and at every call;
* nothing is sent without the exact word ``CONFERMO`` (or the automatic demo confirmation that
  ``BotConfig`` only enables for a demo desk);
* every proposal is validated again, the budget cap is re-read from the live positions, sells are
  only for positions of the bot's own state, the entry must be a real (not CFD) instrument with an
  eToro-estimated entry cost within the stress scenario, and the order must carry stop and target;
* there is no method that sends an arbitrary body and no access to the desk's client;
* the desk is built here (``DemoExecutor.from_env``): the rest of the package never holds an OrderDesk.
"""

from __future__ import annotations

import contextlib
import math
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from tradingagents.bot.config import (
    CONFIRM_WORD,
    HARD_ORDER_USD_CEILING,
    RECOMMENDED_MAX_ORDER_USD,
    ROME,
    BotConfig,
    BotError,
    autoconfirm_enabled,
    fx_cross,
    fx_problem,
)
from tradingagents.bot.journal import Journal
from tradingagents.bot.proposals import Proposal, ProposalError, validate
from tradingagents.bot.state import live_exposure_eur
from tradingagents.broker.orders import EtoroError, GuardError, OrderTicket, desk_from_env

_FAILED = frozenset({"rejected", "canceled", "expired"})
_TOKEN_SECONDS = 120
# Cost rows that are charged while a position stays open, not at the entry (eToro lists them in the
# currency of the listing, with value 0 for the EUR ETFs).
_RECURRING_COSTS = frozenset({"overnightFee", "overWeekendFee"})
_WAITING_WARNING = "in attesa di esecuzione"


def desk_from_environment(environ: Mapping[str, str] | None = None) -> Any:
    """The desk configured by the ``.env`` keys, or ``None`` when eToro is not configured."""
    desk = desk_from_env(environ)
    return desk if desk.environment is not None else None


def _message(exc: Exception) -> str:
    if isinstance(exc, (GuardError, EtoroError)) and exc.message:
        return str(exc.message)
    return str(exc)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


@dataclass(frozen=True)
class ExecContext:
    """What the executor needs to know about the bot besides the proposals."""

    bot_positions: Mapping[int, dict]  # position_id -> state entry
    eurusd: float | None
    today: date
    halted_reason: str | None = None
    anomaly: bool = False
    # Buy orders that left the bot without a recorded outcome (in flight or pending): they count in the
    # exposure and hold a slot, and their instruments are "already held".
    reserved_eur: float = 0.0
    reserved_tickers: frozenset[str] = frozenset()
    bought_today: int = 0  # buys already sent on this Rome calendar day, from the state
    last_eurusd: float | None = None  # last accepted rate, for the 3% jump check
    last_eurusd_day: str | None = None
    # eToro's own EUR/USD (``DemoExecutor.etoro_eurusd``): without it, or more than 1% away from
    # ``eurusd``, there are no new buys; the lower of the two sizes the orders and values the exposure.
    etoro_eurusd: float | None = None


@dataclass(frozen=True)
class Skipped:
    proposal: Proposal
    reason: str
    rule: str


@dataclass(frozen=True)
class Previewed:
    proposal: Proposal
    ticket: OrderTicket | None
    summary: dict
    _token: str = field(repr=False, compare=False, default="")


@dataclass
class PreviewBatch:
    previews: list[Previewed]
    skipped: list[Skipped]
    exposure_eur: float


@dataclass
class SendResult:
    proposal: Proposal
    outcome: str
    ok: bool
    sent: bool
    anomaly: bool
    message: str
    order_id: int | None = None
    request_id: str | None = None
    positions: list[dict] = field(default_factory=list)
    closed: list[dict] = field(default_factory=list)
    proceeds: float | None = None


@dataclass
class SendReport:
    results: list[SendResult]
    aborted: str | None = None
    anomaly: str | None = None


class DemoExecutor:
    def __init__(self, desk: Any, journal: Journal, config: BotConfig, *, phase: str = "mattina",
                 environ: Mapping[str, str] | None = None) -> None:
        self._desk = desk
        self._journal = journal
        self._config = config
        self._phase = phase
        self._environ = environ  # None: the process environment, read at the moment of the check
        self._require_demo()

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None, journal: Journal, *, config: BotConfig | None = None,
                 phase: str = "mattina", desk_factory: Callable[[Mapping[str, str] | None], Any] | None = None,
                 require_selection: bool = False) -> DemoExecutor | None:
        """The executor of the desk configured by the ``.env`` keys; ``None`` when eToro is not configured.

        The desk is built here and never leaves this class: the runner cannot reach it. Without a
        ``config`` the run configuration is loaded with the desk's environment (auto-confirm needs it).
        """
        desk = (desk_factory or desk_from_environment)(environ)
        if desk is None:
            return None
        if config is None:
            try:
                desk_env = desk.environment
            except AttributeError:
                desk_env = None
            config = BotConfig.load(environ, desk_environment=desk_env, require_selection=require_selection)
        return cls(desk, journal, config, phase=phase, environ=environ)

    @property
    def config(self) -> BotConfig:
        return self._config

    # -- guards ---------------------------------------------------------------------------------

    def _desk_environment(self) -> Any:
        try:
            return self._desk.environment
        except AttributeError:
            return None

    def _require_demo(self) -> None:
        environment = self._desk_environment()
        if not (isinstance(environment, str) and environment == "demo"):
            raise BotError("Il bot lavora solo con il conto demo di eToro: l'ambiente del conto collegato "
                           f"è {environment!r}. Nessun ordine, nessuna lettura. In questo codice non esiste "
                           "una modalità reale.")

    def require_safe_order_cap(self) -> None:
        """Refuse to work when the broker's per-order cap is above what 300 EUR can ever need (435 USD)."""
        try:
            cap = _number(self._desk.max_order_usd)
        except AttributeError:
            cap = None
        if cap is None or cap <= 0 or cap > HARD_ORDER_USD_CEILING + 1e-9:
            shown = "sconosciuto" if cap is None else f"{cap:g} USD"
            raise BotError(f"Il tetto per ordine del broker (ETORO_MAX_ORDER_USD) è {shown}: per il bot deve "
                           f"essere al massimo {HARD_ORDER_USD_CEILING:.0f} USD (300 € al cambio massimo). "
                           f"Metti ETORO_MAX_ORDER_USD={RECOMMENDED_MAX_ORDER_USD} nel file .env e rilancia.")

    def autoconfirm_active(self) -> bool:
        """Automatic confirmation: the config asks for it AND the environment variable is exactly "1" AND
        the desk is the demo one, all read again now (a ``BotConfig(autoconfirm=True)`` alone is not enough)."""
        environ = os.environ if self._environ is None else self._environ
        return bool(self._config.autoconfirm and autoconfirm_enabled(environ, self._desk_environment()))

    def _log(self, event: str, **fields: Any) -> None:
        self._journal.write(self._phase, event, **fields)

    def _safe_log(self, event: str, **fields: Any) -> None:
        """A journal write after an order left: a failing disk must not hide the outcome."""
        with contextlib.suppress(Exception):
            self._journal.write(self._phase, event, **fields)

    def _skip(self, bucket: list[Skipped], proposal: Proposal, reason: str, rule: str) -> None:
        bucket.append(Skipped(proposal, reason, rule))
        self._log("scartato", id=proposal.id, tipo=proposal.kind, ticker=proposal.ticker, motivo=reason,
                  regola=rule)

    # -- read only ------------------------------------------------------------------------------

    def positions(self) -> dict:
        """Open positions of the demo account (read only)."""
        self._require_demo()
        try:
            return self._desk.positions()
        except (GuardError, EtoroError) as exc:
            raise BotError(f"Non riesco a leggere le posizioni del conto demo: {_message(exc)}") from None

    def etoro_eurusd(self) -> float | None:
        """eToro's own EUR/USD mid (read only), or ``None`` when eToro gives no usable quote."""
        self._require_demo()
        try:
            quote = self._desk.eurusd_quote()
        except (GuardError, EtoroError, AttributeError):
            return None
        return _number(quote.get("mid")) if isinstance(quote, Mapping) else None

    def order_status(self, *, order_id: int | None = None, reference_id: str | None = None) -> dict:
        """Status of an order already sent (read only), by eToro's number or by the request reference."""
        self._require_demo()
        try:
            if order_id is not None:
                return self._desk.order_status(order_id=order_id)
            return self._desk.order_status(reference_id=reference_id)
        except (GuardError, EtoroError) as exc:
            raise BotError(f"Non riesco a leggere lo stato dell'ordine: {_message(exc)}") from None

    # -- previews -------------------------------------------------------------------------------

    def preview_all(self, proposals: Sequence[Proposal], ctx: ExecContext) -> PreviewBatch:
        """Re-check every proposal and ask the desk for a preview; sells first, then buys."""
        self._require_demo()
        cfg = self._config
        live = self.positions()
        live_by_id = {row.get("position_id"): row for row in live.get("positions") or []
                      if isinstance(row, Mapping)}
        bot_positions = list(ctx.bot_positions.values())
        usable = []
        if fx_problem(ctx.eurusd, previous=ctx.last_eurusd, previous_day=ctx.last_eurusd_day,
                      today=ctx.today) is None:
            usable.append(ctx.eurusd)
        if fx_problem(ctx.etoro_eurusd) is None:
            usable.append(ctx.etoro_eurusd)
        if usable:  # the more conservative (lower) rate of the ones that passed the checks
            exposure = live_exposure_eur(bot_positions, live_by_id, min(usable), cfg.fx_margin)
        else:  # a rate that failed the checks never values anything: carry the positions at cost
            exposure = sum(_number(p.get("cost_eur")) or 0.0 for p in bot_positions)
        exposure += ctx.reserved_eur
        previews: list[Previewed] = []
        skipped: list[Skipped] = []
        counts = {"sells": 0, "buys": 0, "allocated": 0.0}
        valid: list[Proposal] = []
        for proposal in proposals:
            try:
                validate(proposal, cfg, today=ctx.today)
            except ProposalError as exc:
                self._skip(skipped, proposal, f"proposta non valida: {exc}", "non valida")
                continue
            valid.append(proposal)
        # one proposal per ticker (buys) and per position (sells): the newest signal wins
        newest: dict[tuple, Proposal] = {}
        for proposal in valid:
            key = self._dedupe_key(proposal)
            if key not in newest or proposal.signal_date > newest[key].signal_date:
                newest[key] = proposal
        ordered = [p for p in valid if p.kind == "vendita"] + [p for p in valid if p.kind != "vendita"]
        for proposal in ordered:
            if newest[self._dedupe_key(proposal)] is not proposal:
                what = "posizione" if proposal.kind == "vendita" else "strumento"
                self._skip(skipped, proposal, f"c'è un'altra proposta più recente per la stessa {what}: "
                                              "uso quella", "duplicato")
                continue
            if proposal.kind == "vendita":
                item = self._preview_sell(proposal, ctx, live_by_id, skipped)
                if item is not None:
                    counts["sells"] += 1
            else:
                item = self._preview_buy(proposal, ctx, exposure, counts, skipped, live_by_id)
                if item is not None:
                    counts["buys"] += 1
                    counts["allocated"] += proposal.size_eur
            if item is not None:
                previews.append(item)
                self._log("anteprima", id=proposal.id, tipo=proposal.kind, ticker=proposal.ticker,
                          **{k: v for k, v in item.summary.items() if k not in ("name", "tipo")})
        return PreviewBatch(previews=previews, skipped=skipped, exposure_eur=exposure)

    @staticmethod
    def _dedupe_key(p: Proposal) -> tuple:
        return ("v", p.position_id) if p.kind == "vendita" else ("a", p.ticker)

    def _preview_sell(self, p: Proposal, ctx: ExecContext, live_by_id: Mapping, skipped: list[Skipped]
                      ) -> Previewed | None:
        if ctx.anomaly:
            self._skip(skipped, p, "interruttore per anomalia: nessuna vendita finché non lo riattivi", "interruttore")
            return None
        own = ctx.bot_positions.get(p.position_id)
        if own is None:
            self._skip(skipped, p, f"la posizione {p.position_id} non è del bot (non è nel suo registro): "
                                   "non la tocco", "posizione estranea")
            return None
        if own.get("ticker") != p.ticker or own.get("instrument_id") != p.instrument_id:
            self._skip(skipped, p, f"la posizione {p.position_id} nel registro è su {own.get('ticker')}, "
                                   f"non su {p.ticker}", "posizione diversa")
            return None
        row = live_by_id.get(p.position_id)
        if row is None:
            self._skip(skipped, p, f"la posizione {p.position_id} non risulta più sul conto demo", "posizione chiusa")
            return None
        if row.get("instrument_id") != own.get("instrument_id"):
            self._skip(skipped, p, "registro e eToro non concordano sullo strumento della posizione "
                                   f"{p.position_id}: verifica a mano", "disaccordo")
            return None
        try:
            preview = self._desk.preview_close(p.position_id)
        except (GuardError, EtoroError) as exc:
            self._skip(skipped, p, f"anteprima di chiusura rifiutata: {_message(exc)}", "broker")
            return None
        instrument = preview.get("instrument") if isinstance(preview.get("instrument"), Mapping) else {}
        token = preview.get("confirm_token")
        if instrument.get("instrument_id") != own.get("instrument_id") or not isinstance(token, str) or not token:
            self._skip(skipped, p, "l'anteprima di chiusura non corrisponde alla posizione del bot", "disaccordo")
            return None
        price = preview.get("price") if isinstance(preview.get("price"), Mapping) else {}
        summary = {"tipo": "vendita", "name": instrument.get("name"), "position_id": p.position_id,
                   "motivo_uscita": p.reason, "bid": _number(price.get("bid")),
                   "valore_stimato_usd": _number(preview.get("estimated_value_usd")),
                   "utile_stimato_usd": _number(preview.get("estimated_profit_usd")),
                   "avvisi": list(preview.get("warnings") or [])}
        return Previewed(proposal=p, ticket=None, summary=summary, _token=token)

    def _preview_buy(self, p: Proposal, ctx: ExecContext, exposure: float, counts: dict,
                     skipped: list[Skipped], live_by_id: Mapping | None = None) -> Previewed | None:
        # positions already open on the instrument before this order: the bot never adopts them later
        live_ids = [pid for pid, row in (live_by_id or {}).items()
                    if isinstance(row, Mapping) and row.get("instrument_id") == p.instrument_id]
        cfg, lim = self._config, self._config.limits
        if ctx.halted_reason:
            self._skip(skipped, p, f"interruttore attivo ({ctx.halted_reason}): nessun nuovo acquisto", "interruttore")
            return None
        problem = fx_problem(ctx.eurusd, previous=ctx.last_eurusd, previous_day=ctx.last_eurusd_day,
                             today=ctx.today)
        rate = None
        if problem is None:
            rate, problem = fx_cross(ctx.eurusd, ctx.etoro_eurusd)
        if problem is not None or rate is None:
            self._skip(skipped, p, f"{problem}: nessun nuovo acquisto", "cambio")
            return None
        if (any(pos.get("ticker") == p.ticker for pos in ctx.bot_positions.values())
                or p.ticker in ctx.reserved_tickers):
            self._skip(skipped, p, f"il bot è già in posizione (o ha un ordine in sospeso) su {p.ticker}",
                       "già in posizione")
            return None
        if ctx.bought_today + counts["buys"] >= lim.max_new_per_day:
            self._skip(skipped, p, f"già {lim.max_new_per_day} nuovi acquisti oggi", "limite giornaliero")
            return None
        slots = len(ctx.bot_positions) + len(ctx.reserved_tickers)
        if slots - counts["sells"] + counts["buys"] >= lim.max_positions:
            self._skip(skipped, p, f"posizioni massime ({lim.max_positions}) già raggiunte", "posizioni")
            return None
        if exposure + counts["allocated"] + p.size_eur > lim.budget_eur + 1e-9:
            self._skip(skipped, p, f"tetto: l'esposizione di {exposure + counts['allocated']:.2f} € più "
                                   f"{p.size_eur:.2f} € supererebbe il budget di {lim.budget_eur:.0f} €", "tetto")
            return None
        amount_usd = round(p.size_eur * rate * (1.0 - cfg.fx_margin), 2)
        # Hard ceiling per order, whatever the rate input says: 300 EUR at the highest credible rate.
        if not amount_usd > 0 or amount_usd > HARD_ORDER_USD_CEILING + 1e-9:
            self._skip(skipped, p, f"importo di {amount_usd:.2f} $ oltre il massimo per ordine di "
                                   f"{HARD_ORDER_USD_CEILING:.0f} $", "tetto")
            return None
        ticket = OrderTicket(symbol=p.etoro_symbol, instrument_id=p.instrument_id, amount_usd=amount_usd,
                             note=f"bot-bollinger {p.id}", stop_loss_pct=p.sl_pct, take_profit_pct=p.tp_pct)
        try:
            preview = self._desk.preview(ticket)
        except (GuardError, EtoroError) as exc:
            self._skip(skipped, p, f"anteprima rifiutata: {_message(exc)}", "broker")
            return None
        reason = self._check_buy_preview(p, preview, amount_usd, ctx)
        if reason is not None:
            self._skip(skipped, p, reason[0], reason[1])
            return None
        prot, price, costs = preview["protection"], preview["price"], preview["costs"]
        ask, stop, target = float(price["ask"]), float(prot["stop_loss_rate"]), float(prot["take_profit_rate"])
        max_loss_usd = _number(prot.get("max_loss_usd"))
        if max_loss_usd is None:
            max_loss_usd = amount_usd * (ask - stop) / ask
        entry_cost = float(costs["entry_cost_usd"])
        instrument = preview.get("instrument") if isinstance(preview.get("instrument"), Mapping) else {}
        summary = {"tipo": "acquisto", "name": instrument.get("name"), "importo_eur": p.size_eur,
                   "importo_usd": amount_usd, "ask": ask, "stop": stop, "stop_pct": p.sl_pct,
                   "target": target, "target_pct": p.tp_pct, "perdita_max_usd": max_loss_usd,
                   "perdita_max_eur": max_loss_usd / rate, "costo_ingresso_usd": entry_cost,
                   "costo_ingresso_pct": entry_cost / amount_usd, "regolamento": preview.get("settlement"),
                   "cambio_usato": rate,
                   "esistenti": sorted({*(i for i in live_ids if isinstance(i, int)),
                                        *(i for i in preview.get("existing_position_ids") or []
                                          if isinstance(i, int))}),
                   "avvisi": list(preview.get("warnings") or [])}
        return Previewed(proposal=p, ticket=ticket, summary=summary, _token=str(preview["confirm_token"]))

    def _check_buy_preview(self, p: Proposal, preview: Mapping, amount_usd: float, ctx: ExecContext
                           ) -> tuple[str, str] | None:
        """The checks that need the preview: instrument kind, cost, protection, price. ``None`` = fine."""
        if not isinstance(preview.get("confirm_token"), str) or not preview.get("confirm_token"):
            return "l'anteprima non ha dato un codice di conferma", "broker"
        settlement = preview.get("settlement")
        if settlement != "real":
            return (f"non è uno strumento reale (regolamento: {settlement}): il bot non compra CFD", "regolamento")
        waiting = preview.get("waiting_orders")
        if isinstance(waiting, int) and not isinstance(waiting, bool):
            has_waiting = waiting > 0
        else:  # a desk that does not give the number: the same fact only as a warning
            has_waiting = any(_WAITING_WARNING in str(w) for w in preview.get("warnings") or [])
        if has_waiting:
            return ("eToro ha già un ordine in attesa di esecuzione su questo strumento: un secondo acquisto "
                    "potrebbe essere un doppione", "ordine in attesa")
        costs = preview.get("costs")
        problem = self._costs_problem(costs)
        if problem is not None:
            return problem, "costi"
        entry = _number(costs.get("entry_cost_usd"))
        if entry is None:
            return "costi d'ingresso non disponibili: non invio senza conoscerli", "costi"
        pct = entry / amount_usd
        limit = self._config.max_entry_cost
        if pct > limit + 1e-12:
            return (f"costo d'ingresso stimato da eToro {pct:.3%}, sopra il massimo {limit:.3%} su cui la "
                    "strategia è stata giudicata", "costi")
        prot = preview.get("protection")
        stop = _number(prot.get("stop_loss_rate")) if isinstance(prot, Mapping) else None
        target = _number(prot.get("take_profit_rate")) if isinstance(prot, Mapping) else None
        if stop is None or target is None or stop <= 0:
            return "l'anteprima non contiene stop loss e take profit: il bot non compra senza protezioni", "protezioni"
        price = preview.get("price") if isinstance(preview.get("price"), Mapping) else {}
        ask = _number(price.get("ask"))
        if ask is None or ask <= 0:
            return "eToro non dà un prezzo 'ask'", "prezzo"
        quoted = self._price_day(price.get("date"))
        if quoted is None:
            return "eToro non dà la data del prezzo (o non è leggibile): non so se lo strumento quota oggi", "prezzo"
        if quoted != ctx.today:
            return (f"il prezzo di eToro è del {quoted}, non di oggi: lo strumento non sta quotando oggi",
                    "mercato chiuso")
        floor, ceiling = p.signal_close * (1.0 - p.sl_pct), p.signal_close * (1.0 + p.tp_pct)
        if ask <= floor * (1.0 + 1e-9) or ask >= ceiling * (1.0 - 1e-9):
            return (f"salto in apertura: ask {ask:g} contro chiusura del segnale {p.signal_close:g} "
                    f"(stop {-p.sl_pct:.1%}, target +{p.tp_pct:.1%})", "salto in apertura")
        return None

    @staticmethod
    def _costs_problem(costs: Any) -> str | None:
        """Why the entry cost cannot be trusted: no cost rows at all, or an entry row we cannot add up.

        An empty answer would read as "free"; a non-recurring row in another currency with a value would
        be missing from the sum. Recurring rows (overnight, weekend) are in the listing currency and
        harmless for a real instrument: they do not count.
        """
        if not isinstance(costs, Mapping):
            return "costi d'ingresso non disponibili: non invio senza conoscerli"
        items = costs.get("items")
        if not isinstance(items, list) or not items:
            return "eToro non ha dato nessuna voce di costo: il costo d'ingresso è sconosciuto, non invio"
        entry_rows = 0
        for row in items:
            if not isinstance(row, Mapping):
                return "una voce di costo di eToro non è leggibile: non invio senza conoscere il costo"
            kind = str(row.get("type") or "")
            if kind in _RECURRING_COSTS:
                continue
            value = _number(row.get("value"))
            if value is None:
                return f"la voce di costo {kind or '?'} non ha un importo leggibile: non invio"
            currency = str(row.get("currency") or "").upper()
            if currency != "USD" and value != 0:
                return (f"la voce di costo {kind or '?'} è in {currency or 'una valuta sconosciuta'} "
                        f"({value:g}) e non è sommata al costo d'ingresso: non invio")
            entry_rows += currency == "USD"
        if not entry_rows:
            return ("eToro non ha dato nessuna voce di costo d'ingresso in dollari (solo costi notturni o in "
                    "un'altra valuta): il costo d'ingresso è sconosciuto, non invio")
        return None

    @staticmethod
    def _price_day(value: Any) -> date | None:
        if not isinstance(value, str):
            return None
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(ROME).date()
        except ValueError:
            return None

    # -- display --------------------------------------------------------------------------------

    def describe(self, batch: PreviewBatch) -> list[str]:
        """The previews in Italian: what would be sent, with stop, target and the loss at the stop."""
        lines = []
        for item in batch.previews:
            s, p = item.summary, item.proposal
            if s["tipo"] == "vendita":
                value = f"{s['valore_stimato_usd']:.2f} $" if s.get("valore_stimato_usd") is not None else "n/d"
                profit = f"{s['utile_stimato_usd']:+.2f} $" if s.get("utile_stimato_usd") is not None else "n/d"
                lines.append(f"VENDITA {p.ticker} ({p.etoro_symbol}), posizione {p.position_id}: "
                             f"motivo {p.reason or 'n/d'}; valore stimato {value}, risultato stimato {profit}.")
            else:
                lines.append(
                    f"ACQUISTO {p.ticker} ({p.etoro_symbol}) {s.get('name') or ''}: {s['importo_eur']:.2f} € "
                    f"= {s['importo_usd']:.2f} $ a mercato (ask {s['ask']:g}); "
                    f"stop {s['stop']:g} (-{s['stop_pct']:.2%}); target {s['target']:g} (+{s['target_pct']:.2%}); "
                    f"perdita massima allo stop {s['perdita_max_usd']:.2f} $ (circa {s['perdita_max_eur']:.2f} €); "
                    f"costi stimati d'ingresso {s['costo_ingresso_usd']:.2f} $ ({s['costo_ingresso_pct']:.3%}); "
                    f"strumento {s['regolamento']}.")
            for warning in s.get("avvisi") or []:
                lines.append(f"    avviso: {warning}")
        for item in batch.skipped:
            lines.append(f"SCARTATA {item.proposal.ticker} ({item.proposal.kind}): {item.reason}.")
        if batch.previews:
            lines.append(f"Per inviare tutto, in quest'ordine (prima le vendite), scrivi esattamente "
                         f"{CONFIRM_WORD} entro {_TOKEN_SECONDS} secondi dall'anteprima.")
        return lines

    # -- sending --------------------------------------------------------------------------------

    def send(self, previewed: Sequence[Previewed], *, typed: str | None,
             on_result: Callable[[Previewed, SendResult], None] | None = None,
             on_before_send: Callable[[Previewed], None] | None = None) -> SendReport:
        """Send the previewed orders one by one, sells first, stopping at the first failure.

        ``on_before_send`` runs right before each order leaves, after the confirmation: the caller
        records there that the order is in flight, so that an interruption between the send and the
        outcome can never look like "not sent". If it raises, that order is not sent.
        """
        self._require_demo()
        ordered = sorted(previewed, key=lambda item: item.proposal.kind != "vendita")
        if not ordered:
            return SendReport(results=[])
        if typed == CONFIRM_WORD:
            by = "utente"
        elif typed is None and self.autoconfirm_active():
            by = "automatico (demo)"
        else:
            raise BotError(f"Nessun ordine inviato: per confermare serve scrivere esattamente {CONFIRM_WORD}.")
        for item in ordered:
            self._log("conferma", id=item.proposal.id, by=by,
                      nota="confermato in automatico (demo)" if by != "utente" else "confermato dall'utente")
        report = SendReport(results=[])
        for item in ordered:
            self._require_demo()
            result = self._send_one(item, on_before_send)
            report.results.append(result)
            if on_result is not None:
                on_result(item, result)
            if result.outcome == "filled" and result.ok and not result.anomaly:
                continue
            if result.anomaly:
                report.anomaly = result.message
            report.aborted = report.aborted or (
                f"Fermo il giro dopo {item.proposal.id}: {result.message}")
            break
        return report

    def _send_one(self, item: Previewed, on_before_send: Callable[[Previewed], None] | None = None
                  ) -> SendResult:
        p = item.proposal
        self._log("invio", id=p.id, tipo=p.kind, ticker=p.ticker)
        if on_before_send is not None:
            on_before_send(item)
        try:
            if item.ticket is not None:
                raw = self._desk.submit(item._token, ticket=item.ticket)
            else:
                raw = self._desk.submit_close(item._token)
        except (GuardError, EtoroError) as exc:
            # Raised before anything was sent (the desk turns a failed send into an answer): safe to retry later.
            rule = exc.rule if isinstance(exc, GuardError) else ""
            rule = rule or "broker"
            text = _message(exc)
            self._safe_log("errore", id=p.id, tipo=p.kind, rule=rule, messaggio=text, inviato=False)
            if rule == "token_expired":
                text = (f"il codice di conferma è scaduto (vale {_TOKEN_SECONDS} secondi): nessun altro ordine "
                        "è partito. Rilancia 'esegui' e conferma più in fretta")
            return SendResult(proposal=p, outcome="non inviato", ok=False, sent=False, anomaly=False,
                              message=text)
        outcome = str(raw.get("outcome") or "unknown")
        filled = outcome == "filled" and raw.get("ok") is True and raw.get("uncertain") is not True
        positions = [dict(r) for r in raw.get("positions") or [] if isinstance(r, Mapping)]
        closed = [dict(r) for r in raw.get("closed") or [] if isinstance(r, Mapping)]
        if filled and p.kind == "acquisto" and not any(isinstance(r.get("position_id"), int) for r in positions):
            filled = False
            message = "ordine eseguito ma senza numero di posizione: non posso seguirla"
        else:
            message = str(raw.get("message") or outcome)
        anomaly = not filled and outcome not in _FAILED
        result = SendResult(
            proposal=p, outcome=outcome, ok=filled, sent=True, anomaly=anomaly, message=message,
            order_id=raw.get("order_id"), request_id=raw.get("request_id"), positions=positions,
            closed=closed, proceeds=_number(raw.get("proceeds")))
        self._safe_log("esito", id=p.id, tipo=p.kind, ticker=p.ticker, outcome=outcome, ok=filled,
                       anomalia=anomaly, order_id=result.order_id, request_id=result.request_id,
                       position_ids=[r.get("position_id") for r in positions], messaggio=message,
                       stato=raw.get("status"))
        return result
