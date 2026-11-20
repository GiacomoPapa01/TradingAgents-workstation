#!/usr/bin/env python
"""Render a backtest directory as a single HTML page (see ``tradingagents/backtest_report.py``).

    python scripts/backtest_report.py --out backtests/y2026 --capital 1400 --expected-runs 220 \\
        --html backtests/y2026/report.html
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

DEFAULT_PORTFOLIO = ROOT / "scripts" / "portfolio.txt"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True, help="directory holding decisions.csv, logs/ and memory.md")
    parser.add_argument("--html", help="where to write the page (default: <out>/report.html)")
    parser.add_argument("--capital", type=float, default=1400.0, help="starting capital in USD (default 1400)")
    parser.add_argument("--portfolio", default=str(DEFAULT_PORTFOLIO), help="portfolio file with etf tags")
    parser.add_argument("--etfs", default="", help="comma-separated tickers to treat as ETFs (adds to the file tags)")
    parser.add_argument("--expected-runs", type=int, help="grid size, to show progress while the run is still going")
    parser.add_argument("--end", help="last price date, YYYY-MM-DD (default: today)")
    parser.add_argument("--models", default="", help="label for the models used (default: read from decisions.csv)")
    parser.add_argument("--no-fees", action="store_true", help="frictionless scoring")
    args = parser.parse_args(argv)

    from tradingagents import backtest as bt, backtest_report as rep

    costs = bt.TradingCosts.none() if args.no_fees else bt.TradingCosts()
    etfs = {t.strip().upper() for t in args.etfs.split(",") if t.strip()}
    if Path(args.portfolio).exists():
        etfs |= {t for t, tag in bt.load_portfolio_tags(args.portfolio).items() if tag == "etf"}

    data = rep.collect(
        args.out, capital=args.capital, costs=costs, etfs=sorted(etfs),
        expected_runs=args.expected_runs, end=args.end, models=args.models,
    )
    target = Path(args.html) if args.html else Path(args.out) / "report.html"
    rep.write_report(target, data)
    size_kb = target.stat().st_size / 1024
    print(f"Written {target} ({size_kb:,.0f} KB): {len(data['trail'])} decisions, "
          f"API cost ${data['api_cost']:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
