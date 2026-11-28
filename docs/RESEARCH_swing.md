# Ricerca swing trading: esito del primo giro (2026-11-27)

**Esito: NESSUNA FAMIGLIA PROMOSSA (esito nullo). L'holdout 2020-2026 non e' stato aperto.**
Nessun bot swing viene specificato. Nessun ordine, nemmeno demo, e' stato toccato.

## Cosa e' stato fatto

- Protocollo congelato prima di ogni calcolo: `docs/PREREG_SWING.md`
  (sha256 `f405afb8...262f`, in `docs/PREREG_SWING.sha256`). 5 famiglie x 8 varianti = **N = 40** prove,
  2 controlli (C1 ingresso casuale, C2 buy&hold equiripartito), 3 blocchi di dati
  (addestramento 2006-2014, convalida 2015-2019, holdout 2020-2026 mai letto).
- Universo: 51 azioni USA, 11 ETF settoriali, 16 ETF indice/paese/materie, 11 UCITS (solo informativi).
  Dati Yahoo adjusted, snapshot `~/.tradingagents/ricerca/swing/snapshot-20261127/`.
- Costi del caso decisivo: 200 EUR a posizione, 5 posizioni, commissione $2 per lato sulle azioni
  (1,91% a giro), ETF come CFD circa 0,39%.
- Due revisioni indipendenti Opus prima del giro: la prima ha trovato un difetto bloccante (F3 e F4
  non filtravano l'universo ETF) e tre rilievi alti, la seconda due rilievi alti (apertura impossibile
  dell'holdout con gli UCITS, numero del giro azzerabile). Tutti corretti prima di vedere un risultato.
- Giro n. 1 reale: 57 minuti, 6 processi. Risultati: `~/.tradingagents/ricerca/swing/giri/20261127-173232/`
  (`report.md`, `metriche.json`, `selezione.json`).

## Risultato

Per la variante scelta di ogni famiglia (solo sull'addestramento) falliscono quasi tutti i cancelli G1-G10:

| Famiglia | Scelta | Sharpe add. / conv. | Cancelli superati |
|---|---|---|---|
| F1 pullback nel trend | F1-4 | -0,18 / -0,85 | solo G1 (numero di trade) |
| F2 Donchian | F2-8 | -0,23 / -0,34 | solo G1 |
| F3 ipervenduto ETF + VIX | F3-3 | -0,05 / -0,48 | solo G1 |
| F4 rotazione per momentum (ETF) | F4-8 | +0,54 / -0,41 | solo G1 |
| F5 inversione di breve | F5-2 | -0,71 / -0,57 | solo G1 |

Benchmark: SPY Sharpe 0,56. Il Sharpe deflazionato e' 0,000 per tutte le 40 prove, il reality check e lo SPA
non rifiutano (p SPA = 1,000).

- **F4 e' l'unica che non perde**: rotazione settimanale degli ETF sopravvive (1000 -> 1991 EUR in 14 anni nel
  caso decisivo), ma l'edge dell'addestramento (Sharpe 0,54) sparisce in convalida (-0,41) ed e' sotto SPY
  (0,56). Non batte il caso (C1 p = 0,135), non regge i vicini a +-20% e i 5 sfasamenti del calendario.
- **F1, F2, F5 su azioni singole** (e F3 in parte): il capitale scende da 1000 a circa 90 EUR in 2-4 anni e
  la strategia smette di operare, perche' sotto una certa soglia non si puo' aprire una posizione da 200 EUR
  piu' commissione. Per questo molte configurazioni diverse mostrano lo stesso rendimento annuo (-6,4 / -6,5%).
  **Va letto come effetto dei costi fissi su un conto da 1000 EUR, non come giudizio sul segnale**: con $1 di
  commissione o posizioni da 400 EUR alcune varianti sono positive in sensibilita' (per esempio F2-8 con
  P400: +1015 EUR), ma restano lontane dai cancelli.

## Conclusione per l'utente

1. Non c'e' evidenza di un vantaggio swing netto dei costi, su questo universo e con 1000 EUR, ne' per
   azioni singole ne' per ETF. Il risultato nullo e' un esito valido del protocollo.
2. Il vincolo piu' forte e' il conto piccolo: la commissione fissa sulle azioni rende lo swing su singoli
   titoli non praticabile sotto circa 400-500 EUR a posizione. Questo vale a prescindere dal segnale.
3. L'unica famiglia che merita attenzione e' F4 (rotazione ETF), ma non supera SPY ne' il caso.

## Limiti e rilievi aperti

- Survivorship: i titoli sono quelli sopravvissuti, risultati su azioni "ottimistici" (e sono comunque negativi).
- Holdout non vergine: il 2016-2026 era gia' stato guardato in ricerche precedenti; resterebbe solo il test in avanti.
- Rilievi BASSA aperti dalle revisioni: L1-L4, N6-N9, N11, N12; parziali M2, L5, L6. Nessuno puo' gonfiare i risultati.
  M2 (C1 e strumenti non ancora ammissibili) e L7 (reality check un po' troppo severo, circa 7%) sono dichiarati.
- La prova di trasferibilita' sugli UCITS (G4) e' informativa e si calcola solo nel giro dell'holdout, mai aperto.
- Non modellati: tasse italiane, cambio EUR/USD realizzato, liquidita' intraday.
- Il dato NVDA +31,5% del 2026-11-23 e' un dato reale di Yahoo non verificato altrove (fuori da addestramento e convalida).
- Un giro in piu' costerebbe prove in piu' (2.8): ogni altra variante o parametro va deciso con un nuovo prereg.
- Non eseguiti per questo esito: replica indipendente (Fable) e red team, perche' non ci sono finaliste da replicare.

## Tentativi falliti

### Strategie (giro n. 1, tutte e 40 fallite)
- **F1 pullback nel trend, F2 Donchian, F5 inversione di breve:** nessuna variante supera lo Sharpe di SPY né il caso. Su azioni singole il capitale scende sotto la soglia operativa in 2-4 anni.
- **F3 ipervenduto ETF con VIX:** Sharpe negativo in addestramento per tutte le varianti; la migliore (F3-3) perde anche in convalida.
- **F4 rotazione ETF:** unica con rendimento positivo, ma Sharpe in convalida −0,41 e sotto SPY. Fallisce G2, G3, G4, G5, G9 e G10 (sfasamenti del calendario).
- **Nessuna variante** passa il reality check (p SPA = 1,000) né il Sharpe deflazionato (0,000).

### Errori di processo trovati e corretti prima del giro
Il giro è stato lanciato solo dopo queste correzioni, perché ogni giro extra conta come prove in più (2.8).
- **B1 (bloccante):** F3 e F4 non filtravano l'universo ETF e avrebbero comprato anche titoli singoli e UCITS. Trovato dalla prima revisione.
- **A1:** il benchmark C2 non richiedeva un universo esplicito, quindi per le azioni era più debole.
- **A2:** DSR e reality check accettavano un numero di prove diverso da 40.
- **A3:** i parametri non erano sovrascrivibili, quindi i vicini ±20% non si potevano calcolare.
- **A4:** mancava l'orchestratore.
- **M1:** il cancello dell'holdout era più debole del protocollo.
- **N1 (seconda revisione):** con l'universo completo l'holdout non si sarebbe mai aperto, per le impronte degli UCITS.
- **N2:** un giro interrotto o con un altro registro tornava a "giro n. 1" e lasciava congelare codice diverso.
- **N3, N4:** nessun hash dello snapshot e del codice nei file congelati.
- **N5:** mancava la prova di trasferibilità su UCITS.
- **N10:** l'hash cambiava con i terminatori di riga tra sistemi.
- Il lint ha trovato 3 errori di stile in `swing_data.py` che il primo report del Sonnet non riportava: corretti con `ruff --fix`.

### Tentativi tecnici e limiti dell'ambiente
- **Limite di utilizzo Opus:** la seconda revisione si è fermata per il limite di 5 ore. Ripresa con lo stesso agente, senza rifare il lavoro.
- **Test:** la suite completa del progetto ha 4 fallimenti (`tests/test_trendbot_*`), tutti del lavoro trendbot di un'altra sessione. Nessun test swing fallisce.
- **Ruff:** resta 1 errore preesistente (I001 in `tests/test_bollinger_bounce.py`, già nel commit 75961a0), non dovuto al lavoro swing.
- **Pyright e pytest-cov** non sono installati: tipi e copertura non verificati.

Revisioni: `docs/REVISIONE_SWING.md`, `docs/REVISIONE_SWING_2.md`.
