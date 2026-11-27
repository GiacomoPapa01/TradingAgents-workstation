"""Security regressions of the independent review: orders in flight, pending outcomes, the run lock, the
exchange-rate checks and the confirmation channel (docs/BOT_SPEC.md sections 7, 9 and 10).

Fakes only: no network, no real keys, nothing is ever sent.
"""

from __future__ import annotations

import builtins
import os
from datetime import date, datetime, timezone

import pytest

from tests.test_bot_executor import (
    FakeDesk,
    bot_position,
    filled_open,
    live_row,
    outcome,
)
from tests.test_bot_runner import (
    DAY,
    FOREIGN,
    MORNING,
    UnreadableDesk,
    closed_position,
    loose_config,
    make_fetch,
    read_journal,
    run_decidi,
    run_esegui,
    sample_buy,
    sample_sell,
    state_with,
    stored,
    submits,
    written_proposals,
)
from tradingagents.bot import runner
from tradingagents.bot.config import BotConfig, BotError
from tradingagents.bot.journal import Journal
from tradingagents.bot.lock import RunLock, lock_path
from tradingagents.bot.proposals import write_proposals
from tradingagents.bot.runner import esegui, riattiva, stato
from tradingagents.bot.state import StateStore, is_anomaly, latch_anomaly, load_breaker
from tradingagents.quant.bot_risk import CircuitBreaker, RiskLimits

SENT_AT = datetime(2026, 11, 27, 8, 30, tzinfo=timezone.utc)
AFTER_SEND = "2026-11-27T08:31:00Z"


@pytest.fixture(autouse=True)
def _bot_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADINGAGENTS_BOT_DIR", str(tmp_path / "bot"))
    monkeypatch.delenv("BOT_DEMO_AUTOCONFERMA", raising=False)
    monkeypatch.delenv("ETORO_API_KEY", raising=False)
    monkeypatch.delenv("ETORO_USER_KEY", raising=False)
    monkeypatch.setattr(runner, "_utcnow", lambda: SENT_AT)


def breaker_of(state=None):
    return load_breaker(state or stored(), RiskLimits())


def interrupted_run(proposals=None):
    """The HTTP POST went out and the user pressed Ctrl-C while the bot followed the order."""
    desk = FakeDesk()
    desk.open_results = [KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        run_esegui(desk, [sample_buy("CSPX.L")] if proposals is None else proposals)
    return desk


# ---------------------------------------------------------------------------
# H1: an interrupted send is recorded, counts, and is never sent twice
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_ctrl_c_during_the_send_leaves_an_in_flight_record_and_latches_the_breaker():
    interrupted_run()
    state = stored()
    (flight,) = state.inflight
    assert flight["proposal_id"] == "2026-11-26-A-CSPX.L" and flight["ticker"] == "CSPX.L"
    assert flight["instrument_id"] == 3434 and flight["size_eur"] == 300.0 and flight["kind"] == "acquisto"
    assert flight["sent_utc"] == SENT_AT.isoformat()
    assert state.processed["2026-11-26-A-CSPX.L"]["outcome"] == "inviato"
    assert state.processed["2026-11-26-A-CSPX.L"]["sent"] is True
    assert is_anomaly(breaker_of(state))
    assert state.positions == []


@pytest.mark.unit
def test_after_an_interrupted_send_the_next_run_does_not_send_the_same_order_again():
    interrupted_run()
    again = FakeDesk()
    code, lines, asked, _ = run_esegui(again)
    assert code == 0 and asked == [] and submits(again) == 0 and "preview" not in again.names()
    rewritten = FakeDesk()
    code, *_ = run_esegui(rewritten, [sample_buy("CSPX.L")])  # even if the same proposal is written again
    assert submits(rewritten) == 0


@pytest.mark.unit
def test_the_in_flight_order_counts_in_the_exposure_and_the_slots_until_resolved():
    interrupted_run()
    state = stored()
    assert state.reserved_eur() == 300.0 and state.unresolved()
    lines: list[str] = []
    stato(out=lines.append)
    text = "\n".join(lines)
    assert "ORDINE IN VOLO" in text and "Esposizione: 300.00 EUR" in text


@pytest.mark.unit
def test_the_in_flight_record_is_saved_before_the_order_leaves():
    seen = {}

    class Inspecting(FakeDesk):
        def submit(self, token, *, ticket=None):
            seen["state"] = StateStore().load()
            return super().submit(token, ticket=ticket)

    desk = Inspecting()
    run_esegui(desk, [sample_buy("CSPX.L")])
    before = seen["state"]
    assert [e["ticker"] for e in before.inflight] == ["CSPX.L"]
    assert before.processed["2026-11-26-A-CSPX.L"]["outcome"] == "inviato"
    after = stored()
    assert after.inflight == [] and [p["ticker"] for p in after.positions] == ["CSPX.L"]
    assert after.processed["2026-11-26-A-CSPX.L"]["outcome"] == "filled"


@pytest.mark.unit
def test_an_unexpected_exception_during_the_send_also_latches_and_saves_the_in_flight_order():
    desk = FakeDesk()
    desk.open_results = [RuntimeError("boom")]
    with pytest.raises(RuntimeError):
        run_esegui(desk, [sample_buy("CSPX.L")])
    state = stored()
    assert len(state.inflight) == 1 and is_anomaly(breaker_of(state))


@pytest.mark.unit
def test_a_not_sent_result_leaves_no_in_flight_record_and_the_proposal_stays_available():
    from tradingagents.broker.orders import GuardError

    desk = FakeDesk()
    desk.open_results = [GuardError("scaduto", rule="token_expired")]
    run_esegui(desk, [sample_buy("CSPX.L")])
    state = stored()
    assert state.inflight == [] and state.processed == {} and state.positions == []
    assert not is_anomaly(breaker_of(state))


@pytest.mark.unit
def test_a_journal_failure_right_after_a_filled_send_does_not_lose_the_position():
    """Reviewer probe 2: the journal could not be written after the fill; the state must still be saved."""

    class Flaky(Journal):
        def write(self, phase, event, **fields):
            if event in ("esito", "uscita", "interruttore"):
                raise PermissionError("file bloccato")
            return super().write(phase, event, **fields)

    desk = FakeDesk()
    desk.open_results = [filled_open(position_id=9001)]
    code, *_ = run_esegui(desk, [sample_buy("CSPX.L")], journal=Flaky())
    state = stored()
    assert code == 0 and [p["position_id"] for p in state.positions] == [9001]
    assert state.inflight == [] and state.processed["2026-11-26-A-CSPX.L"]["outcome"] == "filled"
    assert not is_anomaly(breaker_of(state))


@pytest.mark.unit
def test_a_journal_failure_while_latching_an_anomaly_still_saves_the_latch():
    class Flaky(Journal):
        def write(self, phase, event, **fields):
            if event in ("esito", "interruttore"):
                raise PermissionError("file bloccato")
            return super().write(phase, event, **fields)

    desk = FakeDesk()
    desk.open_results = [outcome("unknown", ok=False, uncertain=True)]
    code, *_ = run_esegui(desk, [sample_buy("CSPX.L")], journal=Flaky())
    assert code == 1 and is_anomaly(breaker_of()) and len(stored().pending) == 1


@pytest.mark.unit
def test_an_in_flight_buy_is_adopted_when_exactly_one_new_position_shows_on_the_instrument():
    interrupted_run()
    row = live_row(9500, "CSPX.L", 310.0) | {"opened": AFTER_SEND, "invested": 323.0, "units": 2.9, "open_rate": 101.0}
    desk = FakeDesk(live_positions=[row])
    run_esegui(desk)
    state = stored()
    (pos,) = state.positions
    assert pos["position_id"] == 9500 and pos["ticker"] == "CSPX.L" and pos["cost_eur"] == pytest.approx(300.0)
    assert pos["open_rate"] == 101.0 and pos["units"] == 2.9 and pos["entry_date"] == "2026-11-27"
    assert pos["sl_rate"] == pytest.approx(97.4) and pos["tp_rate"] == pytest.approx(105.0)
    assert state.inflight == []
    assert is_anomaly(breaker_of(state)), "an adopted guess stays latched until the user checks"


@pytest.mark.unit
@pytest.mark.parametrize("rows", [
    [],
    [live_row(9500, "EXS1.DE") | {"opened": AFTER_SEND, "invested": 323.0}],
    [live_row(9500, "CSPX.L") | {"opened": "2026-11-27T08:20:00Z"}],
    [live_row(9500, "CSPX.L") | {"opened": None}],
    [live_row(9500, "CSPX.L") | {"opened": AFTER_SEND, "invested": 323.0}, live_row(9501, "CSPX.L") | {"opened": AFTER_SEND, "invested": 323.0}],
], ids=["no-row", "other-instrument", "too-old", "no-open-time", "two-candidates"])
def test_an_in_flight_buy_that_cannot_be_matched_stays_and_keeps_counting(rows):
    interrupted_run()
    run_esegui(FakeDesk(live_positions=rows))
    state = stored()
    assert state.positions == [] and len(state.inflight) == 1 and state.reserved_eur() == 300.0
    assert is_anomaly(breaker_of(state))


@pytest.mark.unit
def test_an_interrupted_close_is_recorded_and_cleared_when_the_position_is_still_open():
    state_with(bot_position(9001, "CSPX.L", 300.0))
    desk = FakeDesk(live_positions=[live_row(9001, "CSPX.L", 330.0)])
    desk.close_results = [KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        run_esegui(desk, [sample_sell(9001, "CSPX.L")])
    state = stored()
    assert [e["kind"] for e in state.inflight] == ["vendita"] and state.reserved_eur() == 0.0
    assert is_anomaly(breaker_of(state)) and [p["position_id"] for p in state.positions] == [9001]
    run_esegui(FakeDesk(live_positions=[live_row(9001, "CSPX.L", 330.0)]))
    after = stored()
    assert after.inflight == [] and [p["position_id"] for p in after.positions] == [9001]
    assert is_anomaly(breaker_of(after))


def with_desk(desk=None):
    return lambda environ: desk or FakeDesk()


@pytest.mark.unit
def test_riattiva_keeps_unresolved_orders_unless_the_user_also_discards_them():
    interrupted_run()
    lines: list[str] = []
    answers = iter(["RIATTIVA", "no"])
    assert riattiva(input_fn=lambda prompt: next(answers), out=lines.append, desk_factory=with_desk()) == 0
    state = stored()
    assert len(state.inflight) == 1 and not breaker_of(state).halted
    assert any("Ordine senza esito" in line for line in lines)
    run_esegui(FakeDesk())  # the next run latches again because the order is still unresolved
    assert is_anomaly(breaker_of())
    answers = iter(["RIATTIVA", "SCARTO"])
    assert riattiva(input_fn=lambda prompt: next(answers), out=lambda text: None, desk_factory=with_desk()) == 0
    state = stored()
    assert state.inflight == [] and state.reserved_eur() == 0.0 and not breaker_of(state).halted
    run_esegui(FakeDesk())
    assert not is_anomaly(breaker_of())


@pytest.mark.unit
def test_a_wrong_word_in_riattiva_changes_nothing():
    interrupted_run()
    answers = iter(["riattiva"])
    assert riattiva(input_fn=lambda prompt: next(answers), out=lambda text: None, desk_factory=with_desk()) == 1
    assert len(stored().inflight) == 1 and is_anomaly(breaker_of())


# ---------------------------------------------------------------------------
# M1: partial, pending and unknown outcomes keep counting
# ---------------------------------------------------------------------------


UNCLEAR = [
    outcome("partially_filled", ok=True, order_id=5, positions=[{"position_id": 9700, "invested_usd": 150.0}]),
    outcome("pending", ok=True, uncertain=True, order_id=5),
    outcome("unknown", ok=False, uncertain=True, order_id=None, request_id="req-lost"),
]


@pytest.mark.unit
@pytest.mark.parametrize("answer", UNCLEAR, ids=["partial", "pending", "unknown"])
def test_an_unclear_buy_outcome_is_stored_as_pending_and_counts(answer):
    desk = FakeDesk()
    desk.open_results = [dict(answer)]
    code, *_ = run_esegui(desk, [sample_buy("CSPX.L")])
    state = stored()
    assert code == 1 and state.positions == [] and state.inflight == []
    (entry,) = state.pending
    assert entry["ticker"] == "CSPX.L" and entry["instrument_id"] == 3434 and entry["size_eur"] == 300.0
    assert entry["order_id"] == answer["order_id"] and entry["request_id"] == answer["request_id"]
    assert entry["outcome"] == answer["outcome"] and entry["proposal_id"] == "2026-11-26-A-CSPX.L"
    assert state.reserved_eur() == 300.0 and is_anomaly(breaker_of(state))


@pytest.mark.unit
@pytest.mark.parametrize("kind", ["rejected", "canceled", "expired"])
def test_a_final_failure_is_not_pending(kind):
    desk = FakeDesk()
    desk.open_results = [outcome(kind)]
    run_esegui(desk, [sample_buy("CSPX.L")])
    assert stored().pending == [] and stored().reserved_eur() == 0.0


def pending_state():
    desk = FakeDesk()
    desk.open_results = [dict(UNCLEAR[1])]
    run_esegui(desk, [sample_buy("CSPX.L")])


@pytest.mark.unit
def test_a_pending_order_that_turns_out_filled_becomes_a_bot_position():
    pending_state()
    desk = FakeDesk()
    desk.order_statuses = [{"ok": True, "outcome": "filled", "order_id": 5, "final": True,
                            "positions": [{"position_id": 9800, "units": 2.0, "avg_price": 100.5,
                                           "invested_usd": 330.0}]}]
    run_esegui(desk)
    state = stored()
    (pos,) = state.positions
    assert pos["position_id"] == 9800 and pos["order_id"] == 5 and pos["cost_eur"] == pytest.approx(300.0)
    assert pos["open_rate"] == 100.5 and pos["sl_rate"] == pytest.approx(97.4)
    assert state.pending == [] and is_anomaly(breaker_of(state))
    assert ("order_status", 5, None) in desk.calls


@pytest.mark.unit
@pytest.mark.parametrize("kind", ["rejected", "canceled", "expired"])
def test_a_pending_order_that_ends_without_a_position_is_removed(kind):
    pending_state()
    desk = FakeDesk()
    desk.order_statuses = [{"ok": False, "outcome": kind, "order_id": 5, "final": True, "positions": []}]
    run_esegui(desk)
    state = stored()
    assert state.pending == [] and state.positions == [] and state.reserved_eur() == 0.0


@pytest.mark.unit
@pytest.mark.parametrize("status", [
    {"ok": True, "outcome": "pending", "order_id": 5, "final": False, "positions": []},
    {"ok": True, "outcome": "partially_filled", "order_id": 5, "final": True, "positions": []},
    {"ok": False, "outcome": "unknown", "order_id": 5, "final": False, "positions": []},
], ids=["still-pending", "partial", "unknown"])
def test_a_pending_order_still_unclear_stays_pending_with_the_anomaly(status):
    pending_state()
    desk = FakeDesk()
    desk.order_statuses = [status]
    run_esegui(desk)
    state = stored()
    assert len(state.pending) == 1 and state.positions == [] and state.reserved_eur() == 300.0
    assert is_anomaly(breaker_of(state))


@pytest.mark.unit
def test_an_unreadable_status_is_resolved_through_the_live_positions_by_order_number():
    from tradingagents.broker.orders import GuardError

    pending_state()
    row = live_row(9900, "CSPX.L", 305.0) | {"order_id": 5, "opened": AFTER_SEND, "invested": 323.0}
    foreign = live_row(9901, "CSPX.L", 305.0) | {"order_id": 77, "opened": AFTER_SEND, "invested": 323.0}
    desk = FakeDesk(live_positions=[foreign, row])
    desk.order_statuses = [GuardError("non leggibile", rule="x")]
    run_esegui(desk)
    state = stored()
    assert [p["position_id"] for p in state.positions] == [9900] and state.pending == []


@pytest.mark.unit
@pytest.mark.parametrize("row", [
    live_row(9900, "CSPX.L") | {"order_id": 6, "opened": AFTER_SEND, "invested": 323.0},
    live_row(9900, "CSPX.L") | {"order_id": 5, "opened": "2026-09-01T10:00:00Z"},
    live_row(9900, "CSPX.L") | {"order_id": 5},
    live_row(9900, "EXS1.DE") | {"order_id": 5, "opened": AFTER_SEND, "invested": 323.0},
], ids=["other-order", "old-position", "no-open-time", "other-instrument"])
def test_a_live_position_that_does_not_match_the_order_does_not_resolve_it(row):
    from tradingagents.broker.orders import GuardError

    pending_state()
    desk = FakeDesk(live_positions=[row])
    desk.order_statuses = [GuardError("non leggibile", rule="x")]
    run_esegui(desk)
    state = stored()
    assert state.positions == [] and len(state.pending) == 1 and is_anomaly(breaker_of(state))


# ---------------------------------------------------------------------------
# H2: one run at a time
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_the_lock_is_exclusive_and_names_the_way_out(tmp_path):
    first = RunLock(command="esegui")
    first.acquire()
    try:
        content = lock_path().read_text(encoding="utf-8")
        assert f"pid={os.getpid()}" in content and "utc=" in content
        with pytest.raises(BotError) as caught:
            RunLock(command="decidi").acquire()
        message = str(caught.value)
        assert "bot.lock" in message and "cancella a mano" in message and "non lo rimuove da solo" in message
        assert lock_path().exists(), "a busy lock is never broken"
    finally:
        first.release()
    assert not lock_path().exists()
    again = RunLock()
    again.acquire()
    again.release()


@pytest.mark.unit
def test_release_never_removes_a_lock_that_is_not_ours():
    mine = RunLock()
    mine.acquire()
    lock_path().write_text("pid=1\ntoken=somebody-else\n", encoding="utf-8")
    mine.release()
    assert lock_path().exists()


@pytest.mark.unit
def test_the_lock_is_released_after_a_successful_run_of_each_command():
    run_esegui(FakeDesk(), [sample_buy("CSPX.L")])
    assert not lock_path().exists()
    run_decidi(desk=FakeDesk(live_positions=[live_row(9001, "CSPX.L", 300.0)]))
    assert not lock_path().exists()
    riattiva(input_fn=lambda prompt: "RIATTIVA", out=lambda text: None)
    assert not lock_path().exists()


@pytest.mark.unit
def test_the_lock_is_released_after_an_error_and_after_an_interruption():
    with pytest.raises(BotError):
        run_esegui(FakeDesk("real"), [sample_buy("CSPX.L")])
    assert not lock_path().exists()
    interrupted_run([sample_buy("EXS1.DE")])
    assert not lock_path().exists()


@pytest.mark.unit
def test_every_writing_command_refuses_to_start_when_the_lock_exists():
    write_proposals(DAY, [sample_buy("CSPX.L")])
    lock_path().parent.mkdir(parents=True, exist_ok=True)
    lock_path().write_text("pid=1\nutc=2026-11-27T08:00:00+00:00\n", encoding="utf-8")
    desk = FakeDesk()
    with pytest.raises(BotError, match="bot.lock"):
        run_esegui(desk)
    assert desk.calls == [] and not (lock_path().parent / "stato.json").exists()
    with pytest.raises(BotError, match="bot.lock"):
        run_decidi(desk=desk)
    assert desk.calls == []
    with pytest.raises(BotError, match="bot.lock"):
        riattiva(input_fn=lambda prompt: pytest.fail("not asked"), out=lambda text: None)
    lines: list[str] = []
    assert stato(out=lines.append) == 0, "reading the state needs no lock"
    assert lock_path().exists()


@pytest.mark.unit
def test_probe_two_esegui_at_the_same_time_cannot_both_send():
    """Reviewer probe 6: a second esegui started while the first waits for CONFERMO."""
    write_proposals(DAY, [sample_buy("CSPX.L"), sample_buy("EXS1.DE"), sample_buy("IGLN.L")])
    outer, inner = FakeDesk(), FakeDesk()
    outer.open_results = [filled_open(position_id=2001 + i, order_id=21 + i) for i in range(3)]
    errors: list[BotError] = []

    def typed_while_another_run_waits(_prompt):
        try:
            run_esegui(inner)
        except BotError as exc:
            errors.append(exc)
        return "CONFERMO"

    code = esegui(now=MORNING, fetch=make_fetch(MORNING.date()), journal=Journal(), desk_factory=lambda e: outer,
                  config=loose_config(), out=lambda text: None, input_fn=typed_while_another_run_waits)
    assert code == 0 and len(errors) == 1 and "bot.lock" in str(errors[0])
    assert submits(inner) == 0 and inner.calls == []
    assert submits(outer) == 3 and len(stored().positions) == 3


@pytest.mark.unit
def test_a_state_file_changed_by_another_writer_is_not_overwritten():
    store_a, store_b = StateStore(), StateStore()
    state = store_a.load()
    other = store_b.load()
    other.last_decision_date = "2026-11-26"
    store_b.save(other)
    with pytest.raises(BotError, match="cambiato"):
        store_a.save(state)
    assert stored().last_decision_date == "2026-11-26"
    store_a.load()
    store_a.save(store_a.load())  # after a fresh read it may write again


# ---------------------------------------------------------------------------
# M2: the exchange rate
# ---------------------------------------------------------------------------


def fx_fetch(rate):
    def fetch(symbols, start, end):
        import pandas as pd

        idx = pd.bdate_range(end=pd.Timestamp("2026-11-27"), periods=10)
        return {s: pd.DataFrame({"Open": rate, "High": rate, "Low": rate, "Close": rate, "Volume": 0.0}, index=idx)
                for s in symbols if s == "EURUSD=X"}
    return fetch


@pytest.mark.unit
@pytest.mark.parametrize("rate", [1.70, 0.5, 0.84])
def test_probe_a_bogus_rate_in_the_morning_sends_nothing(rate):
    desk = FakeDesk()
    code, lines, asked, _ = run_esegui(desk, [sample_buy("CSPX.L"), sample_buy("EXS1.DE")], fetch=fx_fetch(rate))
    assert code == 0 and asked == [] and submits(desk) == 0 and "preview" not in desk.names()
    assert any("Cambio" in line for line in lines)
    assert stored().last_eurusd is None, "a rate that failed the checks is never saved"


@pytest.mark.unit
def test_a_rate_that_jumps_more_than_three_percent_since_the_last_run_sends_nothing():
    state_with(last_eurusd=1.00, last_eurusd_date="2026-11-26")
    desk = FakeDesk()
    code, lines, asked, _ = run_esegui(desk, [sample_buy("CSPX.L")], fetch=fx_fetch(1.10))
    assert submits(desk) == 0 and asked == []
    assert stored().last_eurusd == 1.00


@pytest.mark.unit
def test_a_normal_rate_is_used_and_saved_with_its_date():
    state_with(last_eurusd=1.09, last_eurusd_date="2026-11-26")
    desk = FakeDesk()
    code, *_ = run_esegui(desk, [sample_buy("CSPX.L")], fetch=fx_fetch(1.10))
    state = stored()
    assert code == 0 and submits(desk) == 1
    assert state.last_eurusd == pytest.approx(1.10) and state.last_eurusd_date == "2026-11-27"
    amount = next(c for c in desk.calls if c[0] == "preview")[1].amount_usd
    assert amount == pytest.approx(300.0 * 1.10 * 0.98)


@pytest.mark.unit
def test_the_evening_decision_refuses_a_bogus_rate_and_writes_nothing():
    with pytest.raises(BotError, match="EUR/USD"):
        run_decidi(fetch=fx_fetch_all(1.70))
    assert not (lock_path().parent / "proposte-2026-11-26.json").exists()
    state_with(last_eurusd=1.00, last_eurusd_date="2026-11-25")
    with pytest.raises(BotError, match="EUR/USD"):
        run_decidi(fetch=fx_fetch_all(1.10))


def fx_fetch_all(rate):
    base = make_fetch()

    def fetch(symbols, start, end):
        out = dict(base(symbols, start, end))
        if "EURUSD=X" in out:
            out["EURUSD=X"] = out["EURUSD=X"].assign(Open=rate, High=rate, Low=rate, Close=rate)
        return out
    return fetch


@pytest.mark.unit
def test_the_evening_decision_saves_the_rate_it_used_with_the_date():
    run_decidi()
    state = stored()
    assert state.last_eurusd == pytest.approx(1.10) and state.last_eurusd_date == "2026-11-26"


@pytest.mark.unit
@pytest.mark.parametrize("cap", [500.0, 100000.0, 435.5])
def test_esegui_refuses_a_broker_cap_above_the_hard_ceiling(cap):
    desk = FakeDesk()
    desk.max_order_usd = cap
    write_proposals(DAY, [sample_buy("CSPX.L")])
    with pytest.raises(BotError, match="ETORO_MAX_ORDER_USD=400"):
        run_esegui(desk)
    assert desk.calls == [] and not (lock_path().parent / "stato.json").exists()


@pytest.mark.unit
def test_esegui_with_the_real_desk_refuses_the_default_cap_of_500(tmp_path):
    from tests.test_broker_orders import make_desk

    desk, fake, _ = make_desk(tmp_path)
    assert desk.max_order_usd == 500.0
    write_proposals(DAY, [sample_buy("CSPX.L")])
    with pytest.raises(BotError, match="ETORO_MAX_ORDER_USD=400"):
        esegui(now=MORNING, config=BotConfig(), desk_factory=lambda e: desk, out=lambda t: None,
               input_fn=lambda p: "CONFERMO")
    assert fake.calls == []


# ---------------------------------------------------------------------------
# L4: who can confirm
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_a_piped_stdin_cannot_confirm_an_order(monkeypatch):
    monkeypatch.setattr(runner, "_interactive", lambda: False)
    monkeypatch.setattr(builtins, "input", lambda prompt="": pytest.fail("must not read from a pipe"))
    desk = FakeDesk()
    write_proposals(DAY, [sample_buy("CSPX.L")])
    with pytest.raises(BotError, match="terminale interattivo"):
        esegui(now=MORNING, fetch=make_fetch(MORNING.date()), journal=Journal(), desk_factory=lambda e: desk,
               config=BotConfig(), out=lambda text: None)
    assert submits(desk) == 0


@pytest.mark.unit
def test_an_interactive_terminal_can_confirm(monkeypatch):
    monkeypatch.setattr(runner, "_interactive", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda prompt="": "CONFERMO")
    desk = FakeDesk()
    write_proposals(DAY, [sample_buy("CSPX.L")])
    code = esegui(now=MORNING, fetch=make_fetch(MORNING.date()), journal=Journal(), desk_factory=lambda e: desk,
                  config=BotConfig(), out=lambda text: None)
    assert code == 0 and submits(desk) == 1


@pytest.mark.unit
def test_preview_only_needs_no_terminal(monkeypatch):
    monkeypatch.setattr(runner, "_interactive", lambda: False)
    desk = FakeDesk()
    write_proposals(DAY, [sample_buy("CSPX.L")])
    code = esegui(now=MORNING, fetch=make_fetch(MORNING.date()), journal=Journal(), desk_factory=lambda e: desk,
                  config=BotConfig(), out=lambda text: None, solo_anteprima=True)
    assert code == 0 and submits(desk) == 0


@pytest.mark.unit
def test_a_config_with_autoconfirm_but_no_environment_variable_still_asks():
    desk = FakeDesk()
    code, lines, asked, _ = run_esegui(desk, [sample_buy("CSPX.L")], config=BotConfig(autoconfirm=True),
                                       typed="no")
    assert code == 1 and len(asked) == 1 and submits(desk) == 0


@pytest.mark.unit
def test_the_real_automatic_confirmation_still_works_in_demo():
    desk = FakeDesk()
    code, lines, asked, _ = run_esegui(desk, [sample_buy("CSPX.L")], config=None,
                                       environ={"BOT_DEMO_AUTOCONFERMA": "1"})
    assert code == 0 and asked == [] and submits(desk) == 1


# ---------------------------------------------------------------------------
# L1 and L5 through the runner
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_probe_the_same_ticker_on_two_days_is_bought_once():
    older = date(2026, 11, 25)
    write_proposals(older, [sample_buy("CSPX.L", day=older)])
    desk = FakeDesk()
    code, lines, asked, _ = run_esegui(desk, [sample_buy("CSPX.L")])
    assert code == 0 and submits(desk) == 1
    state = stored()
    assert [p["ticker"] for p in state.positions] == ["CSPX.L"]
    assert state.processed["2026-11-25-A-CSPX.L"]["outcome"] == "scartata (duplicato)"


@pytest.mark.unit
def test_the_daily_limit_is_per_calendar_day_not_per_run():
    config = loose_config(max_new_per_day=1)
    first = FakeDesk()
    run_esegui(first, [sample_buy("CSPX.L")], config=config)
    assert submits(first) == 1 and stored().bought_on(MORNING.date()) == 1
    older = date(2026, 11, 25)
    write_proposals(older, [sample_buy("EXS1.DE", day=older)])
    second = FakeDesk(live_positions=[live_row(9001, "CSPX.L", 300.0)])
    code, lines, asked, _ = run_esegui(second, config=config)
    assert code == 0 and submits(second) == 0 and asked == []
    assert any("nuovi acquisti oggi" in line for line in lines)


@pytest.mark.unit
def test_scarcely_anything_counts_as_bought_on_another_day():
    state_with(processed={"x": {"date": "2026-11-26", "outcome": "filled", "ticker": "A", "tipo": "acquisto",
                                "sent": True},
                          "y": {"date": "2026-11-27", "outcome": "scartata (tetto)", "ticker": "B",
                                "tipo": "acquisto", "sent": False},
                          "z": {"date": "2026-11-27", "outcome": "filled", "ticker": "C", "tipo": "vendita",
                                "sent": True}})
    assert stored().bought_on(date(2026, 11, 27)) == 0 and stored().bought_on(date(2026, 11, 26)) == 1


# ---------------------------------------------------------------------------
# H3 reaches the exposure: a kept position still counts
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_a_kept_position_keeps_counting_so_no_new_buy_fits_over_the_cap():
    positions = [bot_position(9001, "CSPX.L", 300.0) | {"entry_date": "2026-11-20"},
                 bot_position(9002, "EXS1.DE", 300.0) | {"entry_date": "2026-11-20"},
                 bot_position(9003, "IGLN.L", 300.0) | {"entry_date": "2026-11-20"}]
    state_with(*positions)
    desk = FakeDesk(live_positions=[])
    run_esegui(desk, [sample_buy("CNDX.L")])
    assert submits(desk) == 0 and len(stored().positions) == 3
    assert stored().reserved_eur() == 0.0 and sum(p["cost_eur"] for p in stored().positions) == 900.0


@pytest.mark.unit
def test_the_command_line_reports_an_interruption_with_exit_code_130(monkeypatch, capsys):
    from tradingagents.bot import __main__ as cli

    def interrupted(**kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "esegui", interrupted)
    assert cli.main(["esegui"]) == 130
    assert "eToro" in capsys.readouterr().err


FLIGHT = {"proposal_id": "2026-11-26-A-CSPX.L", "kind": "acquisto", "ticker": "CSPX.L", "instrument_id": 3434,
          "etoro_symbol": "CSPX.L", "size_eur": 300.0, "position_id": None, "sent_utc": SENT_AT.isoformat(),
          "signal_date": "2026-11-26", "sl_pct": 0.026, "tp_pct": 0.05, "sl_rate": 97.4, "tp_rate": 105.0,
          "ask": 100.0}


@pytest.mark.unit
def test_a_killed_process_leaves_an_in_flight_record_that_the_next_run_latches_on():
    """No handler ran (power cut): the file has the record but no latch. Every run latches at its start."""
    state_with(inflight=[FLIGHT])
    assert not breaker_of().halted
    desk = FakeDesk()
    run_esegui(desk, [sample_buy("EXS1.DE")])
    state = stored()
    assert is_anomaly(breaker_of(state)) and "senza esito" in state.breaker["reason"]
    assert submits(desk) == 0 and len(state.inflight) == 1 and state.reserved_eur() == 300.0


@pytest.mark.unit
def test_the_evening_run_also_latches_and_counts_an_unresolved_order():
    state_with(bot_position(9002, "EXS1.DE", 300.0), inflight=[FLIGHT])
    desk = FakeDesk(live_positions=[live_row(9002, "EXS1.DE", 300.0)])
    run_decidi(desk=desk)
    state = stored()
    assert is_anomaly(breaker_of(state)) and len(state.inflight) == 1
    assert [p for p in written_proposals() if p.kind == "acquisto"] == []
    # with the order released by hand, the same candidates would be proposed again
    state.inflight = []
    state.breaker = None
    StateStore().save(state)
    run_decidi(desk=desk)
    assert [p.ticker for p in written_proposals() if p.kind == "acquisto"]


# ---------------------------------------------------------------------------
# N3: Yahoo's EUR/USD is cross-checked against eToro's own quote, also on the very first run
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("saved", [None, ("2026-11-19", 1.10), ("2026-11-26", 1.40)],
                         ids=["first-run", "saved-eight-days-ago", "saved-the-same-bad-rate"])
def test_probe_a_bad_yahoo_rate_is_stopped_by_eToro_even_without_a_usable_saved_rate(saved):
    """Reviewer probe 7: Yahoo says 1.40 and the truth is 1.10: 3 buys would have been about 1,123 EUR."""
    if saved:
        state_with(last_eurusd=saved[1], last_eurusd_date=saved[0])
    desk = FakeDesk(eurusd_mid=1.10)
    code, lines, asked, _ = run_esegui(desk, [sample_buy("CSPX.L"), sample_buy("EXS1.DE"), sample_buy("IGLN.L")],
                                       fetch=fx_fetch(1.40))
    assert submits(desk) == 0 and asked == [] and "preview" not in desk.names()
    assert any("differiscono" in line for line in lines)
    assert stored().last_eurusd in (None, saved[1] if saved else None), "the bad rate is never saved"


@pytest.mark.unit
def test_without_eToros_own_quote_there_are_no_buys():
    desk = FakeDesk(eurusd_mid=None)
    code, lines, asked, _ = run_esegui(desk, [sample_buy("CSPX.L")], fetch=fx_fetch(1.10))
    assert submits(desk) == 0 and asked == [] and "preview" not in desk.names()
    assert any("non è disponibile" in line for line in lines)
    assert stored().last_eurusd is None


@pytest.mark.unit
def test_with_agreeing_rates_the_lower_one_sizes_the_order_and_the_yahoo_rate_is_saved():
    desk = FakeDesk(eurusd_mid=1.095)
    code, *_ = run_esegui(desk, [sample_buy("CSPX.L")], fetch=fx_fetch(1.10))
    assert code == 0 and submits(desk) == 1
    ticket = next(c for c in desk.calls if c[0] == "preview")[1]
    assert ticket.amount_usd == pytest.approx(round(300.0 * 1.095 * 0.98, 2))
    assert stored().last_eurusd == pytest.approx(1.10)


@pytest.mark.unit
def test_the_evening_decision_refuses_a_rate_that_eToro_contradicts_and_writes_nothing():
    with pytest.raises(BotError, match="differiscono"):
        run_decidi(desk=FakeDesk(eurusd_mid=1.30))
    assert not (lock_path().parent / "proposte-2026-11-26.json").exists()
    code, lines, journal = run_decidi(desk=FakeDesk(eurusd_mid=None))  # no quote: the evening run reads only
    assert code == 0


# ---------------------------------------------------------------------------
# N1 / N2 / N4: what an order record may adopt
# ---------------------------------------------------------------------------


def adopted_ids():
    return [p["position_id"] for p in stored().positions]


@pytest.mark.unit
def test_the_in_flight_record_keeps_the_amount_and_the_positions_that_were_already_open():
    desk = FakeDesk(live_positions=[live_row(7000, "CSPX.L", 300.0)])
    desk.open_results = [KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        run_esegui(desk, [sample_buy("CSPX.L")])
    (flight,) = stored().inflight
    assert flight["amount_usd"] == pytest.approx(round(300.0 * 1.10 * 0.98, 2))
    assert flight["existing_position_ids"] == [7000]


@pytest.mark.unit
def test_probe_a_manual_purchase_days_later_is_never_adopted():
    interrupted_run()
    manual = live_row(5555, "CSPX.L", 1200.0) | {"order_id": 424242, "opened": "2026-11-30T09:00:00Z",
                                                  "invested": 1200.0}
    run_esegui(FakeDesk(live_positions=[manual]))
    state = stored()
    assert state.positions == [] and len(state.inflight) == 1 and state.reserved_eur() == 300.0


@pytest.mark.unit
@pytest.mark.parametrize("opened, invested, adopted", [
    ("2026-11-27T08:31:00Z", 323.0, True),
    ("2026-11-27T08:28:30Z", 323.0, True),          # inside the 120 s before the send
    ("2026-11-27T08:27:00Z", 323.0, False),         # earlier than send - 120 s
    ("2026-11-27T08:40:00Z", 323.0, True),          # 10 minutes after
    ("2026-11-27T08:41:00Z", 323.0, False),         # later than send + 10 min
    ("2026-11-27T08:31:00Z", 340.0, False),         # 5.1% above the order
    ("2026-11-27T08:31:00Z", 308.0, True),          # within 5% below
    ("2026-11-27T08:31:00Z", 306.0, False),
    ("2026-11-27T08:31:00Z", 1200.0, False),        # a manual buy of another size
    ("2026-11-27T08:31:00Z", None, False),          # unknown amount: no guess
])
def test_an_in_flight_buy_adopts_only_a_position_inside_the_time_and_amount_window(opened, invested, adopted):
    interrupted_run()
    row = live_row(9500, "CSPX.L", 310.0) | {"opened": opened}
    if invested is not None:
        row["invested"] = invested
    run_esegui(FakeDesk(live_positions=[row]))
    assert (adopted_ids() == [9500]) is adopted
    assert (stored().inflight == []) is adopted


@pytest.mark.unit
def test_a_position_that_was_open_before_the_preview_is_never_adopted_even_if_it_looks_right():
    desk = FakeDesk(live_positions=[live_row(7000, "CSPX.L", 300.0)])
    desk.open_results = [KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        run_esegui(desk, [sample_buy("CSPX.L")])
    lookalike = live_row(7000, "CSPX.L", 310.0) | {"opened": AFTER_SEND, "invested": 323.0}
    run_esegui(FakeDesk(live_positions=[lookalike]))
    assert adopted_ids() == [] and len(stored().inflight) == 1


def partial_pending():
    desk = FakeDesk()
    desk.open_results = [outcome("partially_filled", ok=True, order_id=55,
                                 positions=[{"position_id": 9700, "invested_usd": 150.0}])]
    run_esegui(desk, [sample_buy("CSPX.L")])
    assert len(stored().pending) == 1


@pytest.mark.unit
def test_a_partially_filled_order_is_final_and_costs_what_was_really_invested():
    """N2 / reviewer probe 5: status 5 used to stay pending forever."""
    partial_pending()
    desk = FakeDesk()
    desk.order_statuses = [{"ok": True, "outcome": "partially_filled", "order_id": 55, "final": True,
                            "positions": [{"position_id": 9700, "units": 1.4, "avg_price": 100.0,
                                           "invested_usd": 150.0}]}]
    run_esegui(desk)
    state = stored()
    (pos,) = state.positions
    assert pos["position_id"] == 9700 and state.pending == []
    assert pos["cost_eur"] == pytest.approx(300.0 * 150.0 / round(300.0 * 1.10 * 0.98, 2))
    assert state.reserved_eur() == 0.0 and is_anomaly(breaker_of(state))


@pytest.mark.unit
@pytest.mark.parametrize("invested, adopted", [(150.0, True), (323.0, True), (339.0, True), (400.0, False),
                                               (None, False)])
def test_a_partial_fill_found_in_the_live_positions_follows_the_same_matching_rules(invested, adopted):
    from tradingagents.broker.orders import GuardError

    partial_pending()
    row = live_row(9701, "CSPX.L", 150.0) | {"order_id": 55, "opened": AFTER_SEND}
    if invested is not None:
        row["invested"] = invested
    desk = FakeDesk(live_positions=[row])
    desk.order_statuses = [GuardError("non leggibile", rule="x")]
    run_esegui(desk)
    assert (adopted_ids() == [9701]) is adopted
    if adopted:
        (pos,) = stored().positions
        assert pos["cost_eur"] == pytest.approx(300.0 * min(1.0, invested / round(300.0 * 1.10 * 0.98, 2)))


@pytest.mark.unit
def test_the_in_flight_record_goes_only_after_the_position_is_in_the_state(monkeypatch):
    seen = {}
    real_adopt = runner._adopt

    def watching(state, entry, rows, day, **kw):
        seen["inflight_during_adoption"] = len(state.inflight)
        return real_adopt(state, entry, rows, day, **kw)

    monkeypatch.setattr(runner, "_adopt", watching)
    run_esegui(FakeDesk(), [sample_buy("CSPX.L")])
    assert seen["inflight_during_adoption"] == 1
    assert stored().inflight == [] and adopted_ids() == [9001]


@pytest.mark.unit
def test_an_interruption_between_the_fill_and_the_booking_does_not_lose_the_record(monkeypatch):
    def boom(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "_adopt", boom)
    with pytest.raises(KeyboardInterrupt):
        run_esegui(FakeDesk(), [sample_buy("CSPX.L")])
    state = stored()
    assert len(state.inflight) == 1 and state.reserved_eur() == 300.0 and is_anomaly(breaker_of(state))


# ---------------------------------------------------------------------------
# N5: riattiva handles one order record at a time, after showing what eToro holds
# ---------------------------------------------------------------------------


PENDING_EXS1 = {"order_id": 77, "request_id": "r", "proposal_id": "2026-11-26-A-EXS1.DE", "ticker": "EXS1.DE",
                "instrument_id": 3401, "size_eur": 200.0, "sent_utc": SENT_AT.isoformat(), "outcome": "pending",
                "amount_usd": 215.6}


def scripted(*answers):
    items = iter(answers)
    asked: list[str] = []

    def fn(prompt):
        asked.append(prompt)
        return next(items)

    fn.asked = asked
    return fn


@pytest.mark.unit
def test_riattiva_shows_the_live_positions_and_discards_one_record_at_a_time():
    state_with(inflight=[FLIGHT], pending=[PENDING_EXS1])
    row = live_row(9500, "CSPX.L", 310.0) | {"opened": AFTER_SEND, "invested": 323.0, "order_id": 1}
    desk = FakeDesk(live_positions=[row])
    ask = scripted("RIATTIVA", "no", "SCARTO")
    lines: list[str] = []
    assert riattiva(input_fn=ask, out=lines.append, desk_factory=with_desk(desk)) == 0
    text = "\n".join(lines)
    assert "posizione 9500" in text and "ATTENZIONE" in text  # the first record has a candidate on eToro
    assert "nessuna posizione su EXS1.DE" in text            # the second one has none
    state = stored()
    assert [e["proposal_id"] for e in state.inflight] == ["2026-11-26-A-CSPX.L"] and state.pending == []
    assert len(ask.asked) == 3 and desk.names().count("positions") == 1
    assert not [c for c in desk.calls if c[0] in ("submit", "submit_close")]


@pytest.mark.unit
@pytest.mark.parametrize("factory", [lambda e: None, lambda e: UnreadableDesk()], ids=["no-desk", "unreadable"])
def test_riattiva_cannot_discard_a_record_without_a_trustworthy_view_of_eToro(factory):
    state_with(inflight=[FLIGHT])
    ask = scripted("RIATTIVA")
    assert riattiva(input_fn=ask, out=lambda text: None, desk_factory=factory) == 0
    assert len(stored().inflight) == 1 and len(ask.asked) == 1  # SCARTO was not even offered


# ---------------------------------------------------------------------------
# N6: a bot position that vanished and cannot be proven closed: the user declares it, per position
# ---------------------------------------------------------------------------


def closed_fetch(close=120.0):
    import pandas as pd

    def fetch(symbols, start, end):
        idx = pd.bdate_range(end=pd.Timestamp("2026-11-27"), periods=5)
        return {s: pd.DataFrame({"Open": close, "High": close, "Low": close, "Close": close, "Volume": 0.0},
                                index=idx) for s in symbols}
    return fetch


def vanished_state():
    from tradingagents.quant.bot_risk import CircuitBreaker

    latched = latch_anomaly(CircuitBreaker(), "la posizione 9100 non risulta più su eToro").state()
    state_with(closed_position(9100, "IUSN.DE", units=3.0, open_rate=100.0), breaker=latched)


@pytest.mark.unit
def test_riattiva_books_a_vanished_position_as_closed_by_hand_only_with_the_word_chiusa():
    vanished_state()
    journal = Journal()
    ask = scripted("RIATTIVA", "CHIUSA")
    lines: list[str] = []
    code = riattiva(input_fn=ask, out=lines.append, desk_factory=with_desk(FakeDesk(live_positions=FOREIGN)),
                    fetch=closed_fetch(120.0), journal=journal, now=MORNING)
    state = stored()
    assert code == 0 and state.positions == [] and not breaker_of(state).halted
    assert state.realized_pnl_eur == pytest.approx(3.0 * (120.0 - 100.0))  # EUR listing: rate 1
    exit_event = next(e for e in read_journal(journal) if e["event"] == "uscita")
    assert exit_event["motivo"] == "chiusura dichiarata dall'utente" and exit_event["stimato"] is True
    assert exit_event["prezzo"] == 120.0 and exit_event["prezzo_stimato_da"] == "ultima chiusura"
    assert exit_event["dichiarata_dall_utente"] is True
    assert any("9100" in line and "non risulta più" in line for line in lines)


@pytest.mark.unit
def test_riattiva_falls_back_to_the_entry_price_when_no_close_can_be_read():
    vanished_state()
    journal = Journal()
    code = riattiva(input_fn=scripted("RIATTIVA", "CHIUSA"), out=lambda text: None, journal=journal, now=MORNING,
                    desk_factory=with_desk(FakeDesk(live_positions=FOREIGN)), fetch=lambda s, a, b: {})
    exit_event = next(e for e in read_journal(journal) if e["event"] == "uscita")
    assert code == 0 and exit_event["prezzo"] == 100.0 and "ingresso" in exit_event["prezzo_stimato_da"]
    assert stored().realized_pnl_eur == 0.0


@pytest.mark.unit
@pytest.mark.parametrize("word", ["no", "chiusa", "CHIUSA ", ""])
def test_any_other_answer_keeps_the_vanished_position(word):
    vanished_state()
    code = riattiva(input_fn=scripted("RIATTIVA", word), out=lambda text: None, now=MORNING,
                    desk_factory=with_desk(FakeDesk(live_positions=FOREIGN)), fetch=closed_fetch())
    state = stored()
    assert code == 0 and [p["position_id"] for p in state.positions] == [9100] and state.realized_pnl_eur == 0.0


@pytest.mark.unit
def test_with_an_empty_or_unreadable_list_no_position_can_be_declared_closed():
    for desk in (FakeDesk(live_positions=[]), UnreadableDesk()):
        vanished_state()
        ask = scripted("RIATTIVA")
        assert riattiva(input_fn=ask, out=lambda text: None, desk_factory=with_desk(desk), now=MORNING) == 0
        assert [p["position_id"] for p in stored().positions] == [9100] and len(ask.asked) == 1


@pytest.mark.unit
def test_a_position_still_on_eToro_is_not_offered_for_chiusa():

    state_with(closed_position(9100, "IUSN.DE"), breaker=CircuitBreaker().state()
               | {"halted": True, "reason": "ANOMALIA: prova"})
    desk = FakeDesk(live_positions=[live_row(9100, "IUSN.DE", 330.0)])
    ask = scripted("RIATTIVA")
    assert riattiva(input_fn=ask, out=lambda text: None, desk_factory=with_desk(desk), now=MORNING) == 0
    assert len(ask.asked) == 1 and [p["position_id"] for p in stored().positions] == [9100]


# ---------------------------------------------------------------------------
# L-a: the lock message says that the data folder must stay the same
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_the_lock_message_names_the_data_folder_variables():
    first = RunLock()
    first.acquire()
    try:
        with pytest.raises(BotError) as caught:
            RunLock().acquire()
    finally:
        first.release()
    message = str(caught.value)
    assert "TRADINGAGENTS_BOT_DIR" in message and "TRADINGAGENTS_HOME" in message and "stessa" in message


@pytest.mark.unit
def test_probe_a_state_file_touched_while_the_order_is_out_keeps_the_in_flight_record_for_the_next_run():
    class Touching(FakeDesk):
        def submit(self, token, *, ticket=None):
            path = StateStore().path
            path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
            return super().submit(token, ticket=ticket)

    code, lines, _, _ = run_esegui(Touching(), [sample_buy("CSPX.L")])
    assert code == 1 and any("controlla su eToro" in line for line in lines)
    state = stored()
    assert len(state.inflight) == 1 and state.reserved_eur() == 300.0
    again = FakeDesk()
    run_esegui(again)
    assert is_anomaly(breaker_of()) and submits(again) == 0
