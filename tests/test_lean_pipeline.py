"""The lean research pipeline: fewer agents, same outputs downstream. No network, no model spend."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from tradingagents.agents.managers.lean_manager import (
    LEAN_RISK_SPEAKER,
    create_lean_research_manager,
)
from tradingagents.agents.managers.portfolio_manager import create_portfolio_manager
from tradingagents.agents.schemas import (
    LeanPlan,
    PortfolioDecision,
    PortfolioRating,
    TraderAction,
)
from tradingagents.dashboard import service as svc
from tradingagents.graph.conditional_logic import ConditionalLogic
from tradingagents.graph.setup import GraphSetup

ANALYSTS = ("market", "social", "news", "fundamentals")
REMOVED_NODES = {"Trader", "Aggressive Analyst", "Conservative Analyst", "Neutral Analyst"}


def _plan(**overrides) -> LeanPlan:
    data = {
        "recommendation": PortfolioRating.OVERWEIGHT, "rationale": "Bull carried it on margins.",
        "strategic_actions": "Add a quarter of the target size.", "action": TraderAction.BUY,
        "entry_price": 101.5, "stop_loss": "N/A", "position_sizing": "5% of portfolio",
        "risk_upside": "Could add more on a breakout.",
        "risk_downside": "Breaks below 95 on weak guidance.",
        "risk_verdict": "Size is proportionate; keep the stop.",
    }
    data.update(overrides)
    return LeanPlan(**data)


def _structured_llm(captured: dict, result):
    """LLM mock whose structured binding records the prompt and returns ``result``."""
    structured = MagicMock()

    def invoke(prompt):
        captured["prompt"] = prompt
        if isinstance(result, Exception):
            raise result
        return result

    structured.invoke.side_effect = invoke
    llm = MagicMock()
    llm.with_structured_output.return_value = structured
    return llm


def _state(**overrides) -> dict:
    state = {
        "company_of_interest": "ACME",
        "position_context": "The investor holds 10 units of ACME.",
        "past_context": "",
        "investment_debate_state": {
            "history": "Bull: margins up.\nBear: guidance weak.", "bull_history": "Bull: margins up.",
            "bear_history": "Bear: guidance weak.", "current_response": "", "judge_decision": "",
            "count": 2,
        },
        "risk_debate_state": {
            "aggressive_history": "", "conservative_history": "", "neutral_history": "",
            "history": "", "latest_speaker": "", "current_aggressive_response": "",
            "current_conservative_response": "", "current_neutral_response": "",
            "judge_decision": "", "count": 0,
        },
        "investment_plan": "", "trader_investment_plan": "",
    }
    state.update(overrides)
    return state


def _graph_nodes(lean: bool) -> tuple[set[str], set[tuple[str, str]]]:
    tool_nodes = {k: (lambda state: {}) for k in ANALYSTS}
    setup = GraphSetup(MagicMock(), MagicMock(), tool_nodes, ConditionalLogic(1, 1))
    workflow = setup.setup_graph(ANALYSTS, lean=lean)
    workflow.compile()  # LangGraph validates every edge and target here
    return set(workflow.nodes), set(workflow.edges)


# --------------------------------------------------------------------------- graph shape


@pytest.mark.unit
def test_lean_graph_drops_trader_and_risk_voices_and_goes_straight_to_the_pm():
    nodes, edges = _graph_nodes(lean=True)
    assert not nodes & REMOVED_NODES
    assert {"Research Manager", "Portfolio Manager", "Bull Researcher", "Bear Researcher"} <= nodes
    assert ("Research Manager", "Portfolio Manager") in edges


@pytest.mark.unit
def test_full_graph_is_unchanged():
    nodes, edges = _graph_nodes(lean=False)
    assert nodes >= REMOVED_NODES
    assert ("Research Manager", "Trader") in edges and ("Trader", "Aggressive Analyst") in edges
    assert ("Research Manager", "Portfolio Manager") not in edges


# --------------------------------------------------------------------------- lean manager


@pytest.mark.unit
def test_lean_manager_fills_plan_proposal_and_risk_review_in_one_call():
    captured: dict = {}
    llm = _structured_llm(captured, _plan())
    out = create_lean_research_manager(llm)(_state())

    assert llm.with_structured_output.return_value.invoke.call_count == 1
    assert "Bear: guidance weak." in captured["prompt"]
    assert "holds 10 units of ACME" in captured["prompt"]
    assert out["investment_plan"].startswith("**Recommendation**: Overweight")
    assert out["investment_debate_state"]["judge_decision"] == out["investment_plan"]
    assert out["investment_debate_state"]["count"] == 2
    trade = out["trader_investment_plan"]
    assert "**Entry Price**: 101.5" in trade and "Stop Loss" not in trade  # "N/A" coerced to None
    assert trade.endswith("FINAL TRANSACTION PROPOSAL: **BUY**")
    risk = out["risk_debate_state"]
    assert risk["latest_speaker"] == LEAN_RISK_SPEAKER and risk["count"] == 1
    assert "Breaks below 95" in risk["history"] and "Size is proportionate" in risk["history"]
    assert risk["aggressive_history"] == ""  # the PM's state update still finds every key


@pytest.mark.unit
def test_lean_manager_falls_back_to_free_text_as_the_whole_plan():
    llm = _structured_llm({}, ValueError("no tool call"))
    llm.invoke.return_value = MagicMock(content="Hold: the evidence is balanced.")
    out = create_lean_research_manager(llm)(_state())
    assert out["investment_plan"] == "Hold: the evidence is balanced."
    assert out["trader_investment_plan"] == "" and out["risk_debate_state"]["history"] == ""


# --------------------------------------------------------------------------- portfolio manager


def _pm_prompt(lean: bool, state: dict) -> str:
    captured: dict = {}
    decision = PortfolioDecision(rating=PortfolioRating.HOLD, executive_summary="Hold.",
                                 investment_thesis="Balanced.")
    create_portfolio_manager(_structured_llm(captured, decision), lean=lean)(state)
    return captured["prompt"]


@pytest.mark.unit
def test_lean_pm_reads_the_risk_review_not_a_debate():
    state = _state(investment_plan="**Recommendation**: Hold", trader_investment_plan="**Action**: Hold")
    state["risk_debate_state"]["history"] = "**Downside (conservative view)**: earnings miss."
    prompt = _pm_prompt(True, state)
    assert "Risk Review (by the Research Manager)" in prompt and "earnings miss" in prompt
    assert "Transaction proposal: **" in prompt and "Risk Analysts Debate History" not in prompt


@pytest.mark.unit
def test_lean_pm_omits_empty_sections_after_a_free_text_plan():
    prompt = _pm_prompt(True, _state(investment_plan="Hold: balanced."))
    assert "Hold: balanced." in prompt
    assert "Transaction proposal" not in prompt and "Risk Review" not in prompt


@pytest.mark.unit
def test_full_pm_prompt_keeps_the_risk_debate():
    state = _state(investment_plan="plan", trader_investment_plan="trade")
    state["risk_debate_state"]["history"] = "Aggressive: go."
    prompt = _pm_prompt(False, state)
    assert "Risk Analysts Debate History:**\nAggressive: go." in prompt
    assert "Trader's transaction proposal: **trade**" in prompt
    assert "Be decisive and ground every conclusion" in prompt


# --------------------------------------------------------------------------- funds skip fundamentals


@pytest.mark.unit
@pytest.mark.parametrize("asset_type,expected", [
    ("stock", ["market", "social", "news", "fundamentals"]),
    ("crypto", ["market", "social", "news"]),
    ("fund", ["market", "social", "news"]),
])
def test_graph_factory_skips_fundamentals_for_coins_and_funds(monkeypatch, asset_type, expected):
    from tradingagents import backtest
    from tradingagents.graph import trading_graph

    seen = {}
    monkeypatch.setattr(trading_graph, "TradingAgentsGraph",
                        lambda **kw: seen.update(kw) or "graph")
    assert backtest.default_graph_factory(asset_type, {"x": 1}, []) == "graph"
    assert seen["selected_analysts"] == expected


@pytest.mark.unit
@pytest.mark.parametrize("asset_type,kind,lean,expected", [
    ("stock", "etf", True, "fund"),
    ("stock", "index", True, "fund"),
    ("stock", "etf", False, "stock"),  # the full profiles stay as backtested
    ("stock", "stock", True, "stock"),
    ("stock", "", True, "stock"),  # records saved before the kind was stored
    ("crypto", "crypto", True, "crypto"),
])
def test_graph_asset_type(asset_type, kind, lean, expected):
    assert svc.graph_asset_type(asset_type, kind, lean) == expected


# --------------------------------------------------------------------------- dashboard profile


@pytest.mark.unit
@pytest.mark.parametrize("provider", ["anthropic", "google"])
def test_lean_flag_follows_the_profile_with_every_provider(provider):
    config = {"llm_provider": provider, "quick_think_llm": "q", "deep_think_llm": "d"}
    assert svc.config_for_profile(config, svc.PROFILES, "snella")["lean_pipeline"] is True
    assert svc.config_for_profile(config, svc.PROFILES, "completa")["lean_pipeline"] is False
    assert svc.config_for_profile(config, svc.PROFILES, "rapida")["lean_pipeline"] is False


@pytest.mark.unit
def test_settings_describe_the_lean_profile(tmp_path):
    settings = svc.settings_for({"llm_provider": "anthropic"}, tmp_path)
    rows = {r["key"]: r for r in settings["profiles"]}
    assert settings["default_profile"] == "completa"
    assert rows["snella"]["lean"] is True and "trader" not in rows["snella"]["agents"]
    assert rows["completa"]["lean"] is False and "tre voci di rischio" in rows["completa"]["agents"]


@pytest.mark.unit
def test_lean_risk_review_is_reported_and_moves_progress_to_the_decision():
    reports = svc.reports_from_state({
        "trader_investment_plan": "**Action**: Buy",
        "risk_debate_state": {"history": "**Verdict**: fine.", "latest_speaker": LEAN_RISK_SPEAKER},
    })
    assert reports == {"trader": "**Action**: Buy", "risk_review": "**Verdict**: fine."}
    assert svc.progress(reports) == (4, "Il portfolio manager decide")
    # A full-pipeline risk history is not mistaken for a lean review.
    full = svc.reports_from_state({"risk_debate_state": {"history": "x", "latest_speaker": "Neutral"}})
    assert "risk_review" not in full


@pytest.mark.unit
def test_dashboard_speaker_constant_matches_the_agent():
    assert svc.LEAN_RISK_SPEAKER == LEAN_RISK_SPEAKER


class _Graph:
    def propagate(self, ticker, date, asset_type="stock", position_context="", on_chunk=None):
        final = {"final_trade_decision": "**Rating**: Hold"}
        return final, "Hold"


@pytest.mark.unit
@pytest.mark.parametrize("profile,expected", [("snella", "fund"), ("completa", "stock")])
def test_dashboard_builds_a_fund_graph_for_an_etf_only_in_the_lean_profile(tmp_path, profile, expected):
    built = []

    def factory(asset_type, config, callbacks):
        built.append((asset_type, config["lean_pipeline"]))
        return _Graph()

    dash = svc.Dashboard(
        {"llm_provider": "google", "quick_think_llm": "q", "deep_think_llm": "d",
         "data_cache_dir": str(tmp_path / "cache")},
        tmp_path / "data", graph_factory=factory,
        snapshot_loader=lambda t: {"ticker": t, "kind": "etf", "technicals": {"price": 1.0},
                                   "fundamentals": {}},
    )
    record = dash.start_analysis("SPY", profile=profile)
    done = dash.wait(record.id, timeout=10)
    assert done.status == "done" and done.kind == "etf"
    assert built == [(expected, profile == "snella")]
