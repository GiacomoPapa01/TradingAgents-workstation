# Verifica del bot "Rimbalzo nel trend" (demo)

Data e ora: 2026-11-27, dalle 13:01 alle 13:28 (ora locale). Pytest e backtest sono stati eseguiti in parallelo. Nessuna chiamata LLM, nessuna chiamata a eToro, nessun comando `esegui` o `decidi`.

## Riepilogo

| Verifica | Esito |
|---|---|
| Suite di test (pytest) | PASS: 2615 passed, 0 failed, 2 skipped |
| Ruff (bot, broker, quant, scripts/bot_backtest.py, tests) | FAIL: 1 finding, pre-esistente, in `tests/test_bollinger_bounce.py`; nessun finding nei file bot/broker/quant |
| Backtest riprodotto (selezione congelata) | SI |
| Numeri identici a `docs/BOT_BACKTEST.md` | SI (differiscono solo data di generazione e tempo di calcolo) |
| Esito della strategia nel backtest | FAIL (criteri 1a, 1b, 3 non superati) |
| CLI smoke test (`--help`, `stato`) | SI (exit code 0 entrambi) |

Il FAIL del backtest è l'esito della strategia, già documentato. La verifica del codice e della riproducibilità è riuscita.

## 1. Suite di test

Comando: `.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`
Esito: exit code 0.

Riga finale:
`2615 passed, 2 skipped, 19 warnings, 73 subtests passed in 529.68s (0:08:49)`

Test saltati:
- `tests\test_bedrock_provider.py:74`: could not import 'langchain_aws' (pacchetto non installato)
- `tests\test_deepseek_reasoning.py:209`: DEEPSEEK_API_KEY not set (or placeholder); skipping live API call

Nessun fallimento, quindi nessun re-run singolo.

## 2. Ruff

Comando: `.venv\Scripts\python.exe -m ruff check tradingagents/bot tradingagents/broker tradingagents/quant scripts/bot_backtest.py tests`
Esito: exit code 1, "Found 1 error" (fixable con `--fix`, non applicato).

Finding (pre-esistente, fuori dai file del bot):
- `I001` Import block is un-sorted or un-formatted, `tests\test_bollinger_bounce.py:7:1`

Il file è committato in `75961a0` e non risulta modificato nel working tree. Non è stato corretto, perché la verifica non modifica altri file.

## 3. Backtest

Comando: `.venv\Scripts\python.exe scripts\bot_backtest.py --out C:\Users\gaiak\AppData\Local\Temp\claude\7d11a0cf796bd67c\ec0b91d9-a3b8-498e-92b8-7f462c853997\scratchpad\verifica_backtest.md` (senza `--refresh` e senza `--force`).
Esito: exit code 0. Tempo di calcolo: 26m28s (26.4 minuti nel report).

Riga di riproducibilità (copiata dal log):
`[13:02:08] scelta: {'bb_k': 1.8, 'sl_atr': 3.0} (31 s) - file: riprodotta: ricalcolo identico alla scelta congelata`

Esito (copiato dal log): `ESITO: FAIL`.
File congelato: `C:\Users\gaiak\.tradingagents\bot\selezione.json`.
Risultati JSON: `C:\Users\gaiak\.tradingagents\bot\backtest\risultati-20261127-132801.json`.
Report prodotto: `C:\Users\gaiak\AppData\Local\Temp\claude\7d11a0cf796bd67c\ec0b91d9-a3b8-498e-92b8-7f462c853997\scratchpad\verifica_backtest.md`.

## 4. Confronto con docs/BOT_BACKTEST.md

Confronto con `diff` tra il report appena generato e `docs/BOT_BACKTEST.md`. Le differenze sono solo due righe:
- riga 3: data di generazione `2026-11-27 13:28` (nuovo) contro `2026-11-27 12:48` (documento)
- riga 239: tempo di calcolo `26.4 minuti` (nuovo) contro `29.7 minuti` (documento)

Tutto il resto è identico: esito FAIL, criteri 1a-9 (base, e le sezioni di stress e ottimistici), tabella per periodo e scenario, parametri scelti, anno per anno, controllo del caso, sensibilità, costi eToro e limiti.

Tabella per periodo e scenario (copiata dal report):

| Scenario | Periodo | Trade | Vincenti | Attesa/trade | Oltre mercato/trade | Profit factor | P&L EUR | CAGR | Max DD | Esposizione media | CAGR mercato | CAGR mercato a pari esposizione |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| BASE | addestr. | 163 | 67.5% | +0.225% | -0.018% | 1.25 | +108.05 | +1.29% | 10.94% | 14.3% | +9.75% | +1.43% |
| BASE | test | 146 | 66.4% | +0.298% | +0.047% | 1.33 | +130.05 | +2.10% | 6.30% | 16.4% | +9.89% | +1.64% |
| STRESS | addestr. | 163 | 66.9% | +0.189% | -0.054% | 1.21 | +90.68 | +1.09% | 11.27% | 14.5% | +9.75% | +1.45% |
| STRESS | test | 146 | 65.8% | +0.169% | -0.082% | 1.17 | +73.44 | +1.21% | 9.31% | 16.6% | +9.89% | +1.67% |
| OPTIMISTIC | addestr. | 163 | 71.2% | +0.490% | +0.246% | 1.60 | +237.45 | +2.70% | 8.25% | 13.6% | +9.75% | +1.36% |
| OPTIMISTIC | test | 146 | 69.9% | +0.470% | +0.219% | 1.52 | +205.48 | +3.22% | 6.83% | 15.8% | +9.89% | +1.58% |

Scenari: BASE 0,35% a giro, STRESS 0,40%, OTTIMISTICO 0,10% (in tabella `OPTIMISTIC`). Tutti i valori sopra sono identici a `docs/BOT_BACKTEST.md`.

## 5. CLI smoke test (senza rete)

Cartella dati: `TRADINGAGENTS_BOT_DIR=C:\Users\gaiak\AppData\Local\Temp\claude\7d11a0cf796bd67c\ec0b91d9-a3b8-498e-92b8-7f462c853997\scratchpad\bot_home_1795780920` (nuova).

- `.venv\Scripts\python.exe -m tradingagents.bot --help`: exit code 0. Prime righe: `usage: python -m tradingagents.bot [-h] comando ...`, poi la descrizione "Bot demo "Rimbalzo nel trend" su ETF UCITS", elenco dei comandi `decidi`, `esegui`, `stato`, `riattiva`.
- `.venv\Scripts\python.exe -m tradingagents.bot stato`: exit code 0. Output:
  - `Stato del bot (solo conto demo)`
  - `Posizioni del bot: 0`
  - `Esposizione: 0.00 EUR su 1000 EUR`
  - `Risultato realizzato: +0.00 EUR`
  - `Interruttore: non attivo`
  - `Ultima decisione serale: mai`

Osservazione: nell'output di `--help` la lettera accentata di "modalità" risulta come carattere di sostituzione (`modalit�`). Il testo è scritto con una codifica che il terminale non legge correttamente. Non blocca nulla, ma andrebbe sistemato.

## 6. Verdetto e criteri (copiati dal run, scenario base, interruttore spento)

Esito: **FAIL**. Criteri non superati: 1a, 1b, 3. La nota del report: il demo è solo una prova tecnica del percorso degli ordini, non una prova che la strategia guadagni.

| # | Criterio | Misurato | Soglia | Superato |
|---|---|---|---|---|
| 1a | Sopra il mercato, per trade | addestr. -0.018%; test +0.047% | > 0 in addestramento e in test | NO |
| 1b | Sopra il mercato, portafoglio: CAGR | addestr. bot 1.29% vs mercato 1.43%; test bot 2.10% vs mercato 1.64% | bot > mercato in addestramento e in test | NO |
| 2 | Stabilità anno per anno | 7 anni positivi su 10; peggiore -41.57 EUR; somma senza il migliore +54.43 EUR | anni positivi >= 6; peggiore >= -60 EUR; somma senza il migliore > 0 | SI |
| 3 | Drawdown massimo | addestr. 10.94%; test 6.30% | <= 10% in addestramento e in test | NO |
| 4 | Numero minimo di trade | addestr. 163; test 146 | >= 100 in addestramento e in test | SI |
| 5 | Profit factor in test | test 1.33 | >= 1.3 | SI |
| 6 | Batte il caso (percentile) | percentile 87.5 | >= 75 | SI |
| 7 | Ampiezza: strumenti positivi | 6 positivi su 10 strumenti con almeno 5 trade (60%) | >= 60% positivi | SI |
| 8 | Robustezza dei parametri | 8 positive su 9 | >= 6 positive | SI |
| 9 | Tenuta allo stress (0,40%) | addestr. +90.68 EUR; test +73.44 EUR | > 0 in addestramento e in test | SI |

## 7. Limiti della verifica

- La riproducibilità è verificata sul confronto dei numeri stampati e del file di report, non su un confronto bit a bit dei JSON.
- I criteri di stress e ottimistici non sono stati ricopiati qui: sono identici a `docs/BOT_BACKTEST.md` per il confronto `diff` sopra.
- Il tempo di calcolo (26.4 minuti) è diverso dal run precedente (29.7 minuti); la differenza non incide sui numeri.
