# Inventario dati per il Bot 2 (istantanea prezzi del 2026-11-25)

Data del lavoro: 2026-11-27. Solo inventario: nessuna decisione di merito, nessuna strategia, nessuna modifica a file esistenti.

## 0. Fonte e mappatura delle serie

- File: `C:\Users\gaiak\.tradingagents\ricerca\prezzi_ricerca_20261125.csv` (il nome esiste, nessun file alternativo usato).
- Contenuto: 10.550 righe, colonne `Date, US, INTL, BOND, IRX`, da 1985-01-02 a 2026-11-25.
- Il CSV non contiene i ticker. La mappatura viene da `research/robustezza_strategie.py` riga 46: `US = ^SP500TR`, `INTL = VGTSX`, `BOND = VBMFX`, `IRX = ^IRX`.
- Il download è fatto con `yf.download(..., auto_adjust=True)` (riga 151), quindi le serie di prezzo sono rettificate per dividendi e split. La rettifica non si legge dalle sole colonne: il dato viene dal codice che ha prodotto lo snapshot.
- `IRX` non è un prezzo ma il rendimento annuo in percentuale del T-bill a 13 settimane. Per questa serie i "salti" sono in punti percentuali.

## 1. Inventario per serie

| Serie | Ticker (da codice) | Prima data | Ultima data | Righe non vuote | Buchi interni > 5 gg lav. | Giorni lav. mancanti interni | Salto giornaliero massimo (valore assoluto) | Rettificato |
|---|---|---|---|---|---|---|---|---|
| US | ^SP500TR | 1988-01-04 | 2026-11-25 | 9.799 | 0 | 349 | 11,98% il 2020-03-16 (negativo) | sì, `auto_adjust=True` (da codice) |
| INTL | VGTSX | 1996-04-29 | 2026-11-25 | 7.695 | 0 | 283 | 12,14% il 2008-10-13 (positivo) | sì, `auto_adjust=True` (da codice) |
| BOND | VBMFX | 1986-12-11 | 2026-11-25 | 10.066 | 0 | 359 | 4,22% il 1987-10-22 (positivo) | sì, `auto_adjust=True` (da codice) |
| IRX | ^IRX | 1985-01-02 | 2026-11-25 | 10.511 | 0 | 420 | 0,85 punti % il 2008-09-19 (sul rendimento) | non applicabile (tasso) |

Note sulla tabella:
- "Giorni lav. mancanti interni" conta i giorni dal lunedì al venerdì, nel periodo tra prima e ultima data della serie, senza dato. Include le festività di mercato. Non include i giorni prima della prima data.
- Il periodo precedente alla prima data di ciascuna serie è vuoto nel CSV: US da 1985 a 1987, INTL da 1985 a 1996, BOND da 1985 a 1986.
- Le colonne non riportano il tipo di prezzo (chiusura o chiusura rettificata): l'indicazione di rettifica sopra viene dal codice.

## 2. Categorie coperte dall'istantanea

| Categoria | Presente | Serie e nota |
|---|---|---|
| S&P 500 total return (o proxy) | sì | `US` = ^SP500TR, indice total return dell'S&P 500 |
| Obbligazioni | sì | `BOND` = VBMFX, nome del ticker da codice; è un fondo comune, non un ETF (da verificare) |
| T-bill / liquidità | sì, come tasso | `IRX` = ^IRX, rendimento % del T-bill a 13 settimane; nessun prezzo di T-bill |
| ETF a leva | non presente | |
| ETF settoriali | non presente | |
| ETF per paese | non presente | `INTL` è un fondo azionario internazionale ampio (VGTSX per nome del ticker), non un ETF per singolo paese |
| Azioni singole | non presente | |
| Criptovalute | non presente | |
| Oro | non presente | |

Osservazione per il Bot 2: VGTSX e VBMFX sono fondi comuni (per il nome del ticker). I fondi comuni non sono negoziabili come ETF; se il bot deve operare su eToro, questa differenza va considerata. Il dato è da verificare, non è verificato nel file.

## 3. Costi eToro già verificati nel repo

Fonte: `research/costi_etoro.py` e `docs/RICERCA_STRATEGIE.md`, sezione 2. Riporto solo quanto presente in questi due file.

| Strumento | Costo per lato | Giro completo | Notte (long) | Dove si trova | Stato |
|---|---|---|---|---|---|
| Azioni USA reali | $1 o $2 + spread | 0,24% su $1.000 | nessuna | `costi_etoro.py` r. 6-7; `RICERCA_STRATEGIE.md` r. 90 | importo per l'Italia non letto: "da verificare" (r. 7 e r. 90) |
| Azioni Italia reali | $1 o $2 + spread | circa 0,30% su $1.000 | nessuna | `RICERCA_STRATEGIE.md` r. 91 | spread di borsa stimato (r. 91) |
| ETF UCITS europei reali | zero commissioni + spread | circa 0,10% | nessuna | `costi_etoro.py` r. 8; `RICERCA_STRATEGIE.md` r. 92 | spread 0,05% per lato stimato (`costi_etoro.py` r. 46-47) |
| ETF USA (SPY, QQQ) come CFD per clienti UE | 0,15% + spread | circa 0,34% | nessuna senza leva | `costi_etoro.py` r. 8-11; `RICERCA_STRATEGIE.md` r. 93 | dato da "fonti esterne" per l'eseguibilità come CFD (r. 9-10) |
| Cripto reali | 1% per lato | 2,04% | nessuna | `costi_etoro.py` r. 12; `RICERCA_STRATEGIE.md` r. 94 | |
| CFD indici (S&P 500, Nasdaq 100, DAX) | da 0,007% per lato, raddoppiato nel modello (circa 0,015%) | circa 0,03% | circa 9% annuo sui long | `costi_etoro.py` r. 14-19; `RICERCA_STRATEGIE.md` r. 95 | valori minimi eToro, raddoppiati (`costi_etoro.py` r. 15) |
| CFD valute (EUR/USD) | da 0,005% per lato | circa 0,02% | circa 3% annuo | `costi_etoro.py` r. 14-19; `RICERCA_STRATEGIE.md` r. 96 | |
| CFD oro, argento | da 0,01-0,03% per lato | circa 0,06% | circa 9% annuo | `costi_etoro.py` r. 14-19; `RICERCA_STRATEGIE.md` r. 97 | |
| CFD petrolio, gas | da 0,04-0,1% per lato | circa 0,16% | variabile, a volte a favore | `costi_etoro.py` r. 14-15; `RICERCA_STRATEGIE.md` r. 98 | |
| Conversione EUR/USD | 0,75% | non inclusa nei modelli | n/a | `costi_etoro.py` r. 20; `RICERCA_STRATEGIE.md` r. 100 | riguarda depositi e prelievi |

Valori usati nel modello (`research/costi_etoro.py`, righe 44-60, classi `Cost`), per lato:
- `etf_usa_cfd`: 0,15% + spread di mercato 0,02% (`MARKET_SPREAD`, r. 31, "stima").
- `etf_ucits`: 0,05%, zero commissioni fisse.
- `azioni_usa`: spread di mercato 0,02% + $1 fissi.
- `azioni_ita`: 0,05% + $1 fissi.
- `cripto`: 1% + 0,02%.
- `cfd_indici`: 0,015%, notte 9% annuo.
- `cfd_valute`: 0,01%, notte 3% annuo.
- `cfd_metalli`: 0,03%, notte 9% annuo.
- `cfd_energia`: 0,08%, notte 0%.

Il file dice che tutte le cifre sono parametri da ricalibrare con l'endpoint dei costi ipotetici (`costi_etoro.py` r. 22-23). Non ho trovato altri costi nel repo e non ne ho aggiunti.

## 4. Allineamento

Date comuni (calendari completi, non solo sovrapposizione di giorni con dato):
- US con BOND: 9.799 date, US è contenuta in BOND (0 date di US fuori da BOND, 267 date di BOND fuori da US).
- US con INTL: 7.695 date, INTL è contenuta in US (0 date di INTL fuori da US, 2.104 date di US fuori da INTL).
- US con IRX: 9.763 date (36 date di US fuori da IRX, 748 date di IRX fuori da US).
- US, BOND, IRX insieme: 9.763 righe, dal 1988-01-04 al 2026-11-25.
- US, INTL, BOND, IRX insieme: 7.680 righe, dal 1996-04-29 al 2026-11-25.

Storia comune per un test su indice + obbligazioni + liquidità (US, BOND, IRX): circa 38,9 anni (dal 1988-01-04 al 2026-11-25). Con INTL la storia comune scende a circa 30,6 anni (dal 1996-04-29).

Nota da codice (non da dati): `assemble()` in `research/robustezza_strategie.py` righe 160-171 allinea le serie sui giorni di US con un riempimento in avanti (`ffill(limit=5)`) e scarta le righe prima della prima data di ciascuna serie. Il calendario comune usato dagli script è quindi quello di US.

## 5. Anomalie

Nessuna data duplicata. Nessuna data non leggibile. Date in ordine crescente.

Valori nulli (righe vuote per colonna, nel file intero): US 751, INTL 2.855, BOND 484, IRX 39. Le righe vuote in US, INTL e BOND sono concentrate prima della prima data di ciascuna serie. Per US, nel periodo tra prima e ultima data non ci sono righe vuote (0).

Valori negativi o zero:
- IRX, 7 righe, dal 2020-03-19 al 2020-03-27, valori tra -0,028 e -0,105 (il minimo è -0,105 il 2020-03-26). Nessun valore non positivo nelle altre colonne.

Salti giornalieri superiori al 15%: nessuno in nessuna serie.

Salti giornalieri massimi (per riferimento, senza spiegazione):
- US: -11,98% il 2020-03-16; +11,58% il 2008-10-13; +10,79% il 2008-10-28.
- INTL: +12,14% il 2008-10-13; +11,93% il 2008-10-28; -10,37% il 2020-03-12.
- BOND: +4,22% il 1987-10-22; +1,95% il 2022-11-10; -1,68% il 2020-03-17.
- IRX: +0,85 punti % il 2008-09-19; -0,84 punti % il 2008-09-17; -0,67 punti % il 2007-08-20.
