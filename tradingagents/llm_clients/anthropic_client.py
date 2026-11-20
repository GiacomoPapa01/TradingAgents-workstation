import re
from typing import Any

from langchain_anthropic import ChatAnthropic

from .base_client import BaseLLMClient, normalize_content
from .validators import validate_model

_PASSTHROUGH_KWARGS = (
    "timeout", "max_retries", "api_key", "max_tokens", "temperature",
    "callbacks", "http_client", "http_async_client", "effort",
)

# Anthropic's extended-thinking ``effort`` parameter is accepted by Opus 4.5+,
# Sonnet 4.6+, Haiku 5.5+, and the Claude 5 family (Sonnet 5, Fable 5). Sonnet
# 4.5 and Haiku up to 4.5 400 with ``"This model does not support the effort
# parameter"`` (#831). Versions may be dotted (``opus-4-8``) or single-number
# (``sonnet-5``, ``fable-5``); the per-family minimum below is forward-compatible.
_EFFORT_EXACT = {
    "claude-mythos-preview",  # non-standard preview name; effort-capable
    "claude-mythos-5",        # Fable 5 twin (Project Glasswing); effort-capable
}
_EFFORT_MODEL = re.compile(r"^claude-(opus|sonnet|fable|haiku)-(\d+)(?:-(\d+))?$")
_EFFORT_MIN_VERSION = {"opus": (4, 5), "sonnet": (4, 6), "fable": (5, 0), "haiku": (5, 5)}

# Thinking shares the output budget with the visible answer. langchain's
# default (4096) is routinely exhausted by a Claude 5 model's reasoning alone,
# which returns an empty or truncated reply (``stop_reason=max_tokens``) and
# silently hollows out an agent's turn - observed on the Bear Researcher. 16k
# keeps non-streaming requests inside the SDK's timeout guidance.
DEFAULT_MAX_TOKENS = 16000


def _supports_effort(model: str) -> bool:
    """Whether Anthropic accepts the ``effort`` parameter for this model."""
    model_lc = model.lower()
    if model_lc in _EFFORT_EXACT:
        return True
    match = _EFFORT_MODEL.match(model_lc)
    if not match:
        return False
    family = match.group(1)
    major = int(match.group(2))
    minor = int(match.group(3)) if match.group(3) else 0
    return (major, minor) >= _EFFORT_MIN_VERSION[family]


class NormalizedChatAnthropic(ChatAnthropic):
    """ChatAnthropic with normalized content output.

    Claude models with extended thinking or tool use return content as a
    list of typed blocks. This normalizes to string for consistent
    downstream handling.
    """

    def invoke(self, input, config=None, **kwargs):
        return normalize_content(super().invoke(input, config, **kwargs))

    def with_structured_output(self, schema, *, method="json_schema", **kwargs):
        """Default to Claude's native JSON-schema output (``output_config.format``).

        langchain-anthropic defaults to ``function_calling``, which binds the
        schema as a tool and forces it through ``tool_choice``. Claude Opus 5.5,
        Sonnet 5.5 and Fable 5.1 reject a forced ``tool_choice`` with a 400, so
        on those models every structured agent would silently drop to its
        free-text fallback. ``json_schema`` needs no tool call and is accepted
        by every model in the catalog.
        """
        return super().with_structured_output(schema, method=method, **kwargs)


class AnthropicClient(BaseLLMClient):
    """Client for Anthropic Claude models."""

    def __init__(self, model: str, base_url: str | None = None, **kwargs):
        super().__init__(model, base_url, **kwargs)

    def get_llm(self) -> Any:
        """Return configured ChatAnthropic instance."""
        self.warn_if_unknown_model()
        llm_kwargs = {"model": self.model}

        if self.base_url:
            llm_kwargs["base_url"] = self.base_url

        for key in _PASSTHROUGH_KWARGS:
            if key not in self.kwargs:
                continue
            if key == "effort" and not _supports_effort(self.model):
                continue
            llm_kwargs[key] = self.kwargs[key]
        llm_kwargs.setdefault("max_tokens", DEFAULT_MAX_TOKENS)

        return NormalizedChatAnthropic(**llm_kwargs)

    def validate_model(self) -> bool:
        """Validate model for Anthropic."""
        return validate_model("anthropic", self.model)
