"""The bot commands: decidi (evening), esegui (morning), stato, riattiva, proposals validation.

Synthetic bars, a fake desk and a fake eToro: no network, no real keys, nothing is ever sent.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from tests.test_bot_executor import (
    FakeDesk,
    bot_position,
    filled_close,
    filled_open,
    live_row,
    outcome,
)
from tests.test_broker_etoro import API_KEY, USER_KEY, FakeEtoro
from tests.test_broker_orders import make_desk
from tradingagents.bot import __main__ as cli
from tradingagents.bot.config import (
    ROME,
    UNIVERSE,
    BotConfig,
    BotError,
    autoconfirm_enabled,
    load_rule_params,
)
from tradingagents.bot.journal import Journal
from tradingagents.bot.proposals import (
    Proposal,
    ProposalError,
    make_id,
    proposals_path,
    read_proposals,
    validate,
    write_proposals,
)
from tradingagents.bot.runner import decidi, esegui, riattiva, stato
from tradingagents.bot.state import BotState, StateStore, is_anomaly, load_breaker
from tradingagents.broker.orders import GuardError
from tradingagents.quant.bot_risk import CircuitBreaker, RiskLimits

EVENING = datetime(2026, 11, 26, 19, 30, tzinfo=ROME)  # Thursday
MORNING = datetime(2026, 11, 27, 9, 30, tzinfo=ROME)  # Friday
DAY = date(2026, 11, 26)
BY_YAHOO = {i.yahoo: i for i in UNIVERSE}
DIPS = ("CSPX.L", "EXS1.DE")
RAMPS = ("IGLN.L",)


@pytest.fixture(autouse=True)
def _bot_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADINGAGENTS_BOT_DIR", str(tmp_path / "bot"))
    monkeypatch.delenv("BOT_DEMO_AUTOCONFERMA", raising=False)
    # importing tradingagents loads the real .env: no test may build a desk from the real keys
    monkeypatch.delenv("ETORO_API_KEY", raising=False)
    monkeypatch.delenv("ETORO_USER_KEY", raising=False)


# ---------------------------------------------------------------------------
# helpers: synthetic bars, fetch, desk
# ---------------------------------------------------------------------------


def make_bars(day=DAY, *, drop=None, ramp=False, seed=0, n=320, skip_last=False) -> pd.DataFrame:
    index = pd.bdate_range(end=pd.Timestamp(day), periods=n)
    rng = np.random.default_rng(seed)
    rets = np.full(n, 0.001) if ramp else 0.002 + rng.normal(0.0, 0.008, n)
    rets[-1] = -drop if drop else 0.003
    close = 100.0 * np.cumprod(1.0 + rets)
    frame = pd.DataFrame({"Open": np.r_[100.0, close[:-1]], "High": close * 1.01, "Low": close * 0.99,
                          "Close": close, "Volume": 1000.0}, index=index)
    return frame.iloc[:-1] if skip_last else frame


def make_fetch(day=DAY, *, dips=DIPS, ramps=RAMPS, skip_last=(), fx_end=None, same_seed=False, drop=0.10):
    calls = []

    def fetch(symbols, start, end):
        calls.append(list(symbols))
        out = {}
        for k, sym in enumerate(symbols):
            if sym == "EURUSD=X":
                idx = pd.bdate_range(end=pd.Timestamp(fx_end or day), periods=30)
                out[sym] = pd.DataFrame({"Open": 1.10, "High": 1.11, "Low": 1.09, "Close": 1.10,
                                         "Volume": 0.0}, index=idx)
            else:
                out[sym] = make_bars(day, drop=drop if sym in dips else None, ramp=sym in ramps,
                                     seed=2 if same_seed else k + 1, skip_last=sym in skip_last)
        return out

    fetch.calls = calls
    return fetch


def loose_config(**limits) -> BotConfig:
    """Default config with the correlation filter off (synthetic series are not independent)."""
    return BotConfig(limits=RiskLimits(corr_max=1.0, **limits))


def read_journal(journal: Journal) -> list[dict]:
    if not journal.path.exists():
        return []
    return [json.loads(line) for line in journal.path.read_text(encoding="utf-8").splitlines()]


def run_decidi(*, desk=None, fetch=None, config=None, now=EVENING, **kw):
    journal = kw.pop("journal", None) or Journal()
    lines: list[str] = []
    code = decidi(now=now, fetch=fetch or make_fetch(), config=config or loose_config(), journal=journal,
                  desk_factory=lambda environ: desk, out=lines.append, **kw)
    return code, lines, journal


def written_proposals(day=DAY) -> list[Proposal]:
    return read_proposals(proposals_path(day))[0]


def sample_buy(ticker="CSPX.L", *, day=DAY, size=300.0, sl=0.026, tp=0.05, close=100.0) -> Proposal:
    inst = BY_YAHOO[ticker]
    return Proposal(id=make_id("acquisto", day, ticker), kind="acquisto", ticker=ticker,
                    instrument_id=inst.instrument_id, etoro_symbol=inst.etoro_symbol, signal_date=day,
                    signal_close=close, size_eur=size, sl_pct=sl, tp_pct=tp, reason="prova")


def sample_sell(position_id=9001, ticker="CSPX.L", *, day=DAY) -> Proposal:
    inst = BY_YAHOO[ticker]
    return Proposal(id=make_id("vendita", day, ticker, position_id), kind="vendita", ticker=ticker,
                    instrument_id=inst.instrument_id, etoro_symbol=inst.etoro_symbol, signal_date=day,
                    signal_close=101.0, size_eur=300.0, position_id=position_id, reason="media")


def state_with(*positions, **fields) -> StateStore:
    store = StateStore()
    store.save(BotState(positions=list(positions), **fields))
    return store


_DEFAULT = object()


def run_esegui(desk, proposals=(), *, typed="CONFERMO", now=MORNING, config=_DEFAULT, **kw):
    if proposals:
        write_proposals(DAY, list(proposals))
    journal = kw.pop("journal", None) or Journal()
    lines: list[str] = []
    asked: list[str] = []

    def input_fn(prompt: str) -> str:
        asked.append(prompt)
        return typed

    code = esegui(now=now, fetch=kw.pop("fetch", None) or make_fetch(MORNING.date()), journal=journal,
                  desk_factory=lambda environ: desk,
                  config=BotConfig() if config is _DEFAULT else config, out=lines.append,
                  input_fn=input_fn, **kw)
    return code, lines, asked, journal


def stored() -> BotState:
    return StateStore().load()


def submits(desk) -> int:
    return desk.names().count("submit") + desk.names().count("submit_close")


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_the_universe_is_the_eleven_listings_of_the_spec():
    assert len(UNIVERSE) == 11
    assert [(i.yahoo, i.etoro_symbol, i.instrument_id, i.currency) for i in UNIVERSE][:3] == [
        ("IWDA.AS", "IWDA.NV", 15518, "EUR"), ("CSPX.L", "CSPX.L", 3434, "USD"),
        ("CNDX.L", "CNDX.L", 8015, "USD")]
    assert {i.currency for i in UNIVERSE} == {"EUR", "USD"}
    assert len({i.instrument_id for i in UNIVERSE}) == 11


@pytest.mark.unit
def test_limits_can_only_be_lowered_and_nothing_in_the_environment_changes_them(monkeypatch):
    for name in ("budget_eur", "max_position_eur"):
        with pytest.raises(ValueError):
            RiskLimits(**{name: 5000.0})
    with pytest.raises(ValueError):
        BotConfig(max_entry_cost=0.0021)
    with pytest.raises(ValueError):
        BotConfig(proposal_max_age_days=5)
    assert BotConfig(max_entry_cost=0.0010).max_entry_cost == 0.0010
    monkeypatch.setenv("BOT_BUDGET_EUR", "5000")
    monkeypatch.setenv("BOT_MAX_POSITION_EUR", "5000")
    config = BotConfig.load({"BOT_BUDGET_EUR": "5000"}, require_selection=False)
    assert config.limits.budget_eur == 1000.0 and config.limits.max_position_eur == 300.0


@pytest.mark.unit
@pytest.mark.parametrize("value, environment, expected", [
    ("1", "demo", True), ("1", "real", False), ("1", None, False), ("1", "", False),
    ("0", "demo", False), ("true", "demo", False), ("yes", "demo", False), ("", "demo", False),
    (" 1", "demo", False), ("11", "demo", False), (None, "demo", False)])
def test_automatic_confirmation_needs_exactly_one_and_the_demo_account(value, environment, expected):
    environ = {} if value is None else {"BOT_DEMO_AUTOCONFERMA": value}
    assert autoconfirm_enabled(environ, environment) is expected
    assert BotConfig.load(environ, desk_environment=environment, require_selection=False).autoconfirm is expected


@pytest.mark.unit
def test_rule_parameters_come_from_the_frozen_selection_file(tmp_path):
    folder = tmp_path / "bot"
    folder.mkdir(parents=True)
    (folder / "selezione.json").write_text(json.dumps({"params": {"bb_k": 1.8, "sl_atr": 3.0},
                                                       "fingerprint": "x"}), encoding="utf-8")
    params = load_rule_params()
    assert params.bb_k == 1.8 and params.sl_atr == 3.0 and params.max_hold == 15
    assert BotConfig.load({}, require_selection=True).params == params
    # a file in a "backtest" subfolder is not the selection
    (folder / "selezione.json").unlink()
    (folder / "backtest").mkdir()
    (folder / "backtest" / "selezione.json").write_text(json.dumps({"params": {"bb_k": 2.2, "sl_atr": 2.0}}),
                                                        encoding="utf-8")
    with pytest.raises(BotError, match="selezione.json"):
        load_rule_params()


@pytest.mark.unit
@pytest.mark.parametrize("content", ["", "{", "[]", '{"params": {}}', '{"params": {"bb_k": "x", "sl_atr": 2}}',
                                     '{"params": {"bb_k": -1, "sl_atr": 2}}'])
def test_an_unreadable_selection_is_a_clear_error(tmp_path, content):
    (tmp_path / "bot").mkdir(parents=True)
    (tmp_path / "bot" / "selezione.json").write_text(content, encoding="utf-8")
    with pytest.raises(BotError, match="selezione"):
        load_rule_params()


# ---------------------------------------------------------------------------
# proposals validation
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_a_correct_proposal_validates_and_survives_the_file_round_trip():
    proposal = sample_buy()
    validate(proposal, BotConfig(), today=date(2026, 11, 27))
    write_proposals(DAY, [proposal, sample_sell()])
    parsed, errors = read_proposals(proposals_path(DAY))
    assert errors == [] and parsed == [proposal, sample_sell()]


@pytest.mark.unit
@pytest.mark.parametrize("edit, message", [
    ({"size_eur": 500.0}, "fuori dai limiti"),
    ({"size_eur": 99.0}, "fuori dai limiti"),
    ({"size_eur": float("inf")}, "fuori dai limiti"),
    ({"sl_pct": 0.0149}, "stop loss"), ({"sl_pct": 0.0401}, "stop loss"),
    ({"tp_pct": 0.0099}, "take profit"), ({"tp_pct": 0.0501}, "take profit"),
    ({"tp_pct": None}, "take profit"),
    ({"signal_close": 0.0}, "prezzo"),
    ({"position_id": 5}, "posizione"),
    ({"kind": "short"}, "sconosciuto"),
    ({"id": "2026-11-26-A-CSPX.L-x"}, "identificativo"),
    ({"signal_date": date(2026, 11, 28), "id": make_id("acquisto", date(2026, 11, 28), "CSPX.L")}, "futuro"),
    ({"signal_date": date(2026, 11, 22), "id": make_id("acquisto", date(2026, 11, 22), "CSPX.L")}, "scaduta"),
])
def test_a_hand_edited_proposal_is_rejected(edit, message):
    edited = replace(sample_buy(), **edit)
    with pytest.raises(ProposalError, match=message):
        validate(edited, BotConfig(), today=date(2026, 11, 27))


@pytest.mark.unit
def test_an_instrument_outside_the_universe_is_rejected():
    foreign = replace(sample_buy(), ticker="AAPL", etoro_symbol="AAPL", instrument_id=1001,
                      id=make_id("acquisto", DAY, "AAPL"))
    with pytest.raises(ProposalError, match="universo"):
        validate(foreign, BotConfig(), today=date(2026, 11, 27))
    swapped = replace(sample_buy("CSPX.L"), instrument_id=BY_YAHOO["EXS1.DE"].instrument_id)
    with pytest.raises(ProposalError, match="universo"):
        validate(swapped, BotConfig(), today=date(2026, 11, 27))


@pytest.mark.unit
def test_a_sell_needs_a_position_number_and_a_four_day_old_signal_is_still_valid():
    with pytest.raises(ProposalError, match="posizione"):
        validate(replace(sample_sell(), position_id=None, id=make_id("vendita", DAY, "CSPX.L")),
                 BotConfig(), today=date(2026, 11, 27))
    validate(sample_buy(), BotConfig(), today=DAY + timedelta(days=4))
    with pytest.raises(ProposalError, match="scaduta"):
        validate(sample_buy(), BotConfig(), today=DAY + timedelta(days=5))


@pytest.mark.unit
def test_a_hand_edited_file_never_reaches_the_desk(tmp_path):
    write_proposals(DAY, [sample_buy("CSPX.L"), sample_buy("EXS1.DE")])
    path = proposals_path(DAY)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["proposals"][0]["size_eur"] = 500
    data["proposals"][1]["instrument_id"] = 1001
    path.write_text(json.dumps(data), encoding="utf-8")
    desk = FakeDesk()
    code, lines, asked, journal = run_esegui(desk)
    assert code == 0 and asked == []
    assert "preview" not in desk.names() and submits(desk) == 0
    assert [e["regola"] for e in read_journal(journal) if e["event"] == "scartato"] == ["non valida"] * 2


# ---------------------------------------------------------------------------
# decidi
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_decidi_refuses_before_19_rome_time_and_writes_nothing(tmp_path):
    fetch = make_fetch()
    with pytest.raises(BotError, match="19:00"):
        decidi(now=datetime(2026, 11, 26, 18, 59, tzinfo=ROME), fetch=fetch, config=loose_config(),
               desk_factory=lambda environ: None, out=lambda text: None)
    assert fetch.calls == []
    assert not (tmp_path / "bot").exists()


@pytest.mark.unit
def test_the_time_check_uses_rome_time_not_the_machine_zone():
    from datetime import timezone

    just_before = datetime(2026, 11, 26, 17, 59, tzinfo=timezone.utc)  # 18:59 in Rome
    with pytest.raises(BotError, match="19:00"):
        decidi(now=just_before, fetch=make_fetch(), config=loose_config(), desk_factory=lambda e: None,
               out=lambda text: None)
    code = decidi(now=datetime(2026, 11, 26, 18, 0, tzinfo=timezone.utc), fetch=make_fetch(),
                  config=loose_config(), desk_factory=lambda e: None, out=lambda text: None)
    assert code == 0


@pytest.mark.unit
def test_decidi_refuses_without_the_frozen_selection():
    with pytest.raises(BotError, match="selezione.json"):
        decidi(now=EVENING, fetch=make_fetch(), desk_factory=lambda environ: None, out=lambda text: None)
    assert not proposals_path(DAY).exists()


@pytest.mark.unit
def test_decidi_refuses_when_the_exchange_rate_is_old():
    with pytest.raises(BotError, match="EUR/USD"):
        decidi(now=EVENING, fetch=make_fetch(fx_end=DAY - timedelta(days=6)), config=loose_config(),
               desk_factory=lambda environ: None, out=lambda text: None)
    assert not proposals_path(DAY).exists()


@pytest.mark.unit
def test_decidi_proposes_the_dips_with_size_stop_target_and_writes_the_journal():
    code, lines, journal = run_decidi()
    assert code == 0
    proposals = written_proposals()
    assert sorted(p.ticker for p in proposals) == ["CSPX.L", "EXS1.DE"]
    for p in proposals:
        assert p.kind == "acquisto" and p.signal_date == DAY and p.size_eur == 300.0
        assert 0.015 <= p.sl_pct <= 0.04 and 0.01 <= p.tp_pct <= 0.05
        validate(p, loose_config(), today=DAY)
    events = read_journal(journal)
    kinds = [e["event"] for e in events]
    assert kinds.count("candidato") == 2 and kinds.count("proposta") == 2
    candidate = next(e for e in events if e["event"] == "candidato")
    for key in ("ticker", "chiusura", "lower", "mid", "sigma", "atr", "profondita", "sl_pct", "tp_pct"):
        assert key in candidate
    assert all(e["phase"] == "sera" for e in events if e["event"] in ("candidato", "proposta"))
    assert stored().last_decision_date == "2026-11-26" and stored().last_eurusd == pytest.approx(1.10)
    assert any("esegui" in line for line in lines)


@pytest.mark.unit
def test_decidi_sends_nothing_and_a_demo_desk_is_only_read():
    desk = FakeDesk()
    code, _, _ = run_decidi(desk=desk)
    assert code == 0
    assert desk.names() == ["positions"]


@pytest.mark.unit
def test_decidi_never_touches_a_desk_that_is_not_demo():
    desk = FakeDesk("real")
    code, lines, _ = run_decidi(desk=desk)
    assert code == 0 and desk.calls == []
    assert any("riconciliazione" in line for line in lines)


@pytest.mark.unit
def test_the_size_follows_the_capital_after_a_loss():
    state_with(realized_pnl_eur=-50.0)
    run_decidi()
    sizes = {p.size_eur for p in written_proposals()}
    assert sizes == {285.0}  # 30% of (1000 - 50)


@pytest.mark.unit
def test_correlated_dips_are_not_both_proposed_with_the_default_limits():
    fetch = make_fetch(same_seed=True)
    code, _, journal = run_decidi(fetch=fetch, config=BotConfig())
    assert code == 0
    assert len(written_proposals()) == 1
    assert any(e["event"] == "scartato" and e.get("motivo") == "correlazione" for e in read_journal(journal))


@pytest.mark.unit
def test_an_instrument_without_todays_bar_produces_no_candidate():
    run_decidi(fetch=make_fetch(skip_last=("CSPX.L",)))
    assert [p.ticker for p in written_proposals()] == ["EXS1.DE"]


@pytest.mark.unit
def test_a_weekend_with_no_bars_of_today_gives_no_proposals_and_says_so():
    saturday = datetime(2026, 11, 28, 20, 0, tzinfo=ROME)
    code, lines, journal = run_decidi(now=saturday, fetch=make_fetch(day=date(2026, 11, 27)))
    assert code == 0 and written_proposals(date(2026, 11, 28)) == []
    assert any("barra di oggi" in line for line in lines)


@pytest.mark.unit
def test_decidi_proposes_the_exit_to_the_average_for_a_bot_position():
    state_with(bot_position(9001, "IGLN.L", 300.0) | {"entry_date": "2026-11-20", "signal_date": "2026-11-19"})
    desk = FakeDesk(live_positions=[live_row(9001, "IGLN.L", 330.0)])
    run_decidi(desk=desk)
    sells = [p for p in written_proposals() if p.kind == "vendita"]
    assert [(p.ticker, p.position_id, p.reason) for p in sells] == [("IGLN.L", 9001, "media")]
    assert stored().find(9001)["bars_held"] == 5  # 20, 23, 24, 25, 26 November


@pytest.mark.unit
def test_decidi_proposes_the_time_exit_and_does_not_buy_what_it_holds():
    index = make_bars().index
    state_with(bot_position(9002, "EXS1.DE", 300.0) | {"entry_date": index[-16].date().isoformat(),
                                                      "signal_date": index[-17].date().isoformat()})
    desk = FakeDesk(live_positions=[live_row(9002, "EXS1.DE", 300.0)])
    _, _, journal = run_decidi(desk=desk)
    proposals = written_proposals()
    assert [(p.kind, p.ticker, p.reason) for p in proposals if p.kind == "vendita"] == [
        ("vendita", "EXS1.DE", "tempo")]
    assert [p.ticker for p in proposals if p.kind == "acquisto"] == ["CSPX.L"]
    assert any(e["event"] == "scartato" and e.get("motivo") == "già in posizione" for e in read_journal(journal))


def fetch_with_bars(ticker, **columns):
    """The normal synthetic bars, except that the given columns of ``ticker`` are forced to a value."""
    base = make_fetch()

    def fetch(symbols, start, end):
        out = dict(base(symbols, start, end))
        if ticker in out:
            frame = out[ticker].copy()
            for name, value in columns.items():
                frame[name] = value
            out[ticker] = frame
        return out

    return fetch


def closed_position(position_id=9100, ticker="IUSN.DE", **extra):
    return bot_position(position_id, ticker, 300.0) | {"sl_rate": 50.0, "tp_rate": 5000.0, "open_rate": 100.0,
                                                       "units": 3.0, "entry_date": "2026-11-18"} | extra


FOREIGN = [live_row(1000 + i, "CSPX.L", 100.0) for i in range(3)]


class UnreadableDesk(FakeDesk):
    """positions() as the real desk answers when eToro's P&L has no readable position list."""

    def positions(self):
        out = super().positions()
        out.update(positions=[], positions_readable=False)
        return out


@pytest.mark.unit
def test_a_position_closed_by_etoro_becomes_an_estimated_exit_when_the_bars_touched_the_stop():
    state_with(closed_position())
    desk = FakeDesk(live_positions=FOREIGN)
    _, _, journal = run_decidi(desk=desk, fetch=fetch_with_bars("IUSN.DE", Low=40.0))
    state = stored()
    assert state.positions == []
    assert state.realized_pnl_eur == pytest.approx(3.0 * (50.0 - 100.0))  # estimated at the stop, in EUR
    exit_event = next(e for e in read_journal(journal) if e["event"] == "uscita")
    assert exit_event["motivo"] == "chiusa da eToro (stimato)" and exit_event["stimato"] is True
    assert exit_event["prezzo"] == 50.0 and exit_event["prezzo_stimato_da"] == "stop"
    assert state.breaker["streak"] == 1 and state.closed_unreported == []
    assert any(e["event"] == "riconciliazione" for e in read_journal(journal))
    assert not is_anomaly(load_breaker(state, RiskLimits()))


@pytest.mark.unit
def test_a_server_exit_estimated_at_the_target_when_the_bars_touched_it():
    state_with(closed_position(sl_rate=1.0, tp_rate=120.0))
    run_decidi(desk=FakeDesk(live_positions=FOREIGN), fetch=fetch_with_bars("IUSN.DE", Low=90.0, High=130.0))
    assert stored().realized_pnl_eur == pytest.approx(3.0 * 20.0)


def assert_kept_with_anomaly(*ids):
    state = stored()
    assert sorted(p["position_id"] for p in state.positions) == sorted(ids)
    assert state.realized_pnl_eur == 0.0 and state.closed_unreported == []
    assert is_anomaly(load_breaker(state, RiskLimits()))
    return state


@pytest.mark.unit
@pytest.mark.parametrize("desk_class, rows", [(FakeDesk, []), (UnreadableDesk, FOREIGN)],
                         ids=["empty-list", "unreadable-list"])
def test_absence_in_an_empty_or_unreadable_list_is_not_a_close(desk_class, rows):
    """Reviewer probe 3: a malformed P&L must not turn open positions into booked exits."""
    state_with(closed_position())
    _, lines, journal = run_decidi(desk=desk_class(live_positions=rows), fetch=fetch_with_bars("IUSN.DE", Low=40.0))
    assert_kept_with_anomaly(9100)
    assert not [e for e in read_journal(journal) if e["event"] == "uscita"]
    assert [p for p in written_proposals() if p.kind == "acquisto"] == []
    assert any("non la registro come chiusa" in line or "INTERRUTTORE" in line for line in lines)


@pytest.mark.unit
def test_two_positions_vanishing_together_are_not_booked():
    state_with(closed_position(9100, "IUSN.DE"), closed_position(9101, "EXS1.DE"))
    fetch = fetch_with_bars("IUSN.DE", Low=40.0)
    run_decidi(desk=FakeDesk(live_positions=FOREIGN), fetch=fetch)
    assert_kept_with_anomaly(9100, 9101)


@pytest.mark.unit
def test_a_missing_position_whose_bars_never_touched_stop_or_target_is_not_booked():
    state_with(closed_position(sl_rate=1.0, tp_rate=1.0e6))
    run_decidi(desk=FakeDesk(live_positions=FOREIGN))
    assert_kept_with_anomaly(9100)


@pytest.mark.unit
def test_the_morning_run_without_bars_latches_instead_of_guessing():
    state_with(closed_position())
    desk = FakeDesk(live_positions=FOREIGN)
    code, lines, asked, _ = run_esegui(desk, [sample_buy("CNDX.L")])
    assert code == 0 and asked == [] and submits(desk) == 0
    assert_kept_with_anomaly(9100)


@pytest.mark.unit
def test_probe_three_positions_and_an_empty_live_list_send_nothing():
    state_with(closed_position(9001, "CSPX.L"), closed_position(9002, "EXS1.DE"), closed_position(9003, "IGLN.L"))
    desk = FakeDesk(live_positions=[])
    code, lines, asked, _ = run_esegui(desk, [sample_buy("CNDX.L"), sample_buy("EIMI.L"), sample_buy("IUSN.DE")])
    assert submits(desk) == 0 and asked == []
    assert len(assert_kept_with_anomaly(9001, 9002, 9003).positions) == 3


@pytest.mark.unit
def test_positions_that_are_not_the_bots_are_ignored_with_a_warning():
    foreign = [live_row(1000 + i, "CSPX.L", 100.0) for i in range(63)]
    foreign[0]["instrument_id"] = 3434
    state_with(bot_position(9001, "IGLN.L", 300.0))
    desk = FakeDesk(live_positions=[*foreign, live_row(9001, "IGLN.L", 330.0)])
    _, lines, journal = run_decidi(desk=desk)
    state = stored()
    assert [p["position_id"] for p in state.positions] == [9001]
    assert state.realized_pnl_eur == 0.0
    event = next(e for e in read_journal(journal) if e["event"] == "riconciliazione")
    assert event["estranee"] == 63 and event["estranee_nell_universo"]
    assert any("ignoro" in line for line in lines)
    assert not any(e["event"] == "uscita" for e in read_journal(journal))


@pytest.mark.unit
def test_a_position_on_another_instrument_in_etoro_latches_an_anomaly():
    state_with(bot_position(9001, "CSPX.L", 300.0))
    desk = FakeDesk(live_positions=[live_row(9001, "EXS1.DE", 300.0)])
    _, _, journal = run_decidi(desk=desk)
    breaker = load_breaker(stored(), RiskLimits())
    assert breaker.halted and is_anomaly(breaker)
    assert [p for p in written_proposals() if p.kind == "acquisto"] == []


@pytest.mark.unit
def test_a_halted_breaker_blocks_buys_but_not_the_exit_proposals():
    breaker = CircuitBreaker()
    breaker.update(None, 900.0, [], 0.0)
    state_with(bot_position(9001, "IGLN.L", 300.0), breaker=breaker.state())
    desk = FakeDesk(live_positions=[live_row(9001, "IGLN.L", 330.0)])
    _, lines, journal = run_decidi(desk=desk)
    proposals = written_proposals()
    assert [p.kind for p in proposals] == ["vendita"]
    reasons = [e.get("motivo") for e in read_journal(journal) if e["event"] == "scartato"]
    assert reasons.count("interruttore") == 2
    assert stored().breaker["halted"] is True
    assert any("INTERRUTTORE" in line for line in lines)


@pytest.mark.unit
def test_an_anomaly_halt_blocks_the_exit_proposals_too():
    breaker = CircuitBreaker()
    data = breaker.state() | {"halted": True, "reason": "ANOMALIA: prova"}
    state_with(bot_position(9001, "IGLN.L", 300.0), breaker=data)
    desk = FakeDesk(live_positions=[live_row(9001, "IGLN.L", 330.0)])
    run_decidi(desk=desk)
    assert written_proposals() == []


@pytest.mark.unit
def test_five_losses_in_a_row_stop_the_buys():
    closed = [{"pnl_eur": -5.0}] * 5
    state_with(closed_unreported=closed)
    _, _, journal = run_decidi()
    assert written_proposals() == []
    assert stored().breaker["halted"] is True
    assert any(e["event"] == "interruttore" for e in read_journal(journal))


# ---------------------------------------------------------------------------
# esegui: window, desk, confirmation
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("when", [datetime(2026, 11, 27, 9, 14, tzinfo=ROME), datetime(2026, 11, 27, 10, 31, tzinfo=ROME),
                                  datetime(2026, 11, 27, 8, 0, tzinfo=ROME), datetime(2026, 11, 28, 9, 30, tzinfo=ROME),
                                  datetime(2026, 11, 29, 9, 30, tzinfo=ROME)])
def test_esegui_refuses_outside_the_morning_window_unless_told_otherwise(when):
    desk = FakeDesk()
    write_proposals(DAY, [sample_buy()])
    with pytest.raises(BotError, match="09:15"):
        run_esegui(desk, now=when)
    assert desk.calls == []
    code, _, asked, _ = run_esegui(desk, now=when, fuori_orario=True, solo_anteprima=True)
    assert code == 0 and asked == [] and submits(desk) == 0


@pytest.mark.unit
def test_the_window_edges_are_inside():
    for when in (datetime(2026, 11, 27, 9, 15, tzinfo=ROME), datetime(2026, 11, 27, 10, 30, tzinfo=ROME)):
        code, *_ = run_esegui(FakeDesk(), [sample_buy()], now=when, solo_anteprima=True)
        assert code == 0


@pytest.mark.unit
@pytest.mark.parametrize("environment", ["real", None])
def test_esegui_refuses_a_desk_that_is_not_demo(environment):
    desk = FakeDesk(environment)
    with pytest.raises(BotError, match="demo"):
        run_esegui(desk, [sample_buy()])
    assert desk.calls == []


@pytest.mark.unit
def test_esegui_without_a_configured_desk_explains_what_to_do():
    with pytest.raises(BotError, match="ETORO_API_KEY"):
        esegui(now=MORNING, desk_factory=lambda environ: None, config=BotConfig(), out=lambda text: None)


@pytest.mark.unit
def test_solo_anteprima_previews_and_never_asks_or_sends():
    desk = FakeDesk(live_positions=[live_row(9001)])
    state_with(bot_position(9001, "CSPX.L"))
    code, lines, asked, journal = run_esegui(desk, [sample_sell(), sample_buy("EXS1.DE")], solo_anteprima=True,
                                             typed="CONFERMO")
    assert code == 0 and asked == []
    assert submits(desk) == 0 and "preview" in desk.names() and "preview_close" in desk.names()
    assert any("Solo anteprima" in line for line in lines)
    assert stored().processed == {}  # nothing consumed: the real run can still use the proposals
    assert not [e for e in read_journal(journal) if e["event"] in ("conferma", "invio", "esito")]


@pytest.mark.unit
@pytest.mark.parametrize("typed", ["", "confermo", "SI", "n", "CONFERMO!"])
def test_a_wrong_word_sends_nothing(typed):
    desk = FakeDesk()
    code, lines, asked, _ = run_esegui(desk, [sample_buy()], typed=typed)
    assert code == 1 and len(asked) == 1
    assert submits(desk) == 0
    assert any("Nessun ordine inviato" in line for line in lines)
    assert stored().positions == [] and stored().processed == {}


@pytest.mark.unit
def test_the_word_confermo_sends_and_the_ids_are_stored_in_the_state():
    desk = FakeDesk()
    desk.open_results = [filled_open(position_id=9001, order_id=777, units=1.5, price=100.2, amount=323.4)]
    code, lines, asked, journal = run_esegui(desk, [sample_buy()])
    assert code == 0 and len(asked) == 1 and "CONFERMO" in asked[0]
    state = stored()
    (pos,) = state.positions
    assert pos["position_id"] == 9001 and pos["order_id"] == 777 and pos["ticker"] == "CSPX.L"
    assert pos["instrument_id"] == 3434 and pos["entry_date"] == "2026-11-27" and pos["signal_date"] == "2026-11-26"
    assert pos["open_rate"] == 100.2 and pos["units"] == 1.5 and pos["cost_eur"] == pytest.approx(300.0)
    assert pos["sl_rate"] == pytest.approx(97.4) and pos["tp_rate"] == pytest.approx(105.0)
    assert state.processed["2026-11-26-A-CSPX.L"]["outcome"] == "filled"
    kinds = [e["event"] for e in read_journal(journal)]
    for kind in ("anteprima", "conferma", "invio", "esito"):
        assert kind in kinds


@pytest.mark.unit
def test_a_second_run_does_not_repeat_what_was_already_processed():
    first = FakeDesk()
    run_esegui(first, [sample_buy()])
    assert first.names().count("submit") == 1
    second = FakeDesk(live_positions=[live_row(9001, "CSPX.L", 300.0)])
    code, lines, asked, _ = run_esegui(second)
    assert code == 0 and asked == [] and "preview" not in second.names()
    assert any("Nessuna proposta" in line for line in lines)


@pytest.mark.unit
def test_only_the_confirmed_batch_in_one_go_sells_first_then_buys():
    state_with(bot_position(9001, "CSPX.L", 300.0))
    desk = FakeDesk(live_positions=[live_row(9001, "CSPX.L", 363.0)])
    desk.open_results = [filled_open(position_id=9002)]
    desk.close_results = [filled_close(rate=101.5, proceeds=363.0)]
    run_esegui(desk, [sample_buy("EXS1.DE"), sample_sell(9001, "CSPX.L")])
    assert [n for n in desk.names() if n.startswith("submit")] == ["submit_close", "submit"]
    state = stored()
    assert [p["position_id"] for p in state.positions] == [9002]
    assert state.realized_pnl_eur == pytest.approx(363.0 / 1.10 - 300.0)  # EUR: 30
    assert state.closed_unreported[-1]["pnl_eur"] == pytest.approx(30.0)


@pytest.mark.unit
def test_a_sell_for_a_foreign_position_is_refused_and_the_desk_is_not_asked():
    state_with(bot_position(9001, "CSPX.L", 300.0))
    desk = FakeDesk(live_positions=[live_row(9001), live_row(4242, "EXS1.DE", 400.0)])
    code, lines, asked, journal = run_esegui(desk, [sample_sell(4242, "EXS1.DE")])
    assert code == 0 and asked == []
    assert "preview_close" not in desk.names() and submits(desk) == 0
    assert any("non è del bot" in line for line in lines)


@pytest.mark.unit
def test_an_uncertain_outcome_latches_the_breaker_and_stops_the_batch():
    desk = FakeDesk()
    desk.open_results = [outcome("unknown", ok=False, uncertain=True)]
    code, lines, _, journal = run_esegui(desk, [sample_buy("CSPX.L"), sample_buy("EXS1.DE")])
    assert code == 1 and desk.names().count("submit") == 1
    state = stored()
    breaker = load_breaker(state, RiskLimits())
    assert breaker.halted and is_anomaly(breaker)
    assert state.positions == []
    assert len(state.processed) == 1  # the unsent proposal stays available once the user has checked
    assert any(e["event"] == "interruttore" for e in read_journal(journal))
    assert any("INTERRUTTORE" in line for line in lines)
    # while the latch is on, a new run buys nothing and sells nothing
    again = FakeDesk()
    run_esegui(again, [])
    assert submits(again) == 0 and "preview" not in again.names()


@pytest.mark.unit
def test_a_rejected_order_is_journaled_and_stops_the_batch_without_a_latch():
    desk = FakeDesk()
    desk.open_results = [outcome("rejected", error_message="Mercato chiuso")]
    code, _, _, journal = run_esegui(desk, [sample_buy("CSPX.L"), sample_buy("EXS1.DE")])
    assert code == 1 and desk.names().count("submit") == 1
    state = stored()
    assert state.positions == [] and not load_breaker(state, RiskLimits()).halted
    assert state.processed["2026-11-26-A-CSPX.L"]["outcome"] == "rejected"
    assert [e["outcome"] for e in read_journal(journal) if e["event"] == "esito"] == ["rejected"]


@pytest.mark.unit
def test_an_expired_token_aborts_the_batch_and_the_proposals_stay_available():
    desk = FakeDesk()
    desk.open_results = [GuardError("scaduto", rule="token_expired")]
    code, lines, _, _ = run_esegui(desk, [sample_buy("CSPX.L"), sample_buy("EXS1.DE")])
    assert code == 1 and desk.names().count("submit") == 1
    assert stored().processed == {} and stored().positions == []
    assert any("Rilancia" in line for line in lines)
    retry = FakeDesk()
    code, *_ = run_esegui(retry)
    assert code == 0 and retry.names().count("submit") == 2


@pytest.mark.unit
def test_automatic_confirmation_in_demo_never_asks():
    desk = FakeDesk()
    code, lines, asked, journal = run_esegui(desk, [sample_buy()], config=None, environ={"BOT_DEMO_AUTOCONFERMA": "1"})
    assert code == 0 and asked == [] and desk.names().count("submit") == 1
    assert any("automatico" in e.get("by", "") for e in read_journal(journal) if e["event"] == "conferma")


@pytest.mark.unit
@pytest.mark.parametrize("value", ["0", "true", "", "yes", "11", " 1"])
def test_any_other_value_of_the_option_still_asks(value):
    desk = FakeDesk()
    code, _, asked, _ = run_esegui(desk, [sample_buy()], typed="no", config=None,
                                   environ={"BOT_DEMO_AUTOCONFERMA": value})
    assert code == 1 and len(asked) == 1 and submits(desk) == 0


@pytest.mark.unit
def test_old_proposals_are_consumed_as_expired_and_never_previewed():
    old = DAY - timedelta(days=5)
    write_proposals(old, [sample_buy(day=old)])
    desk = FakeDesk()
    code, lines, asked, journal = run_esegui(desk)
    assert code == 0 and asked == [] and "preview" not in desk.names()
    assert stored().processed[f"{old.isoformat()}-A-CSPX.L"]["outcome"] == "scaduta"
    assert any("scaduta" in str(e.get("motivo")) for e in read_journal(journal))


@pytest.mark.unit
def test_a_halted_breaker_blocks_buys_in_the_morning_but_sells_go_on():
    breaker = CircuitBreaker()
    breaker.update(None, 900.0, [], 0.0)
    state_with(bot_position(9001, "CSPX.L", 300.0), breaker=breaker.state())
    desk = FakeDesk(live_positions=[live_row(9001, "CSPX.L", 330.0)])
    run_esegui(desk, [sample_sell(), sample_buy("EXS1.DE")])
    assert desk.names().count("submit_close") == 1 and desk.names().count("submit") == 0
    assert stored().positions == []


@pytest.mark.unit
def test_without_an_exchange_rate_the_morning_run_does_not_buy():
    def broken_fetch(symbols, start, end):
        return {}

    desk = FakeDesk()
    code, lines, asked, _ = run_esegui(desk, [sample_buy()], fetch=broken_fetch)
    assert code == 0 and asked == [] and submits(desk) == 0
    assert any("Cambio" in line for line in lines)


@pytest.mark.unit
def test_the_gap_guard_consumes_the_proposal():
    desk = FakeDesk(ask=90.0)
    code, lines, asked, _ = run_esegui(desk, [sample_buy(close=100.0)])
    assert code == 0 and asked == [] and submits(desk) == 0
    assert stored().processed["2026-11-26-A-CSPX.L"]["outcome"].startswith("scartata")
    assert any("salto in apertura" in line for line in lines)


# ---------------------------------------------------------------------------
# end to end with the real OrderDesk on the fake eToro
# ---------------------------------------------------------------------------


def etoro_desk(tmp_path):
    desk, fake, _ = make_desk(tmp_path, max_order_usd=400.0)
    fake.instruments[3434] = {"instrumentId": 3434, "displayName": "iShares Core S&P 500 UCITS", "type": "ETF",
                              "symbol": "CSPX.L", "exchangeId": 4}
    fake.rates[3434] = (199.5, 200.0)
    fake.rates[1] = (1.0999, 1.1001)  # eToro's own EUR/USD
    fake.eligibility[3434] = FakeEtoro.eligibility_entry(3434)
    fake.script["costs"] = [lambda call: (200, {"instrumentId": 3434, "symbol": "CSPX.L",
                                                "lastUpdated": "2026-11-12T15:00:00Z",
                                                "costs": [{"costType": "marketSpread", "value": 0.1,
                                                           "currency": "USD"}]})]
    return desk, fake


@pytest.mark.unit
def test_end_to_end_on_the_real_desk_with_a_fake_etoro(tmp_path, monkeypatch):
    monkeypatch.setenv("ETORO_API_KEY", API_KEY)
    monkeypatch.setenv("ETORO_USER_KEY", USER_KEY)
    desk, fake = etoro_desk(tmp_path)
    day, morning = date(2026, 11, 11), datetime(2026, 11, 12, 9, 30, tzinfo=ROME)
    write_proposals(day, [sample_buy("CSPX.L", day=day, close=200.0)])
    lines: list[str] = []
    journal = Journal()
    code = esegui(now=morning, fetch=make_fetch(morning.date()), journal=journal, config=BotConfig(),
                  desk_factory=lambda environ: desk, out=lines.append, input_fn=lambda prompt: "CONFERMO")
    assert code == 0, lines
    created = fake.calls_to("create_order")
    assert len(created) == 1
    body = created[0]["body"]
    assert body["instrumentId"] == 3434 and body["stopLossType"] == "fixed" and body["leverage"] == 1
    assert body["stopLossRate"] == pytest.approx(194.8) and body["takeProfitRate"] == pytest.approx(210.0)
    assert body["amount"] == pytest.approx(300.0 * 1.10 * 0.98)
    assert created[0]["path"].startswith("/api/v2/trading/execution/demo/")
    (pos,) = stored().positions
    assert pos["position_id"] == 9001 and pos["order_id"] == 777 and pos["sl_rate"] == pytest.approx(194.8)
    # the 2 foreign positions of the fake account are untouched, and no key was written anywhere
    assert [c["op"] for c in fake.calls if c["op"] == "close_position"] == []
    for file in tmp_path.rglob("*"):
        if file.is_file():
            text = file.read_text(encoding="utf-8", errors="ignore")
            assert API_KEY not in text and USER_KEY not in text, file
    assert any(file.name.startswith("audit-") for file in tmp_path.rglob("*"))


@pytest.mark.unit
def test_end_to_end_a_real_desk_is_refused_before_any_request(tmp_path):
    desk, fake, _ = make_desk(tmp_path, environment="real", environ={"ETORO_ALLOW_REAL_TRADING": "1"})
    write_proposals(DAY, [sample_buy()])
    with pytest.raises(BotError, match="demo"):
        esegui(now=MORNING, config=BotConfig(), desk_factory=lambda environ: desk, out=lambda text: None,
               input_fn=lambda prompt: "CONFERMO")
    assert fake.calls == []


# ---------------------------------------------------------------------------
# stato, riattiva, command line
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_stato_on_an_empty_directory_shows_nothing_and_sends_nothing():
    lines: list[str] = []
    assert stato(desk_factory=lambda environ: pytest.fail("no desk needed"), out=lines.append) == 0
    text = "\n".join(lines)
    assert "Posizioni del bot: 0" in text and "Interruttore: non attivo" in text and "mai" in text


@pytest.mark.unit
def test_stato_lists_positions_exposure_result_and_breaker():
    breaker = CircuitBreaker()
    breaker.update(None, 900.0, [], 0.0)
    state_with(bot_position(9001, "CSPX.L", 300.0), realized_pnl_eur=-12.5, breaker=breaker.state(),
               last_eurusd=1.10)
    lines: list[str] = []
    stato(out=lines.append)
    text = "\n".join(lines)
    assert "CSPX.L" in text and "9001" in text and "-12.50" in text and "ATTIVO" in text and "300.00" in text


@pytest.mark.unit
def test_stato_live_reads_the_demo_account_only():
    state_with(bot_position(9001, "CSPX.L", 300.0), last_eurusd=1.10)
    desk = FakeDesk(live_positions=[live_row(9001, "CSPX.L", 330.0)])
    lines: list[str] = []
    stato(desk_factory=lambda environ: desk, live=True, out=lines.append)
    assert desk.names() == ["positions"] and "330.00 $" in "\n".join(lines)


@pytest.mark.unit
def test_riattiva_needs_the_exact_word():
    breaker = CircuitBreaker()
    breaker.update(None, 900.0, [], 0.0)
    state_with(breaker=breaker.state())
    lines: list[str] = []
    assert riattiva(input_fn=lambda prompt: "riattiva", out=lines.append) == 1
    assert stored().breaker["halted"] is True
    journal = Journal()
    assert riattiva(input_fn=lambda prompt: "RIATTIVA", out=lines.append, journal=journal) == 0
    assert stored().breaker["halted"] is False
    assert [e["event"] for e in read_journal(journal)] == ["riattivazione"]


@pytest.mark.unit
def test_riattiva_when_nothing_is_halted_does_not_ask():
    lines: list[str] = []
    assert riattiva(input_fn=lambda prompt: pytest.fail("not asked"), out=lines.append) == 0


@pytest.mark.unit
def test_command_line_help_and_stato(capsys, tmp_path):
    with pytest.raises(SystemExit) as info:
        cli.main(["--help"])
    assert info.value.code == 0
    help_text = capsys.readouterr().out
    for word in ("decidi", "esegui", "stato", "riattiva", "demo"):
        assert word in help_text
    assert cli.main(["stato"]) == 0
    assert "Posizioni del bot: 0" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["--fuori-orario"])


@pytest.mark.unit
def test_the_command_line_has_no_real_mode_option():
    parser = cli.build_parser()
    flags = set()
    for action in parser._actions:
        flags.update(action.option_strings)
        for sub in getattr(action, "choices", None) or {}:
            flags.update(opt for a in action.choices[sub]._actions for opt in a.option_strings)
    assert flags == {"-h", "--help", "--solo-anteprima", "--fuori-orario", "--live"}
