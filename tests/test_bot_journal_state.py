"""Bot journal, state file, exposure arithmetic and the bot directory (docs/BOT_SPEC.md sections 7 and 10).

Files only: nothing here talks to eToro or Yahoo.
"""

from __future__ import annotations

import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tradingagents import paths
from tradingagents.bot import state as state_mod
from tradingagents.bot.config import BotError
from tradingagents.bot.journal import EVENTS, PHASES, Journal
from tradingagents.bot.state import (
    ANOMALY_PREFIX,
    BotState,
    StateStore,
    atomic_write_text,
    equity_eur,
    is_anomaly,
    latch_anomaly,
    live_exposure_eur,
    load_breaker,
)
from tradingagents.quant.bot_risk import CircuitBreaker, RiskLimits

API_KEY = "fake-app-key-7Qe9LmZ2"
USER_KEY = "fake-user-key-Hk3Pw8Xc"


@pytest.fixture(autouse=True)
def _bot_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADINGAGENTS_BOT_DIR", str(tmp_path / "bot"))


def fixed_clock(year=2026, month=11, day=27):
    return lambda: datetime(year, month, day, 18, 30, tzinfo=timezone.utc)


def position(pid=9001, iid=3434, cost=300.0, **extra) -> dict:
    base = {"position_id": pid, "order_id": 777, "ticker": "CSPX.L", "instrument_id": iid,
            "entry_date": "2026-11-20", "signal_date": "2026-11-19", "open_rate": 100.0,
            "units": 3.0, "cost_eur": cost, "sl_rate": 97.4, "tp_rate": 105.0, "bars_held": 3}
    base.update(extra)
    return base


# ---------------------------------------------------------------------------
# paths
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_bot_dir_follows_its_override_and_defaults_under_home(monkeypatch, tmp_path):
    assert paths.bot_dir() == tmp_path / "bot"
    monkeypatch.delenv("TRADINGAGENTS_BOT_DIR")
    monkeypatch.setenv("TRADINGAGENTS_HOME", str(tmp_path / "home"))
    assert paths.bot_dir() == tmp_path / "home" / "bot"


# ---------------------------------------------------------------------------
# journal
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_journal_appends_one_json_line_per_event_in_a_monthly_file(tmp_path):
    journal = Journal(now=fixed_clock(), run_id="run-1")
    journal.write("sera", "candidato", ticker="CSPX.L", close=100.5, sigma=float("nan"))
    journal.write("mattina", "anteprima", id="x", size=300)
    path = tmp_path / "bot" / "registro-2026-11.jsonl"
    assert journal.path == path
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert lines[0]["run_id"] == "run-1"
    assert lines[0]["phase"] == "sera" and lines[0]["event"] == "candidato"
    assert lines[0]["ts"].startswith("2026-11-27T18:30:00") and lines[0]["ts"].endswith("+00:00")
    assert lines[0]["ticker"] == "CSPX.L" and lines[0]["close"] == 100.5
    assert lines[0]["sigma"] is None  # NaN goes through to_jsonable
    assert lines[1]["phase"] == "mattina"


@pytest.mark.unit
def test_journal_is_append_only_across_instances_and_months(tmp_path):
    Journal(now=fixed_clock(), run_id="a").write("sera", "candidato", ticker="A")
    Journal(now=fixed_clock(), run_id="b").write("sera", "candidato", ticker="B")
    Journal(now=fixed_clock(2026, 12, 1), run_id="c").write("sera", "candidato", ticker="C")
    november = (tmp_path / "bot" / "registro-2026-11.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["ticker"] for x in november] == ["A", "B"]
    assert (tmp_path / "bot" / "registro-2026-12.jsonl").exists()


@pytest.mark.unit
def test_journal_refuses_unknown_events_and_phases():
    journal = Journal(now=fixed_clock())
    for event in ("candidato", "scartato", "proposta", "anteprima", "conferma", "invio", "esito",
                  "uscita", "interruttore", "riattivazione", "riconciliazione", "errore"):
        assert event in EVENTS
    assert set(PHASES) == {"sera", "mattina", "riconciliazione", "comando"}
    with pytest.raises(ValueError):
        journal.write("sera", "ordine-segreto")
    with pytest.raises(ValueError):
        journal.write("notte", "candidato")


@pytest.mark.unit
def test_journal_never_writes_key_values_or_secret_named_fields(monkeypatch, tmp_path):
    monkeypatch.setenv("ETORO_API_KEY", API_KEY)
    monkeypatch.setenv("ETORO_USER_KEY", USER_KEY)
    journal = Journal(now=fixed_clock())
    journal.write("mattina", "errore", message=f"boom {API_KEY} e {USER_KEY}",
                  confirm_token="tok-123", nested={"x-api-key": "abc", "ok": f"[{USER_KEY}]"})
    text = journal.path.read_text(encoding="utf-8")
    assert API_KEY not in text and USER_KEY not in text
    assert "tok-123" not in text and "abc" not in text
    assert "***" in text


@pytest.mark.unit
def test_journal_run_id_is_generated_and_stable_within_a_run():
    journal = Journal(now=fixed_clock())
    other = Journal(now=fixed_clock())
    assert journal.run_id and journal.run_id != other.run_id


# ---------------------------------------------------------------------------
# state
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_state_round_trip(tmp_path):
    store = StateStore()
    assert store.path == tmp_path / "bot" / "stato.json"
    empty = store.load()
    assert empty.positions == [] and empty.realized_pnl_eur == 0.0 and empty.breaker is None
    state = BotState(positions=[position()], realized_pnl_eur=-12.5,
                     breaker=CircuitBreaker().state(), last_decision_date="2026-11-27",
                     last_eurusd=1.15, closed_unreported=[{"pnl_eur": -3.0}],
                     processed={"p1": {"date": "2026-11-27", "outcome": "filled"}})
    store.save(state)
    again = store.load()
    assert again.to_dict() == state.to_dict()
    assert again.find(9001)["ticker"] == "CSPX.L"
    assert again.find(1) is None
    assert list(again.by_id()) == [9001]


@pytest.mark.unit
def test_state_write_is_atomic_and_leaves_no_temp_file(tmp_path, monkeypatch):
    store = StateStore()
    store.save(BotState(positions=[position()]))
    before = store.path.read_text(encoding="utf-8")

    def broken_replace(src, dst):
        raise OSError("disk full")

    with monkeypatch.context() as patch, pytest.raises(OSError):
        patch.setattr(os, "replace", broken_replace)
        store.save(BotState(positions=[]))
    assert store.path.read_text(encoding="utf-8") == before
    assert sorted(p.name for p in store.path.parent.iterdir()) == ["stato.json"]


@pytest.mark.unit
def test_atomic_write_text_replaces_whole_content(tmp_path):
    target = tmp_path / "x" / "file.json"
    atomic_write_text(target, "uno")
    atomic_write_text(target, "due")
    assert target.read_text(encoding="utf-8") == "due"
    assert [p.name for p in target.parent.iterdir()] == ["file.json"]


@pytest.mark.unit
@pytest.mark.parametrize("content", ["{not json", "[]", '{"positions": "no"}', '{"positions": [1]}'])
def test_a_damaged_state_file_is_an_error_never_a_silent_reset(content):
    store = StateStore()
    store.path.parent.mkdir(parents=True)
    store.path.write_text(content, encoding="utf-8")
    with pytest.raises(BotError):
        store.load()


@pytest.mark.unit
def test_state_prunes_old_processed_proposals_on_save():
    store = StateStore()
    state = BotState(processed={"old": {"date": "2026-01-01", "outcome": "filled"},
                                "new": {"date": "2026-11-20", "outcome": "filled"}})
    store.save(state, today="2026-11-27")
    assert set(store.load().processed) == {"new"}


# ---------------------------------------------------------------------------
# exposure, equity, breaker
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_exposure_takes_the_larger_of_cost_and_value_with_the_conservative_rate():
    positions = [position(9001, cost=300.0), position(9002, cost=300.0)]
    live = {9001: {"value": 345.0},   # worth 345 USD
            9002: {"value": 200.0}}   # worth less than its cost
    eurusd, margin = 1.15, 0.02
    value_eur = 345.0 / (eurusd * (1 - margin))
    assert value_eur > 300
    expected = value_eur + 300.0
    assert live_exposure_eur(positions, live, eurusd, margin) == pytest.approx(expected)


@pytest.mark.unit
def test_exposure_falls_back_to_cost_when_the_value_is_unknown():
    positions = [position(9001, cost=300.0), position(9002, cost=250.0)]
    assert live_exposure_eur(positions, {9001: {"value": None}}, 1.1, 0.02) == pytest.approx(550.0)
    assert live_exposure_eur([], {}, 1.1, 0.02) == 0.0


@pytest.mark.unit
def test_equity_is_budget_plus_realized_plus_unrealized():
    state = BotState(positions=[position(9001, cost=300.0)], realized_pnl_eur=-20.0)
    live = {9001: {"value": 330.0}}
    assert equity_eur(state, live, eurusd=1.1, budget_eur=1000.0) == pytest.approx(
        1000.0 - 20.0 + (330.0 / 1.1 - 300.0))
    # without live values the positions are carried at cost
    assert equity_eur(state, {}, eurusd=1.1, budget_eur=1000.0) == pytest.approx(980.0)
    assert math.isfinite(equity_eur(BotState(), {}, eurusd=None, budget_eur=1000.0))


@pytest.mark.unit
def test_anomaly_latch_survives_a_state_round_trip_and_needs_the_reset_word():
    state = BotState()
    breaker = load_breaker(state, RiskLimits())
    assert not breaker.halted and not is_anomaly(breaker)
    breaker = latch_anomaly(breaker, "esito incerto dell'ordine 5")
    assert breaker.halted and is_anomaly(breaker)
    assert breaker.reason.startswith(ANOMALY_PREFIX)
    state.breaker = breaker.state()
    StateStore().save(state)
    again = load_breaker(StateStore().load(), RiskLimits())
    assert again.halted and is_anomaly(again)
    with pytest.raises(ValueError):
        again.reset("riattiva")
    again.reset("RIATTIVA")
    assert not again.halted


@pytest.mark.unit
def test_an_ordinary_halt_is_not_an_anomaly():
    breaker = CircuitBreaker()
    breaker.update(None, 900.0, [], 0.0)  # 10% drawdown
    assert breaker.halted and not is_anomaly(breaker)


@pytest.mark.unit
def test_the_state_module_does_not_know_the_broker():
    source = Path(state_mod.__file__).read_text(encoding="utf-8")
    assert "tradingagents.broker" not in source


# ---------------------------------------------------------------------------
# L6: the journal masks the key values as set and as stripped
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("decorate", [lambda v: v, lambda v: f"  {v}\n", lambda v: f"{v} ", lambda v: f"\t{v}"],
                         ids=["plain", "padded-both", "trailing-space", "leading-tab"])
def test_the_journal_masks_raw_and_stripped_key_values(monkeypatch, tmp_path, decorate):
    monkeypatch.setenv("ETORO_API_KEY", decorate(API_KEY))
    monkeypatch.setenv("ETORO_USER_KEY", decorate(USER_KEY))
    journal = Journal(tmp_path / "bot", now=fixed_clock())
    journal.write("mattina", "errore", messaggio=f"chiave {API_KEY} e {decorate(USER_KEY)} nel testo",
                  altro=[f"x{API_KEY}y", {"nested": USER_KEY}])
    text = journal.path.read_text(encoding="utf-8")
    assert API_KEY not in text and USER_KEY not in text
    assert "***" in text


@pytest.mark.unit
def test_the_journal_masks_a_stripped_value_even_when_only_the_raw_one_is_in_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("ETORO_API_KEY", f" {API_KEY} ")
    journal = Journal(tmp_path / "bot", now=fixed_clock())
    journal.write("mattina", "errore", messaggio=f"[{API_KEY}] [ {API_KEY} ]")
    assert API_KEY not in journal.path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# L8: values read from the state file are validated
# ---------------------------------------------------------------------------


def write_state(**fields) -> None:
    data = {"version": 1, "positions": [], "realized_pnl_eur": 0.0, "breaker": None, "last_decision_date": None,
            "last_eurusd": 1.1, "closed_unreported": [], "processed": {}}
    data.update(fields)
    path = paths.bot_dir() / "stato.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.unit
def test_a_clean_state_file_has_no_issues():
    write_state(positions=[position()], breaker={"halted": False, "reason": None, "hwm": 1000.0, "streak": 0,
                                                 "last_capital": 1000.0, "halted_updates": 0})
    state = StateStore().load()
    assert state.issues == [] and state.positions[0]["cost_eur"] == 300.0


@pytest.mark.unit
@pytest.mark.parametrize("cost", [-5.0, "abc", None, float("nan"), float("inf"), True])
def test_an_invalid_position_cost_counts_as_the_maximum_and_is_reported(cost):
    data = json.dumps({"positions": [position(cost=cost)]}, allow_nan=True)
    (paths.bot_dir()).mkdir(parents=True, exist_ok=True)
    (paths.bot_dir() / "stato.json").write_text(data, encoding="utf-8")
    state = StateStore().load()
    assert state.positions[0]["cost_eur"] == 300.0
    assert any("costo non valido" in issue for issue in state.issues)
    assert live_exposure_eur(state.positions, {}, 1.10, 0.02) == 300.0


@pytest.mark.unit
@pytest.mark.parametrize("edit, fragment", [
    ({"instrument_id": 99999}, "strumento sconosciuto"),
    ({"ticker": "AAPL"}, "strumento sconosciuto"),
    ({"instrument_id": "3434"}, "strumento sconosciuto"),
    ({"open_rate": "x"}, "open_rate"),
    ({"sl_rate": float("nan")}, "sl_rate"),
    ({"tp_rate": None}, "tp_rate"),
    ({"units": "x"}, "units"),
])
def test_a_position_with_invalid_fields_is_kept_and_reported(edit, fragment):
    (paths.bot_dir()).mkdir(parents=True, exist_ok=True)
    (paths.bot_dir() / "stato.json").write_text(
        json.dumps({"positions": [position(**edit)]}, allow_nan=True), encoding="utf-8")
    state = StateStore().load()
    assert [p["position_id"] for p in state.positions] == [9001]
    assert any(fragment in issue for issue in state.issues), state.issues


@pytest.mark.unit
def test_duplicate_ids_and_too_many_positions_are_reported():
    write_state(positions=[position(1), position(1), position(2), position(3), position(4)])
    state = StateStore().load()
    assert [p["position_id"] for p in state.positions] == [1, 2, 3, 4]
    assert any("ripetuta" in i for i in state.issues) and any("il massimo è 3" in i for i in state.issues)


@pytest.mark.unit
@pytest.mark.parametrize("breaker, fragment", [
    ({"halted": False, "hwm": float("nan")}, "hwm"),
    ({"halted": False, "hwm": -5}, "hwm"),
    ({"halted": False, "hwm": "x"}, "hwm"),
    ({"halted": False, "streak": -1}, "streak"),
    ({"halted": False, "streak": 1.5}, "streak"),
    ({"halted": False, "last_capital": float("inf")}, "last_capital"),
    ({"halted": "yes"}, "halted"),
])
def test_an_invalid_breaker_is_cleaned_so_it_can_load_and_is_reported(breaker, fragment):
    (paths.bot_dir()).mkdir(parents=True, exist_ok=True)
    (paths.bot_dir() / "stato.json").write_text(json.dumps({"breaker": breaker}, allow_nan=True), encoding="utf-8")
    state = StateStore().load()
    assert any(fragment in issue for issue in state.issues)
    loaded = load_breaker(state, RiskLimits())  # must not raise
    assert math.isfinite(loaded.state()["hwm"]) and loaded.state()["hwm"] > 0


@pytest.mark.unit
@pytest.mark.parametrize("value", [0.5, 9.9, "x", float("nan")])
def test_an_implausible_saved_rate_is_dropped_and_reported(value):
    (paths.bot_dir()).mkdir(parents=True, exist_ok=True)
    (paths.bot_dir() / "stato.json").write_text(json.dumps({"last_eurusd": value}, allow_nan=True), encoding="utf-8")
    state = StateStore().load()
    assert state.last_eurusd is None and any("cambio" in i for i in state.issues)


@pytest.mark.unit
def test_invalid_in_flight_and_pending_sizes_count_at_the_maximum():
    write_state(inflight=[{"proposal_id": "a", "ticker": "CSPX.L", "instrument_id": 3434, "size_eur": -1}],
                pending=[{"order_id": 5, "ticker": "CSPX.L", "instrument_id": 3434, "size_eur": "x"},
                         {"order_id": 6, "ticker": "EXS1.DE", "instrument_id": 3401, "size_eur": 120.0}])
    state = StateStore().load()
    assert [e["size_eur"] for e in state.inflight] == [300.0]
    assert [e["size_eur"] for e in state.pending] == [300.0, 120.0]
    assert state.reserved_eur() == 720.0 and len(state.issues) == 2


@pytest.mark.unit
def test_the_run_latches_an_anomaly_when_the_state_file_has_invalid_data():
    from tests.test_bot_executor import FakeDesk
    from tests.test_bot_runner import run_esegui, sample_buy

    write_state(positions=[position(cost="abc")])
    desk = FakeDesk(live_positions=[{"position_id": 9001, "instrument_id": 3434, "symbol": "CSPX.L",
                                     "value": 300.0}])
    code, *_ = run_esegui(desk, [sample_buy("EXS1.DE")])
    state = StateStore().load()
    assert is_anomaly(load_breaker(state, RiskLimits())) and "file di stato" in state.breaker["reason"]
    assert [c for c in desk.calls if c[0] in ("submit", "submit_close")] == []
    assert state.positions[0]["cost_eur"] == 300.0


@pytest.mark.unit
def test_in_flight_and_pending_orders_survive_a_round_trip_and_the_new_fields_default_to_empty():
    store = StateStore()
    store.save(BotState(inflight=[{"proposal_id": "p", "ticker": "CSPX.L", "instrument_id": 3434, "size_eur": 300.0,
                                   "kind": "acquisto"}],
                        pending=[{"order_id": 5, "ticker": "EXS1.DE", "instrument_id": 3401, "size_eur": 200.0}],
                        last_eurusd=1.1, last_eurusd_date="2026-11-27"))
    loaded = StateStore().load()
    assert loaded.reserved_eur() == 500.0 and loaded.last_eurusd_date == "2026-11-27"
    old = {"version": 1, "positions": [position()]}
    (paths.bot_dir() / "stato.json").write_text(json.dumps(old), encoding="utf-8")
    assert StateStore().load().inflight == [] and StateStore().load().pending == []


@pytest.mark.unit
def test_a_sell_in_flight_does_not_count_as_exposure():
    state = BotState(inflight=[{"proposal_id": "p", "ticker": "CSPX.L", "instrument_id": 3434, "size_eur": 300.0,
                                "kind": "vendita"}])
    assert state.reserved_eur() == 0.0 and state.unresolved()
