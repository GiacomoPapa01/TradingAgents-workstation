"""Built-in universes, watchlists and ticker resolution."""

import csv
import json
import re

import pytest

from tradingagents.market import universe as uni
from tradingagents.market.symbols import normalise_ticker

REQUIRED = ["etf_core", "ftse_mib", "dax", "cac40", "eurostoxx50", "dow30", "nasdaq100", "sp500", "crypto"]


@pytest.fixture
def lists(tmp_path):
    return uni.Watchlists(tmp_path / "market")


@pytest.mark.unit
def test_shipped_universes_are_complete():
    index = {u["key"]: u for u in uni.builtin_universes()}
    assert set(REQUIRED) <= set(index)
    for entry in index.values():
        assert entry["label"] and entry["description"] and entry["as_of"] and entry["source"]


@pytest.mark.unit
@pytest.mark.parametrize("key", REQUIRED)
def test_each_universe_is_clean_and_matches_its_count(key):
    rows = uni.load_universe(key)
    declared = next(u["count"] for u in uni.builtin_universes() if u["key"] == key)
    tickers = [r["ticker"] for r in rows]
    assert rows and len(rows) == declared
    assert len(set(tickers)) == len(tickers)
    assert tickers == sorted(tickers)
    assert all(normalise_ticker(t) == t for t in tickers)
    assert all(r["name"] for r in rows)


@pytest.mark.unit
def test_known_members_and_symbol_conventions():
    sp = {r["ticker"]: r for r in uni.load_universe("sp500")}
    assert "BRK-B" in sp and "BRK.B" not in sp
    assert sp["AAPL"]["sector"]
    assert "ENI.MI" in {r["ticker"] for r in uni.load_universe("ftse_mib")}
    assert "SAP.DE" in {r["ticker"] for r in uni.load_universe("dax")}
    assert "BTC-USD" in {r["ticker"] for r in uni.load_universe("crypto")}


@pytest.mark.unit
def test_index_and_files_are_consistent():
    raw = json.loads((uni.UNIVERSE_DIR / "index.json").read_text(encoding="utf-8"))
    keys = [e["key"] for e in raw]
    assert len(keys) == len(set(keys))
    assert all(re.fullmatch(r"[a-z0-9_]+", k) for k in keys)
    listed = {e["file"] for e in raw}
    assert listed == {p.name for p in uni.UNIVERSE_DIR.glob("*.csv")}
    for entry in raw:
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", entry["as_of"])
        with open(uni.UNIVERSE_DIR / entry["file"], encoding="utf-8", newline="") as fh:
            rows = list(csv.reader(fh))
        assert rows[0] == ["ticker", "name", "sector"], entry["file"]
        assert all(len(r) == 3 for r in rows[1:]), entry["file"]
        assert all(cell == cell.strip() for r in rows for cell in r), entry["file"]
        names = [r[1] for r in rows[1:]]
        assert len(names) == len(set(names)) or entry["key"] == "nasdaq100", entry["file"]
        sectors = {r[2] for r in rows[1:] if r[2]}
        assert len({s.casefold() for s in sectors}) == len(sectors), entry["file"]


@pytest.mark.unit
def test_exchange_suffixes_match_the_index():
    def suffixes(key):
        return {t.rsplit(".", 1)[1] if "." in t else "" for t in
                (r["ticker"] for r in uni.load_universe(key))}

    assert suffixes("ftse_mib") == {"MI"}
    assert suffixes("dax") == {"DE"}
    assert suffixes("cac40") <= {"PA", "AS"}
    for key in ("dow30", "nasdaq100", "sp500"):
        assert suffixes(key) == {""}, key
    assert all(r["ticker"].endswith("-USD") for r in uni.load_universe("crypto"))
    dow = {r["ticker"] for r in uni.load_universe("dow30")}
    assert dow <= {r["ticker"] for r in uni.load_universe("sp500")}


@pytest.mark.unit
def test_load_universe_accepts_at_prefix_and_rejects_unknown():
    assert uni.load_universe("@DAX") == uni.load_universe("dax")
    with pytest.raises(ValueError, match="Universo sconosciuto"):
        uni.load_universe("mercato_marziano")


@pytest.mark.unit
def test_watchlist_round_trip_dedupes_and_keeps_order(lists):
    assert lists.save("Crescita", ["nvda", "MSFT", "NVDA", " eni.mi "]) == ["NVDA", "MSFT", "ENI.MI"]
    assert lists.get("Crescita") == ["NVDA", "MSFT", "ENI.MI"]
    assert lists.names() == ["Crescita"]
    assert lists.save("Crescita", ["AAPL"]) == ["AAPL"]
    assert lists.names() == ["Crescita"]


@pytest.mark.unit
def test_watchlist_add_remove_delete(lists):
    assert lists.add("mia lista", "nvda") == ["NVDA"]
    assert lists.add("mia lista", "MSFT") == ["NVDA", "MSFT"]
    assert lists.add("mia lista", "nvda") == ["NVDA", "MSFT"]
    assert lists.remove("mia lista", "NVDA") == ["MSFT"]
    assert lists.remove("mia lista", "ZZZ") == ["MSFT"]
    lists.delete("mia lista")
    assert lists.names() == []
    lists.delete("mia lista")
    with pytest.raises(ValueError, match="inesistente"):
        lists.get("mia lista")
    with pytest.raises(ValueError, match="inesistente"):
        lists.remove("mia lista", "NVDA")


@pytest.mark.unit
def test_watchlists_persist_across_instances_and_write_json(tmp_path):
    root = tmp_path / "market"
    uni.Watchlists(root).save("A", ["SPY", "QQQ"])
    assert uni.Watchlists(root).get("A") == ["SPY", "QQQ"]
    stored = json.loads((root / "watchlists.json").read_text(encoding="utf-8"))
    assert stored == {"A": ["SPY", "QQQ"]}
    assert [p.name for p in root.iterdir()] == ["watchlists.json"]


@pytest.mark.unit
def test_watchlist_default_root_follows_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADINGAGENTS_MARKET_DIR", str(tmp_path / "m"))
    uni.Watchlists().save("X", ["SPY"])
    assert (tmp_path / "m" / "watchlists.json").is_file()


@pytest.mark.unit
def test_watchlist_names_are_case_insensitive(lists):
    lists.save("Mia Lista", ["SPY"])
    assert lists.get("mia lista") == ["SPY"]
    assert lists.add("MIA LISTA", "QQQ") == ["SPY", "QQQ"]
    assert lists.names() == ["Mia Lista"]


@pytest.mark.unit
def test_invalid_tickers_are_rejected_with_italian_message(lists):
    with pytest.raises(ValueError, match="Ticker non valido"):
        lists.save("x", ["SPY", "ro$ba!"])
    with pytest.raises(ValueError, match="ro\\$ba"):
        lists.add("x", "ro$ba!")
    with pytest.raises(ValueError, match="Ticker mancante"):
        lists.add("x", "  ")
    with pytest.raises(ValueError, match="Nome della lista"):
        lists.save("  ", ["SPY"])
    assert lists.names() == []


@pytest.mark.unit
def test_corrupt_watchlist_file_reads_as_empty(tmp_path):
    root = tmp_path / "market"
    root.mkdir()
    (root / "watchlists.json").write_text("{not json", encoding="utf-8")
    store = uni.Watchlists(root)
    assert store.names() == []
    assert store.add("A", "SPY") == ["SPY"]


@pytest.mark.unit
def test_resolve_comma_string_and_list(lists):
    assert uni.resolve("NVDA, msft ,nvda", lists) == ["NVDA", "MSFT"]
    assert uni.resolve(["NVDA", "msft", "eni.mi"], lists) == ["NVDA", "MSFT", "ENI.MI"]
    assert uni.resolve(["NVDA, MSFT", "AAPL"], lists) == ["NVDA", "MSFT", "AAPL"]
    assert uni.resolve("", lists) == []
    assert uni.resolve("btcusd", lists) == ["BTC-USD"]


@pytest.mark.unit
def test_resolve_universe_and_watchlist(lists):
    lists.save("mia lista", ["spy", "QQQ"])
    assert uni.resolve("@ftse_mib", lists) == [r["ticker"] for r in uni.load_universe("ftse_mib")]
    assert uni.resolve("#mia lista", lists) == ["SPY", "QQQ"]
    assert uni.resolve("#Mia Lista, NVDA", lists) == ["SPY", "QQQ", "NVDA"]


@pytest.mark.unit
def test_resolve_text_file_with_comments_and_blank_lines(lists, tmp_path):
    f = tmp_path / "portfolio.txt"
    f.write_text("# il mio portafoglio\nnvda\n\n  msft   # tech\nENI.MI\n\n# fine\n", encoding="utf-8")
    assert uni.resolve(str(f), lists) == ["NVDA", "MSFT", "ENI.MI"]


@pytest.mark.unit
def test_resolve_mixed_sources_dedupes_in_order(lists, tmp_path):
    lists.save("w", ["SPY", "NVDA"])
    f = tmp_path / "t.txt"
    f.write_text("aapl\nspy\n", encoding="utf-8")
    out = uni.resolve(["tsla, #w", "@crypto", str(f)], lists)
    crypto = [r["ticker"] for r in uni.load_universe("crypto")]
    assert out == ["TSLA", "SPY", "NVDA", *crypto, "AAPL"]


@pytest.mark.unit
def test_resolve_errors_are_italian(lists, tmp_path):
    with pytest.raises(ValueError, match="Universo sconosciuto"):
        uni.resolve("@nope", lists)
    with pytest.raises(ValueError, match="Watchlist inesistente"):
        uni.resolve("#nope", lists)
    with pytest.raises(ValueError, match="Ticker non valido.*ro\\$ba"):
        uni.resolve("NVDA, ro$ba!", lists)
    with pytest.raises(ValueError, match="File non trovato"):
        uni.resolve(str(tmp_path / "manca.txt"), lists)
    bad = tmp_path / "bad.txt"
    bad.write_text("NVDA\nnon un ticker\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Ticker non valido"):
        uni.resolve(str(bad), lists)


@pytest.mark.unit
def test_watchlist_name_made_only_of_hashes_is_rejected(lists):
    for name in ("#", "##", " # ", "\t"):
        with pytest.raises(ValueError, match="Nome della lista"):
            lists.save(name, ["SPY"])
        with pytest.raises(ValueError, match="Nome della lista"):
            lists.add(name, "SPY")
    assert lists.names() == []
    with pytest.raises(ValueError, match="Nome della lista"):
        uni.resolve("#", lists)


@pytest.mark.unit
def test_watchlist_names_with_hash_and_spacing_are_the_same_list(lists):
    lists.save("  #Mia   Lista ", ["spy"])
    lists.add("mia lista", "qqq")
    lists.add("#MIA LISTA", "SPY")
    assert lists.names() == ["Mia Lista"]
    assert lists.get("# mia  lista") == ["SPY", "QQQ"]
    assert uni.resolve("#mia lista, #MIA LISTA", lists) == ["SPY", "QQQ"]


@pytest.mark.unit
def test_hand_edited_watchlist_file_is_normalised_on_read(tmp_path):
    root = tmp_path / "market"
    root.mkdir()
    payload = {"A": ["spy", "SPY", "ro$ba!", 7, None, "btcusd"], "B": "not a list"}
    (root / "watchlists.json").write_text(json.dumps(payload), encoding="utf-8")
    store = uni.Watchlists(root)
    assert store.names() == ["A"]
    assert store.get("a") == ["SPY", "BTC-USD"]


@pytest.mark.unit
def test_resolve_csv_reads_only_the_ticker_column(lists, tmp_path):
    table = tmp_path / "titoli.csv"
    table.write_text("ticker,name,sector\nENI.MI,Eni,Energy\nnvda,Nvidia,Technology\n",
                     encoding="utf-8")
    assert uni.resolve(str(table), lists) == ["ENI.MI", "NVDA"]
    semicolons = tmp_path / "export.csv"
    semicolons.write_text("Nome;Symbol;Quantita\nApple;AAPL;3\nMicrosoft;msft;1\n", encoding="utf-8")
    assert uni.resolve(str(semicolons), lists) == ["AAPL", "MSFT"]
    bare = tmp_path / "bare.csv"
    bare.write_text("SPY,10\n\nQQQ,5\n", encoding="utf-8")
    assert uni.resolve(str(bare), lists) == ["SPY", "QQQ"]
    shipped = uni.UNIVERSE_DIR / "dax.csv"
    assert uni.resolve(str(shipped), lists) == [r["ticker"] for r in uni.load_universe("dax")]


@pytest.mark.unit
def test_resolve_empty_and_missing_items(lists):
    assert uni.resolve(None, lists) == []
    assert uni.resolve([], lists) == []
    assert uni.resolve(" , ,, ", lists) == []
    assert uni.resolve(["NVDA", None, float("nan"), "", "msft"], lists) == ["NVDA", "MSFT"]
    with pytest.raises(ValueError, match="Ticker non valido"):
        uni.resolve(["NVDA", 42], lists)


@pytest.mark.unit
def test_resolve_mixed_case_universe_keys_and_repeats(lists):
    dax = [r["ticker"] for r in uni.load_universe("dax")]
    assert uni.resolve("@DAX, @dax, sap.de", lists) == dax
    assert uni.resolve(" @Dax ", lists) == dax


@pytest.mark.unit
def test_resolve_without_watchlists_uses_default_root(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADINGAGENTS_MARKET_DIR", str(tmp_path / "m"))
    uni.Watchlists().save("w", ["SPY"])
    assert uni.resolve("#w") == ["SPY"]
