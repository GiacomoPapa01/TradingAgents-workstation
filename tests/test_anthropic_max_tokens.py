"""The Anthropic client must leave room for thinking plus a full answer.

langchain-anthropic's default output budget (4096) is shared with the model's
reasoning; a Claude 5 model can spend it all before writing a word, which
returned an empty Bear Researcher turn in a live run.
"""

import pytest

from tradingagents.llm_clients import anthropic_client as mod


def _capture_kwargs(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(
        mod, "NormalizedChatAnthropic",
        lambda **kwargs: captured.setdefault("kwargs", kwargs),
    )
    return captured


@pytest.mark.unit
def test_default_output_budget_is_raised(monkeypatch):
    captured = _capture_kwargs(monkeypatch)
    mod.AnthropicClient(model="claude-haiku-5-5", api_key="x").get_llm()
    assert captured["kwargs"]["max_tokens"] == mod.DEFAULT_MAX_TOKENS
    assert mod.DEFAULT_MAX_TOKENS >= 16000


@pytest.mark.unit
def test_explicit_max_tokens_is_respected(monkeypatch):
    captured = _capture_kwargs(monkeypatch)
    mod.AnthropicClient(model="claude-haiku-5-5", api_key="x", max_tokens=2048).get_llm()
    assert captured["kwargs"]["max_tokens"] == 2048
