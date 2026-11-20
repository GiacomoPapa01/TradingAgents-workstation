"""Present-day-only vendor snapshots must not leak into a historical run.

Some endpoints have no point-in-time variant: the yfinance ``info`` overview,
StockTwits, Reddit. They always answer with today's state, so on a backtest
date their figures describe the present while the agent believes it is reading
the requested date. ``is_live_date`` gates them; these tests pin that gate.

Companion to ``test_news_lookahead.py``, which covers the dated sources.
"""
from datetime import date, timedelta

import pytest

import tradingagents.dataflows.y_finance as yfin
from tradingagents.dataflows.utils import is_live_date

TODAY = date.today()

# Overview labels that move with price or earnings, so they are only valid
# for the day they were fetched.
SNAPSHOT_LABELS = (
    "Market Cap",
    "PE Ratio (TTM)",
    "52 Week High",
    "52 Week Low",
    "200 Day Average",
    "Revenue (TTM)",
    "Return on Equity",
)

FAKE_INFO = {
    "longName": "The Coca-Cola Company",
    "sector": "Consumer Defensive",
    "industry": "Beverages - Non-Alcoholic",
    "marketCap": 373_934_555_136,
    "trailingPE": 26.34,
    "fiftyTwoWeekHigh": 92.49,
    "fiftyTwoWeekLow": 65.84,
    "twoHundredDayAverage": 79.69,
    "totalRevenue": 50_128_998_400,
    "returnOnEquity": 0.42,
}


@pytest.fixture
def fake_yfinance(monkeypatch):
    class FakeTicker:
        def __init__(self, symbol):
            pass

        @property
        def info(self):
            return dict(FAKE_INFO)

    monkeypatch.setattr(yfin.yf, "Ticker", FakeTicker)


# --------------------------------------------------------------------------
# is_live_date
# --------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("value", [TODAY.isoformat(), (TODAY - timedelta(days=1)).isoformat()])
def test_today_and_yesterday_are_live(value):
    # One day of slack: a run started before the session close still counts.
    assert is_live_date(value) is True


@pytest.mark.unit
@pytest.mark.parametrize("value", ["2020-06-30", "2022-06-30", (TODAY - timedelta(days=30)).isoformat()])
def test_past_dates_are_not_live(value):
    assert is_live_date(value) is False


@pytest.mark.unit
@pytest.mark.parametrize("value", [None, "", "not-a-date"])
def test_unparseable_date_falls_back_to_live(value):
    # No date pinned means a live invocation; an unparseable one must not
    # silently degrade every source to "historical".
    assert is_live_date(value) is True


@pytest.mark.unit
def test_future_date_is_live():
    assert is_live_date((TODAY + timedelta(days=5)).isoformat()) is True


# --------------------------------------------------------------------------
# get_fundamentals
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_fundamentals_omits_snapshot_fields_on_historical_date(fake_yfinance):
    out = yfin.get_fundamentals("KO", "2020-06-30")

    for label in SNAPSHOT_LABELS:
        assert f"{label}:" not in out, f"{label} leaked into a 2020 run"
    # Descriptive fields do not move, so they stay.
    assert "Name: The Coca-Cola Company" in out
    assert "Sector: Consumer Defensive" in out
    # The gap is stated, so the analyst reports it instead of inventing figures.
    assert "OMITTED" in out
    assert "2020-06-30" in out


@pytest.mark.unit
def test_fundamentals_keeps_snapshot_fields_on_live_date(fake_yfinance):
    out = yfin.get_fundamentals("KO", TODAY.isoformat())

    for label in SNAPSHOT_LABELS:
        assert f"{label}:" in out
    assert "Data retrieved on:" in out
    assert "OMITTED" not in out


@pytest.mark.unit
def test_fundamentals_without_date_behaves_as_live(fake_yfinance):
    # Programmatic callers that pass no date get the live snapshot, unchanged.
    out = yfin.get_fundamentals("KO")

    assert "Market Cap:" in out
    assert "OMITTED" not in out


# --------------------------------------------------------------------------
# Sentiment analyst social sources
# --------------------------------------------------------------------------


def _run_sentiment_node(monkeypatch, trade_date):
    """Drive the real node with every outbound edge stubbed.

    Returns ``(fetchers_called, blocks_passed_to_the_prompt)``.
    """
    import tradingagents.agents.analysts.sentiment_analyst as sa

    called = []
    captured = {}

    monkeypatch.setattr(sa, "fetch_stocktwits_messages",
                        lambda *a, **k: (called.append("stocktwits"), "ST DATA")[1])
    monkeypatch.setattr(sa, "fetch_reddit_posts",
                        lambda *a, **k: (called.append("reddit"), "RD DATA")[1])

    class FakeNewsTool:
        func = staticmethod(lambda ticker, start, end: "NEWS DATA")

    monkeypatch.setattr(sa, "get_news", FakeNewsTool)
    monkeypatch.setattr(sa, "get_instrument_context_from_state", lambda state: "")
    monkeypatch.setattr(sa, "bind_structured", lambda llm, schema, name: llm)
    monkeypatch.setattr(sa, "invoke_structured_or_freetext",
                        lambda *a, **k: "Sentiment: Neutral")

    def fake_build(**kwargs):
        captured.update(kwargs)
        return "SYSTEM MESSAGE"

    monkeypatch.setattr(sa, "_build_system_message", fake_build)

    node = sa.create_sentiment_analyst(llm=object())
    out = node({"company_of_interest": "KO", "trade_date": trade_date, "messages": []})

    assert out["sentiment_report"] == "Sentiment: Neutral"
    return called, captured


@pytest.mark.unit
def test_sentiment_node_skips_social_on_historical_date(monkeypatch):
    called, blocks = _run_sentiment_node(monkeypatch, "2020-06-30")

    assert called == [], "a present-day-only source was queried for a 2020 date"
    for key in ("stocktwits_block", "reddit_block"):
        assert "skipped for the historical date" in blocks[key]
        assert "2020-06-30" in blocks[key]
    # News is date-filtered by its own fetcher, so it still runs.
    assert blocks["news_block"] == "NEWS DATA"


@pytest.mark.unit
def test_sentiment_node_uses_social_on_live_date(monkeypatch):
    called, blocks = _run_sentiment_node(monkeypatch, TODAY.isoformat())

    assert sorted(called) == ["reddit", "stocktwits"]
    assert blocks["stocktwits_block"] == "ST DATA"
    assert blocks["reddit_block"] == "RD DATA"
