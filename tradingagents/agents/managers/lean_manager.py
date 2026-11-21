"""Lean Research Manager: plan, transaction proposal and risk review in a single call.

Used by the lean pipeline (``config["lean_pipeline"]``) in place of three steps of
the full one: Research Manager, Trader and the three-voice risk debate. That
removes four LLM calls per analysis, and the Portfolio Manager reads one short
risk review instead of a three-voice debate.

The outputs land in the same state fields those steps fill
(``investment_plan``, ``trader_investment_plan``, ``risk_debate_state``), so the
Portfolio Manager, memory log and saved reports need no other change.
"""

from __future__ import annotations

from tradingagents.agents.schemas import LeanPlan, lean_plan_parts
from tradingagents.agents.utils.agent_utils import (
    get_instrument_context_from_state,
    get_language_instruction,
)
from tradingagents.agents.utils.structured import (
    NO_EXTERNAL_TOOLS,
    bind_structured,
    invoke_structured_or_freetext,
)

LEAN_RISK_SPEAKER = "Lean Research Manager"


def create_lean_research_manager(llm):
    structured_llm = bind_structured(llm, LeanPlan, "Lean Research Manager")

    def lean_research_manager_node(state) -> dict:
        instrument_context = get_instrument_context_from_state(state)
        debate = state["investment_debate_state"]
        history = debate.get("history", "")
        position_context = state.get("position_context", "")
        position_block = f"\n{position_context}\n" if position_context else ""

        prompt = f"""You are the Research Manager of a small desk. In one answer you do three jobs: judge the bull/bear debate, turn the verdict into a concrete transaction, and check that transaction against its risks.

{instrument_context}
{position_block}
---

**1. Investment plan.** Rating scale (use exactly one):
- **Buy**: Strong conviction in the bull thesis; take or grow the position
- **Overweight**: Constructive view; gradually increase exposure
- **Hold**: Balanced view; maintain the current position
- **Underweight**: Cautious view; trim exposure
- **Sell**: Strong conviction in the bear thesis; exit or avoid the position

Commit to a clear stance whenever the debate's strongest arguments warrant one; reserve Hold for genuinely balanced evidence.

**2. Transaction proposal.** Translate the plan into Buy / Hold / Sell for this round, with entry, stop-loss and sizing when the debate supports them. Take the current position into account.

**3. Risk review.** Look at the proposal from three angles: what upside it may miss (aggressive), how it can lose money and what would invalidate it (conservative), and whether size and levels are proportionate (neutral). Adjust the plan if the review shows it is not.

---

**Debate History:**
{history}

{NO_EXTERNAL_TOOLS}""" + get_language_instruction()

        parsed: list[LeanPlan] = []

        def render(plan: LeanPlan) -> str:
            parsed.append(plan)
            return ""

        text = invoke_structured_or_freetext(
            structured_llm, llm, prompt, render, "Lean Research Manager",
        )
        if parsed:
            investment_plan, trader_plan, risk_review = lean_plan_parts(parsed[0])
        else:
            # Free-text fallback: one answer covers the three jobs; keep it whole as the plan.
            investment_plan, trader_plan, risk_review = text, "", ""

        risk_state = dict(state.get("risk_debate_state") or {})
        risk_state.update({
            "history": risk_review,
            "latest_speaker": LEAN_RISK_SPEAKER,
            "count": 1,
        })
        return {
            "investment_debate_state": {
                "judge_decision": investment_plan,
                "history": history,
                "bear_history": debate.get("bear_history", ""),
                "bull_history": debate.get("bull_history", ""),
                "current_response": investment_plan,
                "count": debate["count"],
            },
            "investment_plan": investment_plan,
            "trader_investment_plan": trader_plan,
            "risk_debate_state": risk_state,
        }

    return lean_research_manager_node
