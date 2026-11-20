"""HTML report of a backtest directory: parsing helpers and an end-to-end render."""

import json

import pandas as pd
import pytest

from tradingagents import backtest as bt, backtest_report as rep

PM_TEXT = """**Rating**: Overweight

**Executive Summary**: Start small near $220, add above the 50-day.

**Investment Thesis**: Revenue up 106% YoY.
- Margins hold near 75%.
- Momentum has not turned.

**Price Target**: 245.0

**Time Horizon**: 3-6 months"""


@pytest.mark.unit
def test_parse_fields_splits_bold_labels_in_order():
    fields = rep.parse_fields(PM_TEXT)
    assert list(fields) == ["Rating", "Executive Summary", "Investment Thesis", "Price Target", "Time Horizon"]
    assert fields["Rating"] == "Overweight"
    assert fields["Investment Thesis"].startswith("Revenue up 106% YoY.")
    assert fields["Time Horizon"] == "3-6 months"


@pytest.mark.unit
def test_md_to_html_covers_the_agents_markdown_and_escapes():
    out = rep.md_to_html("# Title <b>\n\nText **bold** `code`\n\n- one\n- two\n\n1. first\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n---")
    assert "<h4>Title &lt;b&gt;</h4>" in out
    assert "<strong>bold</strong>" in out and "<code>code</code>" in out
    assert "<ul><li>one</li><li>two</li></ul>" in out.replace("\n", "")
    assert "<ol><li>first</li></ol>" in out.replace("\n", "")
    assert "<th>a</th>" in out and "<td>2</td>" in out
    assert "<hr>" in out


@pytest.mark.unit
def test_nice_ticks_cover_the_range_with_round_steps():
    ticks = rep.nice_ticks(1312.4, 1489.9)
    assert ticks[0] <= 1312.4 and ticks[-1] >= 1489.9
    steps = {round(b - a, 6) for a, b in zip(ticks, ticks[1:], strict=False)}
    assert len(steps) == 1 and steps.pop() in (25, 50, 100)


@pytest.mark.unit
def test_fmt_helpers_use_italian_dates_and_signed_percentages():
    assert rep.fmt_date("2026-03-13") == "13 mar 2026"
    assert rep.fmt_pct(0.0123) == "+1.2%"
    assert rep.fmt_pct(0.5, signed=False) == "50.0%"
    assert rep.fmt_usd(1234.5) == "$1,234.50"
    assert rep.fmt_usd(None) == "n/d"


def _fake_run(tmp_path, ratings):
    class _Graph:
        def propagate(self, ticker, date, asset_type="stock"):
            return {}, ratings[(ticker, date)]

    tickers = sorted({t for t, _ in ratings})
    dates = sorted({d for _, d in ratings})
    bt.run_grid(tickers, dates, tmp_path, {}, graph_factory=lambda *a: _Graph())
    # One state log and one memory entry, so the card renders agent text.
    state = rep.state_path(tmp_path, "AAA", dates[0])
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({
        "final_trade_decision": PM_TEXT,
        "trader_investment_decision": "**Action**: Buy\n\n**Reasoning**: Plan says Overweight.",
        "investment_plan": "**Recommendation**: Overweight\n\n**Rationale**: One-sided round.",
        "market_report": "# Technicals\n\nRSI 48.",
        "fundamentals_report": "", "news_report": "No news found.", "sentiment_report": "",
    }), encoding="utf-8")
    (tmp_path / "memory.md").write_text(
        f"[{dates[0]} | AAA | Overweight | +2.1% | +1.0% | 5d]\n\nDECISION:\n{PM_TEXT}\n\n"
        "REFLECTION:\nThe call worked because momentum turned.\n\n<!-- ENTRY_END -->\n\n"
        f"[{dates[1]} | AAA | Hold | pending]\n\nDECISION:\n**Rating**: Hold\n\n<!-- ENTRY_END -->\n",
        encoding="utf-8",
    )
    return tickers, dates


def _prices(tickers, n=30, start="2026-06-24"):
    idx = pd.bdate_range(start, periods=n)
    return pd.DataFrame({t: [100 * 1.01 ** i * (1 + 0.1 * k) for i in range(n)] for k, t in enumerate(tickers)}, index=idx)


@pytest.mark.unit
def test_collect_builds_the_trail_with_prices_memory_and_state(tmp_path):
    tickers, dates = _fake_run(tmp_path, {
        ("AAA", "2026-07-01"): "Overweight", ("AAA", "2026-07-15"): "Hold",
        ("BBB", "2026-07-01"): "Sell", ("BBB", "2026-07-15"): "Buy",
    })
    prices = _prices(tickers)

    data = rep.collect(tmp_path, capital=1000, etfs=["BBB"], expected_runs=6,
                       prices_loader=lambda t, s, e: prices, end="2026-08-10")

    assert data["tickers"] == ["AAA", "BBB"] and data["dates"] == dates
    first = next(t for t in data["trail"] if t["ticker"] == "AAA" and t["date"] == "2026-07-01")
    assert first["summary"].startswith("Start small")
    assert first["price_target"] == "245.0" and first["trader_action"] == "Buy"
    assert first["realised"]["raw"] == "+2.1%" and "momentum" in first["realised"]["reflection"]
    assert first["entry"][0] == "2026-07-02"           # next-close execution
    assert first["next_date"] == "2026-07-15"
    assert first["hold_return"] == pytest.approx(prices["AAA"].loc["2026-07-16"] / prices["AAA"].loc["2026-07-02"] - 1)
    second = next(t for t in data["trail"] if t["ticker"] == "AAA" and t["date"] == "2026-07-15")
    assert second["realised"] is None and second["summary"] == ""  # no state log for this run
    assert data["results"][0].per_ticker.loc["BBB", "kind"] == "etf"


@pytest.mark.unit
def test_render_produces_a_complete_page(tmp_path):
    tickers, _dates = _fake_run(tmp_path, {
        ("AAA", "2026-07-01"): "Overweight", ("AAA", "2026-07-15"): "Hold",
        ("BBB", "2026-07-01"): "Sell", ("BBB", "2026-07-15"): "Buy",
    })
    data = rep.collect(tmp_path, capital=1000, expected_runs=6,
                       prices_loader=lambda t, s, e: _prices(tickers), end="2026-08-10")

    page = rep.render(data)

    assert page.startswith("<title>Portafoglio 2026 TradingAgents</title>")
    assert "Backtest in corso: 4 analisi su 6" in page
    assert page.count('<article class="card"') == 4
    assert 'id="d-AAA-2026-07-01"' in page and 'href="#d-AAA-2026-07-01"' in page
    assert "Protezioni contro il look-ahead" in page
    assert 'data-chart="equity"' in page and 'class="chart bars"' in page
    assert "Start small near $220" in page and "Riflessione a posteriori" in page
    assert '<option value="BBB">BBB</option>' in page
    assert "<script" in page and "equity-data" in page
    # Every colour token is defined on bare :root before any dark override.
    assert page.index(":root {") < page.index("prefers-color-scheme: dark")
    out = rep.write_report(tmp_path / "report.html", data)
    assert out.exists() and out.stat().st_size > 10_000


@pytest.mark.unit
def test_position_aware_run_renders_one_strategy_line_and_weight_labels(tmp_path):
    class _Graph:
        def propagate(self, ticker, date, asset_type="stock", position_context=""):
            return {}, {"2026-07-01": "Overweight", "2026-07-15": "Underweight"}[date]

    bt.run_grid(["AAA"], ["2026-07-01", "2026-07-15"], tmp_path, {"memory_holding_days": 10},
                graph_factory=lambda *a: _Graph(), initial_position=0.5)
    data = rep.collect(tmp_path, capital=1000, expected_runs=2,
                       prices_loader=lambda t, s, e: _prices(["AAA"]), end="2026-08-10")

    assert data["execution"] == "weights" and data["initial_position"] == 0.5
    assert list(data["results"]) == [0.5]
    assert [t["position_label"] for t in data["trail"]] == ["porta la quota al 75%", "porta la quota al 25%"]
    page = rep.render(data)
    assert "Strategia, partenza al 50%" in page and "partenza investiti" not in page
    assert "peso obiettivo" in page and "Sovrappesa 75%" in page
    assert "a 10 giorni di borsa" in page
    assert '"colors": {"s0": "--s1", "hold": "--s-muted"}' in page
