"""``python -m tradingagents.bot <command>``: the demo bot's command line (Italian)."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from tradingagents.bot import runner
from tradingagents.bot.config import BotError

DESCRIPTION = """\
Bot demo "Rimbalzo nel trend" su ETF UCITS (docs/BOT_SPEC.md).
Lavora solo sul conto DEMO di eToro, sempre con la tua conferma scritta: non esiste una modalità reale.
Ogni sera 'decidi' scrive le proposte; ogni mattina 'esegui' le mostra, chiede CONFERMO e le invia.
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tradingagents.bot", description=DESCRIPTION,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True, metavar="comando")
    sub.add_parser("decidi", help="sera, dopo le 19:00: legge i dati, decide e scrive le proposte. "
                                  "Non invia nulla.")
    run = sub.add_parser("esegui", help="mattina, 09:15-10:30: mostra le anteprime, chiede CONFERMO e "
                                        "invia al conto demo.")
    run.add_argument("--solo-anteprima", action="store_true",
                     help="mostra le anteprime e basta: non chiede conferma e non invia nulla")
    run.add_argument("--fuori-orario", action="store_true",
                     help="per le tue prove: salta il controllo dell'orario (resta solo demo)")
    state = sub.add_parser("stato", help="posizioni del bot, esposizione, risultato e interruttore")
    state.add_argument("--live", action="store_true", help="legge anche i valori attuali dal conto demo (sola lettura)")
    sub.add_parser("riattiva", help="sblocca l'interruttore scrivendo RIATTIVA")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "decidi":
            return runner.decidi()
        if args.command == "esegui":
            return runner.esegui(fuori_orario=args.fuori_orario, solo_anteprima=args.solo_anteprima)
        if args.command == "stato":
            return runner.stato(live=args.live)
        return runner.riattiva()
    except BotError as exc:
        print(f"Errore: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrotto. Se un ordine stava partendo il bot lo ha registrato come 'in volo' e si ferma: "
              "controlla su eToro (Portafoglio e Ordini) e poi lancia 'stato' e 'riattiva'.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
