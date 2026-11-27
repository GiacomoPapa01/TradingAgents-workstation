# Ricerca bot 2 (drawdown alti accettati): risultato nullo

Data: 27 novembre 2026. Protocollo: `docs/PREREG_BOT2.md` versione 1.1, SHA-256
`62e75a50fb57b029d8a4b8b460b47542f908dc6bd9b697fc5195851d3afc950f` (la 1.0 era `ff99596d…`; unica
modifica: il benchmark a pari volatilità nello scenario CFD, motivo in sezione 0.2 e in
`docs/REVISIONE_BOT2_FASE2.md`). Numeri: `C:\Users\gaiak\.tradingagents\ricerca\bot2\fase34_tabelle.md`
e `fase34_numeri.json`, prodotti da `research/bot2_run.py` in 40 secondi, istantanea dei prezzi con
SHA-256 `41da67d4…f6db`.

## 1. Esito

**Nessuna strategia promossa. Regola di arresto 9.1 scattata: l'holdout (2020-01-02 → 2026-11-25) non è
stato aperto e resta intatto.** Nessun file `bot2_finaliste.json` né `bot2_holdout.json`.

| Famiglia | Esito | Criteri non superati | DSR (soglia 0,95) |
|---|---|---|---|
| A. Trend sull'S&P 500 con leva (9 config.) | candidata non promossa | P2, P5, P6 | 0,19 |
| B. Leva solo sopra la media a 200 giorni (8) | candidata non promossa | P2, P5, P6 | 0,15 |
| D. Volatility targeting e parità di rischio con leva (8) | candidata non promossa | P2, P5 | 0,47 |
| E. Dual momentum (GEM) con leva (8) | candidata non promossa | P2, P5, P6 | 0,29 |
| H. Bollinger, controllo negativo (1) | scartata | tutti | 0,001 |

I controlli di costruzione (G1) e il controllo negativo (G2) sono passati: il motore non crea vantaggi
dal nulla e il Bollinger fallisce come previsto. N usato per la correzione: 78 (28 configurazioni nuove
più le 50 del 27/11); N effettivo 10.

## 2. Cosa è successo davvero

Sulla convalida (2003-2019) tutte le quattro famiglie **battono** sia l'S&P 500 comprato e tenuto sia lo
stesso indice a pari volatilità (P1a, P1b), anche con costi di stress (+30%, P3) e con il giorno di
decisione spostato al 3°, 7°, 11° e 15° giorno di borsa (P4). Walk-forward ancorato:

| Famiglia | CAGR | Volatilità | Sharpe | Calo max | ΔCAGR_b (pt) | k (leva) |
|---|---|---|---|---|---|---|
| A | 19,61% | 36,93% | 0,64 | −50,3% | +4,60 | 2,06 |
| B | 19,22% | 36,51% | 0,63 | −53,9% | +4,28 | 2,03 |
| D | 11,30% | 13,33% | 0,77 | −40,7% | +3,15 | 0,74 |
| E | 23,24% | 41,03% | 0,69 | −55,3% | +7,72 | 2,28 |

Quello che non regge è la **stabilità**:

- **P5 (almeno 5 blocchi su 7 meglio del benchmark): 1/7 per A, 3/7 per B, 4/7 per D, 3/7 per E.**
- **P6 (nessun anno pesa più della metà del vantaggio): fallisce per A, B ed E**, sempre per il 2008.
  Il blocco 3 (che contiene il 2007-09) vale +33,9 pt (A) e +36,3 pt (B) sul benchmark; i blocchi
  successivi sono quasi tutti negativi (per A: blocco 4 −26,1, blocco 6 −6,8, blocco 7 −8,3 pt).
- **P2 (Sharpe deflazionato ≥ 0,95): massimo 0,47 (D).** Anche senza leggerlo come test formale, il
  vantaggio è dentro il rumore che si ottiene provando 78 configurazioni.

Lettura: le regole di trend con leva guadagnano quasi tutto evitando un solo crollo lungo (2007-09) e poi
restano indietro. È lo stesso schema della ricerca del 27/11 e del GEM dopo il 2013. Questo **non** è un
vantaggio che si possa chiamare stabile.

## 3. Per l'obiettivo "stabile, poco drawdown" (obiettivo precedente dell'utente)

La famiglia D è la più vicina: volatilità 13%, Sharpe 0,77 in convalida e il DSR più alto (0,47). Ma
tiene un'esposizione lorda media di 2,79 con leva sulle obbligazioni (finanziamento medio 4,2% l'anno), il
calo massimo è comunque −40,7%, e ribilancia 12 volte l'anno. Non è
"calo piccolo": è un rendimento corretto per il rischio migliore che dipende da leva e da pochi anni.

## 4. Cosa non è nel modello

- **Leva:** nessun ETF a leva verificato su eToro. Il modello base ipotizza un ETF a leva giornaliero con
  spread di finanziamento dell'1%. Lo scenario CFD (ricarico 4,68%) non è un criterio ma decide
  l'implementabilità, e non è stato necessario valutarla perché nessuna famiglia è arrivata all'holdout.
- **Fondi internazionale e obbligazionario:** sono fondi comuni (VGTSX, VBMFX), non strumenti eToro.
- **Tasse italiane (26%), cambio EUR/USD:** non modellati (solo sensibilità informativa nel protocollo).
- **Aree C, F, G** (momentum su settori e paesi, azioni singole, criptovalute): saltate per mancanza di
  dati nell'istantanea e per il survivorship bias; nessun dato nuovo scaricato.
- **Holdout non vergine** per A ed E (il report del 27/11 aveva già mostrato 2020-2026 per le versioni a
  leva 1). Sarebbe stata una prova debole comunque.

## 5. Costo e processo

- Agenti: Opus ×4 interventi (protocollo, revisione, protocollo v1.1, seconda verifica), Sonnet ×6
  (nucleo, 3 gruppi di famiglie, script, correzioni), Haiku ×1 (inventario dati). **Fable non è stato usato**: la replica indipendente e il
  red team sono previsti solo per le finaliste, e non ce ne sono.
- La revisione di Opus ha trovato un errore materiale (benchmark CFD con 1<k<2, +8,4 pt/anno regalati) e
  tre difetti sull'accesso all'holdout e uno sul criterio P3; tutti corretti prima del giro reale. Restano due punti da
  chiudere **solo prima di una futura fase 5**: il file delle finaliste va legato al JSON della fase 4 e le
  funzioni di caricamento prezzi del vecchio modulo vanno vietate nel test statico.
- Nessun ordine, nessun import da `tradingagents/broker/`, nessun LLM a runtime.

## 6. Cosa fare adesso (decisione dell'utente)

Con i dati e il protocollo attuali, **la ricerca finisce qui**: il protocollo vieta di allargare la griglia
o di rileggere i criteri dopo aver visto i risultati. Un nuovo tentativo è lecito solo come nuovo
protocollo, con N che parte da 78 e un'ipotesi diversa; le uniche strade con senso economico sarebbero
nuovi dati (ETF settoriali, paesi, materie prime) o una versione 60/40 con una sola regola di uscita nei
ribassi lunghi, già descritta nel rapporto del 27/11.
