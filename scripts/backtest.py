#!/usr/bin/env python
"""Run or score a TradingAgents backtest (see ``tradingagents/backtest.py``).

    python scripts/backtest.py run --start 2026-07-01 --end 2026-10-24 --every 10B \\
        --portfolio scripts/portfolio.txt --out backtests/pilot
    python scripts/backtest.py evaluate --out backtests/pilot --capital 1400

``run`` is resumable: re-running the same command skips pairs already decided.
Add ``--dry-run`` to see the grid size before spending anything.
``evaluate`` charges broker fees (eToro defaults, see --help) and the API
spend of the run, so the net figure is what the account would have made.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

DEFAULT_PORTFOLIO = ROOT / "scripts" / "portfolio.txt"
DEFAULT_OUT = ROOT / "backtests" / "run"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="analyse every ticker on every date (resumable)")
    run.add_argument("--start", required=True, help="first decision date, YYYY-MM-DD")
    run.add_argument("--end", required=True, help="last decision date, YYYY-MM-DD")
    run.add_argument(
        "--every", default="10B",
        help="business-day step: 5B weekly, 10B fortnightly, 21B monthly (default 10B)",
    )
    run.add_argument("--portfolio", default=str(DEFAULT_PORTFOLIO), help="ticker list, one per line")
    run.add_argument("--out", default=str(DEFAULT_OUT), help="output directory")
    run.add_argument("--provider", help="override llm_provider (default: .env / DEFAULT_CONFIG)")
    run.add_argument("--quick", help="override quick_think_llm")
    run.add_argument("--deep", help="override deep_think_llm")
    run.add_argument(
        "--anthropic-effort", choices=["low", "medium", "high"], help="override anthropic_effort"
    )
    run.add_argument(
        "--initial-position", type=float, default=0.5,
        help="weight every sleeve starts at (0 cash, 0.5 neutral, 1 invested; default 0.5). "
             "Each analysis is told what it holds and how ratings execute "
             "(Buy 100%%, Overweight 75%%, Hold keep, Underweight 25%%, Sell 0%%)",
    )
    run.add_argument(
        "--legacy", action="store_true",
        help="old behaviour: tell the agents nothing about the book and score all-or-nothing",
    )
    run.add_argument(
        "--memory-days", type=int, default=10,
        help="trading days over which the agents' memory measures each decision (default 10)",
    )
    run.add_argument(
        "--max-errors", type=int, default=3, help="abort after this many consecutive failures"
    )
    run.add_argument(
        "--max-cost-usd", type=float,
        help="stop once the estimated API spend of the output directory reaches this amount",
    )
    run.add_argument(
        "--dry-run", action="store_true",
        help="print the grid and exit without calling any model",
    )

    ev = sub.add_parser("evaluate", help="score decisions.csv against prices, fees and API cost")
    ev.add_argument("--out", default=str(DEFAULT_OUT), help="directory holding decisions.csv")
    ev.add_argument("--end", help="last price date, YYYY-MM-DD (default: today)")
    ev.add_argument("--capital", type=float, default=1400.0, help="starting capital in USD (default 1400)")
    ev.add_argument(
        "--portfolio", default=str(DEFAULT_PORTFOLIO),
        help="portfolio file whose 'etf' / 'crypto' tags pick each ticker's fee schedule",
    )
    ev.add_argument("--etfs", default="", help="comma-separated tickers to treat as ETFs (adds to the file tags)")
    fees = ev.add_argument_group("broker fees (eToro EU defaults; percentages as numbers, e.g. 0.75)")
    fees.add_argument("--no-fees", action="store_true", help="frictionless run: every fee set to zero")
    fees.add_argument("--stock-commission", type=float, help="USD per side on real stocks (default 1)")
    fees.add_argument("--etf-commission", type=float, help="USD per side on real ETFs (default 0)")
    fees.add_argument("--crypto-fee-pct", type=float, help="percent of notional per side on crypto (default 1)")
    fees.add_argument("--spread-pct", type=float, help="half bid-ask spread per side, percent (default 0.02)")
    fees.add_argument("--fx-fee-pct", type=float, help="EUR/USD conversion, percent (default 0.75)")
    fees.add_argument("--withdrawal-fee", type=float, help="USD per withdrawal (default 5; 0 for a EUR account)")
    return parser


def _run(args: argparse.Namespace) -> int:
    from tradingagents import backtest as bt
    from tradingagents.default_config import DEFAULT_CONFIG

    config = DEFAULT_CONFIG.copy()
    for key, value in (
        ("llm_provider", args.provider), ("quick_think_llm", args.quick),
        ("deep_think_llm", args.deep), ("anthropic_effort", args.anthropic_effort),
    ):
        if value:
            config[key] = value
    config["memory_holding_days"] = args.memory_days
    initial = None if args.legacy else args.initial_position

    tickers = bt.load_portfolio(args.portfolio)
    dates = bt.decision_dates(args.start, args.end, args.every)
    already = bt.read_decisions(args.out)
    done = {(r.ticker, r.date) for r in already.itertuples() if r.status == "ok"}
    todo = [(t, d) for d in dates for t in tickers if (t, d) not in done]

    effort = config.get("anthropic_effort")
    print(f"Portfolio: {len(tickers)} tickers ({', '.join(tickers)})")
    print(f"Dates: {len(dates)} from {dates[0]} to {dates[-1]} every {args.every}")
    print(
        f"Models: {config['llm_provider']} quick={config['quick_think_llm']} "
        f"deep={config['deep_think_llm']}" + (f" effort={effort}" if effort else "")
    )
    print(f"Runs: {len(todo)} to do, {len(done)} already decided -> {args.out}")
    print(
        "Execution: legacy all-or-nothing, agents not told their position" if initial is None
        else f"Execution: target weights, every sleeve starts at {initial:.0%}, "
             f"agents told their position; memory horizon {args.memory_days} trading days"
    )
    spent = bt.api_cost_usd(already)
    if args.max_cost_usd is not None:
        print(f"Budget: ${args.max_cost_usd:.2f}, ${spent:.2f} already spent")
    if args.dry_run:
        return 0

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        bt.run_grid(
            tickers, dates, args.out, config,
            max_consecutive_errors=args.max_errors, max_cost_usd=args.max_cost_usd, log=print,
            initial_position=initial,
        )
    except KeyboardInterrupt:
        print("\nInterrupted. Re-run the same command to resume.")
        return 130
    decisions = bt.read_decisions(args.out)
    n_ok = int((decisions["status"] == "ok").sum())
    n_err = int((decisions["status"] == "error").sum())
    print(
        f"\nDone: {n_ok} ok, {n_err} failed, API cost ${bt.api_cost_usd(decisions):.2f}. "
        f"Next: python scripts/backtest.py evaluate --out {args.out}"
    )
    return 0


def _evaluate(args: argparse.Namespace) -> int:
    from tradingagents import backtest as bt

    if args.no_fees:
        costs = bt.TradingCosts.none()
    else:
        def frac(x: float | None) -> float | None:
            return None if x is None else x / 100.0

        costs = bt.costs_from_overrides(
            stock_commission=args.stock_commission,
            etf_commission=args.etf_commission,
            crypto_fee_pct=frac(args.crypto_fee_pct),
            spread_pct=frac(args.spread_pct),
            fx_fee_pct=frac(args.fx_fee_pct),
            withdrawal_fee=args.withdrawal_fee,
        )

    etfs = {t.strip().upper() for t in args.etfs.split(",") if t.strip()}
    if Path(args.portfolio).exists():
        etfs |= {t for t, tag in bt.load_portfolio_tags(args.portfolio).items() if tag == "etf"}

    results = bt.evaluate(
        args.out, end=args.end, capital=args.capital, costs=costs, etfs=sorted(etfs),
    )
    print(f"ETF fee schedule applied to: {', '.join(sorted(etfs)) or 'none'}")
    print(bt.format_report(bt.read_decisions(args.out), results, costs))
    print(f"\nWritten: {Path(args.out) / 'summary.csv'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return _run(args) if args.command == "run" else _evaluate(args)


if __name__ == "__main__":
    sys.exit(main())
