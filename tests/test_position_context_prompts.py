"""The managed-portfolio position reaches the three decision makers, and only when known."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from tradingagents.agents.managers.portfolio_manager import create_portfolio_manager
from tradingagents.agents.managers.research_manager import create_research_manager
from tradingagents.agents.trader.trader import create_trader
from tradingagents.graph.propagation import Propagator

POSITION = "Managed-portfolio position: you currently hold 50% of this sleeve's allocation in NVDA."


def _capturing_llm(captured: dict, result):
    structured = MagicMock()
    structured.invoke.side_effect = lambda prompt: (captured.__setitem__("prompt", prompt) or result)
    llm = MagicMock()
    llm.with_structured_output.return_value = structured
    return llm


def _text(prompt) -> str:
    if isinstance(prompt, str):
        return prompt
    return "\n".join(
        m.get("content", "") if isinstance(m, dict) else getattr(m, "content", "") for m in prompt
    )


def _risk():
    return {
        "history": "h", "aggressive_history": "a", "conservative_history": "c",
        "neutral_history": "n", "current_aggressive_response": "",
        "current_conservative_response": "", "current_neutral_response": "",
        "latest_speaker": "Neutral", "count": 1,
    }


@pytest.mark.unit
def test_initial_state_carries_the_position_context():
    state = Propagator().create_initial_state("NVDA", "2026-07-01", position_context=POSITION)
    assert state["position_context"] == POSITION
    assert Propagator().create_initial_state("NVDA", "2026-07-01")["position_context"] == ""


@pytest.mark.unit
@pytest.mark.parametrize("given", [POSITION, ""])
def test_portfolio_manager_sees_the_position_only_when_known(given):
    from tradingagents.agents.schemas import PortfolioDecision, PortfolioRating

    captured = {}
    llm = _capturing_llm(captured, PortfolioDecision(
        rating=PortfolioRating.HOLD, executive_summary="x", investment_thesis="y",
    ))
    create_portfolio_manager(llm)({
        "company_of_interest": "NVDA", "risk_debate_state": _risk(),
        "investment_plan": "plan", "trader_investment_plan": "trader plan",
        "position_context": given,
    })
    assert ("Managed-portfolio position" in _text(captured["prompt"])) is bool(given)


@pytest.mark.unit
@pytest.mark.parametrize("given", [POSITION, ""])
def test_trader_sees_the_position_only_when_known(given):
    from tradingagents.agents.schemas import TraderAction, TraderProposal

    captured = {}
    llm = _capturing_llm(captured, TraderProposal(action=TraderAction.BUY, reasoning="x"))
    create_trader(llm)({
        "company_of_interest": "NVDA", "investment_plan": "**Recommendation**: Buy",
        "position_context": given,
    })
    assert ("Managed-portfolio position" in _text(captured["prompt"])) is bool(given)


@pytest.mark.unit
@pytest.mark.parametrize("given", [POSITION, ""])
def test_research_manager_sees_the_position_only_when_known(given):
    from tradingagents.agents.schemas import PortfolioRating, ResearchPlan

    captured = {}
    llm = _capturing_llm(captured, ResearchPlan(
        recommendation=PortfolioRating.BUY, rationale="x", strategic_actions="y",
    ))
    create_research_manager(llm)({
        "company_of_interest": "NVDA",
        "investment_debate_state": {
            "history": "h", "bull_history": "b", "bear_history": "r",
            "current_response": "", "judge_decision": "", "count": 1,
        },
        "position_context": given,
    })
    assert ("Managed-portfolio position" in _text(captured["prompt"])) is bool(given)
