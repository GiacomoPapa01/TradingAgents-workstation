"""Follow-up of an open order when eToro's orders:lookup answers 404 (BOT_SPEC 9.6).

On the demo account an executed order answered 404 to every lookup by referenceId while the lookup
by orderId and the account P&L showed it. The desk now looks the order up by its id and then in the
P&L (position ``orderID``), never resends, and never guesses when the create answer was lost.
Fakes only, no network.
"""

from __future__ import annotations

import json

import pytest

from tests.test_broker_etoro import API_KEY, USER_KEY, FakeEtoro, _no_network
from tests.test_broker_orders import aapl, make_desk
from tradingagents.broker import etoro
from tradingagents.broker.orders import GuardError, positions_of_order

NOT_FOUND = {"message": "No external operation was found for referenceId x"}


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADINGAGENTS_BROKER_DIR", str(tmp_path / "broker"))
    monkeypatch.setattr(etoro, "requests_transport", _no_network)
    monkeypatch.setattr("requests.request", _no_network)


class LookupFake(FakeEtoro):
    """The fake eToro with switchable 404s on the order lookup, one per query parameter."""

    def __init__(self) -> None:
        super().__init__("demo")
        self.reference_404 = True
        self.order_id_404 = True
        self.after_create: list[dict] = []  # positions that appear in the P&L once the order is sent

    def handle(self, key, call):
        if key == "create_order" and self.after_create:
            answer = super().handle(key, call)
            self.positions.extend(self.after_create)
            return answer
        if key == "order_lookup":
            query = call["query"]
            if ("referenceId" in query and self.reference_404) or ("orderId" in query and self.order_id_404):
                return 404, NOT_FOUND
        return super().handle(key, call)


def position_of(order_id, *, instrument_id=1001, position_id=4001, **extra) -> dict:
    row = {"positionID": position_id, "CID": 1, "openDateTime": "2026-11-12T15:00:01.5Z", "openRate": 200.25,
           "instrumentID": instrument_id, "isBuy": True, "leverage": 1, "amount": 99.99, "units": 0.4993,
           "mirrorID": 0, "orderID": order_id, "orderType": 17, "totalFees": 0.0}
    row.update(extra)
    return row


def run_submit(tmp_path, fake, **desk_kwargs):
    desk, _, clock = make_desk(tmp_path, fake=fake, **desk_kwargs)
    preview = desk.preview(aapl())
    return desk, clock, desk.submit(preview["confirm_token"])


def raw_audit(tmp_path) -> str:
    return "".join(f.read_text(encoding="utf-8") for f in sorted((tmp_path / "audit").glob("audit-*.jsonl")))


def audit_events(tmp_path) -> list[dict]:
    return [json.loads(line) for line in raw_audit(tmp_path).splitlines()]


# 777 is the id the fake gives to the first order it receives.


@pytest.mark.unit
def test_404_then_pnl_with_the_order_is_filled_with_that_position(tmp_path):
    fake = LookupFake()
    fake.after_create.append(position_of(777))
    _, _, result = run_submit(tmp_path, fake)
    assert result["ok"] is True and result["outcome"] == "filled"
    assert result["final"] is True and result["uncertain"] is False
    assert result["reconciled_from_pnl"] is True and result["order_id"] == 777
    assert len(result["positions"]) == 1
    position = result["positions"][0]
    assert position["position_id"] == 4001 and position["units"] == pytest.approx(0.4993)
    assert position["open_rate"] == pytest.approx(200.25) and position["opened"] == "2026-11-12T15:00:01.5Z"
    assert "P&L" in result["message"] and "4001" in result["message"]
    assert len(fake.calls_to("create_order")) == 1


@pytest.mark.unit
def test_reference_404_but_order_id_lookup_works_needs_no_pnl(tmp_path):
    fake = LookupFake()
    fake.order_id_404 = False
    _, _, result = run_submit(tmp_path, fake)
    assert result["outcome"] == "filled" and result["final"] and not result["uncertain"]
    assert "reconciled_from_pnl" not in result
    assert result["positions"][0]["position_id"] == 9001
    queries = [c["query"] for c in fake.calls_to("order_lookup")]
    assert "referenceId" in queries[0] and any("orderId" in q for q in queries)
    assert len(fake.calls_to("pnl")) == 2  # only the two guard reads of preview and submit
    assert len(fake.calls_to("create_order")) == 1


@pytest.mark.unit
def test_working_lookup_by_reference_is_unchanged(tmp_path):
    fake = LookupFake()
    fake.reference_404 = False
    _, _, result = run_submit(tmp_path, fake)
    assert result["outcome"] == "filled" and "reconciled_from_pnl" not in result
    assert {tuple(c["query"]) for c in fake.calls_to("order_lookup")} == {("referenceId",)}
    assert len(fake.calls_to("pnl")) == 2


@pytest.mark.unit
def test_404_and_only_other_orders_in_pnl_stays_uncertain(tmp_path):
    fake = LookupFake()
    fake.positions += [
        position_of(999, position_id=5001),                       # another order
        position_of(0, position_id=5002),                         # no order at all
        position_of(777, position_id=5003, instrument_id=2001),   # same id, other instrument
        position_of(777, position_id=5004, isBuy=False),          # a short
        position_of(777, position_id=5005, mirrorID=9),           # a copied position
    ]
    _, clock, result = run_submit(tmp_path, fake)
    assert result["outcome"] == "pending" and result["uncertain"] is True and result["final"] is False
    assert result["ok"] is True and result["positions"] == []
    assert result["order_id"] == 777 and "Non reinviarlo" in result["message"]
    assert "P&L" in result["message"] and result["pnl_checks"] >= 2
    assert len(fake.calls_to("create_order")) == 1
    assert clock.slept and sum(clock.slept) >= 20  # kept polling until the normal timeout


@pytest.mark.unit
def test_lost_create_answer_never_uses_the_pnl_to_guess(tmp_path):
    fake = LookupFake()
    fake.script["create_order"] = [(502, "")]
    fake.positions.append(position_of(777))  # the order was in fact executed
    _, _, result = run_submit(tmp_path, fake)
    assert result["outcome"] == "unknown" and result["uncertain"] is True and result["final"] is False
    assert result["ok"] is False and result["positions"] == []
    assert len(fake.calls_to("create_order")) == 1
    assert len(fake.calls_to("pnl")) == 2  # preview and submit guards only, none for reconciling
    assert all("orderId" not in c["query"] for c in fake.calls_to("order_lookup"))


@pytest.mark.unit
@pytest.mark.parametrize("failure", [(500, ""), TimeoutError()], ids=["http-500", "timeout"])
def test_pnl_failing_keeps_it_uncertain_without_exception_or_resend(tmp_path, failure):
    fake = LookupFake()
    fake.after_create.append(position_of(777))
    ok = lambda call: (200, fake.pnl_body())  # noqa: E731
    fake.script["pnl"] = [ok, ok] + [failure] * 400
    _, _, result = run_submit(tmp_path, fake)
    assert result["outcome"] == "pending" and result["uncertain"] is True and result["final"] is False
    assert "Non reinviarlo" in result["message"]
    assert len(fake.calls_to("create_order")) == 1
    errors = [e for e in audit_events(tmp_path) if e.get("stage") == "reconcile"]
    assert errors and all(e["found"] is False and "P&L non leggibile" in e["error"] for e in errors)


@pytest.mark.unit
def test_audit_records_each_step_and_never_a_key(tmp_path):
    fake = LookupFake()
    fake.after_create.append(position_of(777))
    run_submit(tmp_path, fake)
    text = raw_audit(tmp_path)
    assert API_KEY not in text and USER_KEY not in text
    stages = [e.get("stage") for e in audit_events(tmp_path) if e["event"] == "response"]
    assert stages == ["send", "lookup_by_order_id", "reconcile", "lookup"]
    reconcile = next(e for e in audit_events(tmp_path) if e.get("stage") == "reconcile")
    assert reconcile["found"] is True and reconcile["position_ids"] == [4001] and reconcile["order_id"] == 777
    assert reconcile["environment"] == "demo"


@pytest.mark.unit
@pytest.mark.parametrize("order_id", [None, 0, -5, True, "777"])
def test_positions_of_order_ignores_missing_or_invalid_order_ids(order_id):
    pnl = {"clientPortfolio": {"positions": [position_of(0), position_of(777)]}}
    assert positions_of_order(pnl, order_id, 1001) == []


@pytest.mark.unit
def test_positions_of_order_reads_both_casings():
    row = {"positionId": 11, "orderId": 777, "instrumentId": 1001, "units": 2, "openRate": 3.5}
    found = positions_of_order({"clientPortfolio": {"positions": [row]}}, 777, 1001)
    assert [p["position_id"] for p in found] == [11] and found[0]["units"] == 2.0


# ---------------------------------------------------------------------------
# M3: the P&L fallback never credits a position that was not opened by this send
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_a_preexisting_foreign_position_with_the_same_order_number_is_not_credited(tmp_path):
    """Reviewer probe A: an old position of another order type carries the number 777 too."""
    fake = LookupFake()
    fake.positions.append(position_of(777, position_id=4242, orderType=1, openDateTime="2026-09-01T10:00:00Z"))
    _, _, result = run_submit(tmp_path, fake)
    assert result["outcome"] == "pending" and result["uncertain"] is True and result["positions"] == []
    assert "reconciled_from_pnl" not in result
    assert len(fake.calls_to("create_order")) == 1


@pytest.mark.unit
def test_a_position_that_was_already_open_is_excluded_even_when_it_looks_recent(tmp_path):
    fake = LookupFake()
    fake.positions.append(position_of(777, position_id=4242, openDateTime="2026-11-12T15:00:30Z"))
    _, _, result = run_submit(tmp_path, fake)
    assert result["outcome"] == "pending" and result["positions"] == []


@pytest.mark.unit
def test_the_new_position_is_credited_and_the_old_one_with_the_same_number_is_not(tmp_path):
    fake = LookupFake()
    fake.positions.append(position_of(777, position_id=4242, orderType=1, openDateTime="2026-09-01T10:00:00Z"))
    fake.after_create.append(position_of(777, position_id=4300))
    _, _, result = run_submit(tmp_path, fake)
    assert result["outcome"] == "filled" and result["reconciled_from_pnl"] is True
    assert [p["position_id"] for p in result["positions"]] == [4300]


@pytest.mark.unit
@pytest.mark.parametrize("opened", ["2026-11-12T14:57:59Z", "2026-09-01T10:00:00Z", None, "", "ieri", 12345],
                         ids=["too-old", "months-old", "missing", "empty", "unreadable", "not-a-string"])
def test_a_matching_position_without_a_recent_open_time_is_not_credited(tmp_path, opened):
    fake = LookupFake()
    fake.after_create.append(position_of(777, position_id=4300, openDateTime=opened))
    _, _, result = run_submit(tmp_path, fake)
    assert result["outcome"] == "pending" and result["uncertain"] is True and result["positions"] == []


@pytest.mark.unit
def test_an_open_time_within_the_slack_before_the_send_is_accepted(tmp_path):
    fake = LookupFake()
    fake.after_create.append(position_of(777, position_id=4300, openDateTime="2026-11-12T14:58:30Z"))
    _, _, result = run_submit(tmp_path, fake)
    assert result["outcome"] == "filled" and [p["position_id"] for p in result["positions"]] == [4300]


def _create_with_order_type(fake, order_type):
    def create(call):
        order_id = fake._store_order(call["headers"], call["body"])
        fake.positions.extend(fake.after_create)
        return 200, {"token": "t", "orderId": order_id, "referenceId": call["headers"]["x-request-id"],
                     "orderType": order_type}
    fake.script["create_order"] = [create]


@pytest.mark.unit
def test_the_order_type_is_matched_when_the_create_answer_gives_it(tmp_path):
    fake = LookupFake()
    fake.after_create.append(position_of(777, position_id=4300, orderType=17))
    _create_with_order_type(fake, 99)
    _, _, result = run_submit(tmp_path, fake)
    assert result["outcome"] == "pending" and result["positions"] == []
    fake = LookupFake()
    fake.after_create.append(position_of(777, position_id=4300, orderType=17))
    _create_with_order_type(fake, 17)
    _, _, result = run_submit(tmp_path / "second", fake)
    assert result["outcome"] == "filled" and [p["position_id"] for p in result["positions"]] == [4300]


@pytest.mark.unit
def test_positions_of_order_filters_by_exclusion_time_and_type_directly():
    from datetime import datetime, timezone

    pnl = {"clientPortfolio": {"positions": [
        position_of(5, position_id=1, openDateTime="2026-11-12T15:00:10Z", orderType=17),
        position_of(5, position_id=2, openDateTime="2026-11-12T14:00:00Z", orderType=17),
        position_of(5, position_id=3, openDateTime="2026-11-12T15:00:10Z", orderType=3)]}}
    when = datetime(2026, 11, 12, 15, 0, 0, tzinfo=timezone.utc)
    assert [p["position_id"] for p in positions_of_order(pnl, 5, 1001)] == [1, 2, 3]
    assert [p["position_id"] for p in positions_of_order(pnl, 5, 1001, exclude=[1])] == [2, 3]
    assert [p["position_id"] for p in positions_of_order(pnl, 5, 1001, not_before=when)] == [1, 3]
    assert [p["position_id"] for p in positions_of_order(pnl, 5, 1001, not_before=when, order_type=17)] == [1]


# ---------------------------------------------------------------------------
# an unreadable P&L is flagged, not turned into "no positions"
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("body", [{"clientPortfolio": {"credit": 100.0}}, {"clientPortfolio": {"positions": "x"}},
                                  {"clientPortfolio": {"positions": [1, 2], "credit": 5.0}}, {"other": 1}],
                         ids=["missing", "not-a-list", "odd-rows", "no-portfolio"])
def test_positions_flags_an_unreadable_position_list(tmp_path, body):
    fake = LookupFake()
    fake.script["pnl"] = [(200, body)] * 3
    desk, _, _ = make_desk(tmp_path, fake=fake)
    result = desk.positions()
    assert result["positions_readable"] is False and result["positions"] == []
    assert any("leggibile" in w for w in result["warnings"])


@pytest.mark.unit
def test_positions_marks_a_normal_list_and_an_empty_account_as_readable(tmp_path):
    desk, fake, _ = make_desk(tmp_path, fake=LookupFake())
    assert desk.positions()["positions_readable"] is True
    fake.positions.clear()
    result = desk.positions()
    assert result["positions_readable"] is True and result["positions"] == []


@pytest.mark.unit
def test_preview_reports_the_waiting_orders_as_a_number(tmp_path):
    desk, fake, _ = make_desk(tmp_path, fake=LookupFake())
    assert desk.preview(aapl())["waiting_orders"] == 2  # the fake has a waiting open order and a MIT order on AAPL
    fake.orders_for_open.clear()
    fake.mit_orders.clear()
    assert desk.preview(aapl())["waiting_orders"] == 0


@pytest.mark.unit
def test_positions_rows_carry_the_order_number_and_type_for_the_bots_resolution(tmp_path):
    fake = LookupFake()
    fake.positions.append(position_of(321, position_id=4401, orderType=17))
    desk, _, _ = make_desk(tmp_path, fake=fake)
    rows = {p["position_id"]: p for p in desk.positions()["positions"]}
    assert rows[4401]["order_id"] == 321 and rows[4401]["order_type"] == 17
    assert rows[555]["order_id"] is None  # a position of the fake account without an order number


# ---------------------------------------------------------------------------
# N3: eToro's own EUR/USD quote, read only
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_eurusd_quote_is_eToros_own_rate_from_the_rates_endpoint_only(tmp_path):
    from tradingagents.broker.orders import EURUSD_INSTRUMENT_ID

    fake = LookupFake()
    fake.rates[EURUSD_INSTRUMENT_ID] = (1.09677, 1.09678)
    desk, _, _ = make_desk(tmp_path, fake=fake)
    quote = desk.eurusd_quote()
    assert EURUSD_INSTRUMENT_ID == 1 and quote["instrument_id"] == 1
    assert quote["bid"] == pytest.approx(1.09677) and quote["mid"] == pytest.approx(1.096775)
    assert [c["op"] for c in fake.calls] == ["rates"]
    assert fake.calls[0]["method"] == "GET" and fake.calls[0]["query"]["instrumentIds"] == "1"


@pytest.mark.unit
@pytest.mark.parametrize("rate", [None, (0.0, 1.1), (1.1, 0.0), (1.30, 1.10)], ids=["absent", "bid-0", "ask-0", "crossed"])
def test_eurusd_quote_refuses_an_unusable_quote(tmp_path, rate):
    fake = LookupFake()
    if rate is not None:
        fake.rates[1] = rate
    desk, _, _ = make_desk(tmp_path, fake=fake)
    with pytest.raises(GuardError) as caught:
        desk.eurusd_quote()
    assert caught.value.rule == "no_price"


@pytest.mark.unit
def test_preview_lists_the_positions_already_open_on_the_instrument(tmp_path):
    desk, fake, _ = make_desk(tmp_path, fake=LookupFake())
    assert desk.preview(aapl())["existing_position_ids"] == [555]
