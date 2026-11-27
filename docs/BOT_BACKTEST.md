# Backtest del bot "Rimbalzo nel trend" (demo)

Generato da `scripts/bot_backtest.py` il 2026-11-27 12:48. Dati: snapshot `snapshot-20261127`, ultima barra completa 2026-11-26. Ogni numero viene dal run: non è scritto a mano.

## 1. Esito

**FAIL**

**Il demo è solo una prova tecnica del percorso degli ordini: non è una prova che la strategia guadagni.**

Criteri non superati: 1a, 1b, 3.

Margine allo 0,35% a giro (scenario base): addestramento: +0.225% netto a trade, -0.018% oltre lo stesso ETF per gli stessi giorni, +108.05 EUR in 163 trade; test: +0.298% netto a trade, +0.047% oltre lo stesso ETF per gli stessi giorni, +130.05 EUR in 146 trade.

Il vantaggio rispetto al mercato a questi costi è nullo o troppo piccolo per essere distinto dal caso: in termini pratici, con costi dello 0,35% a giro il margine è praticamente zero.

## 2. Criteri di accettazione

Scenario base (0,35% a giro), interruttore spento, parametri scelti sull'addestramento. Il criterio 9 usa lo stress (0,40%).

| # | Criterio | Misurato | Soglia | Superato |
|---|---|---|---|---|
| 1a | Sopra il mercato, per trade: rendimento netto meno stesso ETF per gli stessi giorni | addestr. -0.018%; test +0.047% | > 0 in addestramento e in test | NO |
| 1b | Sopra il mercato, portafoglio: CAGR netto del bot contro mercato a pari esposizione | addestr. bot 1.29% vs mercato 1.43%; test bot 2.10% vs mercato 1.64% | bot > mercato a pari esposizione in addestramento e in test | NO |
| 2 | Stabilità anno per anno (walk-forward): anni positivi, anno peggiore, somma senza il migliore | 7 anni positivi su 10; peggiore -41.57 EUR; somma senza il migliore +54.43 EUR | anni positivi >= 6; anno peggiore >= -60 EUR; somma senza l'anno migliore > 0 | SI |
| 3 | Drawdown massimo | addestr. 10.94%; test 6.30% | <= 10% in addestramento e in test | NO |
| 4 | Numero minimo di trade | addestr. 163; test 146 | >= 100 in addestramento e in test | SI |
| 5 | Profit factor in test | test 1.33 | >= 1.3 | SI |
| 6 | Batte il caso: percentile del risultato di test tra i bot casuali | percentile 87.5 | >= 75 | SI |
| 7 | Ampiezza: strumenti con almeno 5 trade in test e risultato netto positivo | 6 positivi su 10 strumenti con almeno 5 trade (60%) | >= 60% positivi | SI |
| 8 | Robustezza dei parametri: combinazioni della griglia positive in addestramento | 8 positive su 9 | >= 6 positive | SI |
| 9 | Tenuta allo stress: risultato netto in EUR con i costi di stress (0,40% a giro) | addestr. +90.68 EUR; test +73.44 EUR | > 0 in addestramento e in test | SI |

### Criteri 1-8 con costi di stress (0,40% a giro), solo informazione

Stessi parametri; anno per anno con le scelte fatte nello scenario base; il criterio 6 rifà i bot casuali con questi costi. Non è un giudizio.

| # | Criterio | Misurato | Soglia | Superato |
|---|---|---|---|---|
| 1a | Sopra il mercato, per trade: rendimento netto meno stesso ETF per gli stessi giorni | addestr. -0.054%; test -0.082% | > 0 in addestramento e in test | NO |
| 1b | Sopra il mercato, portafoglio: CAGR netto del bot contro mercato a pari esposizione | addestr. bot 1.09% vs mercato 1.45%; test bot 1.21% vs mercato 1.67% | bot > mercato a pari esposizione in addestramento e in test | NO |
| 2 | Stabilità anno per anno (walk-forward): anni positivi, anno peggiore, somma senza il migliore | 7 anni positivi su 10; peggiore -75.26 EUR; somma senza il migliore -5.96 EUR | anni positivi >= 6; anno peggiore >= -60 EUR; somma senza l'anno migliore > 0 | NO |
| 3 | Drawdown massimo | addestr. 11.27%; test 9.31% | <= 10% in addestramento e in test | NO |
| 4 | Numero minimo di trade | addestr. 163; test 146 | >= 100 in addestramento e in test | SI |
| 5 | Profit factor in test | test 1.17 | >= 1.3 | NO |
| 6 | Batte il caso: percentile del risultato di test tra i bot casuali | percentile 82.0 | >= 75 | SI |
| 7 | Ampiezza: strumenti con almeno 5 trade in test e risultato netto positivo | 6 positivi su 10 strumenti con almeno 5 trade (60%) | >= 60% positivi | SI |
| 8 | Robustezza dei parametri: combinazioni della griglia positive in addestramento | 8 positive su 9 | >= 6 positive | SI |

### Criteri 1-8 con costi ottimistici (0,10% a giro), solo informazione

Stessi parametri; anno per anno con le scelte fatte nello scenario base; il criterio 6 rifà i bot casuali con questi costi. Non è un giudizio.

| # | Criterio | Misurato | Soglia | Superato |
|---|---|---|---|---|
| 1a | Sopra il mercato, per trade: rendimento netto meno stesso ETF per gli stessi giorni | addestr. +0.246%; test +0.219% | > 0 in addestramento e in test | SI |
| 1b | Sopra il mercato, portafoglio: CAGR netto del bot contro mercato a pari esposizione | addestr. bot 2.70% vs mercato 1.36%; test bot 3.22% vs mercato 1.58% | bot > mercato a pari esposizione in addestramento e in test | SI |
| 2 | Stabilità anno per anno (walk-forward): anni positivi, anno peggiore, somma senza il migliore | 7 anni positivi su 10; peggiore -48.91 EUR; somma senza il migliore +165.43 EUR | anni positivi >= 6; anno peggiore >= -60 EUR; somma senza l'anno migliore > 0 | SI |
| 3 | Drawdown massimo | addestr. 8.25%; test 6.83% | <= 10% in addestramento e in test | SI |
| 4 | Numero minimo di trade | addestr. 163; test 146 | >= 100 in addestramento e in test | SI |
| 5 | Profit factor in test | test 1.52 | >= 1.3 | SI |
| 6 | Batte il caso: percentile del risultato di test tra i bot casuali | percentile 62.5 | >= 75 | NO |
| 7 | Ampiezza: strumenti con almeno 5 trade in test e risultato netto positivo | 7 positivi su 10 strumenti con almeno 5 trade (70%) | >= 60% positivi | SI |
| 8 | Robustezza dei parametri: combinazioni della griglia positive in addestramento | 9 positive su 9 | >= 6 positive | SI |

## 3. Risultati per periodo e scenario

Addestramento 2013-01-01 - 2020-12-31; test 2021-01-01 - 2026-11-26. Ogni periodo parte da 1.000 EUR.

| Scenario | Periodo | Trade | Vincenti | Attesa/trade | Oltre mercato/trade | Profit factor | P&L EUR | CAGR | Max DD | Esposizione media | CAGR mercato | CAGR mercato a pari esposizione |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| BASE | addestr. | 163 | 67.5% | +0.225% | -0.018% | 1.25 | +108.05 | +1.29% | 10.94% | 14.3% | +9.75% | +1.43% |
| BASE | test | 146 | 66.4% | +0.298% | +0.047% | 1.33 | +130.05 | +2.10% | 6.30% | 16.4% | +9.89% | +1.64% |
| STRESS | addestr. | 163 | 66.9% | +0.189% | -0.054% | 1.21 | +90.68 | +1.09% | 11.27% | 14.5% | +9.75% | +1.45% |
| STRESS | test | 146 | 65.8% | +0.169% | -0.082% | 1.17 | +73.44 | +1.21% | 9.31% | 16.6% | +9.89% | +1.67% |
| OPTIMISTIC | addestr. | 163 | 71.2% | +0.490% | +0.246% | 1.60 | +237.45 | +2.70% | 8.25% | 13.6% | +9.75% | +1.36% |
| OPTIMISTIC | test | 146 | 69.9% | +0.470% | +0.219% | 1.52 | +205.48 | +3.22% | 6.83% | 15.8% | +9.89% | +1.58% |

Il mercato è un paniere a pesi uguali degli stessi ETF, ribilanciato ogni mese, senza costi. "A pari esposizione" lo scala per la quota media del budget che il bot ha tenuto investita.

## 4. Parametri scelti

Scelti sull'addestramento con costi base, media con le combinazioni vicine: **bb_k = 1.8**, **sl_atr = 3.0**.

- File congelato prima del test: `C:\Users\gaiak\.tradingagents\bot\selezione.json` (riprodotta: ricalcolo identico alla scelta congelata).
- Impronta dei dati di addestramento: `fe40c73160579dcb939d5f49c508a1983419e27301abe0df0035c826c3093e07`.

| bb_k | stop ATR | Trade | P&L EUR | Attesa/trade | Profit factor | Max DD | Media dei vicini EUR | Ammessa (>=100 trade) |  |
|---|---|---|---|---|---|---|---|---|---|
| 1.8 | 2.0 | 177 | +107.18 | +0.202% | 1.24 | 8.81% | +106.97 | si |  |
| 1.8 | 2.5 | 170 | +117.39 | +0.233% | 1.26 | 9.05% | +108.24 | si |  |
| 1.8 | 3.0 | 163 | +108.05 | +0.225% | 1.25 | 10.94% | +109.28 | si | **scelta** |
| 2.0 | 2.0 | 160 | +105.12 | +0.219% | 1.25 | 9.76% | +69.82 | si |  |
| 2.0 | 2.5 | 154 | +98.21 | +0.213% | 1.23 | 10.36% | +74.32 | si |  |
| 2.0 | 3.0 | 146 | +113.49 | +0.259% | 1.30 | 11.09% | +77.94 | si |  |
| 2.2 | 2.0 | 117 | -11.02 | -0.021% | 0.97 | 9.26% | +48.59 | si |  |
| 2.2 | 2.5 | 112 | +2.07 | +0.012% | 1.01 | 11.24% | +56.05 | si |  |
| 2.2 | 3.0 | 109 | +28.43 | +0.089% | 1.08 | 10.75% | +60.55 | si |  |

## 5. Anno per anno (walk-forward ancorato)

Per ogni anno la scelta usa solo gli anni precedenti (dal 2013), poi si applica all'anno senza guardarlo. Costi base, tranne le due colonne finali.

| Anno | Parametri scelti | Trade | P&L base EUR | Max DD | P&L stress EUR | P&L ottimistico EUR | Note |
|---|---|---|---|---|---|---|---|
| 2017 | k 1.8, stop 3.0 | 25 | +50.34 | 1.05% | +46.96 | +68.96 | scelta senza minimo trade |
| 2018 | k 1.8, stop 3.0 | 16 | +8.74 | 2.73% | +6.86 | +21.31 |  |
| 2019 | k 1.8, stop 3.0 | 19 | -41.21 | 6.52% | -42.32 | -25.76 |  |
| 2020 | k 1.8, stop 3.0 | 22 | +3.51 | 7.44% | +1.04 | +21.31 |  |
| 2021 | k 1.8, stop 3.0 | 29 | +26.36 | 3.26% | +15.00 | +40.57 |  |
| 2022 | k 1.8, stop 2.0 | 8 | -9.25 | 3.21% | -10.22 | -3.07 |  |
| 2023 | k 1.8, stop 3.0 | 21 | +15.51 | 3.29% | +12.63 | +31.67 |  |
| 2024 | k 1.8, stop 3.0 | 37 | +72.02 | 3.14% | +67.56 | +101.01 |  |
| 2025 | k 1.8, stop 3.0 | 22 | +42.01 | 4.76% | +39.35 | +59.35 |  |
| 2026 | k 1.8, stop 3.0 | 30 | -41.57 | 7.42% | -75.26 | -48.91 | anno parziale |

## 6. Per strumento, uscite e scarti

### Addestramento (costi base)

| Strumento | Trade | Rendimento netto medio | P&L EUR |
|---|---|---|---|
| CNDX.L | 20 | +0.091% | +3.68 |
| CSPX.L | 29 | +0.544% | +47.30 |
| EIMI.L | 14 | +0.241% | +10.11 |
| EUNA.DE | 2 | +0.207% | +1.24 |
| EXS1.DE | 20 | -0.151% | -9.06 |
| EXSA.DE | 18 | +0.245% | +13.23 |
| IGLN.L | 20 | +0.703% | +42.21 |
| IWDA.AS | 16 | +0.443% | +21.28 |
| VGWD.DE | 4 | +0.027% | +0.32 |
| XY4P.DE | 20 | -0.370% | -22.27 |

Motivi di uscita: media 72, stop 37, target 46, tempo 8.

Segnali scartati dal portafoglio: correlazione 226, posti 32, salto in apertura 2.

### Test (costi base)

| Strumento | Trade | Rendimento netto medio | P&L EUR |
|---|---|---|---|
| CNDX.L | 19 | -1.050% | -59.96 |
| CSPX.L | 13 | +0.966% | +37.64 |
| EIMI.L | 21 | +0.068% | +4.17 |
| EUNA.DE | 4 | -0.313% | -3.75 |
| EXS1.DE | 20 | +1.217% | +73.01 |
| EXSA.DE | 16 | -0.220% | -10.60 |
| IGLN.L | 13 | +0.949% | +37.00 |
| IUSN.DE | 12 | -0.168% | -6.05 |
| IWDA.AS | 8 | +1.435% | +34.44 |
| VGWD.DE | 12 | +0.905% | +32.54 |
| XY4P.DE | 8 | -0.350% | -8.40 |

Motivi di uscita: fine periodo 2, media 58, stop 34, target 46, tempo 6.

Segnali scartati dal portafoglio: correlazione 116, posti 94, salto in apertura 2.

## 7. Controllo del caso

200 bot casuali sul periodo di test (costi base): comprano un ribasso nel trend (chiusura sotto la media a 20 e sopra la media a 200) con la stessa frequenza dei segnali veri per strumento, stesse uscite, taglia e costi.

| Scenario | Minimo EUR | Mediana | 75° perc. | 90° perc. | Massimo | Bot EUR (test) | Percentile del bot |
|---|---|---|---|---|---|---|---|
| BASE | -87.68 | +45.53 | +100.77 | +143.56 | +233.43 | +130.05 | 87.5 |
| STRESS | -119.89 | +11.86 | +54.93 | +102.47 | +221.76 | +73.44 | 82.0 |
| OPTIMISTIC | +45.85 | +188.43 | +230.94 | +278.48 | +402.69 | +205.48 | 62.5 |

Il percentile conta i casuali sotto il bot, con i pari merito a metà.

## 8. Sensibilità (solo informazione, non decide nulla)

| Variante | Periodo | Trade | P&L EUR | Max DD | Nota |
|---|---|---|---|---|---|
| senza filtri (riferimento) | addestr. | 163 | +108.05 | 10.94% |  |
| interruttore acceso (sblocco dopo 20 giorni) | addestr. | 161 | +94.58 | 12.10% | 1 blocchi (2019-09-13) |
| filtro VIX > 30 (chiusura del giorno precedente) | addestr. | 154 | +110.66 | 7.30% | 12 giorni con segnale bloccato |
| senza filtri (riferimento) | test | 146 | +130.05 | 6.30% |  |
| interruttore acceso (sblocco dopo 20 giorni) | test | 146 | +130.05 | 6.30% | 0 blocchi |
| filtro VIX > 30 (chiusura del giorno precedente) | test | 141 | +78.20 | 7.49% | 9 giorni con segnale bloccato |

## 9. Costi veri misurati su eToro

Misurati con l'endpoint eToro dei costi ipotetici (demo, 27 novembre 2026, acquisto da 350 $). Fonte: `docs/BOT_READINESS.md`, sezione 6.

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
| SXR8.DE | SXR8.DE | 0,9991 | 0,011 | 0,300 | commissione fissa 1 $: scartato |
| IS3N.DE | IS3N.DE | 0,9990 | 0,055 | 0,340 | commissione fissa 1 $: scartato |
| PPFB.DE | PPFB.DE | 1,0000 | 0,031 | 0,303 | commissione fissa 1 $: scartato |
| VUSA.NV | VUSA.AS | 0,9986 | 0,029 | 0,306 | commissione fissa 1 $: scartato |
| WGLD.L | WGLD.L | 0,9994 | 0,036 | 0,306 | commissione fissa 1 $: scartato |
| EXIE.DE | EXSA.DE | 0,1219 | 0,103 | 0,091 | prezzo diverso: altro strumento, scartato |

Ricarico di eToro e di cambio: zero su tutti. Costo notturno: zero (strumenti reali). Gli strumenti scelti sono reali, frazionabili, con minimo 10 $.

Commissione (`docs/BOT_SPEC.md`, sezione 8): il what-if stima una `transactionFee` dello 0,15% per lato quando l'ordine non indica il tipo di regolamento (è il caso del broker per gli strumenti offerti solo come reali), e nessuna commissione se indica `settlementType: "real"`. Su una posizione demo vera (CSPX.L, 100 $) all'apertura le commissioni erano 0,0; non sappiamo ancora se compaiono alla chiusura (posizione lasciata aperta di proposito). Per questo lo scenario base assume la commissione dello 0,15% per lato (0,35% a giro con lo slippage), lo stress 0,40%, e lo 0,10% è solo informativo (commissione assente).

## 10. Tasse

Con un'aliquota del 26% sui guadagni (nessuna imposta sulle perdite, nessun riporto): test +130.05 EUR lordi -> +96.24 EUR dopo le tasse; addestramento +108.05 EUR -> +79.96 EUR.

## 11. Limiti di questi numeri

- La regola è stata scelta **dopo** che la ricerca aveva già visto anche il 2021-2026: il periodo di test non è davvero "nuovo". L'unico dato nuovo sarà il demo.
- Il backtest riempie gli ordini all'apertura di Yahoo; il bot vero eseguirà tra le 09:15 e le 10:30, con una dispersione di prezzo non modellata (in media zero, ma è rumore in più).
- Dati Yahoo corretti per i dividendi (`auto_adjust`): non coincidono esattamente con i prezzi che eToro mostra; le barre di un listing possono avere errori che non vedo.
- Cambio: i listing in dollari si convertono con il cambio EUR/USD di chiusura di Yahoo, senza margine prudenziale e senza spread di cambio; segnali, stop e target restano nel prezzo in dollari.
- IUSN, VGWD ed EUNA hanno storia breve (dal 2017-2018): pesano poco sull'addestramento.
- Stop e target sono simulati con massimo e minimo della barra; se nella stessa barra si toccano entrambi vince lo stop (prudente). Lo stop eToro reale può scattare con uno scivolamento diverso.
- Le tasse non sono nei criteri; il margine a 0,35% a giro è piccolo rispetto all'incertezza dei costi veri.

## Dati di controllo

| Strumento | Valuta | Prima barra | Ultima barra | Barre | Massima variazione giornaliera |
|---|---|---|---|---|---|
| IWDA.AS | EUR | 2012-01-02 | 2026-11-26 | 3812 | 8.9% (2020-03-12) |
| CSPX.L | USD | 2012-01-03 | 2026-11-26 | 3764 | 9.3% (2020-03-12) |
| CNDX.L | USD | 2012-01-03 | 2026-11-26 | 3759 | 9.0% (2020-03-12) |
| EIMI.L | USD | 2014-05-30 | 2026-11-26 | 3160 | 12.3% (2020-03-12) |
| EXS1.DE | EUR | 2012-01-02 | 2026-11-26 | 3781 | 12.1% (2020-03-12) |
| EXSA.DE | EUR | 2012-01-02 | 2026-11-26 | 3781 | 12.3% (2020-03-12) |
| IUSN.DE | EUR | 2018-04-26 | 2026-11-26 | 2181 | 11.1% (2020-03-12) |
| VGWD.DE | EUR | 2017-10-26 | 2026-11-26 | 2306 | 9.5% (2020-03-12) |
| IGLN.L | USD | 2012-01-03 | 2026-11-26 | 3766 | 8.5% (2013-04-15) |
| EUNA.DE | EUR | 2017-11-21 | 2026-11-26 | 2289 | 2.5% (2020-03-17) |
| XY4P.DE | EUR | 2012-01-02 | 2026-11-26 | 3783 | 7.0% (2020-03-12) |

Tempo di calcolo: 29.7 minuti. Risultati JSON in `C:\Users\gaiak\.tradingagents\bot\backtest`.
