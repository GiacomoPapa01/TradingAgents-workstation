"""Anthropic structured output must not rely on a forced tool call.

langchain-anthropic's default ``function_calling`` method binds the schema as a
tool and forces it through ``tool_choice``. Claude Opus 5.5, Sonnet 5.5 and
Fable 5.1 reject a forced ``tool_choice`` with a 400, which would push every
structured agent (Research Manager, Trader, Portfolio Manager, Sentiment
Analyst) onto its free-text fallback. The Anthropic client therefore defaults
to ``json_schema`` (``output_config.format``), which needs no tool call.
"""

import pytest
from pydantic import BaseModel

from tradingagents.agents.schemas import (
    PortfolioDecision,
    ResearchPlan,
    SentimentReport,
    TraderProposal,
)
from tradingagents.llm_clients.anthropic_client import AnthropicClient


class _Tiny(BaseModel):
    answer: str


def _request_kwargs(chain):
    # ``with_structured_output`` returns ``bound_llm | parser``; the binding's
    # kwargs are what reaches the Messages API request.
    return chain.first.kwargs


@pytest.mark.unit
@pytest.mark.parametrize(
    "model",
    ["claude-sonnet-5", "claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-1"],
)
def test_structured_output_uses_json_schema_not_a_forced_tool(model):
    llm = AnthropicClient(model=model, api_key="x").get_llm()
    kwargs = _request_kwargs(llm.with_structured_output(_Tiny))

    assert kwargs["output_config"]["format"]["type"] == "json_schema"
    assert "tool_choice" not in kwargs
    assert "tools" not in kwargs


@pytest.mark.unit
@pytest.mark.parametrize(
    "schema", [PortfolioDecision, ResearchPlan, TraderProposal, SentimentReport]
)
def test_every_agent_schema_converts_to_the_output_format(schema):
    llm = AnthropicClient(model="claude-sonnet-5", api_key="x").get_llm()
    fmt = _request_kwargs(llm.with_structured_output(schema))["output_config"]["format"]

    assert fmt["type"] == "json_schema"
    assert set(schema.model_fields) <= set(fmt["schema"]["properties"])


@pytest.mark.unit
def test_an_explicit_method_is_still_respected():
    llm = AnthropicClient(model="claude-sonnet-5", api_key="x").get_llm()
    kwargs = _request_kwargs(llm.with_structured_output(_Tiny, method="function_calling"))

    assert "tool_choice" in kwargs
