from typing import Annotated

from langchain_core.tools import tool

from tradingagents.dataflows.interface import route_to_vendor
from tradingagents.dataflows.utils import is_live_date


@tool
def get_prediction_markets(
    topic: Annotated[
        str,
        "Event topic/keyword, e.g. 'Fed rate cut', 'recession 2026', "
        "'US election', or a sector/company event.",
    ],
    curr_date: Annotated[str, "The analysis date in yyyy-mm-dd format"],
    limit: Annotated[int | None, "Max markets to return; omit for a default of 6"] = None,
) -> str:
    """
    Retrieve live, market-implied probabilities for forward-looking events from
    prediction markets (Polymarket): Fed decisions, recession, elections,
    geopolitics, crypto. Returns the most-traded open markets matching the
    topic, each with its implied probability, traded volume, resolution date,
    and recent move. Uses the configured prediction_markets vendor.

    Prediction markets have no historical query: they only ever answer with
    today's odds. On a past analysis date the tool therefore reports that it
    was skipped instead of leaking present-day probabilities into a backtest.

    Args:
        topic (str): Event keyword(s) to search
        curr_date (str): The analysis date in yyyy-mm-dd format
        limit (int): Max markets to return; omit for a default of 6

    Returns:
        str: A formatted markdown report of matching prediction markets
    """
    if not is_live_date(curr_date):
        return (
            f"<skipped for the historical date {curr_date}: prediction markets only "
            "serve present-day odds, which would be look-ahead bias>"
        )
    return route_to_vendor("get_prediction_markets", topic, limit)
