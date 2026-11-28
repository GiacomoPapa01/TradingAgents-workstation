# Revisione indipendente del codice della ricerca swing

27 novembre 2026. Revisore indipendente (Opus), con un approccio avversariale: per ogni sospetto ho
cercato di dimostrare un errore con un esperimento. Non ho corretto il codice: qui ci sono solo le
segnalazioni.

- **Oggetto**: `research/swing_engine.py`, `research/swing_stats.py`, `research/swing_f1_f2.py`,
  `research/swing_f3_f4.py`, `research/swing_f5_controls.py`. Dei test ho letto solo quello che
  serviva a capire cosa non è coperto.
- **Riferimento**: `docs/PREREG_SWING.md`, congelato. Il suo sha256 (`f405afb8…f262f`) coincide con
  `docs/PREREG_SWING.sha256`, quindi il documento non è stato toccato.
- **Esperimenti**: tutti su dati sintetici costruiti a mano. Gli script non sono nel repo: stanno
  in `C:\Users\gaiak\AppData\Local\Temp\claude\7d11a0cf796bd67c\59f570fa-59c2-4124-92dd-1a2d4f25fd86\scratchpad\`
  (`synth.py`, `exp1_future.py`, `exp2_universe.py`, `exp3_reference.py`, `exp4_stats_null.py`,
  `exp4b_rc_iid.py`, `exp4c_misuse.py`, `exp4d_rc_diag.py`, `exp5_gates_c1_c2.py`). È una cartella
  temporanea: per conservarli vanno copiati altrove.
- **Dati reali**: nessun rendimento, Sharpe o risultato di strategia calcolato. Ho letto solo
  `manifest.json` e `qualita.csv` dello snapshot e le prime e ultime righe di un CSV, per
  controllare il formato.
- **Stato del lavoro**: non esistono ancora `finaliste.json`, giri salvati né un orchestratore dei
  giri. In `~/.tradingagents/ricerca/swing/` c'è solo lo snapshot.

## Rilievi

Gravità: **BLOCCANTE** = può gonfiare i risultati; ALTA; MEDIA; BASSA.

| ID | Gravità | File:riga | Descrizione | Esperimento che lo dimostra | Correzione proposta |
|---|---|---|---|---|---|
| B1 | **BLOCCANTE** | `swing_f3_f4.py:151-163` (`F3Rule.entries`), `:212-222` (`F4Rule.target_set`); `swing_engine.py:444-445, 471` (`load_snapshot` carica di default tutti gli 88 strumenti, G4 compreso) | **F3 e F4 non applicano l'universo U_E.** Scelgono tra tutti gli strumenti che ricevono. `UNIVERSE_E` è definito (riga 42) ma nessuna regola lo usa. F1, F2 e F5 invece filtrano da sole (U_S, U_E, U_A). Un orchestratore che passa a tutte le 40 regole lo snapshot completo di `load_snapshot()`, come per F1, F2 e F5 funziona correttamente, fa ruotare F4 e comprare F3 anche sulle 51 azioni G1, che sono vincitori noti a posteriori, e sugli 11 UCITS G4, sul calendario SPY. Il risultato non è più quello delle prove preregistrate. Il momentum sulle azioni sopravvissute gonfia i numeri, e il C2 su U_E non le contiene. | `exp2_universe.py`: mercato sintetico con 8 azioni G1, 5 ETF G2 e 6 ETF G3. **F4-1: 80 trade su 167 in G1** (AAPL, NVDA, …). F4-7: 50 su 125. F3-3: 9 su 18. A confronto, F1-2 (U_E): 0 trade in G1; F5-1 (U_S): solo G1. | Filtro di universo dentro `F3Rule` e `F4Rule`, come in F1, F2 e F5: `universe=frozenset(UNIVERSE_E)` per default, e `"universe": "U_E"` in `params`. Servono un test (un ticker G1 o G4 nei `frames` non è mai restituito) e un'asserzione nell'orchestratore: `set(trades.ticker) ⊆ universo della configurazione`, per tutte le 40. |
| A1 | ALTA | `swing_engine.py:1191-1202` (`c2_equal_weight_returns`, `universe=None` → tutti i ticker di `data`) | **L'universo predefinito del C2 è "tutto quello che ricevo".** Per le famiglie su azioni (F1 su U_S, F5) il benchmark decisivo contro la survivorship (1.6, punto 1) diventerebbe un paniere di azioni, ETF, obbligazioni, oro e UCITS. È un benchmark molto più debole del C2 sui 51 sopravvissuti, e gonfierebbe G2 e H2 ("batte C2"). Oggi solo `swing_f5_controls.run_controls` passa l'universo giusto (G1). Per F1-F4 non c'è nessun aiuto. | `exp5_gates_c1_c2.py`, E8: con SPY, AAPL, TLT e CSPX.L e senza universo, la media giornaliera del C2 è 0,000351. Sul solo U_S (AAPL) è 0,001194, cioè 3,4 volte di più. | `universe` obbligatorio, senza default. Una funzione `c2_for(config)` che lo deriva dalla configurazione (U_S, U_E, U_A, G4), con un test per ciascuna. |
| A2 | ALTA | `swing_stats.py:72-92` (`deflated_sharpe`), `:142-178` (`reality_check`) | **Il DSR e il reality check non controllano di ricevere le 40 prove.** `deflated_sharpe` calcola V su qualunque `sr_trials` e `reality_check` fa il massimo su qualunque `D`. Se l'orchestratore passa solo le 5 scelte per famiglia (un errore naturale nella fase B), il max-t si fa su 5 serie invece che su 40, e la correzione per test multipli quasi sparisce. | `exp4c_misuse.py`: 40 serie di puro rumore (H0), scelta per famiglia sui primi 9/14, test sul giro intero, 200 ripetizioni. La finalista passa max-t e SPA nell'**8,0%** dei casi con D su 40 serie e nel **33,5%** con D sulle sole 5 scelte. DSR ≥ 0,95: 0,0% contro 0,5%. | `assert len(sr_trials) == N` in `deflated_sharpe` (N = 40, oppure 54 nella sensibilità). Parametro `expected_k=40` con `assert D.shape[0] == expected_k` in `reality_check`. Un test per ciascuno. |
| A3 | ALTA | `swing_f1_f2.py:62-67`; `swing_engine.py:269-277` (`three_down` fisso a 3, `five_day_low` fisso a `rolling(4)`); `swing_f3_f4.py:44-46, 145` (ATR **letterale** 14); `swing_f5_controls.py:42` | **Il cancello G9 (vicini a ±20%, 8.4) non si può calcolare senza cambiare il codice delle regole dopo il congelamento.** Non sono parametri del costruttore: SMA200, SMA5, soglia dell'RSI, numero di ribassi, ATR 14, SMA10 del VIX, finestra del minimo, SMA200 dell'SPY, stop a 3 ATR, SMA200 di F5. Alcuni sono costanti di modulo (si possono solo rattoppare a mano), altri sono numeri scritti nel codice. Il rischio è che G9 venga saltato o calcolato solo sui parametri della griglia, e che passi una candidata fragile. | `exp5_gates_c1_c2.py`, E10: firme dei costruttori (`F1Rule(config_id, trigger, exit_kind, universe_name)`, `F3Rule(config_id, v, trend, H)`, …); `three_down(close)` e `five_day_low(close)` senza parametro; `"close, 14)"` presente nel sorgente di `F3Rule.prepare`. | Parametri del costruttore con i valori del prereg come default, e una tabella dei vicini copiata da 8.4 con un test di uguaglianza, come `test_grid_equals_the_frozen_prereg_document`. Da fare prima della fase B. Le 40 configurazioni restano identiche. |
| A4 | ALTA | assente (nessun `research/swing_run.py`) | **Manca l'orchestratore**, quindi non posso verificare parti che proteggono dai falsi positivi. Oggi non esistono: la scelta per famiglia (5.3, punto 2), i cancelli G1-G10, la scrittura di `finaliste.json` (`freeze_selection`, già importata), `holdout_aperto.json` (5.3, punto 5), il seme di C1 per F1-F4 (c'è solo `c1_seed_key` di F5), il C2 per l'universo giusto (A1), la quota dei vicini, e il controllo "numero di giri = 40 × blocchi" (audit 15). | Revisione del codice (`grep`): nessun chiamante di `freeze_selection`, `deflated_sharpe` o `reality_check` fuori dai test. | Scrivere l'orchestratore con test sintetici di integrazione: universo per configurazione (B1, A1), D e V sulle 40 (A2), semi di 10.6 per tutte e 5 le famiglie, conteggio dei giri. Poi una nuova revisione mirata, breve. |
| M1 | MEDIA | `swing_engine.py:808-809` (`simulate_swing` guarda solo il flag); `:465` e `:423-432` (basta che il file esista, ed è un parametro); `:686-714` (`snapshot_signals`) e `:410` (`read_csv_strict`) senza nessun cancello | **Il cancello dell'holdout è più debole di 5.3, punto 5.** (a) `simulate_swing(..., holdout_unlocked=True)` gira dal 2020 senza `finaliste.json`. (b) `load_snapshot` apre l'holdout con qualunque file esistente passato come `finalists_path` e non ne controlla il contenuto (sha256 del prereg, impronta dei dati). (c) `snapshot_signals` applica una regola a date ≥ 2020 senza flag (lo vieta 0.3). (d) Nessuno scrive `holdout_aperto.json`. I dati arrivano solo dal caricatore, quindi oggi la porta è chiusa. Ma la serratura è una convenzione, non un controllo. | `exp5_gates_c1_c2.py`, E5a: `simulate_swing` con flag e senza finaliste esegue 35 trade dal 2020-01-02 al 2021-06-30. E5b: `load_snapshot(..., finalists_path=manifest.json)` restituisce barre fino al 2021-06-30. E5c: `snapshot_signals` sul 2021-03-01 risponde senza errori. | Un solo cancello, usato anche da `simulate_swing`, `snapshot_signals`, C1 e C2 quando la data finale è ≥ 2020-01-02. Percorso fisso `FINALISTS_PATH` (non un parametro). Validazione del JSON: sha256 del prereg uguale a `PREREG_SWING.sha256`, `data_fingerprint` ricalcolata uguale, al massimo 2 finaliste. Scrittura di `holdout_aperto.json` in modalità "x". |
| M2 | MEDIA | `swing_stats.py:243` (`keep = inside & has[e'] & has[x']`) | **Il C1 sposta trade in finestre in cui lo strumento non era negoziabile per la regola.** Il filtro guarda solo la barra valida, non l'ammissibilità (1.4: 252 barre e 20 M$). Un trade spostato può cadere nel primo anno dopo la quotazione: META 2012-13 (−50% dopo la IPO), V 2008-09 (la crisi), TSLA 2010-11, ABBV, AVGO, XLRE, XLC. Lì la regola reale non poteva entrare. È conforme alla lettera di 6.4, punto 3, ma cambia la composizione del controllo. Se in quei periodi i prezzi sono scesi, il C1 peggiora e p_C1 favorisce la strategia. | `exp5_gates_c1_c2.py`, E7: uno strumento quotato alla seduta 100, con un crollo tra le sedute 150 e 300, è ammissibile solo dalla 351. **249 spostamenti su 297** tengono un ingresso nel periodo non ammissibile. | Non cambia la decisione, perché il prereg è congelato. Si riportano come sensibilità la quota dei trade spostati con ingresso non ammissibile e il p_C1 ricalcolato con `has & eligible` in e'. Se le due versioni portano a conclusioni diverse su G5 o H4, lo si dichiara. |
| L1 | BASSA | `swing_stats.py:245-251` | **Uno spostamento senza nessun trade tenuto (m = NaN) conta come "peggiore del reale".** Questo abbassa p_C1, cioè favorisce la strategia, al contrario di quanto dice l'intestazione del motore ("sempre l'interpretazione più costosa"). Con centinaia di trade su molti strumenti il caso è quasi impossibile. | E6: un solo strumento con dati solo nella prima parte del calendario. 188 spostamenti su 297 senza trade danno **p = 0,0034**, contro **0,0091** sui soli spostamenti validi. | Calcolare p sui soli spostamenti con almeno un trade, R_valido = numero di m(s) non NaN, oppure contare il NaN come ≥. Riportare il numero degli spostamenti vuoti. |
| L2 | BASSA | `swing_engine.py:1221-1230` | **Il C2 parte con pesi a zero e investe solo dal primo fine mese interno al blocco**, per circa 19-20 sedute in liquidità all'inizio di ogni blocco. Per il prereg (2.7) uno strumento entra al primo fine mese dopo l'ammissibilità, che per quasi tutti cade prima del blocco (2005-12-30). L'effetto è piccolo e il segno dipende dal blocco (gennaio 2006 positivo, gennaio 2015 negativo). | E9: il primo rendimento non nullo del C2 arriva solo dopo il primo fine mese del blocco. | Inizializzare i pesi all'ultimo fine mese ≤ inizio del blocco, con l'ammissibilità di quella data. |
| L3 | BASSA | `swing_engine.py:817` e `:643` | **Le serie ausiliarie (VIX, SPY) non si troncano alla fine del blocco**: `_clean_all` taglia solo `data`. La lettera di 3.5 dice di troncare prima degli indicatori. Gli indicatori di F3 sono causali, quindi oggi non cambia nulla (verificato in E1). Resta una fuga potenziale per una regola futura non causale. | `exp1_future.py`: con VIX e SPY alterati dopo X, nessuna differenza prima di X. | `aux = {k: s[s.index <= t1]}` in `simulate_swing` e `snapshot_signals`. |
| L4 | BASSA | nessun codice (1.5, punto 4; audit 4) | **Le correzioni degli scorpori e l'elenco degli eventi controllati non sono nel codice.** `suspicious_jumps` segnala e basta. Da `qualita.csv`, i titoli con scorpori in addestramento e convalida (ABT 2013, HON 2018) non hanno salti oltre il 25% (ABT: massimo 10,9% nel 2020), quindi Yahoo sembra averli già rettificati. | Lettura di `qualita.csv` (solo qualità del dato). | Allegare al report l'elenco degli eventi controllati (audit 4) con l'esito, prima della fase A. |
| L5 | BASSA | `swing_engine.py:819-821` e `:338-364`; `:909`; `:825-830` | Tre scelte, tutte conformi al prereg, da dichiarare con i numeri. (a) L'esclusione per qualità usa le barre di tutto il blocco, comprese quelle successive a t: è un criterio sul dato, ma va registrata prima del giro. (b) Gli stop non si valutano sulle barre non valide (1.5, punto 1): in teoria è ottimistico, quindi va contato quante posizioni attraversano una barra non valida. (c) `excess_ret` e la soglia P\*_exc usano la deriva media dell'intero blocco: solo informativo. | Revisione del codice. | Riportare i conteggi: esclusi per blocco, posizioni su barre non valide, scarti per motivo. |
| L6 | BASSA | `swing_engine.py:77-83`, prereg 1.1 | La lista G1 ha **51** nomi (INTC è il 51°), quindi U_A ne ha 78, non i 50 e 77 della tabella. Il codice usa la lista chiusa per intero, e la scelta è coerente. Va solo dichiarata. | Conteggio della lista. | Dichiarazione nel report. |
| L7 | BASSA | `swing_stats.py:158-178` (metodo di 6.3, implementato fedelmente) | **Il reality check prescritto dal prereg rifiuta un po' più del 5% sotto H0.** ω_k viene dal bootstrap, ma la statistica bootstrap non è studentizzata in ogni replicazione, quindi il rumore di ω̂ non entra nella distribuzione di M\*: con K = 40 il massimo pesca le serie con ω̂ sottostimato. Le formule sono giuste, il difetto sta nel metodo. Nel caso decisivo (T = 3523, L = 20) l'eccesso è piccolo, e G4 è comunque congiunto con il DSR, molto prudente, e con C1. Con L = 60, la sensibilità prevista, la taglia peggiora molto. | `exp4d_rc_diag.py`, 40 serie di rumore iid. Il motore del bootstrap è corretto: con ω vero il rifiuto familywise è 6,3% (T = 1200) e **4,7%** (T = 3523). Con ω stimato, come nel codice e nel prereg: 10,3% (T = 1200) e **6,7%** (T = 3523, B = 1000, 150 ripetizioni, errore standard di circa 2 punti). `exp4b_rc_iid.py` (T = 1200): 11,7% iid, 8,7% con ρ = 0,5, 12,7% con MA(5), **22%** con L = 60. A confronto, P(DSR ≥ 0,95 \| H0) = 0,3% (ρ = 0), 4,3% (ρ = 0,9) e 5,8% (ρ = 0,99) (`exp4_stats_null.py`). | Il prereg è congelato, quindi la soglia non cambia. Nel report va dichiarata la taglia effettiva di G4, intorno al 7% nel caso decisivo. La sensibilità con L = 60 va letta come **meno** severa, non come più prudente. Per una versione futura: bootstrap studentizzato (ω\* ricalcolato in ogni replicazione) o Romano-Wolf. Manca un test di taglia sotto H0: oggi i test provano una sola estrazione di rumore. |

## Cosa ho verificato ed è corretto

- **Nessun lookahead nell'intera catena regola + motore** (`exp1_future.py`). Ho alterato con un
  rumore casuale tutti i prezzi, il VIX e l'SPY dopo una data X. Per tutte le 40 configurazioni,
  e per F4 e F5 anche con lo sfasamento o = 2, sono rimasti identici: il registro giornaliero
  prima di X (equity, cassa, esposizione, posizioni, costi), i trade chiusi prima di X e i segnali
  della chiusura X−1. Nessuna differenza.
- **La contabilità coincide con un simulatore indipendente** (`exp3_reference.py`). Il
  simulatore l'ho scritto io dal solo testo di 3.1-3.5, 4.1, 1.4 e 1.5. Ho fatto 24 scenari
  casuali: modo a segnale e a ribilanciamento; P = 100, 200 e 400 con K = 10, 5 e 2; tutti e 4 gli
  scenari di costo; barre non valide e mancanti; stop in salto e al prezzo; dimensioni ridotte per
  la liquidità (132 trade ridotti in un solo scenario); esclusioni di blocco. Risultato:
  **0 differenze** su elenco dei trade, P&L (1e-9), equity e cassa giornaliere.
- **Esecuzione**: ingresso all'Open di t+1 (o di t+2 con `entry_delay`). Vendite prima degli
  acquisti. Salto oltre lo stop pagato all'Open. Il giorno d'ingresso conta solo Low ≤ stop. Stop
  calcolato dal fill con i costi. Ordine annullato se l'apertura è già oltre lo stop, oppure se in
  t+1 manca la barra (senza riporto). Uscita segnata eseguita alla prima apertura valida. Fine
  blocco alla Close, con i costi.
- **Costi** (4.1, 4.2, 4.4): entrambi i lati, fine blocco compresa. Chi resta in F4 e F5 non
  paga. Commissione fissa 2/1,10 = 1,8182 EUR per lato. 1,91% a giro sull'azione con P = 200,
  0,39% sull'ETF. Formula della liquidità di 3.2. Contabilità a nominale fisso, cassa mai
  negativa.
- **Indicatori** (10.5): causali, calcolati sulle sole barre valide. Le medie di Wilder partono
  dalla prima barra della serie. Il canale di Donchian esclude oggi. Il VIX entra con il valore
  ≤ t (`aux_asof`). Nessuna normalizzazione sull'intero campione nelle regole.
- **Statistiche**: le formule di DSR, PSR, VIF di Bartlett e momenti seguono 6.2 e 6.5. Il
  fattore 2,19 vale per N = 40. Il bootstrap stazionario coincide con la ricorrenza sequenziale di
  10.6, ed è testato. Il max-t e lo SPA seguono 6.3 alla lettera. **Sotto H0 il DSR è
  prudente** (0,3-5,8% di falsi positivi a seconda della correlazione tra le prove).
- **C1** (6.4): S = {252..T−252}, R = min(1000, \|S\|), una sola `rng.choice`, spostamento in
  blocco di tutti i trade, uscita all'Open o alla Close secondo il tipo. I trade reali di
  dimensione ridotta abbassano m_reale, quindi su questo punto il test è prudente.
- **C2**: i pesi decisi alla chiusura del fine mese valgono dal giorno dopo. Nessun lookahead.
  Senza costi.
- **Benchmark**: SPY total return (prezzi rettificati), senza costi né finanziamento. d = r − w·SPY
  con w = sd(r)/sd(SPY). Il confronto tra Sharpe non dipende dalla scala.
- **Semi** (10.6): chiave `[20261127, scopo, famiglia, configurazione, blocco]`; ordine delle
  chiamate rispettato; esecuzione deterministica (iterazioni ordinate, nessun `set` che decida
  l'ordine).
- **Caricatore**: senza flag il taglio è al 2019-12-31. sha256 per file dal manifest. Intestazione e
  date controllate. I CSV finiscono il 2026-11-25. G4 è tagliato all'ultima barra comune.
- **Isolamento**: nessun import da `tradingagents/broker/`, nessuna rete, nessun LLM a runtime.

## Verdetto

**OK per il primo giro: NO, per ora.** Il motore, i costi, l'esecuzione e le statistiche hanno
superato le prove avversariali (nessun lookahead, contabilità identica a un'implementazione
indipendente). Il primo giro, però, non va lanciato finché non sono chiusi:

1. **B1**: filtro U_E dentro F3 e F4, più un'asserzione sull'universo dei trade per tutte le 40.
2. **A1 e A2**: universo del C2 obbligatorio; DSR e reality check che rifiutano un numero di prove
   diverso da 40.
3. **A4**: orchestratore con test sintetici di integrazione, che applichi i punti 1 e 2, i semi
   di 10.6 per tutte le famiglie e il registro dei giri.

Prima della fase B serve A3 (G9 calcolabile). Prima dell'holdout serve M1 (cancello vero). M2 e L7
vanno dichiarati nel report come limiti, con le sensibilità indicate. Sono correzioni piccole:
dopo, basta una revisione breve del solo orchestratore e dei punti B1, A1 e A2.
