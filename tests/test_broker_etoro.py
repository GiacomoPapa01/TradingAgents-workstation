"""eToro client: headers, key masking, path table, pagination, retries, errors, symbol map, conformance.

Every request goes to a fake transport; nothing here talks to eToro.
"""

from __future__ import annotations

import json
import pickle
import re
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from tradingagents.broker import etoro
from tradingagents.broker.etoro import (
    BASE_URL,
    CLOSE_INSTRUMENT_FIELD,
    OPERATIONS,
    EtoroClient,
    EtoroConfig,
    EtoroError,
    check_environment,
    check_open_order,
    load_symbol_overrides,
    path_for,
    yahoo_symbol,
)

FIXTURE = Path(__file__).parent / "fixtures" / "etoro_openapi_subset.json"
API_KEY = "fake-app-key-7Qe9LmZ2"
USER_KEY = "fake-user-key-Hk3Pw8Xc"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _no_network(*_args, **_kwargs):
    raise AssertionError("a test tried to reach eToro over the network")


@pytest.fixture(autouse=True)
def _forbid_real_transport(monkeypatch, tmp_path):
    monkeypatch.setattr(etoro, "requests_transport", _no_network)
    monkeypatch.setattr("requests.request", _no_network)
    monkeypatch.setenv("TRADINGAGENTS_BROKER_DIR", str(tmp_path / "broker-home"))


# ---------------------------------------------------------------------------
# a fake eToro, shared with tests/test_broker_orders.py
# ---------------------------------------------------------------------------


class FakeClock:
    def __init__(self, start=None):
        from datetime import datetime, timezone

        self.t = start or datetime(2026, 11, 12, 15, 0, 0, tzinfo=timezone.utc)
        self.slept: list[float] = []

    def now(self):
        return self.t

    def sleep(self, seconds: float) -> None:
        from datetime import timedelta

        self.slept.append(seconds)
        self.t = self.t + timedelta(seconds=seconds)


def _match_operation(method: str, path: str):
    """(operation key, environment or None for shared paths) of a request path."""
    for op in OPERATIONS.values():
        if op.method != method:
            continue
        for env in ("real", "demo"):
            template = op.path(env)
            pattern = "^" + re.sub(r"\\\{[A-Za-z]+\\\}", r"([^/]+)", re.escape(template)) + "$"
            m = re.match(pattern, path)
            if m:
                return op.key, (env if op.environment_specific else None), m.groups()
    return None, None, ()


class FakeEtoro:
    """An in-memory eToro answering the documented operations with documented shapes."""

    def __init__(self, environment: str = "demo"):
        self.environment = environment
        self.calls: list[dict] = []
        self.script: dict[str, list] = {}
        self.instruments = {
            1001: {"instrumentId": 1001, "displayName": "Apple Inc", "type": "Stocks", "symbol": "AAPL",
                   "exchangeId": 4},
            100000: {"instrumentId": 100000, "displayName": "Bitcoin", "type": "Crypto", "symbol": "BTC",
                     "exchangeId": 8},
            2001: {"instrumentId": 2001, "displayName": "Eni SpA", "type": "Stocks", "symbol": "ENI.MI",
                   "exchangeId": 30},
        }
        self.exchange_names = {4: "Nasdaq", 8: "Digital Currency", 30: "Borsa Italiana"}
        self.rates = {1001: (199.5, 200.0), 100000: (60000.0, 60100.0), 2001: (14.0, 14.02)}
        self.eligibility = {iid: self.eligibility_entry(iid) for iid in self.instruments}
        self.credit = 1000.0
        self.positions = [
            {"positionID": 555, "CID": 1, "openDateTime": "2026-10-01T14:00:00Z", "openRate": 190.0,
             "instrumentID": 1001, "isBuy": True, "leverage": 1, "amount": 380.0, "units": 2.0,
             "mirrorID": 0, "settlementTypeID": 1, "totalFees": 0.0,
             "unrealizedPnL": {"pnL": 19.0, "exposureInAccountCurrency": 399.0, "closeRate": 199.5}},
            {"positionID": 556, "CID": 1, "openDateTime": "2026-10-02T14:00:00Z", "openRate": 13.0,
             "instrumentID": 2001, "isBuy": True, "leverage": 1, "amount": 130.0, "units": 10.0,
             "mirrorID": 0, "settlementTypeID": 1, "totalFees": 0.0,
             "unrealizedPnL": {"pnL": -5.0, "exposureInAccountCurrency": 125.0, "closeRate": 14.0}},
        ]
        self.orders_for_open = [{"orderId": 1, "amount": 100.0, "mirrorId": 0, "instrumentId": 1001},
                                {"orderId": 2, "amount": 50.0, "mirrorId": 9, "instrumentId": 1001}]
        self.mit_orders = [{"orderId": 3, "amount": 25.0, "instrumentId": 1001}]
        self.orders_for_close: list[dict] = []
        self.lookup_statuses: list[int] = [1, 3]
        self.close_statuses: list[int] = [1, 3]
        self.sent_orders: dict[str, dict] = {}
        self.next_order_id = 777

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def eligibility_entry(iid: int, *, settlements=("real", "cfd"), allow_open=True, minimum=10.0,
                          quantity="fractional", partial_close=True) -> dict:
        configs = [{"settlementType": s, "direction": "long", "leverageValues": [1] if s == "real" else [1, 2, 5],
                    "isPotential": False, "minPositionAmount": minimum} for s in settlements]
        configs.append({"settlementType": "cfd", "direction": "short", "leverageValues": [1, 2],
                        "isPotential": False, "minPositionAmount": minimum})
        return {"instrumentId": iid, "symbol": "X", "minPositionExposure": minimum, "maxUnitsPerOrder": 10000.0,
                "allowOpenPosition": allow_open, "allowClosePosition": True,
                "allowPartialClosePosition": partial_close, "allowMitOrders": True, "allowEntryOrders": True,
                "allowExitOrders": True, "allowTrailingStopLoss": True, "requiresW8Ben": None,
                "unitsQuantityType": quantity, "orderFillBehaviorType": "bestEffort",
                "allowedOrderQuantityType": "all", "tradeUnitType": "units", "additionalBufferPercent": None,
                "leverageConfigs": configs}

    def calls_to(self, key: str) -> list[dict]:
        return [c for c in self.calls if c["op"] == key]

    def pnl_body(self) -> dict:
        return {"clientPortfolio": {
            "positions": self.positions, "credit": self.credit, "mirrors": [], "orders": self.mit_orders,
            "ordersForOpen": self.orders_for_open, "ordersForClose": self.orders_for_close,
            "ordersForCloseMultiple": [], "bonusCredit": 0.0, "unrealizedPnL": 14.0, "accountCurrencyId": 1}}

    def portfolio_body(self) -> dict:
        positions = [{k: v for k, v in p.items() if k != "unrealizedPnL"} for p in self.positions]
        orders = [{"orderID": o["orderId"], "amount": o["amount"], "instrumentID": o["instrumentId"]}
                  for o in self.mit_orders]
        return {"clientPortfolio": {"positions": positions, "credit": self.credit, "mirrors": [], "orders": orders,
                                    "ordersForOpen": [], "ordersForClose": [], "bonusCredit": 0.0}}

    def lookup_body(self, reference: str | None, order_id: int | None) -> tuple[int, object]:
        order = None
        for rid, item in self.sent_orders.items():
            if rid == reference or item["orderId"] == order_id:
                order = item
        if order is None:
            return 404, {"title": "Not Found", "status": 404, "detail": "Order not found."}
        status = self.lookup_statuses.pop(0) if len(self.lookup_statuses) > 1 else self.lookup_statuses[0]
        names = {1: "Received", 3: "Filled", 4: "Rejected", 11: "WaitingForMarket"}
        executions = []
        if status in (3, 5):
            executions = [{"positionId": 9001, "state": "open", "investedAmountCurrency": order["body"].get("amount", 0),
                           "remainingUnits": 0.5, "openingData": {"units": 0.5, "avgPrice": 200.0, "fees": 0.0,
                                                                  "taxes": 0.0, "executionTime": "2026-11-12T15:00:01Z"}}]
        return 200, {"orderId": order["orderId"], "action": "open", "transaction": "buy", "type": "mkt",
                     "status": {"id": status, "name": names.get(status, "X"), "errorCode": 4 if status == 4 else 0,
                                "errorMessage": "Mercato chiuso" if status == 4 else None},
                     "asset": {"symbol": "AAPL", "instrumentId": order["body"]["instrumentId"], "currency": "USD",
                               "settlementType": "real", "leverage": 1, "side": "long"},
                     "orderCurrency": "usd", "requestedAmount": order["body"].get("amount"),
                     "totalCosts": 1.0, "positionsToClose": [], "positionExecutions": executions}

    # -- transport ------------------------------------------------------------

    def __call__(self, method, url, headers, query, json_body, timeout):
        parts = urlsplit(url)
        key, env, groups = _match_operation(method, parts.path)
        call = {"method": method, "url": url, "path": parts.path, "headers": dict(headers),
                "query": dict(query or {}), "body": json_body, "op": key, "env": env, "groups": groups,
                "timeout": timeout}
        self.calls.append(call)
        assert parts.scheme + "://" + parts.netloc == BASE_URL
        if key is None:
            return 404, {}, ""
        if env is not None and env != self.environment:
            return 401, {}, json.dumps({"errorCode": "Unauthorized", "errorMessage": "wrong environment"})
        scripted = self.script.get(key)
        if scripted:
            item = scripted.pop(0)
            if isinstance(item, BaseException):
                if key == "create_order":
                    self._store_order(headers, json_body)
                raise item
            if callable(item):
                item = item(call)
            status, payload = item[0], item[1]
            extra_headers = item[2] if len(item) > 2 else {}
            if key == "create_order" and status >= 500:
                self._store_order(headers, json_body)
            text = payload if isinstance(payload, str) else json.dumps(payload)
            return status, extra_headers, text
        status, payload = self.handle(key, call)
        return status, {"Content-Type": "application/json"}, json.dumps(payload)

    def _store_order(self, headers, body) -> int:
        order_id = self.next_order_id
        self.next_order_id += 1
        self.sent_orders[headers["x-request-id"]] = {"orderId": order_id, "body": body}
        return order_id

    def handle(self, key: str, call: dict) -> tuple[int, object]:
        query, body = call["query"], call["body"]
        if key == "me":
            return 200, {"gcid": 1, "realCid": 2, "demoCid": 3, "username": "tester", "playerLevel": 1,
                         "gender": 0, "language": 1, "dateOfBirth": "1980-01-01",
                         "scopes": ["etoro-public:demo:read", "etoro-public:demo:write"]}
        if key == "pnl":
            return 200, self.pnl_body()
        if key == "portfolio":
            return 200, self.portfolio_body()
        if key == "instruments":
            ids = [int(x) for x in query.get("instrumentsIds", "").split(",") if x]
            syms = [x for x in query.get("symbols", "").split(",") if x]
            rows = [r for r in self.instruments.values()
                    if (ids and r["instrumentId"] in ids) or (syms and r["symbol"] in syms)]
            return 200, {"results": rows, "pagination": {"hasNext": False, "nextPageToken": None, "pageSize": 100}}
        if key == "search":
            text = query["query"].lower()
            return 200, {"results": [r for r in self.instruments.values()
                                     if text in r["displayName"].lower() or text in r["symbol"].lower()]}
        if key == "rates":
            ids = [int(x) for x in query["instrumentIds"].split(",")]
            rows = [{"instrumentId": i, "bid": self.rates[i][0], "ask": self.rates[i][1],
                     "date": "2026-11-12T15:00:00Z", "quoteType": "realtime"} for i in ids if i in self.rates]
            if not rows:
                return 404, {"success": False, "error": {"code": "NotFound", "message": "no rates"}}
            return (200 if len(rows) == len(ids) else 206), {"results": rows}
        if key == "exchanges":
            return 200, {"exchangeInfo": [{"exchangeID": k, "exchangeDescription": v}
                                          for k, v in self.exchange_names.items()]}
        if key == "eligibility":
            ids = body.get("instrumentIds") or []
            found = [self.eligibility[i] for i in ids if i in self.eligibility]
            return 200, {"currency": "USD", "eligibilities": found,
                         "notFoundInstrumentIds": [i for i in ids if i not in self.eligibility],
                         "notFoundSymbols": []}
        if key == "costs":
            return 200, {"instrumentId": body["instrumentId"], "symbol": "AAPL", "lastUpdated": "2026-11-12T15:00:00Z",
                         "costs": [{"costType": "markup", "value": 0.1, "currency": "USD"},
                                   {"costType": "marketSpread", "value": 0.05, "currency": "USD"},
                                   {"costType": "transactionFee", "value": 1.0, "currency": "USD"}]}
        if key == "create_order":
            order_id = self._store_order(call["headers"], body)
            return 200, {"token": str(uuid.uuid4()), "orderId": order_id,
                         "referenceId": call["headers"]["x-request-id"]}
        if key == "order_lookup":
            order_id = int(query["orderId"]) if "orderId" in query else None
            return self.lookup_body(query.get("referenceId"), order_id)
        if key == "close_position":
            pid = int(call["groups"][0])
            units = body.get("UnitsToDeduct")
            return 200, {"orderForClose": {"positionID": pid, "instrumentID": body.get("InstrumentID", body.get("InstrumentId")),
                                           "unitsToDeduct": units or 0, "orderID": 888, "orderType": 19, "statusID": 1,
                                           "CID": 1}, "token": str(uuid.uuid4())}
        if key == "close_order":
            status = self.close_statuses.pop(0) if len(self.close_statuses) > 1 else self.close_statuses[0]
            return 200, {"orderID": int(call["groups"][0]), "CID": 1, "statusID": status, "orderType": 19,
                         "operationType": 1, "assetCurrencyID": 1, "accountCurrencyID": 1, "instrumentID": 1001,
                         "requestOccurred": "2026-11-12T15:00:00Z", "proceeds": 399.0 if status == 3 else 0.0,
                         "externalOperationType": 0,
                         "positions": [{"positionID": 555, "units": 2.0, "rate": 199.5, "amount": 399.0,
                                        "occurred": "2026-11-12T15:00:01Z"}] if status == 3 else []}
        if key == "cancel_order":
            return 200, {"token": str(uuid.uuid4())}
        return 404, {}


def make_client(environment: str = "demo", fake: FakeEtoro | None = None, **kwargs):
    fake = fake or FakeEtoro(environment)
    sleeps: list[float] = []
    config = EtoroConfig(api_key=API_KEY, user_key=USER_KEY, environment=environment)
    client = EtoroClient(config, transport=fake, sleep=sleeps.append, **kwargs)
    return client, fake, sleeps


# ---------------------------------------------------------------------------
# configuration and headers
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_config_masks_keys_everywhere():
    config = EtoroConfig(api_key=API_KEY, user_key=USER_KEY)
    for text in (repr(config), str(config), f"{config}", repr(EtoroClient(config, transport=FakeEtoro()))):
        assert API_KEY not in text and USER_KEY not in text
    assert "***" in repr(config)
    with pytest.raises(TypeError):
        pickle.dumps(config)


@pytest.mark.unit
def test_config_from_env():
    assert EtoroConfig.from_env({}) is None
    assert EtoroConfig.from_env({"ETORO_API_KEY": API_KEY}) is None
    config = EtoroConfig.from_env({"ETORO_API_KEY": API_KEY, "ETORO_USER_KEY": USER_KEY})
    assert config.environment == "demo" and config.base_url == BASE_URL
    real = EtoroConfig.from_env({"ETORO_API_KEY": API_KEY, "ETORO_USER_KEY": USER_KEY, "ETORO_ENV": "REAL"})
    assert real.environment == "real"
    with pytest.raises(ValueError) as info:
        EtoroConfig.from_env({"ETORO_API_KEY": API_KEY, "ETORO_USER_KEY": USER_KEY, "ETORO_ENV": "live"})
    assert API_KEY not in str(info.value)
    with pytest.raises(ValueError) as info:
        EtoroConfig(api_key="abc def", user_key=USER_KEY)
    assert "abc def" not in str(info.value)
    with pytest.raises(ValueError):
        EtoroConfig(api_key=API_KEY, user_key=USER_KEY, base_url="http://public-api.etoro.com")


@pytest.mark.unit
def test_every_request_carries_keys_and_a_fresh_request_id():
    client, fake, _ = make_client()
    client.me()
    client.pnl()
    client.eligibility(ids=[1001])
    ids = []
    for call in fake.calls:
        headers = call["headers"]
        assert headers["x-api-key"] == API_KEY
        assert headers["x-user-key"] == USER_KEY
        assert UUID_RE.match(headers["x-request-id"])
        ids.append(headers["x-request-id"])
        assert ("Content-Type" in headers) == (call["body"] is not None)
    assert len(set(ids)) == len(ids)


# ---------------------------------------------------------------------------
# path table
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_path_table_is_complete_and_in_the_official_subset():
    spec = json.loads(FIXTURE.read_text(encoding="utf-8"))
    documented = set(spec["operations"])
    for op in OPERATIONS.values():
        assert f"{op.method} {op.real}" in documented
        assert f"{op.method} {op.demo}" in documented
        assert not spec["operations"][f"{op.method} {op.real}"]["deprecated"]
        if op.environment_specific:
            assert "demo" in op.demo and "demo" not in op.real
    assert CLOSE_INSTRUMENT_FIELD == {"real": "InstrumentId", "demo": "InstrumentID"}


@pytest.mark.unit
@pytest.mark.parametrize("environment", ["demo", "real"])
def test_each_environment_only_uses_its_own_paths(environment):
    client, fake, _ = make_client(environment)
    exercise_client(client, fake)
    assert fake.calls
    for call in fake.calls:
        assert call["env"] in (None, environment), call["path"]
        if environment == "real":
            assert "/demo/" not in call["path"]


@pytest.mark.unit
def test_cross_environment_paths_are_refused():
    with pytest.raises(EtoroError):
        check_environment("/api/v1/trading/info/real/pnl", "demo")
    with pytest.raises(EtoroError):
        check_environment("/api/v2/trading/execution/orders", "demo")
    with pytest.raises(EtoroError):
        check_environment("/api/v2/trading/execution/demo/orders", "real")
    with pytest.raises(EtoroError):
        check_environment("/api/v1/trading/execution/market-close-orders/positions/5", "demo")
    check_environment("/api/v2/market-data/rates", "demo")
    assert path_for("pnl", "demo") == "/api/v1/trading/info/demo/pnl"
    assert path_for("pnl", "real") == "/api/v1/trading/info/real/pnl"
    assert path_for("close_order", "real", orderId=12) == "/api/v1/trading/info/real/close-orders/12"
    with pytest.raises(ValueError):
        path_for("close_order", "real", orderId=-1)


@pytest.mark.unit
def test_a_demo_client_cannot_be_turned_into_a_real_one(monkeypatch):
    client, fake, _ = make_client("demo")
    with pytest.raises(AttributeError):
        client.config.environment = "real"  # frozen
    # even a corrupted table cannot route a demo client to a real path
    broken = dict(OPERATIONS)
    broken["pnl"] = etoro.Operation("pnl", "GET", "/api/v1/trading/info/real/pnl",
                                    "/api/v1/trading/info/real/pnl", "", "")
    monkeypatch.setattr(etoro, "OPERATIONS", broken)
    with pytest.raises(EtoroError) as info:
        client.pnl()
    assert info.value.kind == "environment"
    assert fake.calls == []


# ---------------------------------------------------------------------------
# pagination, chunking, retries, errors
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_instruments_follows_the_page_tokens():
    client, fake, _ = make_client()
    pages = [
        (200, {"results": [{"instrumentId": 1, "symbol": "A"}], "pagination": {"hasNext": True, "nextPageToken": "p2"}}),
        (200, {"results": [{"instrumentId": 2, "symbol": "B"}], "pagination": {"hasNext": True, "nextPageToken": "p3"}}),
        (200, {"results": [{"instrumentId": 3, "symbol": "C"}], "pagination": {"hasNext": False, "nextPageToken": None}}),
    ]
    fake.script["instruments"] = list(pages)
    rows = client.instruments(symbols=["A", "B", "C"])
    assert [r["instrumentId"] for r in rows] == [1, 2, 3]
    queries = [c["query"] for c in fake.calls_to("instruments")]
    assert "pageToken" not in queries[0]
    assert queries[1]["pageToken"] == "p2" and queries[2]["pageToken"] == "p3"
    assert all(q["symbols"] == "A,B,C" and q["pageSize"] == "100" for q in queries)
    with pytest.raises(ValueError):
        client.instruments(symbols=["A"], ids=[1])


@pytest.mark.unit
def test_instruments_by_id_are_sent_in_chunks_of_100():
    client, fake, _ = make_client()
    client.instruments(ids=list(range(1, 251)))
    queries = [c["query"]["instrumentsIds"] for c in fake.calls_to("instruments")]
    assert [len(q.split(",")) for q in queries] == [100, 100, 50]


@pytest.mark.unit
def test_get_is_retried_on_429_and_5xx_with_backoff():
    client, fake, sleeps = make_client()
    fake.script["me"] = [(429, {"errorCode": "TooManyRequests", "errorMessage": "slow down"}),
                         (503, "")]
    assert client.me()["username"] == "tester"
    assert len(fake.calls_to("me")) == 3
    assert sleeps == [1.0, 2.0]
    ids = [c["headers"]["x-request-id"] for c in fake.calls_to("me")]
    assert len(set(ids)) == 3


@pytest.mark.unit
def test_get_retry_honours_retry_after_and_gives_up_after_three_tries():
    client, fake, sleeps = make_client()
    fake.script["pnl"] = [(429, {}, {"Retry-After": "7"}), (500, ""), (502, "")]
    with pytest.raises(EtoroError) as info:
        client.pnl()
    assert info.value.status == 502
    assert len(fake.calls_to("pnl")) == 3
    assert sleeps == [7.0, 2.0]


@pytest.mark.unit
def test_post_and_delete_are_never_retried():
    client, fake, sleeps = make_client()
    fake.script["create_order"] = [(503, "")]
    body = {"action": "open", "transaction": "buy", "instrumentId": 1001, "orderType": "mkt", "leverage": 1,
            "amount": 50.0, "orderCurrency": "usd"}
    with pytest.raises(EtoroError) as info:
        client.create_order(body, request_id=str(uuid.uuid4()))
    assert info.value.outcome_unknown
    fake.script["cancel_order"] = [(429, {"errorCode": "TooManyRequests", "errorMessage": "x"})]
    with pytest.raises(EtoroError):
        client.cancel_order(5, request_id=str(uuid.uuid4()))
    fake.script["eligibility"] = [(500, "")]
    with pytest.raises(EtoroError):
        client.eligibility(ids=[1001])
    assert len(fake.calls_to("create_order")) == 1
    assert len(fake.calls_to("cancel_order")) == 1
    assert len(fake.calls_to("eligibility")) == 1
    assert sleeps == []


@pytest.mark.unit
def test_post_keeps_the_request_id_given_by_the_caller():
    client, fake, _ = make_client()
    rid = str(uuid.uuid4())
    body = {"action": "open", "transaction": "buy", "instrumentId": 1001, "orderType": "mkt", "leverage": 1,
            "units": 1.0}
    client.create_order(body, request_id=rid)
    assert fake.calls_to("create_order")[0]["headers"]["x-request-id"] == rid
    with pytest.raises(ValueError):
        client.create_order(body, request_id="not-a-uuid")


@pytest.mark.unit
def test_error_envelopes_are_mapped():
    client, fake, _ = make_client()
    fake.script["search"] = [(400, {"success": False, "error": {"code": "InvalidQuery", "message": "bad query"}})]
    with pytest.raises(EtoroError) as info:
        client.search("apple")
    assert info.value.status == 400 and info.value.code == "InvalidQuery"
    assert "bad query" in str(info.value) and UUID_RE.match(info.value.request_id)
    assert not info.value.outcome_unknown

    fake.script["me"] = [(401, {"errorCode": "Unauthorized", "errorMessage": "Unauthorized"})]
    with pytest.raises(EtoroError) as info:
        client.me()
    assert info.value.status == 401 and info.value.code == "Unauthorized"
    assert "chiavi" in info.value.message.lower()

    fake.script["order_lookup"] = [(404, {"title": "Not Found", "status": 404, "detail": "Order not found."})]
    with pytest.raises(EtoroError) as info:
        client.order(order_id=5)
    assert info.value.status == 404 and "Order not found." in info.value.message

    fake.script["portfolio"] = [(422, {"errorCode": "RequestIdRequired", "errorMessage": "Missing X-Request-Id"})]
    with pytest.raises(EtoroError) as info:
        client.portfolio()
    assert info.value.code == "RequestIdRequired"

    fake.script["me"] = [(200, "not json")]
    with pytest.raises(EtoroError) as info:
        client.me()
    assert info.value.kind == "invalid_response"


@pytest.mark.unit
def test_errors_never_echo_the_keys():
    client, fake, _ = make_client()
    fake.script["me"] = [(403, {"errorCode": "Forbidden", "errorMessage": f"key {API_KEY} / {USER_KEY} lacks scope"})]
    with pytest.raises(EtoroError) as info:
        client.me()
    for text in (str(info.value), repr(info.value), json.dumps(info.value.to_dict()), info.value.code):
        assert API_KEY not in text and USER_KEY not in text

    def boom(*_args):
        raise RuntimeError(f"connection failed with {API_KEY}")

    bad = EtoroClient(EtoroConfig(api_key=API_KEY, user_key=USER_KEY), transport=boom, sleep=lambda s: None)
    with pytest.raises(EtoroError) as info:
        bad.me()
    assert info.value.kind == "network" and API_KEY not in str(info.value)
    assert info.value.__context__ is None and info.value.__cause__ is None


@pytest.mark.unit
def test_timeouts_become_etoro_errors_with_unknown_outcome():
    def slow(*_args):
        raise TimeoutError

    client = EtoroClient(EtoroConfig(api_key=API_KEY, user_key=USER_KEY), transport=slow, sleep=lambda s: None)
    with pytest.raises(EtoroError) as info:
        client.order(reference_id=str(uuid.uuid4()))
    assert info.value.kind == "timeout" and info.value.outcome_unknown


@pytest.mark.unit
def test_rates_accepts_partial_answers_and_missing_data():
    client, fake, _ = make_client()
    rates = client.rates([1001, 424242])
    assert set(rates) == {1001} and rates[1001]["ask"] == 200.0
    assert client.rates([424242]) == {}
    assert fake.calls_to("rates")[0]["query"]["instrumentIds"] == "1001,424242"


@pytest.mark.unit
def test_exchanges_are_cached_per_client():
    client, fake, _ = make_client()
    assert client.exchanges()[4] == "Nasdaq"
    client.exchanges()
    assert len(fake.calls_to("exchanges")) == 1


@pytest.mark.unit
def test_lookup_needs_exactly_one_identifier():
    client, _, _ = make_client()
    with pytest.raises(ValueError):
        client.order()
    with pytest.raises(ValueError):
        client.order(order_id=1, reference_id=str(uuid.uuid4()))
    with pytest.raises(ValueError):
        client.order(reference_id="abc")


@pytest.mark.unit
@pytest.mark.parametrize("environment,field", [("demo", "InstrumentID"), ("real", "InstrumentId")])
def test_close_body_uses_the_documented_spelling(environment, field):
    client, fake, _ = make_client(environment)
    client.close_position(555, 1001, request_id=str(uuid.uuid4()))
    client.close_position(555, 1001, units=0.5, request_id=str(uuid.uuid4()))
    full, partial = (c["body"] for c in fake.calls_to("close_position"))
    assert full == {field: 1001}
    assert partial == {field: 1001, "UnitsToDeduct": 0.5}


@pytest.mark.unit
@pytest.mark.parametrize("change", [
    {"leverage": 2},
    {"stopLossRate": 1.0, "stopLossType": "trailing"},  # fixed SL/TP are allowed since the bot spec 9.4
    {"stopLoss": 1.0},  # still an unknown field
    {"transaction": "sellShort"},
    {"orderType": "mit"},
    {"symbol": "AAPL"},
    {"units": 1.0},
    {"orderCurrency": "eur"},
    {"settlementType": "realFutures"},
    {"amount": -5.0},
    {"amount": float("nan")},
    {"instrumentId": True},
    {"leverage": 1.0},
    {"amount": "50"},
])
def test_open_order_outside_the_allowed_subset_is_refused(change):
    body = {"action": "open", "transaction": "buy", "instrumentId": 1001, "orderType": "mkt", "leverage": 1,
            "amount": 50.0, "orderCurrency": "usd"}
    body.update(change)
    client, fake, _ = make_client()
    with pytest.raises(ValueError):
        check_open_order(body)
    with pytest.raises(ValueError):
        client.create_order(body, request_id=str(uuid.uuid4()))
    assert fake.calls == []


@pytest.mark.unit
@pytest.mark.parametrize("payload", ["[]", "null", "123", '"ok"'])
def test_a_success_status_with_a_non_object_body_is_an_invalid_response(payload):
    client, fake, _ = make_client()
    fake.script["me"] = [(200, payload)]
    with pytest.raises(EtoroError) as info:
        client.me()
    assert info.value.kind == "invalid_response" and info.value.outcome_unknown
    fake.script["create_order"] = [(200, payload)]
    body = {"action": "open", "transaction": "buy", "instrumentId": 1001, "orderType": "mkt", "leverage": 1,
            "amount": 50.0, "orderCurrency": "usd"}
    with pytest.raises(EtoroError) as info:
        client.create_order(body, request_id=str(uuid.uuid4()))
    assert info.value.outcome_unknown
    assert len(fake.calls_to("create_order")) == 1


@pytest.mark.unit
def test_error_body_is_scrubbed_of_the_keys():
    client, fake, _ = make_client()
    fake.script["me"] = [(403, {"errorCode": "Forbidden", "errorMessage": f"key {API_KEY}",
                                "echo": {"x-user-key": USER_KEY, "list": [f"k={API_KEY}"]}})]
    with pytest.raises(EtoroError) as info:
        client.me()
    dumped = json.dumps(info.value.body)
    assert API_KEY not in dumped and USER_KEY not in dumped
    assert info.value.body["errorCode"] == "Forbidden"


@pytest.mark.unit
def test_transport_failures_keep_no_reference_to_the_original_exception():
    def boom(*_args):
        raise RuntimeError(f"connection failed with {API_KEY}")

    def slow(*_args):
        raise TimeoutError(f"timed out {USER_KEY}")

    for transport in (boom, slow):
        client = EtoroClient(EtoroConfig(api_key=API_KEY, user_key=USER_KEY), transport=transport,
                             sleep=lambda s: None)
        with pytest.raises(EtoroError) as info:
            client.me()
        assert info.value.__context__ is None and info.value.__cause__ is None


@pytest.mark.unit
def test_redirect_on_a_post_is_never_followed_and_its_outcome_is_unknown():
    client, fake, _ = make_client()
    fake.script["create_order"] = [(307, "", {"Location": "https://elsewhere.example/orders"})]
    body = {"action": "open", "transaction": "buy", "instrumentId": 1001, "orderType": "mkt", "leverage": 1,
            "amount": 50.0, "orderCurrency": "usd"}
    with pytest.raises(EtoroError) as info:
        client.create_order(body, request_id=str(uuid.uuid4()))
    assert info.value.status == 307 and info.value.outcome_unknown
    assert len(fake.calls) == 1


@pytest.mark.unit
def test_a_demo_client_refuses_any_trading_path_without_demo():
    for path in ("/api/v3/trading/execution/orders", "/api/v1/trading/execution/market-open-orders/by-amount",
                 "/api/v2/trading/info/instrument-breakdown", "/api/v1/trading/info/trade/history"):
        with pytest.raises(EtoroError) as info:
            check_environment(path, "demo")
        assert info.value.kind == "environment"
    for op in OPERATIONS.values():
        check_environment(op.demo.replace("{positionId}", "1").replace("{orderId}", "1"), "demo")
        check_environment(op.real.replace("{positionId}", "1").replace("{orderId}", "1"), "real")


@pytest.mark.unit
def test_instruments_not_found_is_an_empty_list():
    client, fake, _ = make_client()
    fake.script["instruments"] = [(404, {"success": False, "error": {"code": "NotFound", "message": "none"}})]
    assert client.instruments(ids=[424242]) == []


# ---------------------------------------------------------------------------
# Yahoo symbol map
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_yahoo_symbol_only_maps_what_is_certain():
    us = {"instrumentId": 1001, "symbol": "AAPL", "type": "Stocks", "exchangeId": 4}
    assert yahoo_symbol(us, exchange_name="Nasdaq", overrides={}) == "AAPL"
    assert yahoo_symbol({"symbol": "SPY", "type": "ETF"}, exchange_name="NYSE Arca", overrides={}) == "SPY"
    assert yahoo_symbol(us, exchange_name=None, overrides={}) is None
    assert yahoo_symbol({"symbol": "BTC", "type": "Crypto"}, overrides={}) == "BTC-USD"
    assert yahoo_symbol({"symbol": "BTCEUR", "type": "Crypto"}, overrides={}) is None
    assert yahoo_symbol({"symbol": "ENI.MI", "type": "Stocks"}, exchange_name="Borsa Italiana", overrides={}) is None
    assert yahoo_symbol({"symbol": "BRK.B", "type": "Stocks"}, exchange_name="NYSE", overrides={}) is None
    assert yahoo_symbol({"symbol": "EURUSD", "type": "Forex"}, overrides={}) is None
    assert yahoo_symbol({"symbol": "ETH", "type": "Crypto"}, overrides={}) == "ETH-USD"


@pytest.mark.unit
def test_yahoo_symbol_refuses_uncertain_coins_and_european_nyse_listings():
    # Yahoo lists several coins under suffixed tickers (for example SUI20947-USD, UNI7083-USD):
    # a plain <COIN>-USD can be another coin or nothing at all.
    for coin in ("SUI", "UNI", "APT", "LUNA", "XYZ"):
        assert yahoo_symbol({"symbol": coin, "type": "Crypto"}, overrides={}) is None, coin
    assert yahoo_symbol({"symbol": "MC", "type": "Stocks"}, exchange_name="NYSE Euronext Paris",
                        overrides={}) is None
    assert yahoo_symbol({"symbol": "IBM", "type": "Stocks"}, exchange_name="NYSE", overrides={}) == "IBM"


@pytest.mark.unit
def test_symbol_overrides_file(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADINGAGENTS_BROKER_DIR", str(tmp_path))
    assert load_symbol_overrides() == {}
    (tmp_path / "symbol_map.json").write_text(json.dumps({"eni.mi": "eni.mi", "2001": "ENI.MI", "BRK.B": "BRK-B"}),
                                              encoding="utf-8")
    overrides = load_symbol_overrides()
    assert overrides == {"ENI.MI": "ENI.MI", "2001": "ENI.MI", "BRK.B": "BRK-B"}
    assert yahoo_symbol({"instrumentId": 2001, "symbol": "X", "type": "Stocks"}) == "ENI.MI"
    assert yahoo_symbol({"symbol": "BRK.B", "type": "Stocks"}, exchange_name="NYSE") == "BRK-B"
    (tmp_path / "symbol_map.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError):
        load_symbol_overrides()
    assert yahoo_symbol({"symbol": "BTC", "type": "Crypto"}) == "BTC-USD"
    (tmp_path / "symbol_map.json").write_text(json.dumps({"X": "not a ticker!"}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_symbol_overrides()


# ---------------------------------------------------------------------------
# conformance against the official OpenAPI subset
# ---------------------------------------------------------------------------


def exercise_client(client: EtoroClient, fake: FakeEtoro) -> None:
    """Call every client method with every shape of request it can build."""
    client.me()
    client.portfolio()
    client.pnl()
    client.instruments(ids=[1001, 2001])
    client.instruments(symbols=["AAPL"])
    client.search("apple", limit=5)
    client.rates([1001, 100000])
    client.exchanges()
    client.eligibility(ids=[1001])
    client.eligibility(symbols=["AAPL"])
    client.eligibility(ids=[1001], symbols=["BTC"])
    by_amount = {"action": "open", "transaction": "buy", "instrumentId": 1001, "orderType": "mkt", "leverage": 1,
                 "amount": 50.0, "orderCurrency": "usd"}
    by_units = {"action": "open", "transaction": "buy", "instrumentId": 1001, "orderType": "mkt", "leverage": 1,
                "units": 0.5, "settlementType": "real"}
    with_cfd = dict(by_amount, settlementType="cfd")
    for body in (by_amount, by_units, with_cfd):
        client.costs(body)
        client.create_order(body, request_id=str(uuid.uuid4()))
    rid = next(iter(fake.sent_orders))
    client.order(reference_id=rid)
    client.order(order_id=fake.sent_orders[rid]["orderId"])
    client.close_position(555, 1001, request_id=str(uuid.uuid4()))
    client.close_position(555, 1001, units=1.0, request_id=str(uuid.uuid4()))
    client.close_order(888)
    client.cancel_order(777, request_id=str(uuid.uuid4()))


def _template_match(template: str, path: str):
    names = re.findall(r"\{([A-Za-z]+)\}", template)
    pattern = "^" + re.sub(r"\\\{[A-Za-z]+\\\}", r"([^/]+)", re.escape(template)) + "$"
    m = re.match(pattern, path)
    return dict(zip(names, m.groups(), strict=True)) if m else None


def _check_value(value, schema: dict, where: str, problems: list[str]) -> None:
    if value is None:
        if not schema.get("nullable"):
            problems.append(f"{where}: null not allowed")
        return
    kind = schema.get("type")
    if kind == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
        problems.append(f"{where}: expected integer, got {value!r}")
    elif kind == "number" and (isinstance(value, bool) or not isinstance(value, (int, float))):
        problems.append(f"{where}: expected number, got {value!r}")
    elif kind == "string" and not isinstance(value, str):
        problems.append(f"{where}: expected string, got {value!r}")
    elif kind == "boolean" and not isinstance(value, bool):
        problems.append(f"{where}: expected boolean, got {value!r}")
    elif kind == "array":
        if not isinstance(value, list):
            problems.append(f"{where}: expected array")
        else:
            for i, item in enumerate(value):
                _check_value(item, schema.get("items", {}), f"{where}[{i}]", problems)
    elif kind == "object" or schema.get("properties"):
        _check_object(value, schema, where, problems, require=True)
    if schema.get("enum") and value not in schema["enum"]:
        problems.append(f"{where}: {value!r} not in {schema['enum']}")


def _check_object(value, schema: dict, where: str, problems: list[str], *, require: bool) -> None:
    if not isinstance(value, dict):
        problems.append(f"{where}: expected object")
        return
    props = schema.get("properties") or {}
    if not props:  # a free-form object in the official document
        return
    for name in value:
        if name not in props:
            problems.append(f"{where}.{name}: not a documented field")
    if require:
        for name in schema.get("required", []):
            if name not in value:
                problems.append(f"{where}.{name}: required field missing")
    for name, item in value.items():
        if name in props:
            _check_value(item, props[name], f"{where}.{name}", problems)


def _check_query_value(text: str, schema: dict, where: str, problems: list[str]) -> None:
    kind = schema.get("type")
    items = text.split(",") if kind == "array" else [text]
    item_schema = schema.get("items", {}) if kind == "array" else schema
    if kind == "array" and schema.get("maxItems") and len(items) > schema["maxItems"]:
        problems.append(f"{where}: more than {schema['maxItems']} items")
    for item in items:
        if item_schema.get("type") == "integer" and not re.fullmatch(r"-?\d+", item):
            problems.append(f"{where}: {item!r} is not an integer")
        if item_schema.get("enum") and item not in item_schema["enum"]:
            problems.append(f"{where}: {item!r} not in enum")


# Mutual exclusions stated in the descriptions of the official operations.
EXCLUSIVE_BODY = {
    "/api/v2/trading/execution/orders": [("symbol", "instrumentId"), ("amount", "units", "contracts")],
    "/api/v2/trading/info/costs": [("symbol", "instrumentId"), ("amount", "units", "contracts")],
}
EXCLUSIVE_QUERY = {
    "/api/v2/market-data/instruments": [("instrumentsIds", "symbols")],
    "/api/v2/trading/info/orders:lookup": [("orderId", "referenceId")],
}


def validate_request(spec: dict, call: dict) -> list[str]:
    problems: list[str] = []
    candidates = []
    for key, op in spec["operations"].items():
        method, template = key.split(" ", 1)
        if method == call["method"]:
            params = _template_match(template, call["path"])
            if params is not None:
                candidates.append((template, op, params))
    if len(candidates) != 1:
        return [f"{call['method']} {call['path']}: matches {len(candidates)} documented operations"]
    template, op, path_params = candidates[0]
    where = f"{call['method']} {template}"
    if op.get("deprecated"):
        problems.append(f"{where}: deprecated operation")
    headers = {k.lower(): v for k, v in call["headers"].items()}
    schemes = spec["securitySchemes"]
    pair = next((req for req in op["security"] if set(req) == {"apiKeyAuth", "userKeyAuth"}), None)
    if pair is None:
        problems.append(f"{where}: no api-key pair security documented")
    else:
        for name in pair:
            if not headers.get(schemes[name]["name"].lower()):
                problems.append(f"{where}: header {schemes[name]['name']} missing")
    query = call["query"]
    documented_query = {p["name"]: p for p in op["parameters"] if p["in"] == "query"}
    for param in op["parameters"]:
        name = param["name"]
        if param["in"] == "header":
            value = headers.get(name.lower())
            if param.get("required") and not value:
                problems.append(f"{where}: required header {name} missing")
            if value and param.get("schema", {}).get("format") == "uuid" and not UUID_RE.match(value):
                problems.append(f"{where}: header {name} is not a UUID")
        elif param["in"] == "path":
            value = path_params.get(name)
            if value is None:
                problems.append(f"{where}: path parameter {name} missing")
            elif param["schema"].get("type") == "integer" and not value.isdigit():
                problems.append(f"{where}: path parameter {name}={value!r} is not an integer")
        elif param["in"] == "query":
            if param.get("required") and name not in query:
                problems.append(f"{where}: required query parameter {name} missing")
            if name in query:
                if param["schema"].get("type") == "array" and (param.get("style", "form") != "form"
                                                                or param.get("explode", True)):
                    problems.append(f"{where}: unexpected array style for {name}")
                _check_query_value(query[name], param["schema"], f"{where}?{name}", problems)
    for name in query:
        if name not in documented_query:
            problems.append(f"{where}: query parameter {name} is not documented")
    base = template.replace("/demo/", "/")
    for group in EXCLUSIVE_QUERY.get(base, []):
        if sum(1 for name in group if name in query) > 1:
            problems.append(f"{where}: mutually exclusive query parameters {group}")
    body = call["body"]
    request_body = op.get("requestBody")
    if request_body is None:
        if body is not None:
            problems.append(f"{where}: body sent but none documented")
        return problems
    if body is None:
        if request_body.get("required"):
            problems.append(f"{where}: required body missing")
        return problems
    if headers.get("content-type") != "application/json":
        problems.append(f"{where}: Content-Type must be application/json")
    schema = request_body["content"]["application/json"]["schema"]
    _check_object(body, schema, f"{where} body", problems, require=True)
    for group in EXCLUSIVE_BODY.get(base, []):
        present = [name for name in group if body.get(name) is not None]
        if len(present) != 1:
            problems.append(f"{where}: exactly one of {group} expected, got {present}")
    return problems


@pytest.mark.unit
@pytest.mark.parametrize("environment", ["demo", "real"])
def test_every_request_conforms_to_the_official_openapi(environment):
    spec = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert spec["version"].lstrip("v") == "1.415.0"
    client, fake, _ = make_client(environment)
    exercise_client(client, fake)
    used = {c["op"] for c in fake.calls}
    assert used == set(OPERATIONS), set(OPERATIONS) - used
    problems = [p for call in fake.calls for p in validate_request(spec, call)]
    assert problems == []


@pytest.mark.unit
def test_the_conformance_checker_catches_bad_requests():
    spec = json.loads(FIXTURE.read_text(encoding="utf-8"))
    good = {"method": "POST", "path": "/api/v2/trading/execution/demo/orders",
            "headers": {"x-api-key": "a", "x-user-key": "b", "x-request-id": str(uuid.uuid4()),
                        "Content-Type": "application/json"},
            "query": {}, "body": {"action": "open", "transaction": "buy", "instrumentId": 1, "orderType": "mkt",
                                  "leverage": 1, "amount": 5.0, "orderCurrency": "usd"}}
    assert validate_request(spec, good) == []
    bad_body = dict(good, body=dict(good["body"], units=1.0, stopLoss=3))
    assert len(validate_request(spec, bad_body)) == 2
    no_key = dict(good, headers={"x-user-key": "b", "x-request-id": str(uuid.uuid4()),
                                 "Content-Type": "application/json"})
    assert any("x-api-key" in p for p in validate_request(spec, no_key))
    bad_enum = dict(good, body=dict(good["body"], orderType="market"))
    assert any("not in" in p for p in validate_request(spec, bad_enum))
    bad_query = {"method": "GET", "path": "/api/v2/market-data/instruments", "headers": good["headers"],
                 "query": {"instrumentsIds": "1", "symbols": "A", "limit": "3"}, "body": None}
    assert len(validate_request(spec, bad_query)) == 2
    deprecated_path = dict(good, path="/api/v1/trading/execution/demo/market-open-orders/by-amount")
    assert validate_request(spec, deprecated_path)


@pytest.mark.unit
def test_fake_answers_use_documented_response_fields():
    """Keep the fake honest: its default answers only use fields of the official 200 schemas."""
    spec = json.loads(FIXTURE.read_text(encoding="utf-8"))
    client, fake, _ = make_client("demo")
    exercise_client(client, fake)
    problems = []
    for call in fake.calls:
        status, payload = fake.handle(call["op"], call)
        if status not in (200, 206):
            continue
        for key, op in spec["operations"].items():
            method, template = key.split(" ", 1)
            if method == call["method"] and _template_match(template, call["path"]) is not None:
                schema = op["responses"][str(status)]["content"]["application/json"]["schema"]
                _check_object(payload, schema, key, problems, require=False)
    assert problems == []
