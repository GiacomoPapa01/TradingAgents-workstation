"""OrderDesk: guards, confirm tokens, submission and follow-up, closing, positions and the audit log.

Everything runs against the fake eToro of tests/test_broker_etoro.py with an injected clock.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest

from tests.test_broker_etoro import API_KEY, USER_KEY, FakeClock, FakeEtoro, _no_network
from tradingagents.broker import etoro
from tradingagents.broker.etoro import EtoroClient, EtoroConfig, EtoroError
from tradingagents.broker.orders import (
    CLOSE_FINAL_STATUS_IDS,
    OPEN_FINAL_STATUS_IDS,
    GuardError,
    OrderDesk,
    OrderTicket,
    available_cash,
    build_order_body,
    desk_from_env,
    settlement_choice,
)


@pytest.fixture(autouse=True)
def _broker_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADINGAGENTS_BROKER_DIR", str(tmp_path / "broker"))
    monkeypatch.setattr(etoro, "requests_transport", _no_network)
    monkeypatch.setattr("requests.request", _no_network)


def make_desk(tmp_path, environment: str = "demo", fake: FakeEtoro | None = None,
              environ: dict | None = None, **kwargs):
    clock = FakeClock()
    fake = fake or FakeEtoro(environment)
    client = EtoroClient(EtoroConfig(api_key=API_KEY, user_key=USER_KEY, environment=environment),
                         transport=fake, sleep=clock.sleep)
    desk = OrderDesk(client, audit_dir=tmp_path / "audit", now=clock.now, sleep=clock.sleep,
                     environ=environ or {}, **kwargs)
    return desk, fake, clock


def audit_lines(tmp_path) -> list[dict]:
    lines = []
    for file in sorted((tmp_path / "audit").glob("audit-*.jsonl")):
        lines.extend(json.loads(line) for line in file.read_text(encoding="utf-8").splitlines())
    return lines


def aapl(amount=100.0, units=None) -> OrderTicket:
    return OrderTicket(symbol="AAPL", instrument_id=1001, amount_usd=amount if units is None else None, units=units)


# ---------------------------------------------------------------------------
# body and helpers
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_order_body_contains_only_the_documented_fields():
    assert build_order_body(aapl(50)) == {"action": "open", "transaction": "buy", "instrumentId": 1001,
                                          "orderType": "mkt", "leverage": 1, "amount": 50.0,
                                          "orderCurrency": "usd"}
    assert build_order_body(aapl(units=2), settlement_type="real") == {
        "action": "open", "transaction": "buy", "instrumentId": 1001, "orderType": "mkt", "leverage": 1,
        "units": 2.0, "settlementType": "real"}
    for bad in (OrderTicket("AAPL", 1001), OrderTicket("AAPL", 1001, amount_usd=5, units=1),
                OrderTicket("AAPL", 0, amount_usd=5), OrderTicket("", 1001, amount_usd=5),
                OrderTicket("AAPL", 1001, amount_usd=float("inf"))):
        with pytest.raises(GuardError):
            build_order_body(bad)
    with pytest.raises(GuardError):
        build_order_body(aapl(), settlement_type="realFutures")


@pytest.mark.unit
def test_available_cash_follows_the_official_formula():
    pnl = {"clientPortfolio": {"credit": 1000, "ordersForOpen": [
        {"amount": 200, "mirrorId": 0}, {"amount": 200, "mirrorID": 0}, {"amount": 100, "mirrorId": 4}],
        "orders": [{"amount": 150}]}}
    assert available_cash(pnl)["available"] == 450  # the guide's own example
    assert available_cash({"clientPortfolio": {}})["available"] is None


@pytest.mark.unit
def test_settlement_choice_reads_long_leverage_one_configurations():
    entry = FakeEtoro.eligibility_entry
    assert settlement_choice(entry(1, settlements=("real",)))["chosen"] == "real"
    assert settlement_choice(entry(1, settlements=("real",)))["send"] is False
    both = settlement_choice(entry(1, settlements=("real", "cfd")))
    assert both["chosen"] == "real" and both["send"] is True
    only_cfd = settlement_choice(entry(1, settlements=("cfd",)))
    assert only_cfd["chosen"] == "cfd" and only_cfd["send"] is False
    upper = {"leverageConfigs": [{"settlementType": "CFD", "direction": "LONG", "leverageValues": [1, 2]}]}
    assert settlement_choice(upper)["chosen"] == "cfd"
    potential = {"leverageConfigs": [{"settlementType": "real", "direction": "long", "leverageValues": [1],
                                      "isPotential": True}]}
    assert settlement_choice(potential)["chosen"] is None
    leveraged_only = {"leverageConfigs": [{"settlementType": "cfd", "direction": "long", "leverageValues": [2, 5]}]}
    assert settlement_choice(leveraged_only)["chosen"] is None


@pytest.mark.unit
def test_status_ids_documented():
    assert {3, 4, 5, 7, 8, 9, 10} == OPEN_FINAL_STATUS_IDS
    assert {3, 4, 7, 8, 9, 10} == CLOSE_FINAL_STATUS_IDS


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_desk_reads_its_limits_from_the_environment(tmp_path):
    desk, _, _ = make_desk(tmp_path, environ={"ETORO_MAX_ORDER_USD": "250", "ETORO_ALLOW_REAL_TRADING": "1",
                                              "ETORO_ALLOW_CFD": "1"})
    assert desk.max_order_usd == 250 and desk.allow_real and desk.allow_cfd
    desk, _, _ = make_desk(tmp_path, environ={"ETORO_MAX_ORDER_USD": "molto", "ETORO_ALLOW_REAL_TRADING": "yes"})
    assert desk.max_order_usd == 500 and not desk.allow_real
    assert desk.status()["warnings"]
    desk, _, _ = make_desk(tmp_path, environ={"ETORO_ALLOW_REAL_TRADING": "1"}, allow_real=False)
    assert not desk.allow_real


@pytest.mark.unit
def test_unconfigured_desk_explains_itself(tmp_path):
    desk = desk_from_env({}, audit_dir=tmp_path / "audit")
    status = desk.status()
    assert status["configured"] is False and status["environment"] is None
    with pytest.raises(GuardError) as info:
        desk.preview(aapl())
    assert info.value.rule == "not_configured"
    bad = desk_from_env({"ETORO_API_KEY": API_KEY, "ETORO_USER_KEY": USER_KEY, "ETORO_ENV": "live"},
                        audit_dir=tmp_path / "audit")
    assert bad.client is None and "ETORO_ENV" in bad.status()["error"]


@pytest.mark.unit
def test_status_shows_identity_but_never_the_keys(tmp_path):
    desk, _, _ = make_desk(tmp_path)
    status = desk.status()
    assert status["configured"] and status["username"] == "tester" and status["environment"] == "demo"
    assert "etoro-public:demo:write" in status["scopes"]
    text = json.dumps(status) + repr(desk)
    assert API_KEY not in text and USER_KEY not in text


# ---------------------------------------------------------------------------
# guards
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_real_environment_is_blocked_without_explicit_permission(tmp_path):
    desk, fake, _ = make_desk(tmp_path, environment="real")
    with pytest.raises(GuardError) as info:
        desk.preview(aapl())
    assert info.value.rule == "real_not_allowed" and "ETORO_ALLOW_REAL_TRADING=1" in info.value.message
    with pytest.raises(GuardError):
        desk.preview_close(555)
    assert fake.calls == []
    allowed, fake, _ = make_desk(tmp_path, environment="real", environ={"ETORO_ALLOW_REAL_TRADING": "1"})
    preview = allowed.preview(aapl())
    assert preview["environment"] == "real"
    assert all("/demo/" not in c["path"] for c in fake.calls)


@pytest.mark.unit
def test_amount_above_the_cap_is_refused_before_any_request(tmp_path):
    desk, fake, _ = make_desk(tmp_path, max_order_usd=80)
    with pytest.raises(GuardError) as info:
        desk.preview(aapl(100))
    assert info.value.rule == "cap"
    assert fake.calls == []


@pytest.mark.unit
def test_units_above_the_cap_are_refused(tmp_path):
    desk, _, _ = make_desk(tmp_path, max_order_usd=300)
    with pytest.raises(GuardError) as info:
        desk.preview(aapl(units=2))  # 2 x 200 USD
    assert info.value.rule == "cap"


@pytest.mark.unit
def test_amount_above_available_cash_is_refused(tmp_path):
    fake = FakeEtoro()
    fake.credit = 150.0  # 150 - 125 pending = 25 available
    desk, _, _ = make_desk(tmp_path, fake=fake)
    with pytest.raises(GuardError) as info:
        desk.preview(aapl(100))
    assert info.value.rule == "cash" and "25.00" in info.value.message


@pytest.mark.unit
def test_instrument_not_open_for_trading_is_refused(tmp_path):
    fake = FakeEtoro()
    fake.eligibility[1001] = FakeEtoro.eligibility_entry(1001, allow_open=False)
    desk, _, _ = make_desk(tmp_path, fake=fake)
    with pytest.raises(GuardError) as info:
        desk.preview(aapl())
    assert info.value.rule == "not_tradable"
    del fake.eligibility[1001]
    with pytest.raises(GuardError) as info:
        desk.preview(aapl())
    assert info.value.rule == "not_tradable"


@pytest.mark.unit
def test_amount_below_the_minimum_is_refused(tmp_path):
    fake = FakeEtoro()
    fake.eligibility[1001] = FakeEtoro.eligibility_entry(1001, minimum=50.0)
    desk, _, _ = make_desk(tmp_path, fake=fake)
    with pytest.raises(GuardError) as info:
        desk.preview(aapl(20))
    assert info.value.rule == "minimum" and "50.00" in info.value.message


@pytest.mark.unit
def test_cfd_only_instrument_needs_allow_cfd(tmp_path):
    fake = FakeEtoro()
    fake.eligibility[1001] = FakeEtoro.eligibility_entry(1001, settlements=("cfd",))
    desk, _, _ = make_desk(tmp_path, fake=fake)
    with pytest.raises(GuardError) as info:
        desk.preview(aapl())
    assert info.value.rule == "cfd_not_allowed"
    permissive, fake2, _ = make_desk(tmp_path, fake=fake, environ={"ETORO_ALLOW_CFD": "1"})
    preview = permissive.preview(aapl())
    assert preview["settlement"] == "cfd" and "settlementType" not in preview["order"]
    assert any("CFD" in w for w in preview["warnings"])


@pytest.mark.unit
def test_settlement_type_is_sent_only_when_needed(tmp_path):
    fake = FakeEtoro()
    fake.eligibility[1001] = FakeEtoro.eligibility_entry(1001, settlements=("real",))
    desk, _, _ = make_desk(tmp_path, fake=fake)
    assert "settlementType" not in desk.preview(aapl())["order"]
    fake.eligibility[1001] = FakeEtoro.eligibility_entry(1001, settlements=("cfd", "real"))
    assert desk.preview(aapl())["order"]["settlementType"] == "real"


@pytest.mark.unit
def test_symbol_must_match_the_instrument(tmp_path):
    desk, _, _ = make_desk(tmp_path)
    with pytest.raises(GuardError) as info:
        desk.preview(OrderTicket(symbol="MSFT", instrument_id=1001, amount_usd=50))
    assert info.value.rule == "instrument"
    with pytest.raises(GuardError) as info:
        desk.preview(OrderTicket(symbol="XYZ", instrument_id=99999, amount_usd=50))
    assert info.value.rule == "instrument"


@pytest.mark.unit
def test_units_need_a_price_known_to_be_in_dollars(tmp_path):
    desk, _, _ = make_desk(tmp_path)
    with pytest.raises(GuardError) as info:
        desk.preview(OrderTicket(symbol="ENI.MI", instrument_id=2001, units=3))
    assert info.value.rule == "sizing"
    preview = desk.preview(OrderTicket(symbol="ENI.MI", instrument_id=2001, amount_usd=50))
    assert preview["estimated_units"] is None


@pytest.mark.unit
def test_whole_unit_instruments(tmp_path):
    fake = FakeEtoro()
    fake.eligibility[1001] = FakeEtoro.eligibility_entry(1001, quantity="whole")
    desk, _, _ = make_desk(tmp_path, fake=fake)
    with pytest.raises(GuardError) as info:
        desk.preview(aapl(100))  # half a share
    assert info.value.rule == "fractional"
    with pytest.raises(GuardError):
        desk.preview(aapl(units=0.5))


# ---------------------------------------------------------------------------
# confirm tokens
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_unknown_token_is_refused(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    for token in ("", "nope", None):
        with pytest.raises(GuardError) as info:
            desk.submit(token)
        assert info.value.rule == "token_unknown"
    assert fake.calls_to("create_order") == []


@pytest.mark.unit
def test_expired_token_is_refused(tmp_path):
    desk, fake, clock = make_desk(tmp_path)
    preview = desk.preview(aapl())
    clock.t += timedelta(seconds=120)
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"])
    assert info.value.rule == "token_expired"
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"])
    assert info.value.rule == "token_used"
    assert fake.calls_to("create_order") == []


@pytest.mark.unit
def test_token_is_single_use(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    preview = desk.preview(aapl())
    assert desk.submit(preview["confirm_token"])["outcome"] == "filled"
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"])
    assert info.value.rule == "token_used"
    assert len(fake.calls_to("create_order")) == 1


@pytest.mark.unit
def test_token_built_for_another_ticket_is_refused(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    ticket = aapl(100)
    preview = desk.preview(ticket)
    ticket.amount_usd = 400.0
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"], ticket=ticket)
    assert info.value.rule == "token_mismatch"
    assert fake.calls_to("create_order") == []
    other = desk.preview(aapl(100))
    with pytest.raises(GuardError):
        desk.submit_close(other["confirm_token"])  # an open token is not a close token
    assert fake.calls_to("close_position") == []


@pytest.mark.unit
def test_tokens_are_random_and_bound_to_the_preview(tmp_path):
    desk, _, _ = make_desk(tmp_path)
    tokens = {desk.preview(aapl())["confirm_token"] for _ in range(3)}
    assert len(tokens) == 3 and all(len(t) >= 40 for t in tokens)


@pytest.mark.unit
def test_submit_rechecks_every_guard(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    preview = desk.preview(aapl())
    fake.eligibility[1001] = FakeEtoro.eligibility_entry(1001, allow_open=False)
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"])
    assert info.value.rule == "not_tradable"
    fake.eligibility[1001] = FakeEtoro.eligibility_entry(1001)
    preview = desk.preview(aapl())
    fake.credit = 100.0
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"])
    assert info.value.rule == "cash"
    fake.credit = 1000.0
    preview = desk.preview(aapl())
    fake.eligibility[1001] = FakeEtoro.eligibility_entry(1001, settlements=("real",))
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"])
    assert info.value.rule == "changed"
    assert fake.calls_to("create_order") == []


# ---------------------------------------------------------------------------
# submission
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_happy_path_preview_submit_filled(tmp_path):
    desk, fake, clock = make_desk(tmp_path)
    preview = desk.preview(aapl(100))
    assert preview["instrument"]["name"] == "Apple Inc" and preview["instrument"]["yahoo"] == "AAPL"
    assert preview["settlement"] == "real" and preview["confirm_word"] == "COMPRA"
    assert preview["estimated_units"] == pytest.approx(0.5)
    assert preview["price"] == {"bid": 199.5, "ask": 200.0, "date": "2026-11-12T15:00:00Z",
                                "quote_type": "realtime"}
    assert preview["costs"]["entry_cost_usd"] == pytest.approx(1.15)
    assert preview["cash"]["available"] == pytest.approx(875.0)
    assert preview["cash"]["required"] == pytest.approx(101.0)
    assert preview["cash"]["after"] == pytest.approx(774.0)
    assert preview["expires_in_seconds"] == 120
    assert any("stime" in n for n in preview["notes"])
    assert fake.calls_to("create_order") == []

    result = desk.submit(preview["confirm_token"], ticket=aapl(100))
    posts = fake.calls_to("create_order")
    assert len(posts) == 1
    assert posts[0]["body"] == preview["order"]
    request_id = posts[0]["headers"]["x-request-id"]
    lookups = fake.calls_to("order_lookup")
    assert {c["query"]["referenceId"] for c in lookups} == {request_id}
    assert result["ok"] and result["outcome"] == "filled" and result["final"]
    assert result["order_id"] == 777 and result["request_id"] == request_id
    assert result["positions"][0]["position_id"] == 9001
    assert result["lookups"] == 2 and clock.slept == [1.0]
    events = [line["event"] for line in audit_lines(tmp_path)]
    assert events == ["preview", "submit", "response", "response"]
    assert all(line["environment"] == "demo" for line in audit_lines(tmp_path))


@pytest.mark.unit
def test_pending_order_when_the_market_is_closed(tmp_path):
    fake = FakeEtoro()
    fake.lookup_statuses = [11]
    desk, _, clock = make_desk(tmp_path, fake=fake)
    start = clock.t
    result = desk.submit(desk.preview(aapl())["confirm_token"])
    assert result["outcome"] == "pending" and result["final"] is False and result["ok"]
    assert "apertura del mercato" in result["message"] and "Non reinviarlo" in result["message"]
    assert (clock.t - start).total_seconds() == pytest.approx(20)
    assert result["lookups"] == 21
    assert len(fake.calls_to("create_order")) == 1


@pytest.mark.unit
def test_rejected_order_reports_the_reason(tmp_path):
    fake = FakeEtoro()
    fake.lookup_statuses = [4]
    desk, _, _ = make_desk(tmp_path, fake=fake)
    result = desk.submit(desk.preview(aapl())["confirm_token"])
    assert result["outcome"] == "rejected" and not result["ok"] and "Mercato chiuso" in result["message"]


@pytest.mark.unit
def test_post_timeout_is_followed_by_a_lookup_never_a_resend(tmp_path):
    fake = FakeEtoro()
    fake.script["create_order"] = [TimeoutError()]
    desk, _, _ = make_desk(tmp_path, fake=fake)
    result = desk.submit(desk.preview(aapl())["confirm_token"])
    assert len(fake.calls_to("create_order")) == 1
    request_id = fake.calls_to("create_order")[0]["headers"]["x-request-id"]
    assert fake.calls_to("order_lookup")[0]["query"]["referenceId"] == request_id
    assert result["outcome"] == "filled" and "andata persa" in result["message"]
    assert [line["event"] for line in audit_lines(tmp_path)].count("error") == 1


@pytest.mark.unit
def test_post_5xx_with_an_order_that_cannot_be_found(tmp_path):
    fake = FakeEtoro()
    fake.script["create_order"] = [(502, "")]
    fake.script["order_lookup"] = [(404, {"title": "Not Found", "detail": "Order not found."})] * 30
    desk, _, _ = make_desk(tmp_path, fake=fake)
    result = desk.submit(desk.preview(aapl())["confirm_token"])
    assert len(fake.calls_to("create_order")) == 1
    assert result["outcome"] == "unknown" and result["uncertain"] and result["sent"] is None
    assert "NON reinviarlo" in result["message"]


@pytest.mark.unit
def test_post_4xx_is_a_definite_rejection(tmp_path):
    fake = FakeEtoro()
    fake.script["create_order"] = [(400, {"title": "Bad Request", "detail": "Amount too small"})]
    desk, _, _ = make_desk(tmp_path, fake=fake)
    result = desk.submit(desk.preview(aapl())["confirm_token"])
    assert result["outcome"] == "rejected" and "Amount too small" in result["message"]
    assert fake.calls_to("order_lookup") == []


@pytest.mark.unit
def test_order_status(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    desk.submit(desk.preview(aapl())["confirm_token"])
    status = desk.order_status(777)
    assert status["outcome"] == "filled" and fake.calls_to("order_lookup")[-1]["query"] == {"orderId": "777"}
    assert desk.order_status(4242)["outcome"] == "unknown"


@pytest.mark.unit
def test_audit_failure_stops_the_order(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    preview = desk.preview(aapl())
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    desk._audit_log.directory = blocker
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"])
    assert info.value.rule == "audit"
    assert fake.calls_to("create_order") == []


@pytest.mark.unit
@pytest.mark.parametrize("payload", ["[]", "null", "123"])
def test_a_200_with_an_unexpected_body_is_followed_up_never_resent(tmp_path, payload):
    fake = FakeEtoro()
    fake.script["create_order"] = [(200, payload)]
    desk, _, _ = make_desk(tmp_path, fake=fake)
    result = desk.submit(desk.preview(aapl())["confirm_token"])
    assert len(fake.calls_to("create_order")) == 1
    assert fake.calls_to("order_lookup")
    assert result["outcome"] == "unknown" and "NON reinviarlo" in result["message"]
    fake.script["close_position"] = [(200, payload)]
    result = desk.submit_close(desk.preview_close(555)["confirm_token"])
    assert len(fake.calls_to("close_position")) == 1
    assert result["outcome"] == "unknown" and "NON reinviarla" in result["message"]


@pytest.mark.unit
def test_a_redirected_post_is_looked_up_not_reported_as_rejected(tmp_path):
    fake = FakeEtoro()
    fake.script["create_order"] = [(307, "", {"Location": "https://elsewhere.example/"})]
    desk, _, _ = make_desk(tmp_path, fake=fake)
    result = desk.submit(desk.preview(aapl())["confirm_token"])
    assert len(fake.calls_to("create_order")) == 1
    assert fake.calls_to("order_lookup") and result["outcome"] == "unknown"


@pytest.mark.unit
def test_one_token_submitted_from_two_threads_sends_one_order(tmp_path):
    import threading

    desk, fake, _ = make_desk(tmp_path)
    token = desk.preview(aapl())["confirm_token"]
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def run():
        barrier.wait()
        try:
            outcomes.append(desk.submit(token)["outcome"])
        except GuardError as exc:
            outcomes.append(exc.rule)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert sorted(outcomes) == ["filled", "token_used"]
    assert len(fake.calls_to("create_order")) == 1


@pytest.mark.unit
def test_environment_switched_between_preview_and_submit_is_refused(tmp_path):
    desk, demo_fake, _ = make_desk(tmp_path)
    token = desk.preview(aapl())["confirm_token"]
    real_fake = FakeEtoro("real")
    desk.client = EtoroClient(EtoroConfig(api_key=API_KEY, user_key=USER_KEY, environment="real"),
                              transport=real_fake, sleep=lambda s: None)
    desk.allow_real = True
    with pytest.raises(GuardError) as info:
        desk.submit(token)
    assert info.value.rule == "token_mismatch"
    assert demo_fake.calls_to("create_order") == [] and real_fake.calls_to("create_order") == []


@pytest.mark.unit
@pytest.mark.parametrize("value", ["0", "false", "", "no"])
def test_a_non_boolean_switch_is_not_read_as_true(tmp_path, value):
    desk, fake, _ = make_desk(tmp_path, environment="real", allow_real=value, allow_cfd=value)
    assert desk.allow_real is False and desk.allow_cfd is False
    with pytest.raises(GuardError) as info:
        desk.preview(aapl())
    assert info.value.rule == "real_not_allowed" and fake.calls == []


@pytest.mark.unit
def test_unknown_instrument_404_is_a_guard(tmp_path):
    fake = FakeEtoro()
    fake.script["instruments"] = [(404, {"success": False, "error": {"code": "NotFound", "message": "none"}})]
    desk, _, _ = make_desk(tmp_path, fake=fake)
    with pytest.raises(GuardError) as info:
        desk.preview(OrderTicket(symbol="XYZ", instrument_id=99999, amount_usd=50))
    assert info.value.rule == "instrument"


@pytest.mark.unit
def test_preview_warns_about_a_pending_order_on_the_same_instrument(tmp_path):
    desk, _, _ = make_desk(tmp_path)
    preview = desk.preview(aapl())  # the fake has a manual pending order on 1001
    assert any("in attesa" in w for w in preview["warnings"])
    other = desk.preview(OrderTicket(symbol="BTC", instrument_id=100000, amount_usd=50))
    assert not any("in attesa" in w for w in other["warnings"])


@pytest.mark.unit
def test_order_status_by_reference_id_after_a_lost_response(tmp_path):
    fake = FakeEtoro()
    fake.script["create_order"] = [(502, "")]
    fake.script["order_lookup"] = [(404, {"title": "Not Found", "detail": "Order not found."})] * 30
    desk, _, _ = make_desk(tmp_path, fake=fake)
    result = desk.submit(desk.preview(aapl())["confirm_token"])
    assert result["outcome"] == "unknown"
    fake.script["order_lookup"] = []
    fake.lookup_statuses = [3]
    later = desk.order_status(reference_id=result["request_id"])
    assert later["outcome"] == "filled" and later["order_id"] == 777
    assert fake.calls_to("order_lookup")[-1]["query"] == {"referenceId": result["request_id"]}
    with pytest.raises(ValueError):
        desk.order_status()


# ---------------------------------------------------------------------------
# closing
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_close_is_refused_while_a_close_order_for_the_position_is_pending(tmp_path):
    fake = FakeEtoro()
    fake.orders_for_close.append({"orderId": 890, "positionId": 555, "instrumentId": 1001})
    desk, _, _ = make_desk(tmp_path, fake=fake)
    with pytest.raises(GuardError) as info:
        desk.preview_close(555)
    assert info.value.rule == "position" and "890" in info.value.message
    preview = desk.preview_close(556)  # another position is not affected
    assert preview["position_id"] == 556
    fake.orders_for_close.append({"orderId": 891, "positionId": 556, "instrumentId": 2001})
    with pytest.raises(GuardError):
        desk.submit_close(preview["confirm_token"])  # re-checked at submission
    assert fake.calls_to("close_position") == []


@pytest.mark.unit
def test_close_full_position(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    preview = desk.preview_close(555)
    assert preview["full_close"] and preview["order"] == {"InstrumentID": 1001}
    assert preview["estimated_value_usd"] == pytest.approx(399.0) and preview["confirm_word"] == "CHIUDI"
    result = desk.submit_close(preview["confirm_token"])
    posts = fake.calls_to("close_position")
    assert len(posts) == 1 and posts[0]["path"].endswith("/demo/market-close-orders/positions/555")
    assert posts[0]["body"] == {"InstrumentID": 1001}
    assert result["outcome"] == "filled" and result["order_id"] == 888 and result["proceeds"] == 399.0
    assert {c["path"] for c in fake.calls_to("close_order")} == {"/api/v1/trading/info/demo/close-orders/888"}
    with pytest.raises(GuardError):
        desk.submit_close(preview["confirm_token"])
    assert "close" in [line["event"] for line in audit_lines(tmp_path)]


@pytest.mark.unit
def test_close_partial_position(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    preview = desk.preview_close(555, units=0.5)
    assert not preview["full_close"] and preview["order"] == {"InstrumentID": 1001, "UnitsToDeduct": 0.5}
    assert preview["estimated_value_usd"] == pytest.approx(399.0 / 4)
    desk.submit_close(preview["confirm_token"])
    assert fake.calls_to("close_position")[0]["body"]["UnitsToDeduct"] == 0.5
    whole = desk.preview_close(555, units=2.0)  # all the units: a full close
    assert whole["full_close"] and "UnitsToDeduct" not in whole["order"]


@pytest.mark.unit
def test_close_guards(tmp_path):
    fake = FakeEtoro()
    fake.eligibility[1001] = FakeEtoro.eligibility_entry(1001, partial_close=False)
    desk, _, _ = make_desk(tmp_path, fake=fake)
    with pytest.raises(GuardError) as info:
        desk.preview_close(555, units=1.0)
    assert info.value.rule == "not_tradable"
    with pytest.raises(GuardError) as info:
        desk.preview_close(555, units=5.0)
    assert info.value.rule == "position"
    with pytest.raises(GuardError) as info:
        desk.preview_close(999)
    assert info.value.rule == "position"
    fake.positions[0]["mirrorID"] = 12
    with pytest.raises(GuardError):
        desk.preview_close(555)
    assert fake.calls_to("close_position") == []


@pytest.mark.unit
def test_close_in_the_real_environment_uses_the_real_spelling(tmp_path):
    desk, fake, _ = make_desk(tmp_path, environment="real", environ={"ETORO_ALLOW_REAL_TRADING": "1"})
    preview = desk.preview_close(555, units=1.0)
    assert preview["order"] == {"InstrumentId": 1001, "UnitsToDeduct": 1.0}
    desk.submit_close(preview["confirm_token"])
    post = fake.calls_to("close_position")[0]
    assert post["path"] == "/api/v1/trading/execution/market-close-orders/positions/555"
    assert fake.calls_to("close_order")[0]["path"] == "/api/v1/trading/info/real/close-orders/888"


@pytest.mark.unit
def test_close_timeout_reads_the_account_instead_of_resending(tmp_path):
    fake = FakeEtoro()

    def lost_answer(_call):
        # eToro creates the close order, then the answer is lost on the way back
        fake.orders_for_close.append({"orderId": 890, "positionId": 555, "instrumentId": 1001})
        raise TimeoutError

    fake.script["close_position"] = [lost_answer]
    desk, _, _ = make_desk(tmp_path, fake=fake)
    preview = desk.preview_close(555)
    result = desk.submit_close(preview["confirm_token"])
    assert len(fake.calls_to("close_position")) == 1
    assert result["outcome"] == "pending" and result["order_id"] == 890 and result["uncertain"]
    fake.orders_for_close.clear()
    fake.script["close_position"] = [(500, "")]
    result = desk.submit_close(desk.preview_close(555)["confirm_token"])
    assert result["outcome"] == "unknown" and "NON reinviarla" in result["message"]
    assert len(fake.calls_to("close_position")) == 2


@pytest.mark.unit
def test_close_pending_until_market_opens(tmp_path):
    fake = FakeEtoro()
    fake.close_statuses = [11]
    desk, _, clock = make_desk(tmp_path, fake=fake)
    start = clock.t
    result = desk.submit_close(desk.preview_close(555)["confirm_token"])
    assert result["outcome"] == "pending" and not result["final"]
    assert (clock.t - start).total_seconds() == pytest.approx(20)


# ---------------------------------------------------------------------------
# positions
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_positions_join_names_rates_and_pnl(tmp_path):
    desk, _, _ = make_desk(tmp_path)
    data = desk.positions()
    by_id = {p["position_id"]: p for p in data["positions"]}
    apple, eni = by_id[555], by_id[556]
    assert apple["symbol"] == "AAPL" and apple["name"] == "Apple Inc" and apple["yahoo"] == "AAPL"
    assert apple["bid"] == 199.5 and apple["value"] == pytest.approx(399.0)
    assert apple["profit"] == pytest.approx(19.0) and apple["profit_pct"] == pytest.approx(19 / 380)
    assert apple["settlement"] == "real"
    assert eni["yahoo"] is None and eni["value"] == pytest.approx(125.0)
    assert data["cash"]["available"] == pytest.approx(875.0)
    assert data["total"] == pytest.approx(399 + 125 + 875)
    assert apple["weight"] == pytest.approx(399 / 1399)
    assert data["unmapped"] == ["ENI.MI"]
    assert any("P&L" in n for n in data["notes"])
    json.dumps(data, allow_nan=False)


@pytest.mark.unit
def test_positions_use_the_symbol_overrides_file(tmp_path):
    broker = tmp_path / "broker"
    broker.mkdir()
    (broker / "symbol_map.json").write_text(json.dumps({"ENI.MI": "ENI.MI"}), encoding="utf-8")
    desk, _, _ = make_desk(tmp_path)
    data = desk.positions()
    assert {p["symbol"]: p["yahoo"] for p in data["positions"]} == {"AAPL": "AAPL", "ENI.MI": "ENI.MI"}
    assert data["unmapped"] == []


# ---------------------------------------------------------------------------
# no key material anywhere
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_keys_never_reach_the_audit_log_or_any_error(tmp_path):
    fake = FakeEtoro()
    desk, _, _ = make_desk(tmp_path, fake=fake)
    errors: list[str] = []
    desk.submit(desk.preview(aapl())["confirm_token"])
    desk.submit_close(desk.preview_close(555)["confirm_token"])
    leaky = {"errorCode": "Forbidden", "errorMessage": f"bad key {API_KEY} for {USER_KEY}",
             "x-api-key": API_KEY, "userKey": USER_KEY, "detail": {"apiKey": API_KEY}}
    fake.script["create_order"] = [(403, leaky)]
    result = desk.submit(desk.preview(aapl())["confirm_token"])
    errors.append(json.dumps(result))
    fake.script["eligibility"] = [(401, leaky)]
    with pytest.raises(EtoroError) as info:
        desk.preview(aapl())
    errors += [str(info.value), repr(info.value), json.dumps(info.value.to_dict())]
    for attempt in (lambda: desk.submit("x"), lambda: desk.preview(aapl(10_000))):
        with pytest.raises(GuardError) as guard:
            attempt()
        errors.append(str(guard.value))
    errors += [json.dumps(desk.status()), json.dumps(desk.positions()), repr(desk)]
    files = [f for f in (tmp_path / "audit").rglob("*") if f.is_file()]
    assert files
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert API_KEY not in text and USER_KEY not in text
        for line in text.splitlines():
            entry = json.loads(line)
            assert {"ts", "event", "environment"} <= set(entry)
            assert "x-api-key" not in line and "userKey" not in line and "confirm_token" not in line
    for text in errors:
        assert API_KEY not in text and USER_KEY not in text
    events = {json.loads(line)["event"] for f in files for line in f.read_text(encoding="utf-8").splitlines()}
    assert {"preview", "submit", "response", "error", "close"} <= events


@pytest.mark.unit
def test_audit_lines_record_request_ids_and_status(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    desk.submit(desk.preview(aapl())["confirm_token"])
    lines = audit_lines(tmp_path)
    submit = next(line for line in lines if line["event"] == "submit")
    request_id = fake.calls_to("create_order")[0]["headers"]["x-request-id"]
    assert submit["request_id"] == request_id and uuid.UUID(request_id)
    assert submit["ticket"]["symbol"] == "AAPL" and submit["order"]["amount"] == 100.0
    response = [line for line in lines if line["event"] == "response"]
    assert response[0]["http_status"] == 200 and response[0]["body"]["orderId"] == 777
    assert response[-1]["outcome"] == "filled"
    assert (tmp_path / "audit" / "audit-2026-11.jsonl").exists()
