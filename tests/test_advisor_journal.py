"""Decision journal: append, list, remove, tolerate damage, evaluate against a known path."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pandas as pd
import pytest

from tests.test_advisor_holdings import SyntheticFetcher
from tradingagents.advisor.journal import ACTIONS, Journal, JournalEntry
from tradingagents.market.store import MarketStore


def entry(ticker: str = "ACME", action: str = "compra", created: str = "2026-01-05T10:00:00+00:00",
          **kw) -> JournalEntry:
    base = {"id": "", "created_at": created, "ticker": ticker, "action": action, "amount": 100.0,
            "price": None, "currency": "USD", "thesis": "Margini in crescita.",
            "risks": "Concorrenza.", "review_on": None}
    base.update(kw)
    return JournalEntry(**base)


@pytest.mark.unit
def test_add_list_remove(tmp_path):
    j = Journal(tmp_path)
    assert j.entries() == []
    a = j.add(entry(created="2026-01-05T10:00:00+00:00"))
    b = j.add(entry(ticker="spy", action="non comprare", created="2026-03-01T10:00:00+00:00",
                    tags="prova, etf"))
    assert len(a.id) == 8 and a.id != b.id
    assert b.ticker == "SPY" and b.tags == ["prova", "etf"]
    assert [e.id for e in j.entries()] == [b.id, a.id]          # newest first
    assert j.get(a.id).thesis == "Margini in crescita."
    lines = j.path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and json.loads(lines[0])["id"] == a.id
    j.remove(a.id)
    assert [e.id for e in j.entries()] == [b.id]
    with pytest.raises(KeyError, match="Nessuna voce"):
        j.remove("missing")


@pytest.mark.unit
def test_damaged_lines_are_skipped_and_appends_still_work(tmp_path):
    j = Journal(tmp_path)
    j.add(entry())
    with open(j.path, "a", encoding="utf-8") as handle:
        handle.write("{broken\n")
        handle.write(json.dumps({"id": "x", "action": "boh", "ticker": "AAA"}) + "\n")
        handle.write('{"no newline at the end": 1}')
    j.add(entry(ticker="BBB"))
    assert [e.ticker for e in j.entries()] == ["ACME", "BBB"] or \
        sorted(e.ticker for e in j.entries()) == ["ACME", "BBB"]


@pytest.mark.unit
def test_validation_errors_are_italian(tmp_path):
    j = Journal(tmp_path)
    with pytest.raises(ValueError, match="Azione"):
        j.add(entry(action="scommetti"))
    with pytest.raises(ValueError, match="revisione"):
        j.add(entry(review_on="domani"))
    with pytest.raises(ValueError, match="importo"):
        j.add(entry(amount=-5))
    assert "non comprare" in ACTIONS and j.entries() == []


def _journal_market(tmp_path) -> MarketStore:
    f = SyntheticFetcher()
    idx = pd.bdate_range("2025-12-01", "2026-10-30")
    # ACME: 100 until 2026-01-05 included, then a straight line to 150 at the end.
    acme = pd.Series(100.0, index=idx)
    after = idx > pd.Timestamp("2026-01-05")
    acme[after] = 100.0 + 50.0 * (pd.Series(range(1, int(after.sum()) + 1), dtype=float).values
                                  / after.sum())
    f.add("ACME", acme, info={"quoteType": "EQUITY", "currency": "USD", "longName": "Acme"})
    bench = pd.Series(200.0, index=idx)
    bench[after] = 220.0
    f.add("BENCH", bench, info={"quoteType": "ETF", "currency": "USD", "longName": "Bench"})
    return MarketStore(tmp_path / "market", fetcher=f,
                       now=lambda: datetime(2026, 10, 30, 18, tzinfo=UTC))


@pytest.mark.unit
def test_evaluate_against_a_known_price_path(tmp_path):
    store = _journal_market(tmp_path)
    j = Journal(tmp_path / "advisor")
    buy = j.add(entry(review_on="2026-06-01"))
    paid = j.add(entry(price=120.0, created="2026-01-05T09:00:00+00:00", review_on="2027-01-01"))
    skip = j.add(entry(action="non comprare", created="2026-01-05T08:00:00+00:00"))
    lost = j.add(entry(ticker="GHOST", created="2026-02-01T08:00:00+00:00"))
    rows = {r["id"]: r for r in j.evaluate(store, benchmark="bench")}
    json.dumps(list(rows.values()), allow_nan=False)
    r = rows[buy.id]
    assert r["price_then"] == pytest.approx(100.0) and r["price_now"] == pytest.approx(150.0)
    assert r["return_since"] == pytest.approx(0.5)
    assert r["benchmark_return_since"] == pytest.approx(0.1)
    assert r["excess"] == pytest.approx(0.4)
    assert r["days"] == (pd.Timestamp("2026-10-30") - pd.Timestamp("2026-01-05")).days
    assert r["due"] is True and "data di revisione" in r["text"]
    assert "+50,0%" in r["text"] and "meglio del benchmark" in r["text"]
    # Own entry price: 150 / 120 - 1.
    assert rows[paid.id]["price_then"] == 120.0
    assert rows[paid.id]["return_since"] == pytest.approx(0.25)
    assert rows[paid.id]["due"] is False
    assert "rinunciato" in rows[skip.id]["text"]
    assert rows[lost.id]["return_since"] is None and "non disponibili" in rows[lost.id]["text"]
