"""Where the model-free workstation keeps its files.

Everything lives under one home directory (``~/.tradingagents`` unless
``TRADINGAGENTS_HOME`` says otherwise) so a user can back it up or move it as
a unit. Each area can also be redirected on its own, which is what the tests
and the development smoke checks do.
"""

from __future__ import annotations

import os
from pathlib import Path


def home() -> Path:
    """The workstation home directory (not created here)."""
    return Path(os.environ.get("TRADINGAGENTS_HOME") or Path.home() / ".tradingagents").expanduser()


def _area(env_var: str, name: str) -> Path:
    override = os.environ.get(env_var)
    return Path(override).expanduser() if override else home() / name


def market_dir() -> Path:
    """Prices, company information and statements (``TRADINGAGENTS_MARKET_DIR``)."""
    return _area("TRADINGAGENTS_MARKET_DIR", "market")


def advisor_dir() -> Path:
    """Investor profile, holdings and decision journal (``TRADINGAGENTS_ADVISOR_DIR``)."""
    return _area("TRADINGAGENTS_ADVISOR_DIR", "advisor")


def dashboard_dir() -> Path:
    """Agent analyses archive and their memory log (``TRADINGAGENTS_DASHBOARD_DIR``)."""
    return _area("TRADINGAGENTS_DASHBOARD_DIR", "dashboard")


def broker_dir() -> Path:
    """Broker audit log of every order request and response (``TRADINGAGENTS_BROKER_DIR``)."""
    return _area("TRADINGAGENTS_BROKER_DIR", "broker")


def strategies_dir() -> Path:
    """Your own strategy files and the saved strategies (``TRADINGAGENTS_STRATEGIES_DIR``)."""
    return _area("TRADINGAGENTS_STRATEGIES_DIR", "strategies")


def bot_dir() -> Path:
    """Demo bot journal, state, proposals and backtest output (``TRADINGAGENTS_BOT_DIR``)."""
    return _area("TRADINGAGENTS_BOT_DIR", "bot")
