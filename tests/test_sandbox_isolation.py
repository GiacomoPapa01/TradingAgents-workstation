"""The research sandbox (``sandbox/``) is isolated from everything that can touch money or the models.

Research code may read market data and write only under ``~/.tradingagents/ricerca/``. It must not import the
broker or the bot, name anything that places orders, or call an LLM. The checker reads the source (AST), and is
itself tested against bypass snippets.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SANDBOX = ROOT / "sandbox"

FORBIDDEN_PACKAGES = {
    "tradingagents.broker",
    "tradingagents.bot",
    "tradingagents.agents",
    "tradingagents.llm_clients",
    "tradingagents.graph",
    "anthropic",
    "openai",
    "langchain",
    "langchain_core",
    "langgraph",
    "google.generativeai",
    "google.genai",
}
FORBIDDEN_NAMES = {"OrderDesk", "OrderTicket", "DemoExecutor", "EtoroClient", "EtoroConfig", "create_order",
                   "close_position", "submit_close"}
REFLECTION_NAMES = {"getattr", "setattr", "exec", "eval", "compile", "__import__", "import_module"}


def violations(source: str) -> list[str]:
    """Return what in ``source`` breaks the sandbox rules (empty list = clean)."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            modules = [base] + [f"{base}.{alias.name}" for alias in node.names]
        else:
            modules = []
        for module in modules:
            if any(module == pkg or module.startswith(pkg + ".") for pkg in FORBIDDEN_PACKAGES):
                found.append(f"import {module}")
        if isinstance(node, ast.Name) and (node.id in FORBIDDEN_NAMES or node.id in REFLECTION_NAMES):
            found.append(f"name {node.id}")
        if isinstance(node, ast.Attribute) and (node.attr in FORBIDDEN_NAMES or node.attr in REFLECTION_NAMES):
            found.append(f"attribute {node.attr}")
    return found


# --- the checker itself -------------------------------------------------------------------------------------

@pytest.mark.parametrize(
    "snippet",
    [
        "import tradingagents.broker.orders",
        "from tradingagents.broker import orders",
        "from tradingagents import broker",
        "from tradingagents.bot.executor import DemoExecutor",
        "import anthropic",
        "from langchain_core.messages import HumanMessage",
        "from tradingagents.agents import create_trader",
        "desk = x.OrderDesk()",
        "getattr(x, 'sub' + 'mit')()",
        "__import__('tradingagents.broker')",
        "import importlib\nimportlib.import_module('tradingagents.broker')",
    ],
    ids=["import-orders", "from-broker", "from-package-broker", "bot-executor", "anthropic", "langchain",
         "agents", "order-desk", "getattr", "dunder-import", "import-module"],
)
def test_checker_flags_bypass_snippets(snippet):
    assert violations(snippet)


@pytest.mark.parametrize(
    "snippet",
    [
        "import pandas as pd\nimport numpy as np",
        "from tradingagents.market.store import MarketStore",
        "from tradingagents.quant.trade_sim import simulate",
        "from tradingagents import paths",
        "import yfinance",
    ],
    ids=["pandas", "market-store", "quant", "paths", "yfinance"],
)
def test_checker_allows_research_imports(snippet):
    assert violations(snippet) == []


# --- the real sandbox ---------------------------------------------------------------------------------------

def test_sandbox_has_rules_and_index():
    readme = SANDBOX / "README.md"
    assert readme.is_file(), "sandbox/README.md (rules and index) is missing"
    text = readme.read_text(encoding="utf-8")
    assert "ricerca" in text.lower()
    assert "AGENT_COORDINATION.md" in text


def test_sandbox_code_respects_the_rules():
    files = sorted(SANDBOX.rglob("*.py"))
    bad = {str(path.relative_to(ROOT)): violations(path.read_text(encoding="utf-8")) for path in files}
    bad = {name: found for name, found in bad.items() if found}
    assert not bad, f"sandbox code must not reach broker/bot/LLM: {bad}"
