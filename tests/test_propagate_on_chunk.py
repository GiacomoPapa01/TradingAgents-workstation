"""``propagate(on_chunk=...)`` streams the graph and reports every state to the caller."""

import functools
from unittest.mock import MagicMock

import pytest

from tradingagents.agents.utils.memory import TradingMemoryLog
from tradingagents.graph.trading_graph import TradingAgentsGraph


def _state(**overrides):
    base = {
        "messages": ["m"],
        "company_of_interest": "NVDA",
        "trade_date": "2026-01-10",
        "market_report": "", "sentiment_report": "", "news_report": "", "fundamentals_report": "",
        "investment_debate_state": {
            "bull_history": "", "bear_history": "", "history": "", "current_response": "",
            "judge_decision": "",
        },
        "investment_plan": "",
        "trader_investment_plan": "",
        "risk_debate_state": {
            "aggressive_history": "", "conservative_history": "", "neutral_history": "",
            "history": "", "judge_decision": "",
        },
        "final_trade_decision": "**Rating**: Buy",
    }
    base.update(overrides)
    return base


def _graph(tmp_path):
    graph = MagicMock()
    graph.memory_log = TradingMemoryLog({"memory_log_path": str(tmp_path / "mem.md")})
    graph.log_states_dict = {}
    graph.debug = False
    graph.config = {"results_dir": str(tmp_path)}
    graph._checkpointer_ctx = None
    graph.propagator.get_graph_args.return_value = {}
    graph.process_signal.return_value = "Buy"
    graph._run_graph = functools.partial(TradingAgentsGraph._run_graph, graph)
    return graph


@pytest.mark.unit
def test_on_chunk_streams_every_state_and_merges_them(tmp_path):
    graph = _graph(tmp_path)
    first = _state(market_report="# Technicals", final_trade_decision="")
    last = _state(market_report="# Technicals", news_report="No news found.")
    graph.propagator.create_initial_state.return_value = first
    graph.graph.stream.return_value = iter([first, last])
    seen = []

    final_state, rating = TradingAgentsGraph.propagate(
        graph, "NVDA", "2026-01-10", on_chunk=seen.append,
    )

    assert seen == [first, last]
    assert rating == "Buy"
    assert final_state["news_report"] == "No news found."
    assert final_state["final_trade_decision"] == "**Rating**: Buy"
    graph.graph.invoke.assert_not_called()
    entries = graph.memory_log.load_entries()
    assert len(entries) == 1 and entries[0]["rating"] == "Buy"


@pytest.mark.unit
def test_without_on_chunk_the_graph_is_invoked_as_before(tmp_path):
    graph = _graph(tmp_path)
    state = _state()
    graph.propagator.create_initial_state.return_value = state
    graph.graph.invoke.return_value = state

    _final_state, rating = TradingAgentsGraph.propagate(graph, "NVDA", "2026-01-10")

    assert rating == "Buy"
    graph.graph.invoke.assert_called_once()
    graph.graph.stream.assert_not_called()
