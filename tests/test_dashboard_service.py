"""The dashboard service: queueing, progress, the archive, outcomes and settings."""

import json
import threading

import pytest

from tradingagents.dashboard import service as svc

PM_TEXT = """**Rating**: Overweight

**Executive Summary**: Add a little; the trend is intact.

**Investment Thesis**: Revenue up 20% and margins hold.

**Price Target**: 150.0

**Time Horizon**: 6-12 months"""


class _FakeGraph:
    """Streams four partial states like the real graph, then returns the final one."""

    def __init__(self, rating="Overweight", fail=False, gate=None):
        self.calls = []
        self.rating = rating
        self.fail = fail
        self.gate = gate

    def propagate(self, ticker, date, asset_type="stock", position_context="", on_chunk=None):
        self.calls.append({"ticker": ticker, "date": date, "asset_type": asset_type,
                           "position_context": position_context})
        if self.gate is not None:
            self.gate.wait(5)
        if self.fail:
            raise RuntimeError("boom")
        states = [
            {"market_report": "# Technicals\n\nRSI 48."},
            {"market_report": "# Technicals\n\nRSI 48.", "news_report": "No news found.",
             "investment_debate_state": {"bull_history": "Bull: up.", "bear_history": "", "judge_decision": ""}},
            {"market_report": "# Technicals\n\nRSI 48.", "news_report": "No news found.",
             "investment_debate_state": {"bull_history": "Bull: up.", "bear_history": "Bear: down.",
                                         "judge_decision": "**Recommendation**: Overweight"},
             "trader_investment_plan": "**Action**: Buy"},
        ]
        final = dict(states[-1], risk_debate_state={
            "aggressive_history": "Go big.", "conservative_history": "Careful.",
            "neutral_history": "Balanced.", "judge_decision": PM_TEXT,
        }, final_trade_decision=PM_TEXT)
        states.append(final)
        for state in states:
            if on_chunk is not None:
                on_chunk(state)
        return final, self.rating


def _snapshot(ticker):
    return {"ticker": ticker, "technicals": {"price": 123.0}, "fundamentals": {"currency": "USD"}}


def _service(tmp_path, graph=None, provider="anthropic", **kw):
    config = {"llm_provider": provider, "quick_think_llm": "q-model", "deep_think_llm": "d-model",
              "data_cache_dir": str(tmp_path / "cache"), "output_language": "Italian"}
    graph = graph or _FakeGraph()
    return graph, svc.Dashboard(
        config, tmp_path / "data", graph_factory=lambda a, c, cb: graph, snapshot_loader=_snapshot, **kw,
    )


@pytest.mark.unit
def test_reports_and_progress_follow_the_graph_stages():
    assert svc.progress({}) == (0, "Analisti al lavoro (0 rapporti pronti)")
    assert svc.progress({"market": "x", "news": "y"})[0] == 0
    assert svc.progress({"market": "x", "bull": "b"}) == (1, "Dibattito toro contro orso")
    assert svc.progress({"research_manager": "r"})[0] == 2
    assert svc.progress({"trader": "t"})[0] == 3
    assert svc.progress({"final": "f"}) == (5, "Decisione presa")
    reports = svc.reports_from_state({
        "sentiment_report": "s", "investment_debate_state": {"judge_decision": "j"},
        "risk_debate_state": {"neutral_history": "n"}, "final_trade_decision": "",
    })
    assert reports == {"sentiment": "s", "research_manager": "j", "risk_neutral": "n"}


@pytest.mark.unit
def test_position_text_describes_the_investor_and_the_rating_meaning():
    none = svc.position_text("nvda")
    assert "no position in NVDA" in none and "Hold = do not buy now" in none
    held = svc.position_text("NVDA", shares=12, avg_price=100.0, last_price=123.0, note="orizzonte 5 anni")
    assert "holds 12 units of NVDA bought at an average of 100.00 USD (+23.0% versus the last close of 123.00 USD)" in held
    assert "Hold = keep the position unchanged" in held and held.endswith("Investor note: orizzonte 5 anni")
    assert "Hold is a real choice" in held


@pytest.mark.unit
def test_start_analysis_runs_the_graph_and_archives_the_record(tmp_path):
    graph, dash = _service(tmp_path)
    record = dash.start_analysis("aaa", shares=10, avg_price=100.0, note="be careful")
    assert record.status == "queued" and record.ticker == "AAA" and record.price == 123.0
    done = dash.wait(record.id, timeout=10)

    assert done.status == "done" and done.rating == "Overweight" and done.step == 5
    assert set(done.reports) >= {"market", "news", "bull", "bear", "research_manager", "trader",
                                 "risk_aggressive", "risk_conservative", "risk_neutral", "final"}
    assert done.fields["Rating"] == "Overweight" and done.fields["Price Target"] == "150.0"
    assert done.finished_at and done.seconds >= 0 and done.tokens_in == 0
    call = graph.calls[0]
    assert call["ticker"] == "AAA" and call["asset_type"] == "stock" and call["date"] == record.date
    assert "holds 10 units of AAA" in call["position_context"] and "+23.0% versus" in call["position_context"]
    assert "Investor note: be careful" in call["position_context"]
    assert dash.store.path(done).exists()
    assert dash.get(record.id).status == "done"
    rows = dash.history("AAA")
    assert rows[0]["id"] == record.id and rows[0]["rating"] == "Overweight" and rows[0]["outcome"] is None
    assert rows[0]["executive_summary"].startswith("Add a little")
    assert dash.recent()[0]["ticker"] == "AAA"


@pytest.mark.unit
def test_crypto_tickers_get_the_crypto_pipeline_and_no_position_text_without_holdings(tmp_path):
    graph, dash = _service(tmp_path)
    record = dash.start_analysis("btc-usd")
    done = dash.wait(record.id, timeout=10)
    assert done.asset_type == "crypto" and graph.calls[0]["asset_type"] == "crypto"
    assert "no position in BTC-USD" in graph.calls[0]["position_context"]
    assert dash.store.load(record.id).ticker == "BTC-USD"


@pytest.mark.unit
def test_rejects_bad_tickers_profiles_and_duplicate_runs(tmp_path):
    gate = threading.Event()
    graph, dash = _service(tmp_path, graph=_FakeGraph(gate=gate))
    with pytest.raises(ValueError):
        dash.start_analysis("bad ticker!")
    with pytest.raises(ValueError):
        dash.start_analysis("AAA", profile="nope")
    first = dash.start_analysis("AAA")
    with pytest.raises(RuntimeError):
        dash.start_analysis("aaa")
    second = dash.start_analysis("BBB")  # another ticker queues fine
    gate.set()
    assert dash.wait(first.id, timeout=10).status == "done"
    assert dash.wait(second.id, timeout=10).status == "done"
    assert [c["ticker"] for c in graph.calls] == ["AAA", "BBB"]


@pytest.mark.unit
def test_unknown_tickers_fail_before_spending(tmp_path):
    def loader(ticker):
        raise KeyError("no rows")

    graph, dash = _service(tmp_path)
    dash.snapshot_loader = loader
    with pytest.raises(ValueError, match="Nessun dato di mercato"):
        dash.start_analysis("ZZZZ")
    assert graph.calls == []


@pytest.mark.unit
def test_graph_errors_are_recorded_not_raised(tmp_path):
    graph, dash = _service(tmp_path, graph=_FakeGraph(fail=True))
    record = dash.start_analysis("AAA")
    done = dash.wait(record.id, timeout=10)
    assert done.status == "error" and done.error == "RuntimeError: boom" and done.stage == "Errore"
    assert done.finished_at and dash.history("AAA")[0]["error"] == "RuntimeError: boom"


@pytest.mark.unit
def test_profiles_apply_only_to_anthropic(tmp_path):
    _graph, dash = _service(tmp_path)
    assert dash._config_for("rapida")["deep_think_llm"] == "claude-haiku-5-5"
    assert dash._config_for("completa")["deep_think_llm"] == "claude-opus-5-5"
    settings = dash.settings()
    assert settings["default_profile"] == "completa" and settings["language"] == "Italian"
    assert settings["profiles"][0]["cost_usd"] == 0.20 and "claude-opus-5-5" in settings["profiles"][0]["models"]
    assert settings["memory_days"] == 10

    _graph, other = _service(tmp_path / "o", provider="openai")
    assert other._config_for("rapida")["deep_think_llm"] == "d-model"
    assert other.settings()["profiles"][0]["cost_usd"] is None


@pytest.mark.unit
def test_history_merges_resolved_memory_outcomes(tmp_path):
    _graph, dash = _service(tmp_path)
    record = dash.wait(dash.start_analysis("AAA").id, timeout=10)
    (dash.data_dir / "memory.md").write_text(
        f"[{record.date} | AAA | Overweight | +2.1% | +1.0% | 10d]\n\nDECISION:\n{PM_TEXT}\n\n"
        "REFLECTION:\nThe trend carried it.\n\n<!-- ENTRY_END -->\n\n"
        f"[{record.date} | BBB | Hold | pending]\n\nDECISION:\n**Rating**: Hold\n\n<!-- ENTRY_END -->\n",
        encoding="utf-8",
    )
    row = dash.history("AAA")[0]
    assert row["outcome"] == {"raw": "+2.1%", "alpha": "+1.0%", "holding": "10d",
                              "reflection": "The trend carried it."}


@pytest.mark.unit
def test_snapshots_are_cached_per_ticker(tmp_path):
    calls = []

    def loader(ticker):
        calls.append(ticker)
        return _snapshot(ticker)

    _graph, dash = _service(tmp_path)
    dash.snapshot_loader = loader
    dash.snapshot("aaa")
    dash.snapshot("AAA")
    assert calls == ["AAA"]
    dash.snapshot("AAA", max_age=0)
    assert calls == ["AAA", "AAA"]


@pytest.mark.unit
def test_store_roundtrip_ignores_unknown_keys_and_lists_newest_first(tmp_path):
    store = svc.AnalysisStore(tmp_path)
    older = svc.AnalysisRecord(id="20260101-090000-AAA", ticker="AAA", asset_type="stock", date="2026-01-01", profile="rapida")
    newer = svc.AnalysisRecord(id="20260301-090000-AAA", ticker="AAA", asset_type="stock", date="2026-03-01", profile="rapida")
    store.save(older)
    store.save(newer)
    assert [r.id for r in store.list("AAA")] == [newer.id, older.id]
    assert store.load("20260101-090000-AAA").date == "2026-01-01"
    assert store.load("nope") is None and store.load("20260101-090000-ZZZ") is None
    assert svc.AnalysisRecord.from_dict({**older.to_dict(), "future_field": 1}).id == older.id


@pytest.mark.unit
def test_store_uses_prefixed_folders_and_still_reads_legacy_ones(tmp_path):
    store = svc.AnalysisStore(tmp_path)
    con = svc.AnalysisRecord(id="20260301-090000-CON.DE", ticker="CON.DE", asset_type="stock",
                             date="2026-03-01", profile="rapida")
    assert store.save(con) == tmp_path / "t_CON.DE" / "20260301-090000-CON.DE.json"
    legacy = svc.AnalysisRecord(id="20260101-090000-AAA", ticker="AAA", asset_type="stock",
                                date="2026-01-01", profile="rapida")
    (tmp_path / "AAA").mkdir()
    (tmp_path / "AAA" / f"{legacy.id}.json").write_text(json.dumps(legacy.to_dict()),
                                                        encoding="utf-8")
    newer = svc.AnalysisRecord(id="20260201-090000-AAA", ticker="AAA", asset_type="stock",
                               date="2026-02-01", profile="rapida")
    store.save(newer)
    assert store.load(legacy.id).date == "2026-01-01"
    assert store.load(con.id).ticker == "CON.DE"
    assert [r.id for r in store.list("AAA")] == [newer.id, legacy.id]
    assert [r.id for r in store.list_all()] == [con.id, newer.id, legacy.id]
    # Ids that could leave the archive folder are never opened.
    for bad in ("20260101-090000-..", "20260101-090000-../x", "20260101-090000-a/b",
                "20260101-090000-a\\b", "../../20260101-090000-AAA"):
        assert store.load(bad) is None
        assert not svc.AnalysisStore.valid_id(bad)


@pytest.mark.unit
def test_analysis_ids_keep_the_plain_ticker_and_folders_the_prefix(tmp_path):
    _graph, dash = _service(tmp_path)
    record = dash.wait(dash.start_analysis("con.de").id, timeout=10)
    assert record.id.endswith("-CON.DE")
    assert (dash.data_dir / "analyses" / "t_CON.DE" / f"{record.id}.json").is_file()
    assert dash.get(record.id).status == "done"


@pytest.mark.unit
def test_settings_name_the_key_variable(tmp_path, monkeypatch):
    _graph, dash = _service(tmp_path)
    assert dash.settings()["api_key_env"] == "ANTHROPIC_API_KEY"
    assert dash.settings()["api_key_present"] is True
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert dash.settings()["api_key_present"] is False
    assert svc.api_key_env("ollama") is None and svc.api_key_present("ollama", {}) is True
    assert svc.api_key_env("somethingnew") == "SOMETHINGNEW_API_KEY"
    assert svc.api_key_present("", {}) is False


@pytest.mark.unit
def test_two_quick_starts_of_the_same_ticker_never_spend_twice(tmp_path):
    """A double click sends two requests: the second must not pass while the first
    is still reading the snapshot (it used to, and both analyses were paid)."""
    entered, release = threading.Event(), threading.Event()

    def slow_snapshot(ticker):
        entered.set()
        release.wait(5)
        return _snapshot(ticker)

    graph = _FakeGraph()
    config = {"llm_provider": "anthropic", "quick_think_llm": "q", "deep_think_llm": "d"}
    dash = svc.Dashboard(config, tmp_path / "data", graph_factory=lambda a, c, cb: graph,
                         snapshot_loader=slow_snapshot)
    first: dict = {}
    worker = threading.Thread(target=lambda: first.setdefault("r", dash.start_analysis("AAA")))
    worker.start()
    try:
        assert entered.wait(5)
        with pytest.raises(RuntimeError):
            dash.start_analysis("aaa")
    finally:
        release.set()
        worker.join(5)
    dash.wait(first["r"].id, timeout=10)
    assert len(graph.calls) == 1
    # A failed start frees the ticker again.
    def broken(ticker):
        raise OSError("disco pieno")

    dash2 = svc.Dashboard(config, tmp_path / "two", graph_factory=lambda a, c, cb: graph,
                          snapshot_loader=broken)
    with pytest.raises(ValueError):
        dash2.start_analysis("BBB")
    dash2.snapshot_loader = _snapshot
    assert dash2.wait(dash2.start_analysis("BBB").id, timeout=10).status == "done"
    assert len(graph.calls) == 2


@pytest.mark.unit
def test_a_failed_analysis_never_stores_the_api_key(tmp_path, monkeypatch):
    secret = "sk-ant-api03-THIS-IS-A-TEST-SECRET"
    monkeypatch.setenv("ANTHROPIC_API_KEY", secret)

    class Leaky(_FakeGraph):
        def propagate(self, *args, **kwargs):
            raise RuntimeError(f"401 invalid key {secret} for request")

    _graph, dash = _service(tmp_path, graph=Leaky())
    record = dash.wait(dash.start_analysis("AAA").id, timeout=10)
    assert record.status == "error" and record.error.startswith("RuntimeError: 401 invalid key")
    assert secret not in record.error
    assert secret not in dash.store.path(record).read_text(encoding="utf-8")


@pytest.mark.unit
def test_the_dashboard_starts_without_importing_the_agents():
    """Creating the workspace, the routes and /api/meta must not pull in the
    agents, langgraph or any LLM client: that happens on the first analysis."""
    import subprocess
    import sys
    import tempfile

    code = (
        "import sys, tempfile\n"
        "from tradingagents.dashboard.app import Workspace, build_router\n"
        "d = tempfile.mkdtemp()\n"
        "ws = Workspace.create(market_dir=d + '/m', advisor_dir=d + '/a', "
        "dashboard_dir=d + '/d', broker_dir=d + '/b', env={})\n"
        "router = build_router(ws); ws.features(); ws.agents_status()\n"
        "bad = sorted(m for m in sys.modules if m == 'langgraph' or m.startswith(("
        "'tradingagents.agents', 'tradingagents.graph', 'langchain_anthropic', "
        "'langchain_openai', 'anthropic', 'openai')))\n"
        "print('BAD', bad[:5])\n"
    )
    with tempfile.TemporaryDirectory() as cwd:     # no .env in the working folder
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                             timeout=120, cwd=cwd)
    assert out.returncode == 0, out.stderr[-2000:]
    assert "BAD []" in out.stdout, out.stdout


@pytest.mark.unit
def test_a_finished_analysis_is_never_seen_without_its_cost_and_end_time(tmp_path):
    """The page polls while the worker closes the record: "done" must arrive together
    with finished_at, the tokens and the cost, never before them."""
    for fail in (False, True):
        graph, dash = _service(tmp_path / str(fail), graph=_FakeGraph(fail=fail))
        closing, go = threading.Event(), threading.Event()
        real = dash._usage

        class SlowUsage:
            def __init__(self, real, closing, go):
                self.real, self.closing, self.go, self.calls = real, closing, go, 0

            def snapshot(self):
                self.calls += 1
                if self.calls == 2:               # the measurement after the run
                    self.closing.set()
                    self.go.wait(5)
                return self.real.snapshot()

        dash._usage = SlowUsage(real, closing, go)
        record = dash.start_analysis("AAA")
        try:
            assert closing.wait(5)
            seen = dash.get(record.id)
            assert seen.status in ("queued", "running") or seen.finished_at, seen.status
        finally:
            go.set()
        done = dash.wait(record.id, timeout=10)
        assert done.finished_at and done.status == ("error" if fail else "done")
