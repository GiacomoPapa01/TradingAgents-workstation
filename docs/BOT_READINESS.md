# Readiness check del bot (Bollinger bounce, ETF UCITS, demo eToro)

Data: 2026-11-27. Verifica eseguita senza chiamate LLM, senza API a pagamento, senza ordini e senza contatto con eToro. Nessun file del repo è stato modificato, tranne questo report. Lo script di supporto è in `C:\Users\gaiak\AppData\Local\Temp\claude\7d11a0cf796bd67c\ec0b91d9-a3b8-498e-92b8-7f462c853997\scratchpad\yf_check.py`.

## Riepilogo

| Voce | Stato | Note |
|---|---|---|
| Chiavi eToro demo | PRESENTI dal 27/11 | Mancanti al primo controllo; aggiunte dall'utente il 27/11 e verificate in sola lettura (sezione 6). |
| Dati Yahoo UCITS | C'È, con 1 ticker sotto soglia e 1 da verificare | MEUD.PA ha 709 barre. CSNDX.MI ha un salto di +34% nel 2012. |
| Test baseline | PASS | 1696 passed, 0 failed, 2 skipped. |
| Ruff (quant, broker) | PASS | All checks passed. |
| Supporto SL/TP nel broker | MANCA | Ordini solo a mercato, solo acquisto, leva 1, senza SL e senza TP. |

Blocchi:
- **Fasi 1-3 (simulazione):** nessun blocco. Dati Yahoo, indicatori Bollinger e test sono disponibili. Serve solo decidere come trattare MEUD.PA e CSNDX.MI.
- **Fase 4 (demo eToro):** blocco. Mancano le chiavi `ETORO_API_KEY` e `ETORO_USER_KEY`. Anche lo stop loss e il take profit non sono supportati dal broker.

Test demo eToro non eseguibile: mancano chiavi. Questo non blocca le fasi di simulazione.

## 1. Chiavi in `.env`

Comandi eseguiti (solo nomi, nessun valore stampato):

- `grep -oE '^[A-Za-z_][A-Za-z0-9_]*=' .env | sed 's/=$//'` restituisce 17 nomi: OPENAI, ANTHROPIC, GOOGLE, XAI, DEEPSEEK, DASHSCOPE (2), ZHIPU (2), MINIMAX (2), OPENROUTER, MISTRAL, MOONSHOT, GROQ, NVIDIA, FRED. Tutti i nomi sono `*_API_KEY` tranne FRED_API_KEY, che è anch'esso una chiave. Nessun `ETORO_*`.
- `.env.example` contiene le stesse chiavi LLM. Le righe eToro sono commentate (`#ETORO_API_KEY=` e altre).

Nomi che il codice si aspetta (da `tradingagents/broker/etoro.py` e `tradingagents/broker/orders.py`, funzione `desk_from_env`):

| Variabile | Presente in `.env` | Valore non vuoto |
|---|---|---|
| `ETORO_API_KEY` | No | No |
| `ETORO_USER_KEY` | No | No |
| `ETORO_ENV` (demo/real, default demo) | No | No |
| `ETORO_ALLOW_REAL_TRADING` (opzionale, deve essere 1) | No | No |
| `ETORO_MAX_ORDER_USD` (opzionale, default 500) | No | No |
| `ETORO_ALLOW_CFD` (opzionale) | No | No |

Verifica del valore senza stamparlo: `grep -cE '^ETORO_API_KEY=.+' .env` restituisce 0. Lo stesso vale per `ETORO_USER_KEY`.

## 2. Dati Yahoo giornalieri (25 UCITS + contesto)

Comando: `.venv\Scripts\python.exe -I yf_check.py` (da radice repo), con `yf.download(..., start="2012-01-01", interval="1d", auto_adjust=True, group_by="ticker")`. Yahoo ha risposto al primo tentativo, nessun throttling. Nessun errore su stderr.

| Ticker | Primo | Ultimo | Barre | NaN close | Vol=0 | Max move % | Data max move |
|---|---|---|---|---|---|---|---|
| AGGH.MI | 2019-06-12 | 2026-11-27 | 1896 | 0 | 15 | 2.26 | 2020-03-23 |
| CSNDX.MI | 2012-01-02 | 2026-11-27 | 3776 | 0 | 40 | 34.21 | 2012-03-13 |
| CSSPX.MI | 2012-01-02 | 2026-11-27 | 3782 | 0 | 8 | 8.11 | 2020-03-24 |
| EIMI.MI | 2014-07-24 | 2026-11-27 | 3096 | 0 | 6 | 11.25 | 2020-03-12 |
| EUNL.DE | 2012-01-02 | 2026-11-27 | 3782 | 0 | 22 | 9.65 | 2020-03-12 |
| EXS1.DE | 2012-01-02 | 2026-11-27 | 3781 | 0 | 6 | 12.15 | 2020-03-12 |
| EXSA.DE | 2012-01-02 | 2026-11-27 | 3781 | 0 | 6 | 12.26 | 2020-03-12 |
| IS3N.DE | 2014-06-11 | 2026-11-27 | 3165 | 0 | 9 | 11.86 | 2020-03-12 |
| IUSN.DE | 2018-04-26 | 2026-11-27 | 2181 | 0 | 4 | 11.13 | 2020-03-12 |
| IWDA.AS | 2012-01-02 | 2026-11-27 | 3812 | 0 | 1 | 8.93 | 2020-03-12 |
| MEUD.PA | 2024-02-19 | 2026-11-27 | 709 | 0 | 1 | 5.27 | 2025-04-07 |
| PHAU.MI | 2012-01-02 | 2026-11-27 | 3784 | 0 | 7 | 8.53 | 2013-04-15 |
| SGLD.MI | 2014-11-28 | 2026-11-27 | 3016 | 0 | 6 | 6.70 | 2026-02-03 |
| SWDA.MI | 2012-01-02 | 2026-11-27 | 3782 | 0 | 126 | 9.09 | 2020-03-12 |
| SXR8.DE | 2012-01-02 | 2026-11-27 | 3782 | 0 | 154 | 8.55 | 2020-03-24 |
| SXRV.DE | 2012-01-02 | 2026-11-27 | 3782 | 0 | 260 | 7.96 | 2020-03-24 |
| VAGF.DE | 2019-06-18 | 2026-11-27 | 1895 | 0 | 33 | 3.16 | 2020-03-12 |
| VEUR.AS | 2013-05-21 | 2026-11-27 | 3460 | 0 | 12 | 11.41 | 2020-03-12 |
| VHYL.MI | 2019-01-18 | 2026-11-27 | 1996 | 0 | 8 | 12.08 | 2020-03-12 |
| VUAA.MI | 2019-05-14 | 2026-11-27 | 1917 | 0 | 186 | 9.75 | 2020-01-16 |
| VUSA.MI | 2019-01-18 | 2026-11-27 | 1995 | 0 | 6 | 8.41 | 2020-03-24 |
| VWCE.DE | 2019-07-29 | 2026-11-27 | 1865 | 0 | 3 | 9.41 | 2020-03-12 |
| VWCE.MI | 2020-01-14 | 2026-11-27 | 1748 | 0 | 9 | 7.76 | 2020-03-12 |
| XDWD.DE | 2014-08-15 | 2026-11-27 | 3117 | 0 | 13 | 10.10 | 2020-03-12 |
| XGLE.DE | 2012-01-02 | 2026-11-27 | 3782 | 0 | 7 | 4.44 | 2020-03-12 |
| ^VIX | 2012-01-03 | 2026-11-27 | 3751 | 0 | 3751 | 115.60 | 2018-02-05 |
| ^STOXX50E | 2012-01-03 | 2026-11-27 | 3737 | 0 | 407 | 12.40 | 2020-03-12 |

Problemi da segnalare:

- **MEUD.PA: 709 barre (sotto 1000).** Storia dal 2024-02-19. Non basta per SMA 200 con due sotto-periodi divisi a fine 2020, perché il periodo fino al 2020 non esiste. Il ticker va escluso o trattato a parte.
- **CSNDX.MI: salto di +34.21% il 2012-03-13.** È un movimento incompatibile con un ETF indicizzato. Probabile errore di prezzo o dato storico non adjusted nel feed Yahoo. Va controllato prima di usare la serie.
- **VWCE.MI: storia dal 2020-01-14.** Ha 1748 barre, quindi supera la soglia, ma il sotto-periodo fino a fine 2020 contiene solo circa un anno di barre. Va tenuto presente per lo split.
- **Ultimo bar = 2026-11-27 (data odierna) per tutti i ticker.** Questo può essere un bar parziale o intraday, non il bar di chiusura. Non è dato stale, ma va verificato prima di usare il bar di oggi.
- **Volume zero:** per gli ETF è raro e segnala poca liquidità o giorni senza scambi (IWDA.AS, EXS1, EXSA, EIMI, IUSN, VHYL e altri hanno 1-9 giorni). Non è un blocco. Per ^VIX e ^STOXX50E il volume non esiste come concetto (indici).
- **^VIX: salto di +115% il 2018-02-05.** È il movimento reale del 5 febbraio 2018 (Volmageddon). Non è un errore di dato.

Tutti gli altri ticker hanno almeno 1000 barre, nessun NaN nei close e data di ultimo bar coerente.

## 3. Test baseline e ruff

Comando: `.venv\Scripts\python.exe -m pytest -q -x --no-header -p no:cacheprovider` (timeout 10 minuti, eseguito in background, circa 179 s).

Risultato: `1696 passed, 2 skipped, 19 warnings, 73 subtests passed in 178.40s`. Esito PASS, nessun fallimento.

Skip:
- `tests\test_bedrock_provider.py:74`: manca `langchain_aws`.
- `tests\test_deepseek_reasoning.py:209`: `DEEPSEEK_API_KEY` non impostata.

Comando: `.venv\Scripts\python.exe -m ruff check tradingagents/quant tradingagents/broker`. Risultato: `All checks passed!`, exit 0.

## 4. Building block esistenti

| File | Esiste | Righe | Note |
|---|---|---|---|
| `tradingagents/quant/engine.py` | Sì | 557 | |
| `tradingagents/quant/costs.py` | Sì | 59 | |
| `tradingagents/quant/indicators.py` | Sì | 420 | Ha `sma`, `bollinger`, `atr`. Ha anche `ema`, `rsi`, `macd`, `stochastic`, `donchian`, `adx`, `roc`, `momentum`, `obv`, `zscore`, `rolling_high`, `rolling_low`, `crossover`, `crossunder`, `realized_volatility`, `compute`, `describe`. |
| `tradingagents/broker/orders.py` | Sì | 1315 | Vedi sotto. |
| `tests/test_bollinger_bounce.py` | Sì | 182 | |

Ricerca in `tradingagents/broker/orders.py`:
- `confirm_word`: presente. Il valore è `"COMPRA"` per l'apertura e `"CHIUDI"` per la chiusura. Il token di conferma è `confirm_token`, presente nel flusso a due passi (`submit` e `submit_close`).
- `stop_loss`, `take_profit`, `StopLossRate`, `TakeProfitRate`: assenti nel broker. Il docstring dichiara "Only one kind of order exists here: buy, at market, leverage 1, no stop loss, no take profit". Il messaggio all'utente dice "senza stop loss e senza take profit".
- `demo`: presente. `environment` può essere `demo` o `real`. Con `real` servono `ETORO_ALLOW_REAL_TRADING=1`. Con `demo` il messaggio dice "denaro virtuale".

Conseguenza: il bot può solo acquistare a mercato. Per la strategia Bollinger bounce servirà o una regola di uscita gestita dal bot, o un'estensione del broker per SL/TP (da decidere e da testare).

scikit-learn: non installato nel venv (`find_spec('sklearn')` non trovato). Non serve per questo bot.

## 6. Aggiornamento 27/11: chiavi demo e verifica di sola lettura su eToro

L'utente ha messo nel `.env` `ETORO_ENV=demo`, `ETORO_USER_KEY` e
`ETORO_API_KEY` (valori mai stampati). Verifica fatta con uno script di sola
lettura nella cartella temporanea, con un trasporto di rete che blocca
qualunque indirizzo `/execution/`: **nessun ordine inviato**.

- Autenticazione: OK. Permessi della chiave: `trade.demo:read` e
  `trade.demo:write` (più dati di mercato e altri permessi di lettura).
- Liquidità virtuale disponibile sul demo: 7.638,92 $.
- Ricerca degli ETF dell'universo: 61 strumenti trovati; quelli scelti sono
  nella sezione 4 di `docs/BOT_SPEC.md`.
- Costi ipotetici (endpoint what-if, acquisto da 350 $, mattina del 27/11):

| eToro | Serie Yahoo | Prezzo eToro / Yahoo | Spread % | Costo d'ingresso % | Voci |
|---|---|---|---|---|---|
| IWDA.NV | IWDA.AS | 0,9994 | 0,016 | 0,017 | solo spread |
| CSPX.L | CSPX.L | 0,9988 | 0,011 | 0,011 | solo spread |
| CNDX.L | CNDX.L | 0,9984 | 0,026 | 0,026 | solo spread |
| EIMI.L | EIMI.L | 0,9989 | 0,042 | 0,043 | solo spread |
| DAXEX.DE | EXS1.DE | 0,9994 | 0,024 | 0,026 | solo spread |
| SXXPIEX.DE | EXSA.DE | 1,0002 | 0,031 | 0,031 | solo spread |
| IUSN.DE | IUSN.DE | 0,9999 | 0,011 | 0,034 | solo spread |
| VGWD.DE | VGWD.DE | 0,9995 | 0,024 | 0,026 | solo spread |
| IGLN.L | IGLN.L | 0,9996 | 0,018 | 0,017 | solo spread |
| EUNA.DE | EUNA.DE | 0,9999 | 0,043 | 0,040 | solo spread |
| XY4P.DE | XY4P.DE | 1,0001 | 0,034 | 0,023 | solo spread |
| SXR8.DE | SXR8.DE | 0,9991 | 0,011 | 0,300 | commissione fissa 1 $ → scartato |
| IS3N.DE | IS3N.DE | 0,9990 | 0,055 | 0,340 | commissione fissa 1 $ → scartato |
| PPFB.DE | PPFB.DE | 1,0000 | 0,031 | 0,303 | commissione fissa 1 $ → scartato |
| VUSA.NV | VUSA.AS | 0,9986 | 0,029 | 0,306 | commissione fissa 1 $ → scartato |
| WGLD.L | WGLD.L | 0,9994 | 0,036 | 0,306 | commissione fissa 1 $ → scartato |
| EXIE.DE | EXSA.DE | 0,1219 | 0,103 | 0,091 | prezzo diverso: altro strumento → scartato |

Ricarico di eToro e ricarico di cambio: zero su tutti. Costo notturno: zero
(strumenti reali). Tutti gli strumenti scelti sono reali, frazionabili, con
minimo 10 $. 8PSG.DE (oro Invesco) è senza commissione ma la serie Yahoo ha
picchi falsi del 40% nel 2013-2014: scartato a favore di IGLN.L.

Conseguenze: la Fase 4 (demo) non è più bloccata dalle chiavi; resta da fare
l'estensione del broker per stop loss e take profit.

## Azioni consigliate prima della fase 4

1. Creare le chiavi demo eToro (vedi `docs/ETORO_API.md`) e metterle nel `.env` come `ETORO_API_KEY`, `ETORO_USER_KEY`, `ETORO_ENV=demo`. Non stampare i valori.
2. Escludere MEUD.PA dall'universo, o usarlo solo senza SMA 200 con split.
3. Verificare CSNDX.MI (salto del 2012) con una seconda fonte, prima di usare la serie storica.
4. Ricontrollare l'ultimo bar del 2026-11-27 dopo la chiusura dei mercati.
5. Decidere come gestire SL/TP: uscita gestita dal bot oppure estensione del broker.
