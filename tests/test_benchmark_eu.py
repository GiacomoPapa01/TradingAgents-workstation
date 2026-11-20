"""European exchange suffixes resolve to their regional index for the alpha calc.

Before these entries, a Milan or Paris listing fell through to SPY, so the
reflection layer measured "alpha" against the wrong market.
"""

from unittest.mock import MagicMock

import pytest

from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.graph.trading_graph import TradingAgentsGraph


@pytest.mark.unit
@pytest.mark.parametrize(
    "ticker, benchmark",
    [
        ("ENI.MI", "FTSEMIB.MI"),
        ("ISP.MI", "FTSEMIB.MI"),
        ("MC.PA", "^FCHI"),
        ("SAP.DE", "^GDAXI"),
        ("ASML.AS", "^AEX"),
        ("SAN.MC", "^IBEX"),
        ("NESN.SW", "^SSMI"),
    ],
)
def test_european_suffixes_resolve_to_their_regional_index(ticker, benchmark):
    graph = MagicMock(spec=TradingAgentsGraph)
    graph.config = {"benchmark_ticker": None, "benchmark_map": DEFAULT_CONFIG["benchmark_map"]}

    assert TradingAgentsGraph._resolve_benchmark(graph, ticker) == benchmark


@pytest.mark.unit
def test_us_listed_european_names_still_default_to_spy():
    # ASML on Nasdaq has no suffix: it is priced in USD against the US market.
    graph = MagicMock(spec=TradingAgentsGraph)
    graph.config = {"benchmark_ticker": None, "benchmark_map": DEFAULT_CONFIG["benchmark_map"]}

    assert TradingAgentsGraph._resolve_benchmark(graph, "ASML") == "SPY"
