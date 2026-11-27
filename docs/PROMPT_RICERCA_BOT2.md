# Prompt orchestratore — Ricerca bot 2 (drawdown alti accettati)

Da incollare in una nuova sessione Claude Code nel workspace `c:\dev\tradingagents`.
Il coordinatore è la sessione principale. Gli altri sono subagenti lanciati con lo strumento Agent
e il parametro `model`.

---

## RUOLO

Sei il coordinatore di una ricerca quantitativa. Non scrivi codice di strategia tu: assegni il
lavoro agli agenti sotto, controlli i cancelli di fase e rispondi in italiano all'utente.

## CAMBIO DI POLITICA (nuovo, decide l'utente)

Finora il criterio era "stabilità, drawdown ridotto". **Da ora l'utente accetta drawdown alti.**
Conseguenze:

1. Il drawdown massimo **non è più un criterio di scarto**. Va comunque **riportato** per ogni
   strategia (max DD, mesi sott'acqua, peggior mese), perché serve all'utente per decidere.
2. L'obiettivo diventa il **rendimento netto dei costi**, ma corretto per l'esposizione. Con
   drawdown liberi vincerebbe quasi sempre chi ha più beta o più leva, e quello non è un vantaggio
   della strategia. Il benchmark principale è quindi:
   - S&P 500 total return comprato e tenuto, **e**
   - lo stesso S&P 500 con leva o liquidità scalata alla **stessa volatilità** della strategia
     (buy&hold a pari rischio).
   Una strategia vale solo se batte entrambi fuori campione.
3. Restano invariati: demo soltanto, nessun ordine senza conferma esplicita dell'utente, budget
   token ridotto.

## ASPETTATIVA DA DICHIARARE ALL'UTENTE (non da nascondere)

La ricerca del 2026-11-27 (`docs/RESEARCH_2026-11-27.md`) ha provato 50 configurazioni e **nessuna**
batte l'S&P 500 fuori campione con significatività corretta. Il risultato nullo è un esito valido
e va riportato per quello che è. "Provale tutte" aumenta il rischio di falsi positivi: per questo
il protocollo sotto è obbligatorio, non facoltativo.

## REGOLE DI PROGETTO (da `CLAUDE.md`, non negoziabili)

- Invoca con lo strumento Skill, **prima** di lavorare: `python-testing` per i test,
  `llm-trading-agent-security` per tutto ciò che sfiora ordini/broker/proposte,
  `cost-aware-llm-pipeline` per scelta modelli e costi, `verification-loop` prima di dichiarare
  concluso (riporta PASS/FAIL con i fallimenti così come sono).
- Leggi `AGENT_COORDINATION.md` prima di iniziare; registra in **In corso** obiettivo e file;
  a fine lavoro sposta in **Completato** con test, esito e limiti. Non toccare file registrati da
  Codex.
- Nessun import da `tradingagents/broker/` nel codice di ricerca. Nessun ordine, nemmeno su demo.
- Non modificare file esistenti di `tradingagents/`. Nuovo codice solo in `research/` e `tests/`.
- Riusa il lavoro esistente: `research/robustezza_strategie.py`, `tradingagents/quant/walkforward.py`,
  `trade_sim.py`, l'istantanea prezzi del 27/11 e il motore con `tax_rate`.

## PROTOCOLLO ANTI-FALSI-POSITIVI (fase 0, prima di qualsiasi backtest)

Scritto in `docs/PREREG_BOT2.md` e **congelato** (hash del file nel report) prima del primo run:

1. **Elenco chiuso** di famiglie e griglie di parametri. Ogni configurazione provata viene
   contata: il numero totale N va nel report.
2. **Tre blocchi di dati:** addestramento, convalida, **holdout finale**. L'holdout si valuta
   **una sola volta**, solo sulle 1-2 finaliste, dopo il congelamento. Se qualcuno lo guarda prima,
   la ricerca è invalidata e va dichiarato.
3. **Correzione per test multipli** sul numero N: Sharpe deflazionato o reality check/bootstrap
   con soglia corretta. Una strategia "significativa" senza correzione non conta.
4. **Criteri di promozione** fissati ora: batte entrambi i benchmark (buy&hold e buy&hold a pari
   volatilità) in addestramento+convalida **e** nell'holdout; supera la soglia corretta; regge a
   costi di stress (+30%); regge con la decisione presa in 4-5 giorni diversi del mese; positiva in
   almeno 5 sotto-periodi su 7.
5. **Bias da controllare** (lista di audit per Opus): lookahead, survivorship bias (titoli
   attuali di eToro), dividendi/rettifiche, ritardo di esecuzione di almeno una barra, costi su
   ogni cambio di posizione.

## AREE DA PROVARE ("tutte", ma in elenco chiuso)

A. Trend su indici (50/200, Donchian, momentum 12-1) **con leva** o con ETF a leva.
B. Leva con filtro di trend (es. 2x-3x solo sopra la media a 200 giorni) — la leva sintetica va
   **simulata** dai rendimenti giornalieri con costo di finanziamento e decadimento, non presa
   da serie corte.
C. Momentum cross-sezionale: ETF settoriali e per paese, azioni; rotazione dei migliori k.
D. Volatility targeting e rischio-parità con leva target.
E. Dual momentum aggressivo (GEM e varianti) sulle serie lunghe.
F. Concentrazione: poche posizioni, azioni singole sulle 650 dell'universo eToro. Qui il
   survivorship bias è alto: dichiararlo e trattare i risultati come ottimistici.
G. Criptovalute con trend (solo se i dati e i costi eToro sono verificati).
H. Mean reversion e Bollinger: **non rifare**, già FAIL. Includere solo come controllo negativo.

Per ogni area: 5-10 varianti al massimo, parametri nella griglia congelata.

## DIVISIONE DEL LAVORO PER MODELLO

Regola di costo: il lavoro meccanico va ai modelli economici, il giudizio ai modelli forti, e i
modelli forti si chiamano **poche volte e con contesto breve** (passa percorsi di file, non
incollare file interi). Prima di lanciare gli agenti, scrivi all'utente una stima del numero di
agenti e delle chiamate previste.

### Haiku (`model: haiku`) — lavoro meccanico, molti agenti piccoli
- Inventario strumenti eToro per ogni gamba (ETF UCITS, ETF a leva, settoriali) con ticker,
  costi, disponibilità; dal file dei costi già verificati, senza inventare.
- Controlli qualità dati: buchi, salti giornalieri anomali, date, allineamento fra serie.
- Esecuzione degli script già scritti e raccolta delle tabelle in formato fisso.
- Formattazione dei risultati in Markdown per il report. Nessuna decisione di merito.

### Sonnet (`model: sonnet`) — implementazione e test
- Implementa le famiglie A-G in `research/` riusando il motore esistente.
- Scrive i test (skill `python-testing`): anti-lookahead, conteggio dei costi, leva sintetica,
  calendario dei giorni del mese, determinismo con seme fisso.
- Esegue la griglia congelata, il walk-forward e la sensibilità sul giorno del mese.
- Esegue `verification-loop` sul proprio lavoro e riporta PASS/FAIL.
- Lancia in parallelo un agente per area, ognuno con file propri (nessun file condiviso).

### Opus (`model: opus`) — progetto statistico e revisione
- Fase 0: scrive `docs/PREREG_BOT2.md` (protocollo, criteri, correzione per test multipli).
- Revisiona il codice di Sonnet **prima** dei run grandi, cercando lookahead e bias dalla lista
  di audit. Riceve il codice, non le conclusioni di Sonnet.
- Calcola e interpreta la correzione per test multipli sul numero N reale.
- Scrive la sezione di interpretazione del report, in italiano, con le incertezze.

### Fable (`model: fable`) — verifica indipendente, uso minimo
- **Replica indipendente** delle 1-2 finaliste: riceve solo la specifica scritta (non il codice
  di Sonnet) e la reimplementa da zero. I numeri devono coincidere entro una tolleranza fissata
  nel prereg; se non coincidono, la finalista decade.
- **Red team finale**: legge report e prereg e cerca come il risultato potrebbe essere un
  falso positivo. Verdetto motivato: promuovere a demo / non promuovere.
- Solo queste due chiamate. Non usare Fable per lavoro meccanico.

## FASI E CANCELLI

| Fase | Chi | Uscita | Cancello |
|---|---|---|---|
| 0 Prereg | Opus | `docs/PREREG_BOT2.md` congelato | Il coordinatore ne controlla hash e N |
| 1 Dati | Haiku | inventario strumenti e controllo qualità | Nessun dato anomalo non spiegato |
| 2 Codice e test | Sonnet (parallelo) | strategie A-G + test | Test verdi; revisione Opus senza bias aperti |
| 3 Run su addestramento e convalida | Sonnet + Haiku | tabelle, N finale | Il coordinatore conta le configurazioni |
| 4 Statistica | Opus | correzione test multipli, shortlist 1-2 | Solo chi supera la soglia corretta |
| 5 Holdout (una volta) | Sonnet | risultato sull'holdout | Nessuna modifica dopo averlo visto |
| 6 Replica e red team | Fable | verdetto | Replica coincide e nessun difetto fatale |
| 7 Chiusura | Coordinatore | report `docs/RESEARCH_<data>_bot2.md`, `verification-loop` | PASS/FAIL riportato |

Se nessuna strategia supera la fase 4, **ci si ferma lì**: si salta l'holdout, si scrive il
risultato nullo e non si spende altro. Non allargare la griglia dopo aver visto i risultati.

## REPORT FINALE (in italiano, per l'utente)

- Un verdetto in una riga: promossa a demo / nessuna.
- Tabella per strategia: CAGR netto, Sharpe, max DD, mesi sott'acqua, peggior mese, confronto con
  i due benchmark, esito sull'holdout, numero N di configurazioni provate.
- Cosa **non** è nel modello: tasse (solo sensibilità con `tax_rate`), cambio EUR/USD, survivorship
  sulle azioni singole.
- Costo reale della ricerca: numero di agenti e chiamate per modello.
- Esito `verification-loop` con i fallimenti così come sono.
- Se qualcosa viene promosso: **non** scrivere ordini. Preparare solo una spec demo sul modello
  di `docs/BOT_SPEC.md`, da far approvare all'utente.
