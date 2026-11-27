"""DemoExecutor: the only door from the bot to the OrderDesk (docs/BOT_SPEC.md sections 9.1-9.3).

Everything runs against a fake desk that records its calls: nothing here reaches eToro.
"""

from __future__ import annotations

import json
from datetime import date

import pytest

from tradingagents.bot.config import UNIVERSE, BotConfig, BotError
from tradingagents.bot.executor import DemoExecutor, ExecContext as _ExecContext
from tradingagents.bot.journal import Journal
from tradingagents.bot.proposals import Proposal, make_id
from tradingagents.broker.orders import GuardError

TODAY = date(2026, 11, 27)
SIGNAL = date(2026, 11, 26)
EURUSD = 1.10
BY_YAHOO = {i.yahoo: i for i in UNIVERSE}


def ExecContext(**kw):  # noqa: N802
    """The executor's context; eToro's own EUR/USD defaults to the rate given (set it to override)."""
    kw.setdefault("etoro_eurusd", kw.get("eurusd"))
    return _ExecContext(**kw)


@pytest.fixture(autouse=True)
def _bot_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADINGAGENTS_BOT_DIR", str(tmp_path / "bot"))
    monkeypatch.delenv("ETORO_API_KEY", raising=False)  # the real .env is loaded on import: never use it here
    monkeypatch.delenv("ETORO_USER_KEY", raising=False)


class FakeDesk:
    """Duck-typed OrderDesk: previews and sends nothing anywhere, records every call."""

    def __init__(self, environment="demo", *, live_positions=(), ask=100.0, settlement="real",
                 cost_pct=0.0005, protection=True, rate_date="2026-11-27T08:30:00Z", cost_items=None,
                 warnings=(), waiting_orders=None, eurusd_mid=1.10):
        self.environment = environment
        self.eurusd_mid = eurusd_mid
        self.quotes = 0
        self.max_order_usd = 400.0
        self.cost_items = cost_items
        self.warnings = list(warnings)
        self.waiting_orders = waiting_orders
        self.order_statuses: list = []
        self.live_positions = list(live_positions)
        self.ask = ask
        self.settlement = settlement
        self.cost_pct = cost_pct
        self.protection = protection
        self.rate_date = rate_date
        self.calls: list[tuple] = []
        self.open_results: list = []
        self.close_results: list = []
        self._count = 0

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]

    def positions(self):
        self.calls.append(("positions",))
        return {"positions": [dict(p) for p in self.live_positions], "cash": {"available": 5000.0}}

    def preview(self, ticket):
        self.calls.append(("preview", ticket))
        self._count += 1
        amount, ask = ticket.amount_usd, self.ask
        stop = round(ask * (1 - ticket.stop_loss_pct), 4)
        target = round(ask * (1 + ticket.take_profit_pct), 4)
        out = {
            "kind": "open", "confirm_token": f"tok-open-{self._count}", "settlement": self.settlement,
            "price": {"bid": ask - 0.1, "ask": ask, "date": self.rate_date, "quote_type": "realtime"},
            "costs": {"entry_cost_usd": amount * self.cost_pct,
                      "items": self.cost_items if self.cost_items is not None else [
                          {"type": "marketSpread", "label": "spread", "value": amount * self.cost_pct,
                           "currency": "USD", "recurring": False}]},
            "amount_usd": amount, "warnings": list(self.warnings), "ticket": ticket.to_dict(),
            "instrument": {"symbol": ticket.symbol, "name": "ETF di prova"},
            "order": {"amount": amount, "stopLossRate": stop, "takeProfitRate": target},
        }
        if self.waiting_orders is not None:
            out["waiting_orders"] = self.waiting_orders
        if self.protection:
            out["protection"] = {"stop_loss_pct": ticket.stop_loss_pct, "take_profit_pct": ticket.take_profit_pct,
                                 "stop_loss_rate": stop, "take_profit_rate": target,
                                 "max_loss_usd": amount * (ask - stop) / ask}
        return out

    def submit(self, token, *, ticket=None):
        self.calls.append(("submit", token, ticket))
        if self.open_results:
            item = self.open_results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return filled_open()

    def eurusd_quote(self):
        self.quotes += 1
        if self.eurusd_mid is None:
            raise GuardError("eToro non fornisce ora una quotazione EUR/USD.", rule="no_price")
        return {"instrument_id": 1, "bid": self.eurusd_mid, "ask": self.eurusd_mid, "mid": self.eurusd_mid}

    def order_status(self, order_id=None, *, reference_id=None):
        self.calls.append(("order_status", order_id, reference_id))
        if self.order_statuses:
            item = self.order_statuses.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return {"ok": False, "outcome": "unknown", "final": False, "message": "non trovato"}

    def preview_close(self, position_id, *, units=None):
        self.calls.append(("preview_close", position_id))
        row = next((p for p in self.live_positions if p["position_id"] == position_id), None)
        if row is None:
            raise GuardError("La posizione non è tra le aperte.", rule="position")
        self._count += 1
        return {"kind": "close", "confirm_token": f"tok-close-{self._count}", "position_id": position_id,
                "instrument": {"instrument_id": row["instrument_id"], "symbol": "X", "name": "ETF di prova"},
                "price": {"bid": 99.0, "ask": 99.1, "date": self.rate_date}, "full_close": True,
                "estimated_value_usd": row.get("value"), "estimated_profit_usd": 5.0, "warnings": []}

    def submit_close(self, token):
        self.calls.append(("submit_close", token))
        if self.close_results:
            item = self.close_results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return filled_close()


def filled_open(position_id=9001, order_id=777, units=1.5, price=100.0, amount=330.0):
    return {"ok": True, "outcome": "filled", "uncertain": False, "sent": True, "order_id": order_id,
            "request_id": "req-1", "status": "eseguito", "message": "Ordine eseguito.",
            "positions": [{"position_id": position_id, "units": units, "avg_price": price,
                           "invested_usd": amount}]}


def filled_close(rate=101.0, proceeds=330.0):
    return {"ok": True, "outcome": "filled", "uncertain": False, "sent": True, "order_id": 888,
            "request_id": "req-2", "message": "Chiusura eseguita.", "proceeds": proceeds,
            "closed": [{"position_id": 9001, "rate": rate, "amount": proceeds}]}


def outcome(kind, **extra):
    base = {"ok": False, "uncertain": False, "sent": True, "order_id": 5, "request_id": "r", "positions": [],
            "message": f"esito {kind}"}
    base.update(extra, outcome=kind)
    return base


def buy(ticker="CSPX.L", size=300.0, sl=0.026, tp=0.05, close=100.0) -> Proposal:
    inst = BY_YAHOO[ticker]
    return Proposal(id=make_id("acquisto", SIGNAL, ticker), kind="acquisto", ticker=ticker,
                    instrument_id=inst.instrument_id, etoro_symbol=inst.etoro_symbol, signal_date=SIGNAL,
                    signal_close=close, size_eur=size, sl_pct=sl, tp_pct=tp, reason="prova")


def sell(position_id=9001, ticker="CSPX.L", close=101.0) -> Proposal:
    inst = BY_YAHOO[ticker]
    return Proposal(id=make_id("vendita", SIGNAL, ticker, position_id), kind="vendita", ticker=ticker,
                    instrument_id=inst.instrument_id, etoro_symbol=inst.etoro_symbol, signal_date=SIGNAL,
                    signal_close=close, size_eur=300.0, position_id=position_id, reason="media")


def bot_position(position_id=9001, ticker="CSPX.L", cost=300.0):
    inst = BY_YAHOO[ticker]
    return {"position_id": position_id, "order_id": 1, "ticker": ticker, "instrument_id": inst.instrument_id,
            "entry_date": "2026-11-20", "signal_date": "2026-11-19", "open_rate": 100.0, "units": 3.0,
            "cost_eur": cost, "sl_rate": 97.4, "tp_rate": 105.0, "bars_held": 3}


def live_row(position_id=9001, ticker="CSPX.L", value=330.0):
    inst = BY_YAHOO[ticker]
    return {"position_id": position_id, "instrument_id": inst.instrument_id, "symbol": inst.etoro_symbol,
            "value": value, "profit": value - 300.0, "units": 3.0, "open_rate": 100.0}


def context(positions=(), **kw) -> ExecContext:
    return ExecContext(bot_positions={p["position_id"]: p for p in positions}, eurusd=EURUSD, today=TODAY, **kw)


def make(desk=None, config=None):
    desk = desk or FakeDesk()
    journal = Journal()
    return DemoExecutor(desk, journal, config or BotConfig()), desk, journal


def events(journal) -> list[dict]:
    if not journal.path.exists():
        return []
    return [json.loads(line) for line in journal.path.read_text(encoding="utf-8").splitlines()]


# ---------------------------------------------------------------------------
# demo only
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("environment", ["real", None, "", "Demo", "demo "])
def test_a_desk_that_is_not_demo_is_refused_at_construction(environment):
    desk = FakeDesk(environment)
    with pytest.raises(BotError):
        DemoExecutor(desk, Journal(), BotConfig())
    assert desk.calls == []


@pytest.mark.unit
def test_an_environment_that_changes_later_is_refused_at_every_call():
    executor, desk, _ = make()
    preview = executor.preview_all([buy()], context())
    assert len(preview.previews) == 1
    desk.environment = "real"
    desk.calls.clear()
    with pytest.raises(BotError):
        executor.positions()
    with pytest.raises(BotError):
        executor.preview_all([buy()], context())
    with pytest.raises(BotError):
        executor.send(preview.previews, typed="CONFERMO")
    assert desk.calls == []


@pytest.mark.unit
def test_the_environment_can_change_between_two_sends_and_the_second_is_not_sent():
    executor, desk, _ = make()
    batch = executor.preview_all([buy("CSPX.L"), buy("EXS1.DE")], context())
    assert len(batch.previews) == 2

    def switch(previewed, result):
        desk.environment = "real"

    with pytest.raises(BotError):
        executor.send(batch.previews, typed="CONFERMO", on_result=switch)
    assert desk.names().count("submit") == 1


@pytest.mark.unit
def test_the_executor_exposes_no_generic_way_to_send_or_reach_the_client():
    executor, _, _ = make()
    public = {name for name in dir(executor) if not name.startswith("_")}
    assert public == {"preview_all", "send", "positions", "describe", "order_status", "from_env", "config",
                      "require_safe_order_cap", "autoconfirm_active", "etoro_eurusd"}
    for name in ("client", "desk", "create_order", "close_position", "submit", "preview", "raw"):
        assert not hasattr(executor, name)


# ---------------------------------------------------------------------------
# confirmation
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("typed", [None, "", "confermo", "Confermo", "CONFERMO ", " CONFERMO", "SI", "OK", "CHIUDI"])
def test_nothing_is_sent_without_the_exact_word(typed):
    executor, desk, journal = make()
    desk.live_positions = [live_row()]
    batch = executor.preview_all([sell(), buy()], context([bot_position()]))
    assert batch.previews
    with pytest.raises(BotError):
        executor.send(batch.previews, typed=typed)
    assert "submit" not in desk.names() and "submit_close" not in desk.names()
    assert not [e for e in events(journal) if e["event"] in ("conferma", "invio")]


@pytest.mark.unit
def test_the_exact_word_sends_sells_first_then_buys_one_by_one():
    desk = FakeDesk(live_positions=[live_row()])
    executor, _, journal = make(desk)
    batch = executor.preview_all([buy("EXS1.DE"), sell(), buy("IUSN.DE")], context([bot_position()]))
    assert [p.proposal.kind for p in batch.previews] == ["vendita", "acquisto", "acquisto"]
    report = executor.send(batch.previews, typed="CONFERMO")
    assert [r.outcome for r in report.results] == ["filled"] * 3
    sends = [n for n in desk.names() if n in ("submit", "submit_close")]
    assert sends == ["submit_close", "submit", "submit"]
    assert report.aborted is None and report.anomaly is None
    kinds = [e["event"] for e in events(journal)]
    assert kinds.count("conferma") == 3 and kinds.count("invio") == 3 and kinds.count("esito") == 3
    conferma = [e for e in events(journal) if e["event"] == "conferma"][0]
    assert conferma["by"] == "utente"


@pytest.mark.unit
def test_submit_receives_the_previewed_ticket_and_token_untouched():
    executor, desk, _ = make()
    batch = executor.preview_all([buy()], context())
    executor.send(batch.previews, typed="CONFERMO")
    preview_call = next(c for c in desk.calls if c[0] == "preview")
    submit_call = next(c for c in desk.calls if c[0] == "submit")
    assert submit_call[1] == "tok-open-1"
    assert submit_call[2] is preview_call[1]


@pytest.mark.unit
def test_automatic_confirmation_needs_the_configuration_and_is_journaled(monkeypatch):
    monkeypatch.setenv("BOT_DEMO_AUTOCONFERMA", "1")
    config = BotConfig(autoconfirm=True)
    executor, desk, journal = make(config=config)
    batch = executor.preview_all([buy()], context())
    report = executor.send(batch.previews, typed=None)
    assert report.results[0].outcome == "filled"
    conferma = [e for e in events(journal) if e["event"] == "conferma"][0]
    assert "automatico" in conferma["by"]


@pytest.mark.unit
def test_without_the_auto_option_none_is_not_a_confirmation():
    executor, desk, _ = make(config=BotConfig(autoconfirm=False))
    batch = executor.preview_all([buy()], context())
    with pytest.raises(BotError):
        executor.send(batch.previews, typed=None)
    assert "submit" not in desk.names()


@pytest.mark.unit
def test_an_expired_token_aborts_the_batch_and_nothing_else_is_sent():
    desk = FakeDesk()
    desk.open_results = [GuardError("Il codice di conferma è scaduto.", rule="token_expired")]
    executor, _, journal = make(desk)
    batch = executor.preview_all([buy("CSPX.L"), buy("EXS1.DE")], context())
    report = executor.send(batch.previews, typed="CONFERMO")
    assert desk.names().count("submit") == 1
    assert report.aborted and "scadut" in report.aborted
    assert report.results[0].sent is False and report.results[0].outcome == "non inviato"
    assert any(e["event"] == "errore" and e.get("rule") == "token_expired" for e in events(journal))


@pytest.mark.unit
def test_any_other_guard_failure_at_submit_stops_the_batch():
    desk = FakeDesk()
    desk.open_results = [GuardError("Il prezzo si è mosso.", rule="price_moved")]
    executor, _, _ = make(desk)
    batch = executor.preview_all([buy("CSPX.L"), buy("EXS1.DE")], context())
    report = executor.send(batch.previews, typed="CONFERMO")
    assert desk.names().count("submit") == 1
    assert report.aborted and not report.anomaly


# ---------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_a_filled_result_reaches_the_callback_with_its_ids():
    executor, _, _ = make()
    batch = executor.preview_all([buy()], context())
    seen = []
    executor.send(batch.previews, typed="CONFERMO", on_result=lambda pv, res: seen.append((pv, res)))
    (previewed, result), = seen
    assert result.outcome == "filled" and result.ok
    assert result.order_id == 777 and [p["position_id"] for p in result.positions] == [9001]
    assert previewed.summary["stop"] == pytest.approx(97.4)
    assert previewed.summary["target"] == pytest.approx(105.0)


@pytest.mark.unit
@pytest.mark.parametrize("kind", ["rejected", "canceled", "expired"])
def test_a_definite_failure_stops_the_batch_without_an_anomaly(kind):
    desk = FakeDesk()
    desk.open_results = [outcome(kind)]
    executor, _, journal = make(desk)
    batch = executor.preview_all([buy("CSPX.L"), buy("EXS1.DE")], context())
    report = executor.send(batch.previews, typed="CONFERMO")
    assert desk.names().count("submit") == 1
    assert report.anomaly is None and report.aborted
    assert [e["outcome"] for e in events(journal) if e["event"] == "esito"] == [kind]


@pytest.mark.unit
@pytest.mark.parametrize("kind", ["unknown", "pending", "partially_filled"])
def test_an_uncertain_result_is_an_anomaly_and_stops_the_batch(kind):
    desk = FakeDesk()
    desk.open_results = [outcome(kind, ok=kind != "unknown", uncertain=kind != "partially_filled")]
    executor, _, _ = make(desk)
    batch = executor.preview_all([buy("CSPX.L"), buy("EXS1.DE")], context())
    report = executor.send(batch.previews, typed="CONFERMO")
    assert desk.names().count("submit") == 1
    assert report.anomaly and report.results[-1].anomaly


# ---------------------------------------------------------------------------
# what is checked before the preview
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_the_ticket_carries_the_note_the_stop_and_the_conservative_usd_amount():
    executor, desk, _ = make()
    proposal = buy(size=300.0, sl=0.026, tp=0.05)
    executor.preview_all([proposal], context())
    ticket = next(c for c in desk.calls if c[0] == "preview")[1]
    assert ticket.symbol == "CSPX.L" and ticket.instrument_id == 3434
    assert ticket.amount_usd == pytest.approx(300.0 * EURUSD * (1 - 0.02))
    assert ticket.units is None
    assert ticket.stop_loss_pct == 0.026 and ticket.take_profit_pct == 0.05
    assert ticket.note == f"bot-bollinger {proposal.id}"


@pytest.mark.unit
def test_a_cfd_is_skipped_and_journaled():
    executor, desk, journal = make(FakeDesk(settlement="cfd"))
    batch = executor.preview_all([buy()], context())
    assert batch.previews == []
    assert "reale" in batch.skipped[0].reason
    assert any(e["event"] == "scartato" for e in events(journal))
    assert executor.send(batch.previews, typed="CONFERMO").results == []
    assert "submit" not in desk.names()


@pytest.mark.unit
@pytest.mark.parametrize("pct, allowed", [(0.0020, True), (0.0021, False), (0.0100, False), (0.0, True)])
def test_the_entry_cost_ceiling_is_two_tenths_of_a_percent(pct, allowed):
    executor, _, journal = make(FakeDesk(cost_pct=pct))
    batch = executor.preview_all([buy()], context())
    assert bool(batch.previews) is allowed
    if not allowed:
        assert "costo" in batch.skipped[0].reason
        assert any(e["event"] == "scartato" for e in events(journal))


@pytest.mark.unit
def test_unknown_costs_are_not_assumed_to_be_small():
    desk = FakeDesk()
    original = desk.preview

    def no_costs(ticket):
        out = original(ticket)
        out["costs"] = None
        return out

    desk.preview = no_costs
    executor, _, _ = make(desk)
    batch = executor.preview_all([buy()], context())
    assert batch.previews == [] and "costi" in batch.skipped[0].reason


@pytest.mark.unit
def test_a_preview_without_stop_and_target_is_skipped():
    executor, _, _ = make(FakeDesk(protection=False))
    batch = executor.preview_all([buy()], context())
    assert batch.previews == [] and "stop" in batch.skipped[0].reason.lower()


@pytest.mark.unit
@pytest.mark.parametrize("ask, skipped", [(97.4, True), (96.0, True), (105.0, True), (110.0, True),
                                          (97.5, False), (100.0, False), (104.9, False)])
def test_the_opening_gap_guard(ask, skipped):
    executor, _, _ = make(FakeDesk(ask=ask))
    batch = executor.preview_all([buy(close=100.0, sl=0.026, tp=0.05)], context())
    assert bool(batch.skipped) is skipped
    if skipped:
        assert "salto in apertura" in batch.skipped[0].reason


@pytest.mark.unit
def test_a_price_that_is_not_from_today_means_the_instrument_is_not_trading():
    executor, _, _ = make(FakeDesk(rate_date="2026-11-26T16:30:00Z"))
    batch = executor.preview_all([buy()], context())
    assert batch.previews == [] and "oggi" in batch.skipped[0].reason


@pytest.mark.unit
def test_the_budget_cap_is_rechecked_with_the_live_positions():
    positions = [bot_position(9001, "CSPX.L", 300.0), bot_position(9002, "EXS1.DE", 300.0)]
    desk = FakeDesk(live_positions=[live_row(9001, "CSPX.L", 400.0), live_row(9002, "EXS1.DE", 400.0)])
    executor, _, journal = make(desk)
    batch = executor.preview_all([buy("IUSN.DE", size=300.0)], context(positions))
    # worth 400 USD each at 1.10 * 0.98 -> about 371 EUR each: 743 + 300 > 1000
    assert batch.exposure_eur == pytest.approx(2 * 400.0 / (EURUSD * 0.98))
    assert batch.previews == [] and "tetto" in batch.skipped[0].reason
    assert "preview" not in desk.names()
    assert any(e["event"] == "scartato" for e in events(journal))


@pytest.mark.unit
def test_the_cap_counts_the_orders_accepted_earlier_in_the_same_batch():
    positions = [bot_position(9001, "CSPX.L", 300.0)]
    desk = FakeDesk(live_positions=[live_row(9001, "CSPX.L", 600.0)])  # worth about 557 EUR
    executor, _, _ = make(desk)
    batch = executor.preview_all([buy("EXS1.DE", size=300.0), buy("IUSN.DE", size=300.0)], context(positions))
    # 557 held + 300 fits, the second 300 would pass 1000
    assert [p.proposal.ticker for p in batch.previews] == ["EXS1.DE"]
    assert "tetto" in batch.skipped[0].reason
    assert sum(p.proposal.size_eur for p in batch.previews) + batch.exposure_eur <= 1000.0 + 1e-6


@pytest.mark.unit
def test_buys_beyond_the_position_limit_or_on_a_held_instrument_are_skipped():
    positions = [bot_position(9001, "CSPX.L"), bot_position(9002, "EXS1.DE"), bot_position(9003, "IUSN.DE")]
    desk = FakeDesk(live_positions=[live_row(9001, "CSPX.L", 300.0), live_row(9002, "EXS1.DE", 300.0),
                                    live_row(9003, "IUSN.DE", 300.0)])
    executor, _, _ = make(desk)
    batch = executor.preview_all([buy("VGWD.DE", size=100.0), buy("CSPX.L", size=100.0)], context(positions))
    assert batch.previews == [] and len(batch.skipped) == 2
    reasons = " ".join(s.reason for s in batch.skipped)
    assert "posizioni" in reasons and "già" in reasons


@pytest.mark.unit
def test_a_sell_frees_its_slot_for_a_buy_in_the_same_batch():
    positions = [bot_position(9001, "CSPX.L"), bot_position(9002, "EXS1.DE"), bot_position(9003, "IUSN.DE")]
    desk = FakeDesk(live_positions=[live_row(9001, "CSPX.L", 300.0), live_row(9002, "EXS1.DE", 300.0),
                                    live_row(9003, "IUSN.DE", 300.0)])
    executor, _, _ = make(desk)
    batch = executor.preview_all([sell(9001, "CSPX.L"), buy("VGWD.DE", size=100.0)], context(positions))
    assert [p.proposal.kind for p in batch.previews] == ["vendita", "acquisto"]


@pytest.mark.unit
def test_sells_only_for_positions_in_the_bot_state():
    desk = FakeDesk(live_positions=[live_row(4242, "CSPX.L", 330.0)])  # exists on eToro, not the bot's
    executor, _, journal = make(desk)
    batch = executor.preview_all([sell(4242)], context([bot_position(9001)]))
    assert batch.previews == [] and "non è del bot" in batch.skipped[0].reason
    assert "preview_close" not in desk.names()
    assert any(e["event"] == "scartato" for e in events(journal))


@pytest.mark.unit
def test_a_sell_whose_position_belongs_to_another_instrument_is_refused():
    desk = FakeDesk(live_positions=[live_row(9001, "EXS1.DE", 330.0)])
    executor, _, _ = make(desk)
    batch = executor.preview_all([sell(9001, "CSPX.L")], context([bot_position(9001, "CSPX.L")]))
    assert batch.previews == [] and batch.skipped
    assert "preview_close" not in desk.names()


@pytest.mark.unit
def test_a_sell_for_a_position_no_longer_on_etoro_is_skipped_without_a_preview():
    executor, desk, _ = make(FakeDesk(live_positions=[]))
    batch = executor.preview_all([sell(9001)], context([bot_position(9001)]))
    assert batch.previews == [] and "preview_close" not in desk.names()


@pytest.mark.unit
@pytest.mark.parametrize("edit", [
    {"size_eur": 500.0}, {"size_eur": 50.0}, {"size_eur": float("nan")}, {"sl_pct": 0.2}, {"tp_pct": 0.0},
])
def test_a_hand_edited_proposal_is_revalidated_by_the_executor(edit):
    executor, desk, _ = make()
    proposal = buy()
    edited = Proposal(**{**proposal.__dict__, **edit})
    batch = executor.preview_all([edited], context())
    assert batch.previews == [] and batch.skipped
    assert "preview" not in desk.names()


@pytest.mark.unit
def test_a_proposal_outside_the_universe_is_never_previewed():
    executor, desk, _ = make()
    base = buy()
    foreign = Proposal(**{**base.__dict__, "instrument_id": 1001, "etoro_symbol": "AAPL", "ticker": "AAPL",
                          "id": make_id("acquisto", SIGNAL, "AAPL")})
    batch = executor.preview_all([foreign], context())
    assert batch.previews == [] and "preview" not in desk.names()


@pytest.mark.unit
def test_a_halted_breaker_blocks_buys_and_an_anomaly_blocks_sells_too():
    desk = FakeDesk(live_positions=[live_row(9001)])
    executor, _, _ = make(desk)
    batch = executor.preview_all([sell(), buy("EXS1.DE")], context([bot_position()], halted_reason="drawdown 8%"))
    assert [p.proposal.kind for p in batch.previews] == ["vendita"]
    assert "interruttore" in batch.skipped[0].reason
    batch = executor.preview_all([sell(), buy("EXS1.DE")],
                                 context([bot_position()], halted_reason="ANOMALIA: x", anomaly=True))
    assert batch.previews == [] and len(batch.skipped) == 2


@pytest.mark.unit
def test_no_rate_means_no_buys_but_sells_can_go_on():
    desk = FakeDesk(live_positions=[live_row(9001)])
    executor, _, _ = make(desk)
    ctx = ExecContext(bot_positions={9001: bot_position()}, eurusd=None, today=TODAY)
    batch = executor.preview_all([sell(), buy("EXS1.DE")], ctx)
    assert [p.proposal.kind for p in batch.previews] == ["vendita"]


@pytest.mark.unit
def test_the_description_shows_what_the_user_needs_in_italian():
    executor, _, _ = make()
    batch = executor.preview_all([buy(size=300.0, sl=0.026, tp=0.05)], context())
    text = "\n".join(executor.describe(batch))
    for word in ("CSPX.L", "acquisto", "stop", "target", "perdita massima", "costi", "CONFERMO"):
        assert word.lower() in text.lower()
    assert "tok-open" not in text  # the confirmation token is never shown or logged


@pytest.mark.unit
def test_no_token_ever_reaches_the_journal():
    desk = FakeDesk(live_positions=[live_row(9001)])
    executor, _, journal = make(desk)
    batch = executor.preview_all([sell(), buy()], context([bot_position()]))
    executor.send(batch.previews, typed="CONFERMO")
    assert "tok-" not in journal.path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# M4: an unknown entry cost is never read as zero
# ---------------------------------------------------------------------------


def rows_from(costs: list[dict]) -> list[dict]:
    """The ``items`` the real desk builds from eToro's cost rows (not a hand-made shape)."""
    from tradingagents.broker.orders import _summarize_costs

    return _summarize_costs({"costs": costs})["items"]


def only_skip(batch):
    assert batch.previews == [] and len(batch.skipped) == 1
    return batch.skipped[0]


@pytest.mark.unit
def test_a_costs_block_without_any_row_is_refused():
    desk = FakeDesk(cost_items=[])
    executor, _, _ = make(desk)
    skip = only_skip(executor.preview_all([buy()], context()))
    assert skip.rule == "costi" and "nessuna voce" in skip.reason


@pytest.mark.unit
def test_a_missing_costs_block_is_refused():
    class NoCosts(FakeDesk):
        def preview(self, ticket):
            out = super().preview(ticket)
            del out["costs"]
            return out

    executor, _, _ = make(NoCosts())
    assert only_skip(executor.preview_all([buy()], context())).rule == "costi"


@pytest.mark.unit
def test_the_empty_200_answer_of_the_costs_endpoint_is_refused():
    desk = FakeDesk(cost_items=rows_from([]))  # eToro answered {} -> no rows -> entry_cost_usd 0.0
    executor, _, _ = make(desk)
    assert only_skip(executor.preview_all([buy()], context())).rule == "costi"


@pytest.mark.unit
def test_the_real_shape_with_eur_overnight_rows_at_zero_is_accepted():
    """eToro lists overnightFee rows in EUR, value 0, for EUR-listed ETFs: they must not refuse the buy."""
    rows = rows_from([{"costType": "marketSpread", "value": 0.1, "currency": "USD"},
                      {"costType": "overnightFee", "value": 0.0, "currency": "EUR"},
                      {"costType": "overWeekendFee", "value": 0.0, "currency": "EUR"}])
    executor, _, _ = make(FakeDesk(cost_items=rows))
    batch = executor.preview_all([buy("EXS1.DE")], context())
    assert len(batch.previews) == 1 and batch.skipped == []


@pytest.mark.unit
def test_a_non_recurring_cost_in_another_currency_with_a_value_is_refused():
    rows = rows_from([{"costType": "marketSpread", "value": 0.1, "currency": "USD"},
                      {"costType": "transactionFee", "value": 1.6, "currency": "EUR"}])
    executor, _, _ = make(FakeDesk(cost_items=rows))
    skip = only_skip(executor.preview_all([buy()], context()))
    assert skip.rule == "costi" and "transactionFee" in skip.reason and "EUR" in skip.reason


@pytest.mark.unit
def test_a_non_recurring_cost_in_another_currency_at_zero_is_accepted():
    rows = rows_from([{"costType": "marketSpread", "value": 0.1, "currency": "USD"},
                      {"costType": "transactionFee", "value": 0.0, "currency": "EUR"}])
    executor, _, _ = make(FakeDesk(cost_items=rows))
    assert len(executor.preview_all([buy()], context()).previews) == 1


@pytest.mark.unit
def test_a_cost_row_without_an_amount_is_refused():
    rows = rows_from([{"costType": "marketSpread", "currency": "USD"}])
    executor, _, _ = make(FakeDesk(cost_items=rows))
    assert only_skip(executor.preview_all([buy()], context())).rule == "costi"


# ---------------------------------------------------------------------------
# M1: a waiting order on the same instrument; L3: no price date; L1: duplicates in a batch
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("desk", [
    FakeDesk(waiting_orders=1),
    FakeDesk(warnings=["Su CSPX.L c'è già un ordine in attesa di esecuzione: se credevi che un ordine "
                       "precedente non fosse partito, questo sarebbe un secondo acquisto."]),
], ids=["structured", "warning-only"])
def test_a_waiting_order_on_the_same_instrument_refuses_the_buy(desk):
    executor, _, _ = make(desk)
    skip = only_skip(executor.preview_all([buy()], context()))
    assert skip.rule == "ordine in attesa"


@pytest.mark.unit
def test_zero_waiting_orders_and_unrelated_warnings_do_not_refuse():
    desk = FakeDesk(waiting_orders=0, warnings=["Il prezzo mostrato è ritardato."])
    executor, _, _ = make(desk)
    assert len(executor.preview_all([buy()], context()).previews) == 1


@pytest.mark.unit
@pytest.mark.parametrize("rate_date", [None, "", "ieri", 20261127])
def test_a_price_without_a_readable_date_refuses_the_buy(rate_date):
    executor, _, _ = make(FakeDesk(rate_date=rate_date))
    skip = only_skip(executor.preview_all([buy()], context()))
    assert skip.rule == "prezzo" and "data" in skip.reason


@pytest.mark.unit
def test_two_proposals_on_the_same_ticker_keep_only_the_newest():
    from dataclasses import replace

    old_day = date(2026, 11, 25)
    older = replace(buy("CSPX.L"), signal_date=old_day, id=make_id("acquisto", old_day, "CSPX.L"))
    executor, desk, journal = make()
    batch = executor.preview_all([older, buy("CSPX.L")], context())
    assert [p.proposal.id for p in batch.previews] == [buy("CSPX.L").id]
    assert [(s.proposal.id, s.rule) for s in batch.skipped] == [(older.id, "duplicato")]
    assert desk.names().count("preview") == 1
    assert any(e["event"] == "scartato" and e.get("regola") == "duplicato" for e in events(journal))


@pytest.mark.unit
def test_two_sells_of_the_same_position_keep_only_the_newest():
    from dataclasses import replace

    old_day = date(2026, 11, 25)
    older = replace(sell(), signal_date=old_day, id=make_id("vendita", old_day, "CSPX.L", 9001))
    desk = FakeDesk(live_positions=[live_row()])
    executor, _, _ = make(desk)
    batch = executor.preview_all([older, sell()], context([bot_position()]))
    assert [p.proposal.id for p in batch.previews] == [sell().id]
    assert [s.rule for s in batch.skipped] == ["duplicato"]


# ---------------------------------------------------------------------------
# M2: the exchange rate and the hard ceiling per order
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("rate", [0.84, 1.46, 1.70, 0.0, -1.1, float("nan"), float("inf"), None])
def test_a_rate_outside_the_credible_band_never_sizes_an_order(rate):
    executor, desk, _ = make()
    batch = executor.preview_all([buy()], ExecContext(bot_positions={}, eurusd=rate, today=TODAY))
    assert only_skip(batch).rule == "cambio" and "preview" not in desk.names()


@pytest.mark.unit
@pytest.mark.parametrize("rate", [0.85, 1.10, 1.45])
def test_the_edges_of_the_band_are_inside(rate):
    executor, _, _ = make()
    batch = executor.preview_all([buy()], ExecContext(bot_positions={}, eurusd=rate, today=TODAY))
    assert len(batch.previews) == 1


@pytest.mark.unit
def test_a_rate_that_jumps_more_than_three_percent_from_the_last_accepted_one_is_refused():
    executor, desk, _ = make()
    ctx = ExecContext(bot_positions={}, eurusd=1.10, today=TODAY, last_eurusd=1.06, last_eurusd_day="2026-11-26")
    assert only_skip(executor.preview_all([buy()], ctx)).rule == "cambio"
    ok = ExecContext(bot_positions={}, eurusd=1.10, today=TODAY, last_eurusd=1.08, last_eurusd_day="2026-11-26")
    assert len(executor.preview_all([buy()], ok).previews) == 1


@pytest.mark.unit
def test_an_old_last_rate_does_not_block_a_real_move():
    executor, _, _ = make()
    ctx = ExecContext(bot_positions={}, eurusd=1.10, today=TODAY, last_eurusd=1.00, last_eurusd_day="2026-10-01")
    assert len(executor.preview_all([buy()], ctx).previews) == 1


@pytest.mark.unit
def test_the_hard_ceiling_per_order_holds_even_if_the_rate_check_were_bypassed(monkeypatch):
    from tradingagents.bot import executor as executor_module

    monkeypatch.setattr(executor_module, "fx_problem", lambda *a, **k: None)
    monkeypatch.setattr(executor_module, "fx_cross", lambda yahoo, etoro: (yahoo, None))
    executor, desk, _ = make()
    batch = executor.preview_all([buy(size=300.0)], ExecContext(bot_positions={}, eurusd=1.60, today=TODAY))
    skip = only_skip(batch)
    assert skip.rule == "tetto" and "435" in skip.reason and "preview" not in desk.names()


@pytest.mark.unit
def test_the_exposure_is_not_valued_with_a_rate_that_failed_the_checks():
    position = bot_position(9001, "CSPX.L", 300.0)
    desk = FakeDesk(live_positions=[live_row(9001, "CSPX.L", value=900.0)])  # worth 900 $ at the live price
    executor, _, _ = make(desk)
    bad = executor.preview_all([], ExecContext(bot_positions={9001: position}, eurusd=1.70, today=TODAY))
    assert bad.exposure_eur == pytest.approx(300.0)  # carried at cost, not 900 / (1.70 * 0.98)
    good = executor.preview_all([], ExecContext(bot_positions={9001: position}, eurusd=1.10, today=TODAY))
    assert good.exposure_eur == pytest.approx(900.0 / (1.10 * 0.98))


@pytest.mark.unit
@pytest.mark.parametrize("cap, ok", [(400.0, True), (435.0, True), (435.01, False), (500.0, False),
                                     (100000.0, False)])
def test_the_broker_cap_must_not_exceed_the_hard_ceiling(cap, ok):
    desk = FakeDesk()
    desk.max_order_usd = cap
    executor, _, _ = make(desk)
    if ok:
        executor.require_safe_order_cap()
    else:
        with pytest.raises(BotError, match="ETORO_MAX_ORDER_USD=400"):
            executor.require_safe_order_cap()


@pytest.mark.unit
def test_a_desk_without_a_known_cap_is_refused():
    desk = FakeDesk()
    del desk.max_order_usd
    executor, _, _ = make(desk)
    with pytest.raises(BotError, match="ETORO_MAX_ORDER_USD=400"):
        executor.require_safe_order_cap()


# ---------------------------------------------------------------------------
# M1 / L5: reserved orders count in the exposure and in the slots; the daily limit comes from the state
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_orders_in_flight_count_in_the_exposure_and_hold_a_slot():
    executor, desk, _ = make()
    positions = [bot_position(9001, "CSPX.L", 300.0), bot_position(9002, "EXS1.DE", 300.0)]
    ctx = ExecContext(bot_positions={p["position_id"]: p for p in positions}, eurusd=EURUSD, today=TODAY,
                      reserved_eur=300.0, reserved_tickers=frozenset({"IGLN.L"}))
    batch = executor.preview_all([buy("IUSN.DE")], ctx)
    assert batch.exposure_eur == pytest.approx(900.0)
    assert only_skip(batch).rule == "posizioni"  # 2 positions + 1 order in flight = 3 slots
    assert "preview" not in desk.names()


@pytest.mark.unit
def test_the_exposure_alone_also_stops_a_buy_when_a_slot_is_free():
    executor, desk, _ = make()
    ctx = ExecContext(bot_positions={}, eurusd=EURUSD, today=TODAY, reserved_eur=800.0)
    assert only_skip(executor.preview_all([buy("IUSN.DE")], ctx)).rule == "tetto"


@pytest.mark.unit
def test_the_instrument_of_an_order_in_flight_is_not_bought_again():
    executor, desk, _ = make()
    ctx = ExecContext(bot_positions={}, eurusd=EURUSD, today=TODAY, reserved_eur=300.0,
                      reserved_tickers=frozenset({"CSPX.L"}))
    assert only_skip(executor.preview_all([buy("CSPX.L")], ctx)).rule == "già in posizione"


@pytest.mark.unit
def test_the_daily_limit_counts_what_was_already_sent_today():
    executor, _, _ = make()
    ctx = ExecContext(bot_positions={}, eurusd=EURUSD, today=TODAY, bought_today=3)
    assert only_skip(executor.preview_all([buy("CSPX.L")], ctx)).rule == "limite giornaliero"
    ctx = ExecContext(bot_positions={}, eurusd=EURUSD, today=TODAY, bought_today=2)
    batch = executor.preview_all([buy("CSPX.L"), buy("EXS1.DE")], ctx)
    assert len(batch.previews) == 1 and [s.rule for s in batch.skipped] == ["limite giornaliero"]


# ---------------------------------------------------------------------------
# L4: automatic confirmation is checked again at send time
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_a_config_with_autoconfirm_alone_does_not_confirm(monkeypatch):
    monkeypatch.delenv("BOT_DEMO_AUTOCONFERMA", raising=False)
    executor, desk, _ = make(config=BotConfig(autoconfirm=True))
    batch = executor.preview_all([buy()], context())
    assert executor.autoconfirm_active() is False
    with pytest.raises(BotError):
        executor.send(batch.previews, typed=None)
    assert "submit" not in desk.names()


@pytest.mark.unit
@pytest.mark.parametrize("value", ["0", "true", "", " 1", "11"])
def test_any_other_environment_value_does_not_confirm(monkeypatch, value):
    monkeypatch.setenv("BOT_DEMO_AUTOCONFERMA", value)
    executor, desk, _ = make(config=BotConfig(autoconfirm=True))
    batch = executor.preview_all([buy()], context())
    with pytest.raises(BotError):
        executor.send(batch.previews, typed=None)
    assert "submit" not in desk.names()


@pytest.mark.unit
def test_the_environment_is_read_again_at_every_send(monkeypatch):
    monkeypatch.setenv("BOT_DEMO_AUTOCONFERMA", "1")
    executor, desk, _ = make(config=BotConfig(autoconfirm=True))
    batch = executor.preview_all([buy()], context())
    assert executor.autoconfirm_active() is True
    monkeypatch.setenv("BOT_DEMO_AUTOCONFERMA", "0")
    with pytest.raises(BotError):
        executor.send(batch.previews, typed=None)
    assert "submit" not in desk.names()


@pytest.mark.unit
def test_an_injected_environment_confirms_without_touching_the_process_environment(monkeypatch):
    monkeypatch.delenv("BOT_DEMO_AUTOCONFERMA", raising=False)
    desk = FakeDesk()
    executor = DemoExecutor(desk, Journal(), BotConfig(autoconfirm=True), environ={"BOT_DEMO_AUTOCONFERMA": "1"})
    batch = executor.preview_all([buy()], context())
    assert executor.send(batch.previews, typed=None).results[0].outcome == "filled"


# ---------------------------------------------------------------------------
# H1 at the executor: the in-flight hook runs before the order leaves; a journal failure after it is harmless
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_the_before_send_hook_runs_right_before_each_order_and_a_failing_hook_sends_nothing():
    desk = FakeDesk()
    executor, _, _ = make(desk)
    batch = executor.preview_all([buy("CSPX.L"), buy("EXS1.DE")], context())
    order: list[str] = []

    def before(item):
        order.append(f"before:{item.proposal.ticker}:{desk.names().count('submit')}")

    executor.send(batch.previews, typed="CONFERMO", on_before_send=before)
    assert order == ["before:CSPX.L:0", "before:EXS1.DE:1"]

    desk2 = FakeDesk()
    executor2, _, _ = make(desk2)
    batch2 = executor2.preview_all([buy()], context())

    def broken(item):
        raise OSError("disco pieno")

    with pytest.raises(OSError):
        executor2.send(batch2.previews, typed="CONFERMO", on_before_send=broken)
    assert "submit" not in desk2.names()


@pytest.mark.unit
def test_a_journal_that_fails_after_the_send_does_not_hide_the_result():
    class FlakyJournal(Journal):
        def write(self, phase, event, **fields):
            if event in ("esito", "errore"):
                raise PermissionError("file bloccato")
            return super().write(phase, event, **fields)

    desk = FakeDesk()
    desk.open_results = [filled_open(position_id=9100)]
    executor = DemoExecutor(desk, FlakyJournal(), BotConfig())
    batch = executor.preview_all([buy()], context())
    report = executor.send(batch.previews, typed="CONFERMO")
    assert report.results[0].ok and report.results[0].positions[0]["position_id"] == 9100


@pytest.mark.unit
def test_an_interruption_during_the_send_propagates_untouched():
    desk = FakeDesk()
    desk.open_results = [KeyboardInterrupt()]
    executor, _, _ = make(desk)
    batch = executor.preview_all([buy()], context())
    with pytest.raises(KeyboardInterrupt):
        executor.send(batch.previews, typed="CONFERMO")


# ---------------------------------------------------------------------------
# N3: Yahoo's EUR/USD is cross-checked against eToro's own quote
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_the_executor_reads_eToros_eurusd_mid_read_only_and_none_when_unavailable():
    executor, desk, _ = make(FakeDesk(eurusd_mid=1.0968))
    assert executor.etoro_eurusd() == pytest.approx(1.0968) and desk.calls == []
    assert make(FakeDesk(eurusd_mid=None))[0].etoro_eurusd() is None

    class NoQuote:  # a desk without the method
        environment = "demo"

    assert DemoExecutor(NoQuote(), Journal(), BotConfig()).etoro_eurusd() is None


@pytest.mark.unit
def test_a_bad_yahoo_rate_with_no_saved_rate_is_stopped_by_eToros_quote():
    """Reviewer probe 7: Yahoo says 1.40, the truth is 1.10, there is no previous rate to compare with."""
    executor, desk, _ = make()
    ctx = ExecContext(bot_positions={}, eurusd=1.40, etoro_eurusd=1.10, today=TODAY)
    skip = only_skip(executor.preview_all([buy("CSPX.L"), buy("EXS1.DE"), buy("IGLN.L")][:1], ctx))
    assert skip.rule == "cambio" and "differiscono" in skip.reason and "preview" not in desk.names()


@pytest.mark.unit
def test_without_eToros_quote_there_are_no_buys_but_sells_go_on():
    desk = FakeDesk(live_positions=[live_row()])
    executor, _, _ = make(desk)
    ctx = ExecContext(bot_positions={9001: bot_position()}, eurusd=EURUSD, etoro_eurusd=None, today=TODAY)
    batch = executor.preview_all([sell(), buy("EXS1.DE")], ctx)
    assert [p.proposal.kind for p in batch.previews] == ["vendita"]
    assert [(s.rule, "non è disponibile" in s.reason) for s in batch.skipped] == [("cambio", True)]


@pytest.mark.unit
@pytest.mark.parametrize("etoro, ok", [(1.10, True), (1.1109, True), (1.0895, True), (1.1115, False),
                                       (1.0885, False), (0.5, False), (1.9, False)])
def test_the_two_rates_must_be_within_one_percent(etoro, ok):
    executor, _, _ = make()
    ctx = ExecContext(bot_positions={}, eurusd=1.10, etoro_eurusd=etoro, today=TODAY)
    assert bool(executor.preview_all([buy()], ctx).previews) is ok


@pytest.mark.unit
@pytest.mark.parametrize("yahoo, etoro, used", [(1.10, 1.095, 1.095), (1.095, 1.10, 1.095)])
def test_the_lower_of_the_two_rates_sizes_the_order(yahoo, etoro, used):
    executor, desk, _ = make()
    ctx = ExecContext(bot_positions={}, eurusd=yahoo, etoro_eurusd=etoro, today=TODAY)
    batch = executor.preview_all([buy(size=300.0)], ctx)
    ticket = next(c for c in desk.calls if c[0] == "preview")[1]
    assert ticket.amount_usd == pytest.approx(round(300.0 * used * 0.98, 2))
    assert batch.previews[0].summary["cambio_usato"] == pytest.approx(used)


@pytest.mark.unit
def test_the_exposure_uses_the_lower_rate_of_the_ones_that_passed():
    position = bot_position(9001, "CSPX.L", 300.0)
    desk = FakeDesk(live_positions=[live_row(9001, "CSPX.L", value=900.0)])
    executor, _, _ = make(desk)
    ctx = ExecContext(bot_positions={9001: position}, eurusd=1.10, etoro_eurusd=1.09, today=TODAY)
    assert executor.preview_all([], ctx).exposure_eur == pytest.approx(900.0 / (1.09 * 0.98))
    only_etoro = ExecContext(bot_positions={9001: position}, eurusd=1.70, etoro_eurusd=1.09, today=TODAY)
    assert executor.preview_all([], only_etoro).exposure_eur == pytest.approx(900.0 / (1.09 * 0.98))


@pytest.mark.unit
def test_a_cost_block_with_only_recurring_or_non_usd_rows_is_refused():
    """L-c, reviewer probe costs2: no non-recurring USD row means the entry cost is unknown."""
    for costs in ([{"costType": "overnightFee", "value": 0, "currency": "EUR"}],
                  [{"costType": "transactionFee", "value": 0, "currency": "EUR"}],
                  [{"costType": "overnightFee", "value": 0.0, "currency": "USD"},
                   {"costType": "overWeekendFee", "value": 0.0, "currency": "USD"}]):
        executor, _, _ = make(FakeDesk(cost_items=rows_from(costs)))
        skip = only_skip(executor.preview_all([buy()], context()))
        assert skip.rule == "costi" and "in dollari" in skip.reason
