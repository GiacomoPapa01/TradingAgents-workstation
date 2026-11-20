#!/usr/bin/env python
"""Local dashboard: the free investment workstation in the browser, plus the
optional pay-per-use agent analyses.

    python scripts/dashboard.py                      # http://127.0.0.1:8765, opens the browser
    python scripts/dashboard.py --port 9000 --no-browser
    python scripts/dashboard.py --language English   # agent reports in English

Market data, the advisor's files, the agent archive and the broker log live
under ``~/.tradingagents`` (see ``tradingagents/paths.py``; each folder can be
moved with its TRADINGAGENTS_*_DIR variable). Nothing is spent until you
start an agent analysis on the page.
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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="port (default 8765; 0 picks a free one)")
    parser.add_argument(
        "--dashboard-dir", "--data-dir", dest="dashboard_dir", default=None,
        help="archive and memory of the agent analyses (default ~/.tradingagents/dashboard)",
    )
    parser.add_argument("--provider", help="override llm_provider (default: .env / DEFAULT_CONFIG)")
    parser.add_argument("--quick", help="override quick_think_llm (non-Anthropic providers)")
    parser.add_argument("--deep", help="override deep_think_llm (non-Anthropic providers)")
    parser.add_argument(
        "--language", default="Italian",
        help="language of the agents' reports (default Italian; the rating stays in English)",
    )
    parser.add_argument(
        "--memory-days", type=int, default=10,
        help="trading days over which the memory measures each decision (default 10)",
    )
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    parser.add_argument("--verbose", action="store_true", help="log every request and model call")
    return parser


def _overrides(args: argparse.Namespace) -> dict:
    out = {"output_language": args.language, "memory_holding_days": args.memory_days}
    for key, value in (("llm_provider", args.provider), ("quick_think_llm", args.quick),
                       ("deep_think_llm", args.deep)):
        if value:
            out[key] = value
    return out


def describe(ws) -> list[str]:
    """Italian lines describing the workspace and its optional features."""
    features = ws.features()
    agents, etoro, advisor = features["agents"], features["etoro"], features["advisor"]
    lines = list(ws.notes)
    lines.append(f"Dati di mercato: {ws.dirs['market']}")
    lines.append(f"Archivio delle analisi: {ws.dirs['dashboard']}")
    if agents["available"]:
        lines.append(f"Analisi con gli agenti: disponibili (fornitore {agents['provider']}, "
                     f"rapporti in {ws.config.get('output_language')}).")
    else:
        lines.append(agents["reason"])
    lines.append("Consulente: disponibile." if advisor["available"]
                 else "Consulente: non ancora disponibile.")
    if not etoro["available"]:
        lines.append("eToro: modulo non ancora disponibile.")
    elif etoro["configured"]:
        mode = "REALE" if etoro["environment"] == "real" else "DEMO"
        lines.append(f"eToro: chiavi presenti, ambiente {mode}.")
    else:
        lines.append("eToro: nessuna chiave nel file .env (la sezione eToro spiega come crearle).")
    return lines


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    from tradingagents.dashboard.app import Workspace
    from tradingagents.dashboard.server import serve

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    ws = Workspace.create(config=_overrides(args), dashboard_dir=args.dashboard_dir)
    for line in describe(ws):
        print(line, flush=True)
    serve(ws, args.host, args.port, open_browser=not args.no_browser)
    return 0


if __name__ == "__main__":
    sys.exit(main())
