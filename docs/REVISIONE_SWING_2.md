# Seconda revisione indipendente del codice della ricerca swing

27 novembre 2026. Revisore indipendente (Opus), approccio avversariale: per ogni sospetto ho cercato
di dimostrare l'errore con un esperimento sintetico. Non ho corretto il codice: qui ci sono solo le
segnalazioni.

- **Oggetto**: `research/swing_run.py` (orchestratore, nuovo) e le correzioni del giorno in
  `research/swing_engine.py`, `research/swing_stats.py`, `research/swing_f1_f2.py`,
  `research/swing_f3_f4.py` e `research/swing_f5_controls.py` (diff rispetto al commit 622acf6).
- **Riferimento**: `docs/PREREG_SWING.md`, congelato. Lo sha256 (`f405afb8…f262f`) coincide con
  `docs/PREREG_SWING.sha256`.
- **Dati reali**: nessun rendimento, Sharpe o risultato di strategia calcolato. Dello snapshot ho
  letto solo `manifest.json` (chiavi e sha256 del file) e la **colonna delle date** dei CSV UCITS
  intorno al 2019-12-31. L'orchestratore non è stato eseguito sullo snapshot reale.
- **File reali**: `finaliste.json` e `holdout_aperto.json` in `~/.tradingagents/ricerca/swing/` non
  esistono, né prima né dopo (controllato con `Test-Path` e alla fine di ogni esperimento). Gli
  esperimenti sostituiscono le variabili di modulo (`FINALISTS_PATH`, `HOLDOUT_OPENED_PATH`,
  `LEDGER_PATH`, `RUNS_DIR`) con cartelle temporanee.
- **Suite**: i 469 test `tests/test_swing_*.py` passano (4 min 33 s). Ruff è pulito sui file swing.
  Pyright non è installato.

### Esperimenti (tutti su dati sintetici, cartella temporanea, da copiare altrove se servono)

- E0, utilità comuni: `C:\Users\gaiak\AppData\Local\Temp\claude\7d11a0cf796bd67c\59f570fa-59c2-4124-92dd-1a2d4f25fd86\scratchpad\rv2_common.py`
- E1, G4 e apertura dell'holdout: `C:\Users\gaiak\AppData\Local\Temp\claude\7d11a0cf796bd67c\59f570fa-59c2-4124-92dd-1a2d4f25fd86\scratchpad\rv2_e1_g4_holdout.py`
- E2, conteggio dei giri e `congela`: `C:\Users\gaiak\AppData\Local\Temp\claude\7d11a0cf796bd67c\59f570fa-59c2-4124-92dd-1a2d4f25fd86\scratchpad\rv2_e2_repeat.py`
- E3, vicini a ±20%: `C:\Users\gaiak\AppData\Local\Temp\claude\7d11a0cf796bd67c\59f570fa-59c2-4124-92dd-1a2d4f25fd86\scratchpad\rv2_e3_neighbors.py`
- E4, snapshot e codice non legati: `C:\Users\gaiak\AppData\Local\Temp\claude\7d11a0cf796bd67c\59f570fa-59c2-4124-92dd-1a2d4f25fd86\scratchpad\rv2_e4_snapshot_code.py`
- E5, fuga verso la scelta e 1 contro 2 processi: `C:\Users\gaiak\AppData\Local\Temp\claude\7d11a0cf796bd67c\59f570fa-59c2-4124-92dd-1a2d4f25fd86\scratchpad\rv2_e5_selection_leak.py`
- E6, confini dei cancelli, DSR a mano, A1/A2/B1/M1, apertura parziale: `C:\Users\gaiak\AppData\Local\Temp\claude\7d11a0cf796bd67c\59f570fa-59c2-4124-92dd-1a2d4f25fd86\scratchpad\rv2_e6_gates_gate.py`
- E7, regressione delle regole rispetto a HEAD: `C:\Users\gaiak\AppData\Local\Temp\claude\7d11a0cf796bd67c\59f570fa-59c2-4124-92dd-1a2d4f25fd86\scratchpad\rv2_e7_regression.py`
- E8, G2 con lo Sharpe del C2 non definito: `C:\Users\gaiak\AppData\Local\Temp\claude\7d11a0cf796bd67c\59f570fa-59c2-4124-92dd-1a2d4f25fd86\scratchpad\rv2_e8_g2_nan.py`

## Rilievi nuovi

Gravità: **BLOCCANTE** = può gonfiare i risultati o aprire l'holdout prima del tempo; ALTA; MEDIA;
BASSA. **Nessun rilievo è BLOCCANTE**: non ho trovato una via per leggere barre dal 2020-01-02 senza
`finaliste.json`, né un cancello con una soglia o un confine sbagliati.

| ID | Gravità | File:riga | Descrizione | Esperimento che lo dimostra | Correzione proposta |
|---|---|---|---|---|---|
| N1 | ALTA | `swing_engine.py:688-693` (G4 tagliato all'ultima barra comune), `:472-474` e `:542-553` (impronte per strumento), `:704-705`; `swing_run.py:1103` | **Con l'universo di default, che contiene G4, l'holdout non si apre mai.** Il 31/12/2019 Xetra era chiusa, Londra e Amsterdam no. Nello snapshot reale i `.DE` non hanno la barra 2019-12-31, i `.L` e `.AS` sì (verificato sulle sole date). Con l'holdout chiuso `load_snapshot` taglia tutto G4 al 2019-12-30, quindi l'impronta congelata di CSPX.L, IWDA.AS, EIMI.L, CNDX.L e IGLN.L non contiene il 31/12. All'apertura G4 è tagliato nel 2026: quelle serie contengono il 31/12/2019, l'impronta (finestra 2005-01-03 → 2019-12-31) non coincide e `open_holdout` solleva `HoldoutLocked`. Il comando `holdout` fallisce sempre. È una regressione della correzione M1. Non fa vedere nulla in anticipo, ma va corretta **prima del primo giro**: dopo, ogni modifica al codice cambia `code_sha256`, e `congela` rifiuta il giro di selezione. | E1: con CSPX.L e EXS1.DE (senza il 31/12) l'apertura con `load_snapshot` e con `run_holdout` dà `HoldoutLocked: CSPX.L: i dati non coincidono con l'impronta di finaliste.json`. La controprova senza G4 si apre. I test non lo vedono perché l'universo piccolo non contiene G4. | Calcolare le impronte sulle barre ≤ 2019-12-31 **prima** del taglio comune G4 (o limitarle a G1-G3, che sono gli strumenti della selezione), e confrontare all'apertura con la stessa regola. Serve un test con due UCITS con festività diverse. |
| N2 | ALTA | `swing_run.py:294-296` (`previous_rounds`), `:811-818`, `:948-953` (la riga `giro_selezione` si scrive solo alla fine), `:985-1024` (`run_congela` non legge il registro), `:1312` (`--registro`) | **Il conteggio dei giri di selezione (2.8, audit 15) si aggira, e `congela` non lo controlla.** (a) Un giro interrotto dopo la fase 1 ha già scritto su disco i trade e le metriche di tutte le 40 configurazioni, ma non lascia la riga `giro_selezione`: il giro successivo torna a essere il n. 1, senza `--giro-ripetuto`. (b) Con un altro `--registro`, o un altro profilo utente (`Path.home()`), il giro è di nuovo il n. 1. (c) `congela` accetta un giro n. 2 anche se il registro dice che il giro n. 1 aveva un altro codice. Il prereg chiede di aggiungere a N ogni altro giro, ma il codice impone N = 40. Così un giro rifatto dopo aver visto i risultati e cambiato una regola si congela come se fosse l'unico: falsi positivi per tentativi. Non succede da solo: serve un secondo giro con codice diverso. | E2: (a) giro interrotto con 120 registri di trade e 120 metriche già su disco, 0 righe `giro_selezione`, il giro dopo è il n. 1. (b) Con un altro registro è il n. 1. (c) `congela` scrive `finaliste.json` per un giro n. 2, con il giro n. 1 registrato con codice `aaaa…`. | Scrivere una riga `giro_selezione_avviato`, con `code_sha256` e impronta dei dati, **prima** di calcolare qualsiasi risultato, e contare quelle. Per i giri non `--piccolo` usare solo il registro fisso (`LEDGER_PATH`, niente `--registro`). In `congela`, rifiutare se il giro non è nel registro fisso, o se un giro precedente non piccolo ha un `code_sha256` o un'impronta dei dati diversi. Poiché N non può cambiare, quel caso va rifiutato e dichiarato. |
| N3 | MEDIA | `swing_engine.py:671-681` (`verify` confronta i CSV solo con il manifest della stessa cartella); `swing_run.py:204-217` (`conforme_prereg`), `:930-944` (`selezione.json`) | **Lo snapshot non è congelato.** L'intestazione del prereg chiede di registrare lo sha256 di `manifest.json` insieme a quello del prereg, ma non è registrato da nessuna parte: nel repo non c'è e il codice non lo verifica. `conforme_prereg` non controlla `snapshot`, `tickers` né `verify`. `selezione.json` non salva l'impronta dei dati e `congela` non la ricalcola. Un altro snapshot coerente con sé stesso (CSV corretti a mano e manifest rifatto, oppure un nuovo scaricamento) passa selezione, `congela` e holdout. Lo stesso vale per un giro non `--piccolo` con un sottoinsieme di strumenti. `data_fingerprint` non copre Volume, che decide validità e liquidità. | E4 (a): uno snapshot B con XLK ×1,25 nel 2010-2012 e il manifest rifatto passa `congela` e apre l'holdout. E2 (c): un giro con 12 strumenti, non `--piccolo`, dà `conforme_prereg() == []`. | Registrare ora lo sha256 del manifest. Quello che ho letto è `296af297c59d1483b98817645b82ee94994006d22b777a4250d8ea760ad5521d`, da confermare da parte del coordinatore. Verificarlo in `load_snapshot` per i giri non piccoli e salvarlo in `selezione.json` e `finaliste.json`. `conforme_prereg` deve controllare `tickers == default_universe()`, `verify`, lo snapshot e il manifest. `congela` deve ricalcolare l'impronta e confrontarla con quella del giro. |
| N4 | MEDIA | `swing_engine.py:490-509` (`extra` contiene solo il prereg e le impronte); `swing_run.py:1073-1093` (`run_holdout`) | **`finaliste.json` non è legato al codice né al giro di selezione, e `run_holdout` non controlla le impostazioni.** Dopo `congela` si può cambiare la logica di una regola: finché `params` resta uguale, l'holdout gira. `run_holdout` non chiama `conforme_prereg`: via API accetta date dei blocchi diverse dal prereg, holdout compreso. Inoltre, una volta aperto l'holdout, una finalista si può risimulare quante volte si vuole leggendo i CSV direttamente: `require_holdout_open` lo permette e non lascia traccia. Il registro del bot 2 annotava già la stessa lezione ("legare il file delle finaliste al JSON della fase 4"). | E4 (b): `finaliste.json` non contiene `code_sha256`. Con un codice diverso (simulato), `run_holdout` gira e registra `cccccccc` contro `a49b6272` della selezione. E4 (a): `run_holdout` gira con blocchi non conformi (`conforme_prereg` = "date dei blocchi diverse da 5.1"). | Mettere in `finaliste.json` `code_sha256`, `run_dir`, lo sha256 di `selezione.json` e lo sha256 del manifest. `run_holdout` rifiuta un codice diverso, salvo un percorso esplicito "difetto del motore" che salva il diff (5.3, punto 5), e chiama `conforme_prereg`. Registrare in `holdout_aperto.json`, o in un registro, ogni simulazione dell'holdout. |
| N5 | MEDIA | `swing_run.py:1151` (nota "Prova su G4 … non eseguita"); prereg 5.3 punto 5 e 5.4 | **Manca la prova di trasferibilità su G4.** Il prereg mette "la prova su G4" tra le cose che l'unico giro dell'holdout deve calcolare, oltre alla convalida 2015-2019. Dopo l'apertura `load_snapshot` rifiuta una seconda apertura, quindi la parte holdout della prova andrebbe persa per sempre. La prova è informativa e non decide, ma l'omissione viola il protocollo dell'unico giro. Implementarla richiede anche di passare l'universo G4 alle regole (F3/F4 filtrano U_E per default) e di adattare `assert_trades_in_universe`, il C2 su G4 e il calendario `CSPX.L`. Anche questa parte tocca il codice, quindi va fatta prima del primo giro (vedi N1). | Revisione del codice: nessun giro con `calendar_key="CSPX.L"` né con l'universo G4 in `swing_run.py`. Con il codice attuale la prova si scontrerebbe anche con N1. | Aggiungere a `run_holdout` (e alla selezione, per la convalida 2015-2019) i giri G4 delle finaliste su ETF (F1 su U_E, F2, F3, F4): costi UCITS, benchmark CSPX.L, C2 su G4, VIX e SPY alla data ≤ t. |
| N6 | BASSA | `swing_engine.py:1203` (`raw[:K]`); `swing_run.py:561-566` | **Vicino degenere: k = 6 con K = 5** (F4-3/4/7/8, F5-3/4/7/8). Il motore compra solo i primi K, quindi il vicino k = 6 è identico al centro. G9 diventa di fatto 5 vicini su 6, perché quello degenere passa sempre se il centro ha P&L > 0. È coerente con 3.2, ma non è dichiarato. | E3: F4-3, F4-7 e F5-3 con k = 6 danno un registro dei trade **identico** al centro (187 e 127 trade per F4). | Segnare il vicino come "degenere: identico al centro" nel risultato di G9 e nel report. Il prereg non si cambia. |
| N7 | BASSA | `swing_engine.py:657-667`, `:585-589` | **L'unica apertura si può consumare con una data parziale.** `load_snapshot(end="2020-01-02", holdout_unlocked=True)` scrive `holdout_aperto.json` e restituisce una sola barra del 2020. Dopo, l'apertura completa è rifiutata per sempre. Il file non registra il taglio. Non anticipa nulla, ma può bruciare l'holdout. | E6: apertura con `end="2020-01-02"` (1 barra 2020 di SPY); il file ha solo `config_ids, finalists_sha256, fingerprint, opened, prereg_sha256`; l'apertura completa dopo dà `HoldoutAlreadyOpened`. | All'apertura accettare solo `end=None` / `LAST_BAR`. Registrare in `holdout_aperto.json` il taglio e l'elenco degli strumenti. |
| N8 | BASSA | `swing_engine.py:661`, `:907`, `:1016`; `swing_run.py:356-357` | **Il confine è su `HOLDOUT_START` (2020-01-02), non su `SELECTION_END` (2019-12-31).** Una barra datata 2020-01-01 passa senza cancello, nel caricatore, nel simulatore e in `_assert_pre_holdout`. Nello snapshot reale nessuno strumento caricato ha una barra il 1/1/2020 (USA, Londra, Xetra ed Euronext chiusi; ce l'ha `EURUSD_X`, che non si carica), quindi oggi non cambia nulla. | E6: con dati sintetici che contengono il 2020-01-01, `load_snapshot(end="2020-01-01")` e `simulate_swing(end="2020-01-01")` lo usano senza flag. | Cancello su `> SELECTION_END`. |
| N9 | BASSA | `swing_engine.py:1536-1537`; `swing_run.py:609-610` | **G2 non è prudente se lo Sharpe del C2 non è definito.** `max(sharpe_spy, nan)` in Python restituisce lo Sharpe dell'SPY, quindi G2 confronta solo con l'SPY e può passare. H2 invece fallisce. Con i dati reali è improbabile (il C2 ha rendimenti non nulli dal 2006). | E8: con il C2 sempre a 0, G2 = PASS e H2 = FAIL sugli stessi numeri. | Se `c2_sharpe` non è finito, G2 = FAIL, come in H2. |
| N10 | BASSA | `swing_run.py:104-105`, `:259-268` (`code_fingerprint`) | **L'hash del codice è fragile.** Si calcola sui byte con terminatori misti: CRLF in engine, stats e f5; LF in f1_f2, f3_f4 e swing_run, con `core.autocrlf=true`. Un checkout o uno stash tra selezione e `congela` cambia `code_sha256`, e il giro va rifatto (giro n. 2, vedi N2). Il codice swing non è committato (`swing_run.py` non è tracciato). L'hash non include `tradingagents/quant/walkforward.py` (`data_fingerprint`, `freeze_selection`) né le versioni di Python, numpy e pandas. | `git ls-files --eol` più il conteggio dei byte CRLF/LF dei 6 file. | Committare prima del giro reale. Calcolare l'hash sul testo normalizzato (CRLF → LF) e includere `walkforward.py`. Salvare git HEAD e le versioni in `selezione.json`. |
| N11 | BASSA | `swing_run.py:1326-1327`, `:1355-1358` | **Il comando `holdout` apre l'holdout senza il flag `--apri-holdout`** che 5.3 (punto 5) e l'audit 11 nominano. Basta digitare il sottocomando. | Revisione del codice e del parser. | Richiedere `holdout --apri-holdout`, eventualmente insieme allo sha256 di `finaliste.json` da ridigitare. |
| N12 | BASSA | `swing_run.py:664-665` | **G8 attribuisce il P&L all'anno di uscita (AMBIGUITA dichiarata).** Non è necessariamente la lettura più prudente: per anno di calendario delle valutazioni giornaliere la quota può essere diversa. | Revisione del codice. | Calcolare le due quote e chiedere che entrambe siano ≤ 50%. |

## Stato dei rilievi della prima revisione (`docs/REVISIONE_SWING.md`)

| ID | Stato | Verifica |
|---|---|---|
| B1 | **chiuso** | F3 e F4 filtrano U_E per default. L'orchestratore passa a ogni regola solo il suo universo più SPY, e `assert_trades_in_universe` controlla i trade di tutte le 40. E6: con AAPL nei dati, F4-1 e F3-3 comprano solo SPY e XLK. |
| A1 | **chiuso** | `universe` e `universe_name` sono obbligatori; `c2_for_rule` ricava l'universo dalla regola. E6: senza universo, oppure con SPY in U_S, si ottiene `ValueError`. Il C2 su G4 esiste, ma non è usato (N5). |
| A2 | **chiuso** | `TrialCountError` con 5 prove, con N = 54 come valore decisivo e con un D di 5 righe (E6). L'orchestratore passa le 40 serie del giro continuo. |
| A3 | **chiuso** (residuo N6) | I costruttori hanno override con i default del prereg. E3: i vicini coincidono con la tabella 8.4 per 40 configurazioni su 40. E7: params e trade identici a HEAD. |
| A4 | **chiuso** (rilievi nuovi N1-N12) | L'orchestratore esiste, con test di integrazione sintetici (469 test PASS). |
| M1 | **chiuso** sui quattro punti (a-d) (residui N1, N4, N7) | E6: `simulate_swing`, `snapshot_signals` e il C2 rifiutano il 2020 senza finaliste. Il percorso è fisso e il JSON è validato (prereg e impronte). `holdout_aperto.json` è in modalità "x" e la seconda apertura è rifiutata (test). |
| M2 | parziale | Dichiarato nel report (testo fisso). La sensibilità con `has & eligible` non è calcolata. |
| L1 | aperto | In `c1_shift_test` uno spostamento senza trade conta ancora come "peggiore del reale". |
| L2 | aperto | Il C2 parte ancora con i pesi a zero fino al primo fine mese del blocco. |
| L3 | aperto | `simulate_swing` non tronca `aux`. Nella selezione lo tronca il caricatore, quindi oggi non ha effetto. |
| L4 | aperto | Nessun elenco degli scorpori controllati, né nel codice né nei documenti. |
| L5 | parziale | Esclusi e scarti per motivo sono nelle metriche. Le esclusioni non sono registrate prima del giro, e le posizioni su barre non valide non sono contate. |
| L6 | parziale | 51 nomi dichiarati in un commento di `swing_f5_controls.py`, non nel report. |
| L7 | chiuso (dichiarato) | Nota fissa nel report: taglia intorno al 7%, e L = 60 va letta come meno severa. |

## Cosa ho verificato ed è corretto

- **Cancello dell'holdout.** `load_snapshot`, `simulate_swing`, `snapshot_signals`, `c1_shift_test`
  e `c2_equal_weight_returns` rifiutano date ≥ 2020-01-02 senza flag, senza `finaliste.json`
  valido e senza `holdout_aperto.json` legato allo stesso file (E6). Il percorso è fisso e il JSON
  è validato (prereg, ID, famiglie, impronte esadecimali). Una regola che non è finalista, o con
  parametri diversi da quelli congelati, è rifiutata. Se l'apertura fallisce i dati non escono dal
  caricatore. Nella selezione `aux` (VIX, SPY) è troncato dal caricatore, e `_assert_pre_holdout`
  controlla dati e serie ausiliarie. La cache del C2 è per (universo, inizio, fine) e si azzera tra
  pre-holdout e holdout. Tutti gli indicatori sono causali. Ho cercato altre vie (`calendar_key` su
  una serie ausiliaria, `aux` più lunga dei dati, dati oltre `end` passati al simulatore o al C2) e
  non ne ho trovate.
- **Nessuna fuga dalla convalida verso la scelta** (audit 12, E5). Con tutti i prezzi, SPY
  compreso, e il VIX sostituiti dopo la fine dell'addestramento, le metriche di addestramento delle
  40 e la scelta per famiglia restano identiche. Gli Sharpe di convalida cambiano in 40 casi su 40.
- **Determinismo.** Il giro A con 1 processo e il giro B con 2 hanno metriche di addestramento
  identiche (E5). Il test del repo confronta byte per byte i CSV di due giri con 1 e 2 processi. I
  risultati si raccolgono nell'ordine dei lavori, e nessun `set` decide un ordine.
- **Cancelli G1-G10 e criteri H1-H7.** Numeri, segni e confini (≥ contro >) coincidono riga per riga
  con 8.1 e 8.2. Ho provato ogni cancello esattamente alla soglia (E6): G1 150/75/40/20 PASS e 149
  FAIL; G2 margine 0,10 PASS, convalida = 0 FAIL, rendimento = C2 FAIL; G3 0,95 PASS; G4 t = quantile
  FAIL e p_SPA = 0,05 PASS; G5 0,01 PASS; G6 rendimento 0 FAIL e Sharpe = SPY FAIL; G7 4/5 e 3/5
  PASS; G8 anno = 50% PASS; G9 = 0,75 PASS; G10 4 su 5 PASS, con Sharpe = SPY non contato; H1-H7
  tutti PASS alla soglia. Le finestre W1-W7 hanno le date di 8.1. G7 e H6 usano il w del blocco
  intero. G6 e H5 girano sullo scenario stress. `⌈5% n⌉` è esatto fino a n = 2000.
- **Scelta per famiglia (5.3, punto 2).** Si basa sul solo addestramento: S = 0,5 × Sharpe + 0,5 ×
  media dei 3 vicini di Hamming 1. Sono ammesse solo le varianti con almeno 150 trade e 40
  settimane in addestramento. A parità entro 1e-9 vince l'ID più basso; se nessuna è ammessa, "prove
  insufficienti". `pick_by_neighbourhood` non si usa. Le finaliste sono le 2 con il DSR più alto, al
  più una per famiglia, in modalità "x".
- **DSR (6.2).** Il calcolo a mano coincide con la funzione a 1e-12. Il fattore vale 2,1895 con N =
  40 e 2,3056 con N = 54. V è calcolata con ddof = 1 sugli SR giornalieri di d delle 40 del giro
  continuo. VIF di Bartlett su 20 ritardi; asimmetria e curtosi non in eccesso; N = 54 solo come
  sensibilità.
- **Reality check e SPA (6.3).** Girano sulle 40 serie d, con il seme (2, 0, 0, 3) di 10.6, B = 2000
  e L = 20; la sensibilità usa L = 60. G4 usa `t_k > quantile` e il p_SPA globale, come scritto.
- **Semi del C1 (10.6).** Chiave (1, famiglia 1-5, configurazione 1-8, blocco 1-4) per tutte le
  famiglie, uguale a quella del modulo F5 (E7). C1 sul giro continuo per G5 e sull'holdout per H4.
- **Costi e dimensioni nei cancelli.** P = 200, K = 5, costi base, $2 (`make_costs` coincide con la
  tabella 4.2 in tutti e 4 gli scenari); stress per G6 e H5; P = 100/400, ottimistico, base-1usd e
  ritardo solo informativi.
- **Vicini a ±20% (8.4).** Coincidono per tutte le 40 (E3). Gli interi sono arrotondati al più
  vicino diverso dal centro (14 → 11, 17; 3 → 2, 4). Non si perturbano i parametri inutilizzati
  (SMA5 nelle uscite a tempo, SMA200 dell'SPY senza filtro). Ogni override costruisce una regola
  valida con lo stesso `config_id`.
- **Nessuna regressione nelle regole.** Per le 40 configurazioni, la regola di HEAD e quella
  attuale hanno `params` identici e danno gli stessi 9886 trade sul proprio universo (E7). Gli
  universi sono coerenti tra i moduli: |U_S| = 51, |U_E| = 27, |U_A| = 78.
- **Registro del singolo giro.** `check_round_count` trova 40 giri base per ciascuno dei 3 blocchi.
  Le prove di sensibilità hanno `config_id` con suffisso, quindi non entrano nel conteggio.
- **`congela`.** Rifiuta un giro `--piccolo`, un bootstrap o soglie di ammissione diversi dal prereg,
  date dei blocchi diverse, prereg o codice cambiati, un elenco delle promosse incoerente con i
  cancelli e un file già esistente (test e E2). I limiti sono in N2, N3 e N10.
- **Isolamento.** Nessun import da `broker/`, nessun LLM e nessuna rete; Ruff pulito.

## Verdetto

**OK per il primo giro reale: NO, per ora.** Nessun rilievo può gonfiare i risultati della selezione
o far vedere l'holdout in anticipo, e il cancello regge. Il motivo del NO è un altro: `congela`
richiede che il codice sia identico a quello del giro di selezione. Quindi ogni correzione che serve
prima dell'holdout va fatta **prima** del primo giro, altrimenti costringe a un giro n. 2, che per
la 2.8 conta come prove in più. Prima del primo giro vanno chiusi:

1. **N1**: l'holdout non si può aprire con G4 nell'universo.
2. **N2**: riga del giro scritta all'avvio, registro fisso, `congela` che controlla i giri
   precedenti.
3. Consigliati nello stesso passaggio, perché toccano il codice: **N3** (sha256 del manifest
   registrato e verificato), **N4** (codice e giro legati a `finaliste.json`), **N5** (prova G4) e
   **N10** (commit e hash normalizzato).

N6-N9, N11 e N12 sono piccoli e si possono correggere insieme, oppure dichiarare nel report. Dopo
le correzioni basta una revisione breve dei soli punti N1-N5. Se il coordinatore decidesse di
lanciare comunque il giro di selezione, i risultati della selezione resterebbero validi. N1 però
andrebbe corretto dopo `congela`, cambiando il codice tra congelamento e holdout. Andrebbe
dichiarato, e oggi niente lo registra (N4).
