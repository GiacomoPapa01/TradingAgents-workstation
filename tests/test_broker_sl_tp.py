"""Optional fixed stop loss and take profit on a buy order (docs/BOT_SPEC.md 9.4).

Everything runs against the fake eToro of tests/test_broker_etoro.py: no network, no real keys.
AAPL in the fake quotes bid 199.5 / ask 200.0.
"""

from __future__ import annotations

import json
import math

import pytest

from tests.test_broker_etoro import API_KEY, USER_KEY, FakeEtoro, _no_network
from tests.test_broker_orders import audit_lines, make_desk
from tradingagents.broker import etoro
from tradingagents.broker.etoro import check_open_order
from tradingagents.broker.orders import (
    GuardError,
    OrderTicket,
    _fingerprint,
    build_order_body,
)

SL = 0.026  # stop 194.8 on ask 200
TP = 0.05  # target 210.0 on ask 200


@pytest.fixture(autouse=True)
def _broker_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADINGAGENTS_BROKER_DIR", str(tmp_path / "broker"))
    monkeypatch.setattr(etoro, "requests_transport", _no_network)
    monkeypatch.setattr("requests.request", _no_network)


def ticket(amount=100.0, sl=SL, tp=TP, **kw) -> OrderTicket:
    return OrderTicket(symbol="AAPL", instrument_id=1001, amount_usd=amount, stop_loss_pct=sl,
                       take_profit_pct=tp, **kw)


def plain(amount=100.0) -> OrderTicket:
    return OrderTicket(symbol="AAPL", instrument_id=1001, amount_usd=amount)


BASE = {"action": "open", "transaction": "buy", "instrumentId": 1001, "orderType": "mkt", "leverage": 1,
        "amount": 100.0, "orderCurrency": "usd"}
# the fake offers real and CFD, so the desk sends settlementType "real" explicitly
DESK_BASE = {**BASE, "settlementType": "real"}


# ---------------------------------------------------------------------------
# check_open_order
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_check_open_order_accepts_fixed_stop_and_target():
    check_open_order({**BASE, "stopLossRate": 194.8, "takeProfitRate": 210.0, "stopLossType": "fixed"})
    check_open_order({**BASE, "stopLossRate": 194.8, "stopLossType": "fixed"})
    check_open_order({**BASE, "takeProfitRate": 210})
    check_open_order(BASE)


@pytest.mark.unit
@pytest.mark.parametrize("extra", [
    {"stopLossRate": 194.8, "stopLossType": "trailing"},
    {"stopLossRate": 194.8, "stopLossType": "FIXED"},
    {"stopLossRate": 194.8, "stopLossType": None},
    {"stopLossRate": 210.0, "takeProfitRate": 194.8},
    {"stopLossRate": 200.0, "takeProfitRate": 200.0},
    {"stopLossRate": "194.8"},
    {"takeProfitRate": "210"},
    {"stopLossRate": None},
    {"stopLossRate": True},
    {"takeProfitRate": True},
    {"stopLossRate": 0},
    {"stopLossRate": -1.0},
    {"takeProfitRate": 0},
    {"stopLossRate": float("nan")},
    {"takeProfitRate": float("inf")},
    {"stopLossType": "fixed"},
    {"takeProfitRate": 210.0, "stopLossType": "fixed"},
], ids=lambda e: json.dumps(e, default=str))
def test_check_open_order_rejects_bad_protection(extra):
    with pytest.raises(ValueError):
        check_open_order({**BASE, **extra})


@pytest.mark.unit
def test_check_open_order_still_rejects_everything_else():
    for bad in ({"trailingStopLoss": True}, {"stopLoss": 1.0}, {"additionalMargin": 5}, {"isTslEnabled": True},
                {"leverage": 2}, {"orderType": "lmt"}, {"transaction": "sellShort"}, {"action": "close"}):
        with pytest.raises(ValueError):
            check_open_order({**BASE, **bad, "stopLossRate": 194.8, "stopLossType": "fixed"})


# ---------------------------------------------------------------------------
# ticket
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_plain_ticket_is_byte_identical_to_before():
    t = plain(50)
    assert t.to_dict() == {"symbol": "AAPL", "instrument_id": 1001, "amount_usd": 50.0, "units": None,
                           "note": ""}
    assert build_order_body(t) == {"action": "open", "transaction": "buy", "instrumentId": 1001,
                                   "orderType": "mkt", "leverage": 1, "amount": 50.0, "orderCurrency": "usd"}
    old = {"symbol": "AAPL", "instrument_id": 1001, "amount_usd": 50.0, "units": None, "note": ""}
    body = build_order_body(t)
    assert json.dumps(t.to_dict(), sort_keys=True) == json.dumps(old, sort_keys=True)
    assert _fingerprint("open", "demo", t.to_dict(), body) == _fingerprint("open", "demo", old, body)


@pytest.mark.unit
def test_ticket_dict_has_the_keys_only_when_set():
    only_sl = OrderTicket("AAPL", 1001, amount_usd=10, stop_loss_pct=0.02).to_dict()
    assert only_sl["stop_loss_pct"] == 0.02 and "take_profit_pct" not in only_sl
    only_tp = OrderTicket("AAPL", 1001, amount_usd=10, take_profit_pct=0.04).to_dict()
    assert only_tp["take_profit_pct"] == 0.04 and "stop_loss_pct" not in only_tp
    both = ticket().to_dict()
    assert both["stop_loss_pct"] == SL and both["take_profit_pct"] == TP


@pytest.mark.unit
def test_body_has_rates_and_fixed_type_when_set():
    body = build_order_body(ticket(), stop_loss_rate=194.8, take_profit_rate=210.0)
    assert body == {**BASE, "stopLossRate": 194.8, "takeProfitRate": 210.0, "stopLossType": "fixed"}
    only_tp = build_order_body(ticket(sl=None), take_profit_rate=210.0)
    assert only_tp["takeProfitRate"] == 210.0 and "stopLossType" not in only_tp and "stopLossRate" not in only_tp


@pytest.mark.unit
def test_body_requires_rates_consistent_with_the_ticket():
    with pytest.raises(GuardError):
        build_order_body(ticket())  # percentages but no rates
    with pytest.raises(GuardError):
        build_order_body(plain(), stop_loss_rate=194.8)  # rates but no percentages


@pytest.mark.unit
@pytest.mark.parametrize("field", ["stop_loss_pct", "take_profit_pct"])
@pytest.mark.parametrize("value", [0.0, 0.004, -0.02, 0.5, 1.0, float("nan"), float("inf"), -math.inf,
                                   True, False, "0.02"])
def test_validate_rejects_out_of_range_values(field, value):
    t = OrderTicket("AAPL", 1001, amount_usd=10, **{field: value})
    with pytest.raises(GuardError) as info:
        t.validate()
    assert info.value.rule == "ticket"


@pytest.mark.unit
def test_validate_bounds_are_per_field_and_inclusive():
    OrderTicket("AAPL", 1001, amount_usd=10, stop_loss_pct=0.005, take_profit_pct=0.005).validate()
    OrderTicket("AAPL", 1001, amount_usd=10, stop_loss_pct=0.10, take_profit_pct=0.20).validate()
    OrderTicket("AAPL", 1001, amount_usd=10, stop_loss_pct=0.05, take_profit_pct=0.15).validate()
    with pytest.raises(GuardError):
        OrderTicket("AAPL", 1001, amount_usd=10, stop_loss_pct=0.11).validate()  # stop max 10%
    with pytest.raises(GuardError):
        OrderTicket("AAPL", 1001, amount_usd=10, take_profit_pct=0.21).validate()  # target max 20%


# ---------------------------------------------------------------------------
# preview
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_preview_computes_rates_from_the_ask_and_reports_the_max_loss(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    preview = desk.preview(ticket(100))
    assert preview["order"] == {**DESK_BASE, "stopLossRate": 194.8, "takeProfitRate": 210.0,
                                "stopLossType": "fixed"}
    block = preview["protection"]
    assert block["stop_loss_pct"] == SL and block["take_profit_pct"] == TP
    assert block["stop_loss_rate"] == 194.8 and block["take_profit_rate"] == 210.0
    assert block["stop_loss_type"] == "fixed"
    assert block["max_loss_usd"] == pytest.approx(100 * (200.0 - 194.8) / 200.0)  # 2.6
    assert preview["ticket"]["stop_loss_pct"] == SL
    assert any("stop loss fisso a 194.8" in n and "take profit a 210" in n for n in preview["notes"])
    assert not any("senza stop loss e senza take profit" in n for n in preview["notes"])
    # the what-if costs request carries the same body (the costs schema lists the same fields)
    assert fake.calls_to("costs")[0]["body"] == preview["order"]
    assert fake.calls_to("create_order") == []


@pytest.mark.unit
def test_preview_without_protection_is_unchanged(tmp_path):
    desk, _, _ = make_desk(tmp_path)
    preview = desk.preview(plain(100))
    assert "protection" not in preview
    assert preview["order"] == DESK_BASE
    assert "Ordine a mercato, solo acquisto, leva 1, senza stop loss e senza take profit." in preview["notes"]
    assert "stop_loss_pct" not in preview["ticket"]
    line = [x for x in audit_lines(tmp_path) if x["event"] == "preview"][0]
    assert "stop_loss_pct" not in line["ticket"] and "stopLossRate" not in line["order"]


@pytest.mark.unit
def test_preview_with_only_a_stop_or_only_a_target(tmp_path):
    desk, _, _ = make_desk(tmp_path)
    only_sl = desk.preview(ticket(sl=0.02, tp=None))
    assert only_sl["order"]["stopLossRate"] == 196.0 and "takeProfitRate" not in only_sl["order"]
    assert only_sl["protection"]["take_profit_rate"] is None
    assert any("senza take profit" in n and "stop loss fisso a 196" in n for n in only_sl["notes"])
    only_tp = desk.preview(ticket(sl=None, tp=0.04))
    assert only_tp["order"]["takeProfitRate"] == 208.0
    assert "stopLossRate" not in only_tp["order"] and "stopLossType" not in only_tp["order"]
    assert only_tp["protection"]["max_loss_usd"] is None
    assert any("senza stop loss" in n and "take profit a 208" in n for n in only_tp["notes"])


@pytest.mark.unit
def test_rates_use_the_instrument_precision_when_it_exists(tmp_path):
    fake = FakeEtoro()
    fake.rates[1001] = (199.5, 203.337)
    fake.instruments[1001] = {**fake.instruments[1001], "precision": 4, "aboveDollarPrecision": 2}
    desk, _, _ = make_desk(tmp_path, fake=fake)
    order = desk.preview(ticket())["order"]
    assert order["stopLossRate"] == round(203.337 * (1 - SL), 2)
    assert order["takeProfitRate"] == round(203.337 * (1 + TP), 2)
    # below one dollar the plain precision applies
    fake.rates[1001] = (0.8, 0.81234567)
    fake.instruments[1001] = {**fake.instruments[1001], "precision": 4}
    order = desk.preview(ticket(amount=100))["order"]
    assert order["stopLossRate"] == round(0.81234567 * (1 - SL), 4)


@pytest.mark.unit
def test_rates_without_precision_keep_six_significant_digits(tmp_path):
    fake = FakeEtoro()
    fake.rates[1001] = (199.5, 203.337)
    desk, _, _ = make_desk(tmp_path, fake=fake)
    order = desk.preview(ticket())["order"]
    assert order["stopLossRate"] == float(f"{203.337 * (1 - SL):.6g}")
    assert order["takeProfitRate"] == float(f"{203.337 * (1 + TP):.6g}")


@pytest.mark.unit
def test_preview_refuses_a_stop_that_would_not_sit_below_the_bid(tmp_path):
    fake = FakeEtoro()
    fake.rates[1001] = (150.0, 200.0)  # a 25% spread: the stop at 194.8 is above the bid
    desk, _, _ = make_desk(tmp_path, fake=fake)
    with pytest.raises(GuardError) as info:
        desk.preview(ticket())
    assert info.value.rule == "protection"
    assert any(x["event"] == "error" and x["rule"] == "protection" for x in audit_lines(tmp_path))


@pytest.mark.unit
def test_preview_refuses_a_stop_without_a_bid(tmp_path):
    fake = FakeEtoro()
    fake.rates[1001] = (None, 200.0)
    desk, _, _ = make_desk(tmp_path, fake=fake)
    with pytest.raises(GuardError):
        desk.preview(ticket())


@pytest.mark.unit
def test_invalid_percentages_are_refused_before_any_request(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    with pytest.raises(GuardError) as info:
        desk.preview(ticket(sl=0.5))
    assert info.value.rule == "ticket" and fake.calls == []


# ---------------------------------------------------------------------------
# token binding
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("other", [
    plain(), ticket(sl=0.03), ticket(tp=0.06), ticket(sl=None), ticket(tp=None),
], ids=["none", "other-sl", "other-tp", "no-sl", "no-tp"])
def test_token_from_an_sl_tp_preview_does_not_fit_another_ticket(tmp_path, other):
    desk, fake, _ = make_desk(tmp_path)
    token = desk.preview(ticket())["confirm_token"]
    with pytest.raises(GuardError) as info:
        desk.submit(token, ticket=other)
    assert info.value.rule == "token_mismatch"
    assert fake.calls_to("create_order") == []


@pytest.mark.unit
def test_token_from_a_plain_preview_does_not_fit_a_ticket_with_protection(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    token = desk.preview(plain())["confirm_token"]
    with pytest.raises(GuardError) as info:
        desk.submit(token, ticket=ticket())
    assert info.value.rule == "token_mismatch"
    assert fake.calls_to("create_order") == []


@pytest.mark.unit
def test_the_rates_are_part_of_the_fingerprint(tmp_path):
    desk, _, _ = make_desk(tmp_path)
    preview = desk.preview(ticket())
    pending = desk._pending[preview["confirm_token"]]
    assert pending.body["stopLossRate"] == 194.8
    tampered = {**pending.body, "stopLossRate": 100.0}
    assert _fingerprint(pending.kind, pending.environment, pending.ticket, tampered) != pending.fingerprint
    pending.body = tampered  # the body was altered after the preview
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"])
    assert info.value.rule == "token_mismatch"


# ---------------------------------------------------------------------------
# submit
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_submit_sends_exactly_the_previewed_rates_even_if_the_price_moved(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    preview = desk.preview(ticket())
    fake.rates[1001] = (200.5, 201.0)  # moved up a little: a recomputation would give other rates
    result = desk.submit(preview["confirm_token"], ticket=ticket())
    posts = fake.calls_to("create_order")
    assert len(posts) == 1
    assert posts[0]["body"] == preview["order"]
    assert posts[0]["body"]["stopLossRate"] == 194.8 and posts[0]["body"]["takeProfitRate"] == 210.0
    assert posts[0]["body"]["stopLossType"] == "fixed"
    assert result["ok"] and result["outcome"] == "filled"
    submit_line = [x for x in audit_lines(tmp_path) if x["event"] == "submit"][0]
    assert submit_line["order"]["stopLossRate"] == 194.8 and submit_line["ticket"]["stop_loss_pct"] == SL


@pytest.mark.unit
def test_submit_sends_exactly_the_previewed_rates_if_the_price_moved_down(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    preview = desk.preview(ticket())
    fake.rates[1001] = (197.0, 197.6)
    desk.submit(preview["confirm_token"])
    assert fake.calls_to("create_order")[0]["body"] == preview["order"]


@pytest.mark.unit
@pytest.mark.parametrize("bid", [194.8, 190.0])
def test_submit_refuses_when_the_bid_has_reached_the_stop(tmp_path, bid):
    desk, fake, _ = make_desk(tmp_path)
    preview = desk.preview(ticket())
    fake.rates[1001] = (bid, bid + 0.5)
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"])
    assert info.value.rule == "price_moved" and "stop loss" in info.value.message
    assert fake.calls_to("create_order") == []
    assert any(x["event"] == "error" and x["rule"] == "price_moved" for x in audit_lines(tmp_path))


@pytest.mark.unit
@pytest.mark.parametrize("ask", [210.0, 230.0])
def test_submit_refuses_when_the_ask_has_reached_the_target(tmp_path, ask):
    desk, fake, _ = make_desk(tmp_path)
    preview = desk.preview(ticket())
    fake.rates[1001] = (ask - 0.5, ask)
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"])
    assert info.value.rule == "price_moved" and "take profit" in info.value.message
    assert fake.calls_to("create_order") == []


@pytest.mark.unit
def test_submit_just_inside_the_levels_still_goes_through(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    preview = desk.preview(ticket())
    fake.rates[1001] = (194.81, 209.99)
    desk.submit(preview["confirm_token"])
    assert len(fake.calls_to("create_order")) == 1


@pytest.mark.unit
def test_a_refused_submit_burns_the_token(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    preview = desk.preview(ticket())
    fake.rates[1001] = (190.0, 190.5)
    with pytest.raises(GuardError):
        desk.submit(preview["confirm_token"])
    fake.rates[1001] = (199.5, 200.0)
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"])
    assert info.value.rule == "token_used"
    assert fake.calls_to("create_order") == []


@pytest.mark.unit
def test_other_guards_still_run_at_submit_with_protection(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    preview = desk.preview(ticket())
    fake.credit = 100.0
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"])
    assert info.value.rule == "cash"
    fake.credit = 1000.0
    preview = desk.preview(ticket())
    fake.eligibility[1001] = FakeEtoro.eligibility_entry(1001, settlements=("real",))
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"])
    assert info.value.rule == "changed"
    assert fake.calls_to("create_order") == []


@pytest.mark.unit
def test_plain_order_still_submits_as_before(tmp_path):
    desk, fake, _ = make_desk(tmp_path)
    preview = desk.preview(plain())
    fake.rates[1001] = (150.0, 151.0)  # a plain order does not care about stop levels
    result = desk.submit(preview["confirm_token"], ticket=plain())
    assert fake.calls_to("create_order")[0]["body"] == DESK_BASE and result["ok"]


# ---------------------------------------------------------------------------
# real environment and secrets
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_real_environment_is_still_refused_without_the_switch(tmp_path):
    desk, fake, _ = make_desk(tmp_path, environment="real")
    with pytest.raises(GuardError) as info:
        desk.preview(ticket())
    assert info.value.rule == "real_not_allowed"
    assert fake.calls == []
    allowed, fake, _ = make_desk(tmp_path, environment="real", environ={"ETORO_ALLOW_REAL_TRADING": "1"})
    token = allowed.preview(ticket())["confirm_token"]
    allowed.allow_real = False  # the switch goes off between preview and submit
    with pytest.raises(GuardError) as info:
        allowed.submit(token)
    assert info.value.rule == "real_not_allowed"
    assert fake.calls_to("create_order") == []


@pytest.mark.unit
def test_keys_never_appear_in_audit_files_or_messages(tmp_path):
    fake = FakeEtoro()
    desk, _, _ = make_desk(tmp_path, fake=fake)
    messages = []
    preview = desk.preview(ticket())
    fake.rates[1001] = (190.0, 190.5)
    with pytest.raises(GuardError) as info:
        desk.submit(preview["confirm_token"])
    messages.append(str(info.value) + info.value.message)
    fake.rates[1001] = (199.5, 200.0)
    with pytest.raises(GuardError) as info:
        desk.preview(ticket(sl=0.5))
    messages.append(str(info.value))
    with pytest.raises(GuardError) as info:
        desk.submit(desk.preview(ticket())["confirm_token"], ticket=plain())
    messages.append(str(info.value))
    desk.submit(desk.preview(ticket())["confirm_token"])
    messages.append(json.dumps(preview, default=str) + repr(desk))
    text = "\n".join(messages)
    files = list((tmp_path / "audit").glob("audit-*.jsonl"))
    assert files
    for file in files:
        text += file.read_text(encoding="utf-8")
    assert API_KEY not in text and USER_KEY not in text
    assert "stopLossRate" in text  # the levels are in the audit trail


# ---------------------------------------------------------------------------
# L2: the real distances after rounding stay inside the allowed ranges
# ---------------------------------------------------------------------------


def _coarse(fake, bid, ask):
    fake.rates[1001] = (bid, ask)
    fake.instruments[1001] = {**fake.instruments[1001], "aboveDollarPrecision": 0}


@pytest.mark.unit
@pytest.mark.parametrize("bid, ask", [(1.399, 1.40), (2.39, 2.40)], ids=["ask-1.40", "ask-2.40"])
def test_a_coarse_precision_that_moves_the_stop_out_of_range_is_refused(tmp_path, bid, ask):
    """Reviewer probes: 4% requested, but whole-dollar rounding sends a stop about 28% / 17% away."""
    fake = FakeEtoro()
    _coarse(fake, bid, ask)
    desk, _, _ = make_desk(tmp_path, fake=fake)
    with pytest.raises(GuardError) as caught:
        desk.preview(OrderTicket(symbol="AAPL", instrument_id=1001, amount_usd=100.0, stop_loss_pct=0.04,
                                 take_profit_pct=0.05))
    assert caught.value.rule == "protection" and "arrotondamento" in caught.value.message


@pytest.mark.unit
def test_a_coarse_precision_that_moves_only_the_target_out_of_range_is_refused(tmp_path):
    fake = FakeEtoro()
    _coarse(fake, 2.39, 2.40)  # target 2.52 rounds to 3.0: 25% above the ask
    desk, _, _ = make_desk(tmp_path, fake=fake)
    with pytest.raises(GuardError) as caught:
        desk.preview(OrderTicket(symbol="AAPL", instrument_id=1001, amount_usd=100.0, take_profit_pct=0.05))
    assert caught.value.rule == "protection" and "arrotondamento" in caught.value.message


@pytest.mark.unit
def test_a_fine_precision_keeps_the_levels_inside_the_ranges(tmp_path):
    fake = FakeEtoro()
    fake.instruments[1001] = {**fake.instruments[1001], "precision": 2, "aboveDollarPrecision": 2}
    desk, _, _ = make_desk(tmp_path, fake=fake)
    result = desk.preview(ticket())
    prot = result["protection"]
    assert 0.005 <= (200.0 - prot["stop_loss_rate"]) / 200.0 <= 0.10
    assert 0.005 <= (prot["take_profit_rate"] - 200.0) / 200.0 <= 0.20
