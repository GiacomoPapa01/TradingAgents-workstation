"""Costi eToro per un cliente retail residente in Italia, usati dagli script di ricerca.

Fonti lette il 2026-11-21: etoro.com/trading/fees, /trading/fees/cfd-spreads,
/trading/fees/cfd-overnight-fees, /trading/fees/conversion.

* Azioni reali: $1 o $2 per lato, secondo paese e borsa (la cifra per l'Italia
  non era leggibile nella pagina: qui $1, da verificare).
* ETF: zero commissioni. "Alcuni" ETF in acquisto senza leva vengono eseguiti
  come CFD (per i clienti UE, secondo fonti esterne, quelli domiciliati negli
  USA come SPY e QQQ). Il CFD su azioni ed ETF costa 0,15% per lato e, se
  l'acquisto è senza leva, non paga il costo notturno.
* Cripto: 1% per lato (Bronze, Silver, Gold).
* CFD su indici, valute e materie prime: spread minimo per lato 0,007% (SPX500,
  NSDQ100, GER40), 0,005% (EUR/USD), 0,01% (oro), 0,04% (petrolio), 0,1% (gas).
  eToro avverte che sono i valori minimi: qui li raddoppio circa.
  Costo notturno dei long (valori per unità del 2026-11-21 divisi per il prezzo):
  indici circa 7-9% annuo, oro circa 9%, EUR/USD circa 3%; il venerdì (indici)
  o il mercoledì (valute, materie prime) conta triplo. Qui lo conto per notte di
  calendario, che include già il weekend.
* Conversione EUR/USD: 0,75%, non inclusa qui (riguarda depositi e prelievi).

Ogni cifra è un parametro: va ricalibrata con l'endpoint eToro dei costi
ipotetici (POST /api/v2/trading/info/demo/costs) quando ci saranno le chiavi.
"""

from __future__ import annotations

from dataclasses import dataclass

TRADE_SIZE_USD = 1000.0  # la commissione fissa pesa in % su questa cifra
MARKET_SPREAD = 0.0002  # mezzo spread di mercato per lato, strumenti liquidi (stima)


@dataclass(frozen=True)
class Cost:
    label: str
    per_side_pct: float  # frazione del nozionale per lato (spread + commissione %)
    fixed_per_side_usd: float  # commissione fissa per lato
    overnight_annual: float  # costo annuo dei long tenuti oltre la notte
    note: str


CLASSES: dict[str, Cost] = {
    "etf_usa_cfd": Cost("ETF USA (CFD per i clienti UE)", 0.0015 + MARKET_SPREAD, 0.0, 0.0,
                        "0,15% per lato, nessun costo notturno sugli acquisti senza leva"),
    "etf_ucits": Cost("ETF UCITS europei (reali)", 0.0005, 0.0, 0.0,
                      "zero commissioni, spread di borsa stimato 0,05% per lato"),
    "azioni_usa": Cost("Azioni USA (reali)", MARKET_SPREAD, 1.0, 0.0,
                       "$1 per lato (per l'Italia potrebbe essere $2)"),
    "azioni_ita": Cost("Azioni Italia (reali)", 0.0005, 1.0, 0.0,
                       "$1 per lato, spread stimato 0,05% per lato"),
    "cripto": Cost("Cripto (reali)", 0.01 + MARKET_SPREAD, 0.0, 0.0, "1% per lato"),
    "cfd_indici": Cost("CFD indici", 0.00015, 0.0, 0.09,
                       "spread minimo 0,007% per lato, notte circa 9% annuo sui long"),
    "cfd_valute": Cost("CFD valute", 0.0001, 0.0, 0.03,
                       "spread minimo 0,005% per lato, notte circa 3% annuo sui long"),
    "cfd_metalli": Cost("CFD oro e argento", 0.0003, 0.0, 0.09,
                        "spread minimo 0,01-0,03% per lato, notte circa 9% annuo sui long"),
    "cfd_energia": Cost("CFD petrolio e gas", 0.0008, 0.0, 0.0,
                        "spread minimo 0,04-0,1% per lato, notte variabile (a volte a favore)"),
}


def round_trip(cls: str, size_usd: float = TRADE_SIZE_USD) -> float:
    """Entrata + uscita come frazione del nozionale."""
    c = CLASSES[cls]
    return 2 * (c.per_side_pct + c.fixed_per_side_usd / size_usd)


def overnight(cls: str, nights) -> float:
    """Costo notturno dei long per un numero di notti di calendario (anche array)."""
    return CLASSES[cls].overnight_annual / 365.0 * nights
