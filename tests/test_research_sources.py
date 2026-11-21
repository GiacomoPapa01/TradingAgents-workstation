"""Source tracing and provider diagnostics of the AI research dashboard: no network, no model."""

from __future__ import annotations

import io
import json
import urllib.error
from datetime import datetime, timezone

import pytest

from tradingagents.dashboard import research_sources as rs
from tradingagents.dashboard.research_sources import (
    ProviderHealth,
    SourceTracer,
    classify,
    describe,
    news_quality,
    registry,
    run_provider_test,
)

NEWS_TEXT = (
    "## AAPL News, from 2026-11-14 to 2026-11-21:\n\n"
    "### Apple beats estimates (source: Reuters)\nSummary.\nLink: https://example.com/a\n\n"
    "### Apple beats estimates (source: Reuters)\nLink: https://example.com/a\n\n"
    "### New iPhone (source: Unknown)\n\n"
)
CONFIG = {"llm_provider": "anthropic", "data_vendors": {"core_stock_apis": "yfinance",
                                                         "macro_data": "fred",
                                                         "prediction_markets": "polymarket"},
          "tool_vendors": {}}
KEYS = {"ANTHROPIC_API_KEY": "sk-ant-secret-value-123", "FRED_API_KEY": "fred-secret-value-456"}


@pytest.mark.unit
@pytest.mark.parametrize("text,expected", [
    ("## AAPL News ...", "ok"),
    ("", "empty"),
    ("No news found for AAPL", "empty"),
    ("NO_DATA_AVAILABLE: nothing", "empty"),
    ("<no StockTwits messages found for $X>", "empty"),
    ("Error fetching news for AAPL: boom", "error"),
    ("<stocktwits unavailable: URLError>", "error"),
    ("DATA_UNAVAILABLE: optional macro_data", "error"),
    ("Polymarket data is currently unavailable (network error)", "error"),
])
def test_classify_tool_text(text, expected):
    assert classify(text) == expected


@pytest.mark.unit
def test_news_text_is_parsed_and_quality_counts_duplicates():
    items = rs._parse_news_text(NEWS_TEXT)
    assert [i["title"] for i in items] == ["Apple beats estimates", "Apple beats estimates", "New iPhone"]
    assert items[0]["publisher"] == "Reuters" and items[0]["url"] == "https://example.com/a"
    assert items[2]["url"] == ""
    now = datetime(2026, 11, 21, 12, tzinfo=timezone.utc)
    items[0]["published_at"] = "2026-11-20T12:00:00+00:00"
    q = news_quality(items, now)
    assert q["articles"] == 3 and q["with_url"] == 2 and q["duplicate_titles"] == 1
    assert q["duplicate_urls"] == 1 and q["with_publisher"] == 2
    assert q["with_date"] == 1 and q["newest_age_days"] == 1.0 and q["within_7_days"] == 1


@pytest.mark.unit
def test_relevance_estimate_counts_titles_naming_the_company():
    items = [{"title": "Nvidia Stock Is Down 35%"}, {"title": "NVDA earnings preview"},
             {"title": "Walmart Has Paid Investors a Growing Dividend"}]
    assert rs.mentions_target(items, "NVDA", "NVIDIA Corporation") == 2
    assert rs.mentions_target(items, "WMT", "") == 0


@pytest.mark.unit
def test_publication_time_is_attached_only_when_the_parser_saw_it():
    items = rs._parse_news_text(NEWS_TEXT)
    seen = [{"title": "New iPhone", "pub_date": datetime(2026, 11, 20, 8, tzinfo=timezone.utc)}]
    out = rs._with_dates(items, seen)
    assert out[2]["published_at"].startswith("2026-11-20T08:00:00")
    assert out[0]["published_at"] == ""        # never invented


@pytest.mark.unit
def test_tracer_records_a_call_only_while_a_run_is_active_but_always_updates_health():
    tracer = SourceTracer(ProviderHealth())
    fn = tracer._wrap("get_news", "yfinance", lambda ticker, start, end: NEWS_TEXT)
    fn("AAPL", "2026-11-14", "2026-11-21")
    assert tracer.entries() == []                       # no run: no entry
    assert tracer.health.get("yfinance")["last_success_at"]

    tracer._active = True
    fn("AAPL", "2026-11-14", "2026-11-21")
    [entry] = tracer.end()
    assert entry["provider"] == "yfinance" and entry["tool"] == "get_news" and entry["kind"] == "retrieved"
    assert entry["args"] == {"ticker": "AAPL", "start": "2026-11-14", "end": "2026-11-21"}
    assert entry["status"] == "ok" and len(entry["items"]) == 3 and entry["requested_at"]


@pytest.mark.unit
def test_tracer_keeps_the_original_error_and_marks_computed_data():
    tracer = SourceTracer(ProviderHealth())
    tracer._active = True

    def boom(*a):
        raise ValueError("vendor down")

    with pytest.raises(ValueError, match="vendor down"):
        tracer._wrap("get_fundamentals", "yfinance", boom)("AAPL", "2026-11-21")
    tracer._wrap("get_indicators", "yfinance", lambda *a: "rsi: 48")("AAPL", "rsi", "2026-11-21", 30)
    failed, computed = tracer.end()
    assert failed["status"] == "error" and "vendor down" in failed["error"]
    assert computed["kind"] == "calculated" and computed["status"] == "ok"
    assert "vendor down" in tracer.health.get("yfinance")["last_error"]


@pytest.mark.unit
def test_tracer_reports_an_error_text_returned_instead_of_raised():
    tracer = SourceTracer(ProviderHealth())
    tracer._active = True
    tracer._wrap("get_news", "yfinance", lambda *a: "Error fetching news for AAPL: down")("AAPL", "a", "b")
    [entry] = tracer.end()
    assert entry["status"] == "error" and entry["items"] == []


@pytest.mark.unit
def test_install_wraps_vendor_functions_once(monkeypatch):
    from tradingagents.dataflows import interface

    calls = []
    table = {"get_news": {"yfinance": lambda *a: calls.append(a) or "ok text"}}
    monkeypatch.setattr(interface, "VENDOR_METHODS", table)
    monkeypatch.setattr(SourceTracer, "_wrap_module_function", lambda *a, **k: None)
    monkeypatch.setattr(rs, "_install_article_capture", lambda: None)
    tracer = SourceTracer(ProviderHealth())
    tracer.install()
    wrapped = table["get_news"]["yfinance"]
    tracer.install()
    assert table["get_news"]["yfinance"] is wrapped and wrapped._ta_traced
    assert rs._unwrap(wrapped) is not wrapped
    tracer._active = True
    assert wrapped("AAPL", "a", "b") == "ok text" and calls
    assert tracer.end()[0]["provider_label"] == "Yahoo Finance (yfinance)"


@pytest.mark.unit
def test_health_is_persisted_and_secrets_are_redacted(tmp_path, monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "fred-secret-value-456")
    path = tmp_path / "research" / "health.json"
    health = ProviderHealth(path)
    health.record("fred", ok=False, tool="get_macro_indicators",
                  error="request failed for key fred-secret-value-456")
    reread = ProviderHealth(path).get("fred")
    assert "fred-secret-value-456" not in path.read_text(encoding="utf-8")
    assert "***" in reread["last_error"]


@pytest.mark.unit
def test_registry_separates_implemented_configured_and_in_use():
    rows = {r["key"]: r for r in registry(CONFIG, {"FRED_API_KEY": "x"})}
    assert rows["yfinance"]["in_use"] and rows["yfinance"]["configured"] and not rows["yfinance"]["needs_key"]
    assert rows["fred"]["configured"] and rows["fred"]["key_env"] == "FRED_API_KEY"
    assert not rows["web_search"]["implemented"] and not rows["analyst_data"]["implemented"]
    assert rows["llm:anthropic"]["key_env"] == "ANTHROPIC_API_KEY" and not rows["llm:anthropic"]["configured"]
    assert not any("sk-" in json.dumps(r) for r in rows.values())


@pytest.mark.unit
def test_status_words_follow_real_tests_not_code(tmp_path):
    health = ProviderHealth()
    states = {r["key"]: r["status"] for r in describe(CONFIG, health, KEYS)}
    assert states["yfinance"] == "untested" and states["fred"] == "untested"
    assert states["web_search"] == "absent"
    health.set_test("fred", {"ok": True, "authenticated": True, "checks": []})
    health.set_test("yfinance", {"ok": False, "checks": []})
    rows = {r["key"]: r for r in describe(CONFIG, health, KEYS)}
    assert rows["fred"]["status"] == "ok" and rows["fred"]["authenticated"] is True
    assert rows["yfinance"]["status"] == "failing"


@pytest.mark.unit
def test_provider_test_without_its_key_sends_nothing_and_says_so(monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("no request may be sent without a key")

    monkeypatch.setattr(rs, "_test_fred", forbidden)
    health = ProviderHealth()
    result = run_provider_test("fred", CONFIG, health, env={})
    assert result["skipped"] and result["ok"] is False and "FRED_API_KEY" in result["summary"]
    assert health.get("fred").get("last_error") is None   # a missing key is not a failed request


@pytest.mark.unit
def test_a_crashing_provider_test_is_reported_not_raised(monkeypatch):
    def crash(ticker, config):
        raise RuntimeError("socket exploded")

    monkeypatch.setattr(rs, "_test_polymarket", crash)
    health = ProviderHealth()
    result = run_provider_test("polymarket", CONFIG, health, env={})
    assert result["ok"] is False and "socket exploded" in result["checks"][0]["detail"]
    assert health.get("polymarket")["last_test"]["ok"] is False


class _Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _http_error(code, message):
    body = json.dumps({"error": {"message": message}}).encode()
    return urllib.error.HTTPError("https://x", code, "err", {}, io.BytesIO(body))


@pytest.mark.unit
def test_llm_check_rejected_key_is_unauthenticated(monkeypatch):
    def deny(req, timeout=0):
        raise _http_error(401, "invalid x-api-key")

    monkeypatch.setattr(rs.urllib.request, "urlopen", deny)
    result = rs._test_llm("anthropic", KEYS)
    assert result["ok"] is False and result["authenticated"] is False


@pytest.mark.unit
def test_llm_check_valid_key_but_empty_balance_fails_the_billing_check(monkeypatch):
    def fake(req, timeout=0):
        if req.get_method() == "POST":
            raise _http_error(400, "Your credit balance is too low")
        return _Resp(json.dumps({"data": [{"id": "m"}]}).encode())

    monkeypatch.setattr(rs.urllib.request, "urlopen", fake)
    result = rs._test_llm("anthropic", KEYS)
    assert result["authenticated"] is True and result["ok"] is False
    assert "credit balance is too low" in result["checks"][1]["detail"]
    assert "sk-ant-secret-value-123" not in json.dumps(result)


@pytest.mark.unit
def test_llm_check_passes_when_both_requests_succeed(monkeypatch):
    monkeypatch.setattr(rs.urllib.request, "urlopen",
                        lambda req, timeout=0: _Resp(json.dumps({"data": []}).encode()))
    result = rs._test_llm("anthropic", KEYS)
    assert result["ok"] is True and len(result["checks"]) == 2


