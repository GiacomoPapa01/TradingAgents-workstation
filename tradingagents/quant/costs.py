"""Broker cost schedule shared by the agents' backtest and the quantitative engine.

Kept in its own light module (no LangChain import) so the model-free side of
the project can price orders without pulling in the agent stack.
``tradingagents.backtest`` re-exports :class:`TradingCosts` for backward
compatibility.
"""

from __future__ import annotations

from dataclasses import dataclass

ASSET_KINDS = ("stock", "etf", "crypto")


@dataclass(frozen=True)
class TradingCosts:
    """Broker costs, defaults modelled on eToro for an EU resident (checked 2026-10).

    Sources: the eToro fee page (etoro.com/trading/fees) and 2026 reviews for
    the EU-specific figures. Everything is a parameter because the schedule
    depends on country, account currency and Club tier. Fixed amounts are in
    the account currency of the simulation (eToro accounts are in USD).

    * Real stocks: a commission of $1 per side on most exchanges ($2 on
      Australia, Hong Kong, Tokyo, Dubai, Abu Dhabi), charged when opening
      and again when closing. No overnight or custody fee.
    * Real ETFs: no commission. (Some ETF orders execute as CFDs, which pay a
      0.15% spread instead; not modelled.)
    * Crypto: 1% of the notional per side at the Bronze-Gold tiers.
    * Market spread: not an eToro charge but a real cost. ``spread_pct`` is
      half the bid-ask spread paid per side, a rounded estimate for liquid US
      names.
    * EUR/USD conversion: around 0.75% on each conversion (varies by payment
      method and Club level; Diamond exempt). Charged here once on the
      deposit and once more if the final value is converted back.
    * Withdrawal: $5 from a USD account ($30 minimum); free from a EUR
      account. The inactivity fee was abolished in May 2026.
    """

    stock_commission: float = 1.0
    etf_commission: float = 0.0
    crypto_fee_pct: float = 0.01
    spread_pct: float = 0.0002
    fx_fee_pct: float = 0.0075
    withdrawal_fee: float = 5.0

    @classmethod
    def none(cls) -> TradingCosts:
        """A frictionless schedule, for comparing against the fee-free view."""
        return cls(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def per_side(self, kind: str) -> tuple[float, float]:
        """``(fixed amount, fraction of notional)`` charged on one order of ``kind``."""
        if kind == "crypto":
            return 0.0, self.crypto_fee_pct + self.spread_pct
        if kind == "etf":
            return self.etf_commission, self.spread_pct
        return self.stock_commission, self.spread_pct
