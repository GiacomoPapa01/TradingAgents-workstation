# Revisione Opus della fase 2, ricerca bot 2

Data: 27 novembre 2026. Revisore: Opus, in modalità avversaria, sul codice e non sulle conclusioni dei
costruttori. Protocollo: `docs/PREREG_BOT2.md` v1.0, SHA-256 ricalcolato
`ff99596d067e39ebbe7ea8e6f78c40686f3ec9361608a37ad894eb7232995eea` (coincide, file non toccato).

## Perimetro e metodo

- Letti per intero: `research/bot2_core.py`, `research/bot2_fam_ab.py`, `research/bot2_fam_d.py`,
  `research/bot2_fam_eh.py`, i quattro `tests/test_bot2_*.py` corrispondenti e le parti riusate di
  `research/robustezza_strategie.py` (`assemble`, `tbill_index`, `window_targets`,
  `ensemble_targets`, `gem_targets`, `tsmom_targets`, `build`, `FAMILIES`), di
  `tradingagents/quant/strategies.py` (`sma_cross`, `donchian`, `bollinger_bounce`, `inverse_vol`,
  `_emit`, `_period_ends`), di `quant/indicators.py` e di `quant/engine.py`.
- Durante la revisione è comparso `research/bot2_run.py` (giro delle fasi 3-4, ultima modifica alle
  13:53) con `tests/test_bot2_run.py` (13:55). Non era nell'incarico, ma calcola P1-P6, le 78 prove e
  le finaliste: l'ho letto e lo cito dove serve. La sua revisione è meno approfondita di quella del
  nucleo.
- Test eseguiti: i 4 file dell'incarico, **353 PASS** in 128 s. In più `tests/test_bot2_run.py`,
  **43 PASS** (solo dati sintetici). Ruff pulito sugli 8 file dell'incarico.
- Prove mie su dati **sintetici**: script in sola lettura nello scratchpad (`rev_bot2_probe1.py`,
  `rev_bot2_probe2.py`). Dai dati reali ho letto una sola cosa, il rendimento di US del 1998-01-05
  (+0,21%), aprendo solo le prime 3.400 righe del CSV (ultima riga letta 1998-06-24). Nessuna griglia
  eseguita, nessuna metrica di strategia stampata, nessun dato dopo il 2019 letto, niente scritto in
  `~/.tradingagents/ricerca`.

## Verdetto

**Bloccato fino alla correzione dei punti 1, 2, 3, 4 e 5.**

Aggiornamento: questo verdetto è superato. Dopo le correzioni e la v1.1 del protocollo, la sezione
"Seconda verifica" dà via libera al giro delle fasi 3-4, con due correzioni ancora da fare prima
della fase 5.

Nel modello base M1 non ho trovato lookahead, costi mancanti o doppi, né errori di formula che
falsino P1-P6, G1 o G2. Il nucleo è fedele al protocollo e i test non sono vacui, tranne le eccezioni
elencate sotto. Per questo nessun punto è classificato "bloccante" nel senso stretto.

La fase 3 però va comunque fermata. Il **punto 1** è un errore materiale del testo congelato, e la
sezione 0.2 permette di correggerlo con la v1.1 **solo prima** che la fase 3 cominci: se si parte
adesso, il difetto resta per sempre. I **punti 2-4** riguardano la riga 13 della lista di audit
("un bias aperto blocca la fase 3"): la guardia dell'holdout si aggira in tre modi semplici. Il
**punto 5** è una lettura del protocollo nel giro che va fissata per iscritto prima di vedere i
numeri. Sono tutte correzioni di poche righe.

## Difetti

### 1. Benchmark (b) in M2 più caro degli strumenti della strategia, con un salto a k = 1

- **Gravità:** da correggere prima della fase 3. Richiede la v1.1, perché la formula sta nel testo
  congelato.
- **Dove:** `docs/PREREG_BOT2.md` sezione 6, riga 360. Il codice la applica alla lettera in
  `research/bot2_core.py` righe 673-675 (`fin = k * (...) if k > 1.0 else 0.0`).
- **Il problema.** La sezione 6 promette che "con k > 1 la leva paga lo stesso finanziamento della
  strategia". In M2 però il benchmark paga `k·(IRX + m)` sull'intero nozionale appena k supera 1.
  Una strategia con esposizione ℓ in (1, 2] usa la mescola della sezione 3: (2−ℓ) in US1, un ETF
  senza costo notturno, più (ℓ−1) in US2 CFD, con nozionale 2(ℓ−1). Paga quindi solo
  `2(ℓ−1)·(IRX + m)`. Per ℓ in (2, 3] i due costi coincidono. Dove sono diversi, il benchmark è
  penalizzato e il ΔCAGR_b in M2 ne esce gonfiato.
- **Scenario numerico** (prova sintetica: mercato piatto, IRX 4%, M2 base). È il vantaggio regalato
  alla strategia rispetto alla mescola con la stessa esposizione:

  | ℓ = k | Mescola M2 della strategia | `benchmark_b` M2 | Vantaggio regalato |
  |---|---|---|---|
  | 1,0001 | −0,002%/anno | −8,40%/anno | +8,40 pt |
  | 1,2 | −3,36% | −10,08% | +6,72 pt |
  | 1,5 | −8,40% | −12,60% | +4,20 pt |
  | 1,8 | −13,44% | −15,12% | +1,68 pt |
  | 2,0 / 2,5 | uguali | uguali | 0 |

  In M1 la mescola e la formula coincidono, quindi P1-P6 non sono toccati. Il danno sta nel
  criterio I: "P1b e P7 valgono anche in M2". Una famiglia come B1/B2 (US2 sopra la media, US1
  sotto, k realizzato circa 1,5-1,8), una famiglia D o E1 con k_W appena sopra 1 passerebbe il
  ramo M2 di I per costruzione. Con k_W = 1,0000 il costo del benchmark è 0; con k_W = 1,0001
  diventa circa 8,4%/anno.
- **Correzione proposta (v1.1).** In M2 il benchmark (b) va costruito con la stessa mescola della
  sezione 3, ribilanciata ogni giorno e senza costi di negoziazione:
  `r_b,t = k·r_US,t − N(k)·(IRX_{t−1}/100 + m)·dd_t/365`, con N(k) = 0 per k ≤ 1, N(k) = 2(k−1) per
  1 < k ≤ 2 e N(k) = k per 2 < k ≤ 3. In M1 la stessa costruzione dà `(k−1)(rf + s)`, cioè la
  formula attuale. M1 quindi non cambia, ed è una prova che la correzione è coerente.
  L'alternativa è togliere il ramo M2 dal criterio I. Serve anche un test che confronti `benchmark_b`
  con la mescola degli strumenti in M1 e in M2 per k ∈ {0,5; 1,0001; 1,5; 2,5}.

### 2. L'holdout si può leggere quante volte si vuole finché nessuno scrive il marcatore

- **Gravità:** da correggere prima della fase 3 (riga 13 della lista di audit).
- **Dove:** `research/bot2_core.py`, `load_snapshot` righe 262-281 (docstring righe 268-269: "Chi
  usa l'holdout deve chiamare poi `write_holdout_marker`") e `write_holdout_marker` righe 207-217.
- **Scenario.** Il marcatore `bot2_holdout.json` si scrive alla *fine* del giro, per scelta di chi
  chiama. Un giro che si interrompe, o che dimentica la chiamata, lascia l'holdout aperto. La prova
  sintetica P3 lo conferma: due `load_snapshot(holdout=True)` di fila restituiscono entrambe i dati
  fino al 2021-06-30. Si possono così fare N valutazioni dell'holdout invece di una, cosa che la
  sezione 10 vieta.
- **Correzione.** Dentro `load_snapshot(holdout=True)`, prima di restituire i dati, creare in modo
  esclusivo (`open(..., "x")`) un marcatore d'accesso, per esempio `bot2_holdout_aperto.json` con data
  e ora. Il secondo accesso va rifiutato se esiste. La seconda e ultima lettura consentita dalla
  sezione 10 ("lo si corregge e si rifà il giro una volta") va gestita con un marcatore numerato e
  una motivazione obbligatoria. Il test va esteso: dopo una sola lettura, la seconda deve essere
  rifiutata anche senza `write_holdout_marker`.

### 3. Qualunque JSON chiamato `bot2_finaliste.json` apre l'holdout, anche con zero finaliste

- **Gravità:** da correggere prima della fase 3 (riga 13 della lista di audit).
- **Dove:** `research/bot2_core.py`, `check_holdout_access` righe 188-204, che controlla solo la
  chiave `protocol_sha256`. `write_output` (riga 172) aggiunge però quella chiave con l'hash giusto a
  **ogni** file che scrive. Anche `research/bot2_run.py` righe 700-703 scrive il JSON dei risultati
  con `write_output` su un percorso libero (`--json`).
- **Scenario.** Prova sintetica P3: `write_output("bot2_finaliste.json", {"finaliste": [],
  "esito": "nullo"})` basta a superare la guardia, e l'holdout si apre. Contraddice la regola 9.1
  ("se nessuna famiglia soddisfa P1-P6 non si apre l'holdout"). Lo stesso succede passando per
  errore `--json .../ricerca/bot2_finaliste.json` al giro delle fasi 3-4. In più `write_output` ha
  `overwrite=True` di base, mentre le finaliste "poi non si toccano più".
- **Correzione.** Una funzione dedicata `write_finalists(result_fase4)` che scrive solo in modo
  esclusivo e rifiuta se `stop.stop` è vero o se la lista è vuota. In `check_holdout_access`
  richiedere una lista `finalists` non vuota (1-2 voci con famiglia, configurazione congelata e
  DSR ≥ 0,95), coerente con `bot2_fase4.json` e con il suo hash. Vietare in `write_output` il nome
  `bot2_finaliste.json`.

### 4. La guardia sulle date è solo in E/H: `build_data(holdout=True)` e `Data(...)` la aggirano

- **Gravità:** da correggere prima della fase 3 (riga 13 della lista di audit).
- **Dove:** `research/bot2_core.py`: `build_data` righe 252-259 (con `holdout=True` non fa nessun
  controllo) e la classe `Data` righe 235-249 (nessuna validazione). Il controllo esiste solo in
  `research/bot2_fam_eh.py` righe 128-130. `bot2_fam_ab.py`, `bot2_fam_d.py` e `simulate_targets` non
  ce l'hanno. Inoltre `core.rs` espone `robustezza_strategie.load_prices()`, che carica l'istantanea
  più recente fino al 2026 **senza verificarne l'hash**.
- **Scenario.** Prova sintetica P3: `core.build_data(raw, holdout=True)` restituisce dati fino al
  2021 senza finaliste. `fam_ab.build_family_ab(core.Data(tabella_lunga, False))` e
  `fam_d.build_family_d(...)` producono pesi datati 2021-05-31 senza protestare. Oggi il giro
  `bot2_run.py` è protetto da `check_inputs` (righe 180-182), ma un qualunque script ausiliario della
  fase 3 o 4 (grafici, controlli, M2) non lo sarebbe.
- **Correzione.** Aggiungere `Data.__post_init__`, che rifiuta `table.index[-1] > 2019-12-31` se
  `holdout` è falso. Rendere privato il ramo `holdout=True` di `build_data`, chiamabile solo da
  `load_snapshot` dopo `check_holdout_access`. Aggiungere un test AST su `research/bot2_*.py` che
  vieti `pd.read_csv`, `rs.load_prices`, `build_data(..., holdout=True)` e
  `load_snapshot(holdout=True)` fuori dal futuro script della fase 5.

### 5. P3 nel giro riscopre la configurazione congelata con i costi di stress

- **Gravità:** da correggere prima della fase 3. Va fissata per iscritto una lettura prima di vedere
  i numeri, perché dopo non si cambiano più metriche né soglie (9.3).
- **Dove:** `research/bot2_run.py` righe 101-102 (`READINGS["P3"]`) e riga 491
  (`"P3": fe_s.p1a["beats"] and fe_s.p1b["beats"]`). `fe_s.frozen` viene da `freeze_config` con
  lo stress.
- **Scenario.** All'holdout va la configurazione congelata **nella base**, e P7 la valuta anche con
  i costi di stress. Con la lettura del giro, P3 può risultare vero grazie a un'altra
  configurazione, scelta dallo stress, mentre quella che andrà all'holdout perde in stress su
  1998-2019. È la lettura più permissiva tra le due possibili.
- **Correzione.** Calcolare anche `compare(stress[fe.frozen].returns, mk, sc_s, None, valid_end)`,
  cioè la congelata della base con costi e benchmark di stress. Richiedere che P3 valga in entrambe
  le letture, o almeno in quella della congelata della base. Riportarle tutte e due.

### 6. Il cambio di configurazione del walk-forward ha ritardo zero

- **Gravità:** minore (è la regola del protocollo e di `walk_forward()` del 27/11).
- **Dove:** `research/bot2_core.py` righe 786-800.
- **Scenario.** La scelta per l'anno y usa i rendimenti fino alla chiusura del 31/12 di y−1. Il
  primo giorno di y la serie usa già i rendimenti della nuova configurazione, come se il cambio
  fosse eseguito alla stessa chiusura su cui si decide. È l'unico punto che non rispetta "decisione
  a t, esecuzione a t+1" (sezione 3). Il segnale è un ΔCAGR_b su 5-21 anni e non contiene
  informazione sul giorno dopo, quindi l'effetto atteso è nullo, ma nei test non si vede.
- **Correzione.** Nessuna per la v1.0. Basta dichiararlo nel report. In alternativa, solo
  informativa: il primo giorno di y con i rendimenti della configurazione vecchia.

### 7. Il primo giorno di rendimento la strategia è in liquidità e i benchmark no

- **Gravità:** minore (è l'ambiguità n. 1, che giudico accettabile).
- **Dove:** `research/bot2_core.py`, `compare` righe 686-696 con finestra dal 1998-01-05;
  `simulate_targets` esegue alla chiusura del 1998-01-05.
- **Scenario** (prova sintetica P6, con il rendimento vero di US del 1998-01-05, +0,21%). Il giorno
  1 costa alla strategia rispetto a (b) **−0,07 pt con k = 1 e −0,11 pt con k = 3** di ΔCAGR_b sulla
  finestra di 5 anni della scelta del 2003, e circa un quinto di questo su 1998-2019. Pesa un po' di
  più sulle configurazioni a leva alta, e per questo può spostare di qualche centesimo di punto una
  scelta del walk-forward nei primi anni. Su CC2 consuma circa metà della tolleranza di 0,02 pt; il
  test reale passa.
- **Correzione.** Nessuna per la v1.0. Va dichiarato nel report insieme all'entità, che è nota. Una
  variante solo informativa potrebbe partire con base alla chiusura del 1998-01-05.

### 8. `dsr_report` allinea per posizione e non impone 78 prove

- **Gravità:** minore (il giro passa oggi 78 colonne costruite sullo stesso indice).
- **Dove:** `research/bot2_core.py` righe 904-916.
- **Scenario.** Prova sintetica P4: con 5 prove e mesi sfasati di 7 rispetto alla serie testata, la
  funzione non dà errore e calcola N_eff e V su prove sbagliate. Con meno di 78 colonne, il tetto
  `cap=N_TRIALS` non corrisponde all'N della formula del protocollo (`78**2 / Σρ²`).
- **Correzione.** `if x.shape[1] != N_TRIALS: raise` e
  `if not trials_active.index.equals(a.index): raise`.

### 9. Costo di riazzeramento dei CFD: la formula del protocollo mescola due basi

- **Gravità:** minore, nessuna azione. È il testo congelato e l'effetto è trascurabile.
- **Dove:** `docs/PREREG_BOT2.md` 2.4, riga 106; `research/bot2_core.py` righe 393-396.
- **Il problema.** `c_cfd·k(k−1)|r|/(1+kr)` è una frazione del capitale *nuovo*, ma viene tolta da
  un fattore che moltiplica il capitale *vecchio*. Il valore esatto sul capitale vecchio è
  `c_cfd·k(k−1)|r|`. Con k = 3 e |r| = 1% l'errore è ±5·10⁻⁷ al giorno; con |r| = 5% è ±1,5·10⁻⁵.
  In un anno vale meno di 0,01 pt. Il codice è fedele al testo e il test (vi) lo verifica.
- **Correzione.** Nessuna. Se si fa comunque la v1.1 per il punto 1, conviene scrivere la forma
  esatta nella stessa occasione.

### 10. Debolezze dei test (passerebbero con un codice sbagliato)

Gravità: minore, salvo dove rimandano ai punti 1-4.

- `tests/test_bot2_core.py` riga 712-716 (`test_benchmark_b_with_leverage...`) verifica la formula
  M2 alla lettera e non la confronta con gli strumenti. Per questo non ha visto il punto 1.
  Correzione: aggiungere il confronto con la mescola (punto 1).
- `test_holdout_is_granted_once_and_the_marker_closes_it_again` (righe 1045-1055) chiama
  `write_holdout_marker` a mano. Non prova la seconda lettura senza marcatore né le finaliste vuote
  (punti 2-3).
- `test_table_calendar_is_the_us_trading_days_on_the_real_snapshot` riga 627 accetta fino a 4 giorni
  di borsa USA mancanti (`len(gaps) < 5`). Il protocollo (test 9) chiede l'uguaglianza.
  Correzione: `len(gaps) == 0`, oppure elencare i giorni ammessi con il motivo.
- CC3 (`bot2_core.py` righe 964-972) confronta `benchmark_b` con `k·US + (1−k)·TBILL` ricostruito
  dai prezzi. È un buon controllo del ramo k < 1 della formula, ma non dice niente sulla
  simulazione del 60/40. Correzione facoltativa: aggiungere una replica vettoriale indipendente del
  60/40 con ribilanciamento di fine mese (stessi costi) e richiedere la coincidenza dei rendimenti
  entro 1e−9.
- I test di troncamento delle regole mensili confrontano le date `< t` invece di `≤ t`. La ragione
  (`period_ends` esclude l'ultima riga) è corretta e il test di perturbazione copre `≤ t`. Va bene,
  ma è una deviazione dal testo della riga 1 e va dichiarata.
- Il walk-forward è provato solo con `Run` finti (`fake_run`). Manca un test che usi `run_family`
  vere su dati sintetici e verifichi il costo del cambio con pesi derivati reali. Facoltativo.

### 11. Altre osservazioni minori

- `compare(r, mk, scenario)` riceve lo scenario separato dal `Run`. Una chiamata con strumenti di
  stress e benchmark di base passerebbe senza errori. Il giro oggi passa gli scenari giusti.
  Proposta: un `compare_run(run, mk, ...)` che usi `run.scenario`.
- `WalkForward` non conserva pesi né esecuzioni. `bot2_run.wf_activity` le ricostruisce anno per
  anno e non conta il giorno del cambio come esecuzione. Va precisato prima della replica (tolleranza
  "numero di esecuzioni in convalida ±max(2, 2%)").
- `bot2_fam_d.run_family` non accetta `lag`, `start` ed `end`, a differenza di A/B ed E/H. La variante
  informativa `lag=2` deve passare da `core.simulate_targets`.
- In `bot2_run.py` P6(i) guarda la rovina solo delle configurazioni usate dal walk-forward e della
  congelata (lettura dichiarata). Nel periodo 1998-2019 non è possibile nessuna rovina: il massimo
  |r| giornaliero è 11,58%, cioè 34,7% con k = 3. Per questo la lettura non cambia niente.
- Il criterio I (M2) e le varianti informative non sono implementati (dichiarato in
  `READINGS["non_calcolati"]`). Il P1b in M2 usa solo dati di convalida e si può calcolare prima
  dell'holdout. Quando verrà scritto, quel codice e lo script della fase 5 (`--holdout`) vanno
  rivisti, e dopo la correzione del punto 1.

## Lista di audit della sezione 12, punto per punto

| # | Bias | Esito della revisione |
|---|---|---|
| 1 | Lookahead | **Chiuso.** Indicatori fino a t compreso (SMA, Donchian con `shift(1)`, finestra W righe i−W+1..i, momentum m−12..m−1, GEM m−12..m), strumenti causali, motore causale. Troncamento e perturbazione provati per tutte le 34 configurazioni, con `< t` per le mensili (punto 10). |
| 2 | Ritardo di esecuzione | **Chiuso** per le regole: `lag ≥ 1` imposto in `simulate_targets`, salto del giorno j non guadagnato (provato in A, D, E). Eccezione del cambio annuale del walk-forward: punto 6. |
| 3 | Universo | **Chiuso.** Solo US, INTL, BOND, TBILL e sintetici. |
| 4 | Dati | **Chiuso.** Hash, colonne, date e salti massimi provati sull'istantanea tagliata. |
| 5 | Costi su ogni cambio | **Chiuso.** `c` sul valore scambiato, TBILL gratis, stress ×1,3, due gambe tra livelli, `k·c_cfd` in M2, cambio del walk-forward `Σ c_i·|Δw_i|` pagato una volta. Nessun costo doppio: il riazzeramento giornaliero sta in `s` (M1) o nel termine `c_cfd` (M2), le esecuzioni nel motore. |
| 6 | Ribilanciamento e deriva | **Chiuso**, con tolleranza O(c²) invece di 1e−9 (ambiguità n. 2). |
| 7 | Leva sintetica | **Chiuso** in M1 (finanziamento, decadimento, rovina e mescola verificati). In M2 la formula è fedele al testo (punto 9); il difetto è nel benchmark (punto 1). |
| 8 | Liquidità | **Chiuso.** TBILL act/360 su IRX_{t−1} e giorni di calendario; IRX negativo usato così com'è; cassa del motore 0 dopo la prima esecuzione; M2 a 0%. |
| 9 | Calendari | **Chiuso** nel codice (riempimento massimo 5 righe, n-esimo giorno, mese corto). Test reale debole (punto 10). |
| 10 | Benchmark (b) | **Aperto in M2** (punto 1). In M1 è corretto. k sulla stessa finestra del confronto, come vuole la sezione 6: nel walk-forward si stima solo sulla finestra di addestramento, quindi senza dati futuri. |
| 11 | Walk-forward | **Chiuso.** La scelta di y usa `compare(..., end=(y−1)-12-31)`, pareggi all'ID più basso, costo del cambio una volta sola. Ritardo zero del cambio: punto 6. |
| 12 | Test multipli | **Chiuso** nelle formule: SR_hat con ddof=1, asimmetria e curtosi con bias, V con ddof=1, SR0 di Bailey-López de Prado (con N = 10 e V = 1e−4 ho ricalcolato a mano SR0 ≈ 0,01575, come la costante del test), DSR con `√(T−1)` e denominatore `1 − g3·SR + (g4−1)/4·SR²`, N_eff = ⌈N²/Σρ²⌉ in [10, 78]. Controlli d'ingresso deboli: punto 8. |
| 13 | Accesso all'holdout | **Aperto** (punti 2, 3, 4). |
| 14 | Determinismo | **Chiuso** sul nucleo (nessuna parte casuale, JSON canonico, nessuna data nelle uscite tranne il marcatore dell'holdout). |
| 15 | Conteggio N | **Chiuso con `bot2_run.py`**: 34 ID, 28 nuove (escluse A1, A4, A7, E1, E4, H1), 46 + 4 del 27/11, N = 78 controllato all'avvio e sulle colonne delle prove. |
| 16 | Controllo negativo | Da verificare in fase 4 (G2). H1 non promuovibile è imposto sia nei metadati sia in `finalize`. |

## Domande specifiche dell'incarico

- **k di (b) con dati della stessa finestra.** Nei confronti di P1a, P1b, P5, P6 e nella serie del
  DSR, k usa tutti i giorni della finestra valutata, quindi anche giorni "futuri" dentro la finestra.
  È lecito per come è definito (sezione 6: "k si calcola sempre sulla stessa finestra del
  confronto"), perché (b) è un metro di paragone ex post e non una decisione. L'unica decisione che
  usa k è la scelta del walk-forward, e lì k viene dalla sola finestra 1998 → (y−1)-12-31.
  Verificato nel codice e dal test di perturbazione (`scores` identici).
- **Walk-forward ancorato.** La scelta di y usa solo dati fino a y−1. I pesi per il costo del cambio
  sono quelli di fine y−1. Il punto 6 riguarda il momento dell'esecuzione, non i dati usati.
- **IRX negativo.** Fa scendere TBILL e abbassa il costo del prestito in M1; in M2 resta positivo
  grazie a m. Cade tutto nell'holdout.
- **Festivi diversi fra serie.** Il calendario è quello di US. INTL, BOND e IRX sono riempiti in
  avanti per al massimo 5 righe dell'unione degli indici. Il rendimento di un giorno saltato confluisce
  nel giorno dopo, e TBILL matura sui giorni di calendario. Nessun difetto; l'asincronia di VGTSX è
  già dichiarata in 2.6.4.
- **Tabelle troncate e date limite.** Il taglio al 2019-12-31 avviene prima di `assemble`, quindi il
  riempimento in avanti non pesca nel 2020. Il 2019-12-31 non è un giorno di decisione di fine mese
  (`period_ends` esclude l'ultima riga). Una decisione in quel giorno sarebbe comunque eseguita il
  2020-01-02, fuori dalla finestra: nessun effetto sui numeri. La configurazione congelata
  (`freeze_config`, o `walk_forward_family` con `last_year=2020`) si calcola senza dati del 2020
  (prova P5). Gli aggiramenti sono nei punti 2-4.
- **Riproducibilità.** Due giri identici danno gli stessi byte. `write_output` non mette date.

## Le 14 ambiguità segnalate dai costruttori

| # | Ambiguità | Giudizio |
|---|---|---|
| 1 | Finestra che parte il 1998-01-05 | **Accettabile come chiarimento.** È la lettura più coerente con "primo giorno in liquidità" (sezione 3) e con "comprato alla chiusura del giorno prima di W". Entità nota e piccola (punto 7): va dichiarata nel report. |
| 2 | Costo sul valore scambiato invece di `c·Σ|Δw|·NAV` | **Accettabile.** La sezione 2.5 lo definisce sul valore scambiato. La differenza nasce dal riscalamento degli acquisti del motore ed è O(c²), circa 2·10⁻⁶ del giro d'affari. |
| 3 | CC3 senza soglia | **Accettabile.** Il protocollo non fissa soglie per CC3. Il controllo scelto (k < 1 e identità del ramo k < 1) è sensato ma debole (punto 10). |
| 4 | Chiave `protocol_sha256` in `bot2_finaliste.json` | **Accettabile come nome**, ma da sola non basta come guardia (punto 3). |
| 5 | B giornaliero senza righe prima della SMA200 | **Accettabile.** La prima SMA200 cade nel 1997, quindi nessun effetto dal 1998-01-02. |
| 6 | Segnale di A7-A9/E con il TBILL reale anche in M2 | **Accettabile.** Il segnale è un dato di mercato; M2 cambia solo come si realizza la posizione. Così la regola resta la stessa nei due scenari. |
| 7 | Mesi senza le 12 decisioni | **Accettabile.** È il riscaldamento, completo prima del 1998. |
| 8 | Uguaglianza alla soglia della banda: si tiene lo stato | **Accettabile.** Lettura letterale delle disuguaglianze strette del testo. |
| 9 | GEM sui rendimenti dei sottostanti, parità a US | **Accettabile.** È `gem_targets()`; E1 ed E4 coincidono col 27/11 (test esatto). |
| 10 | vol ≈ 0 con minimi 1e−12 e 1e−6 | **Accettabile.** Sui dati reali non scattano; il minimo 1e−6 replica `inverse_vol` del 27/11. |
| 11 | Pesi w_i di D5-D8 fissi sulla finestra | **Accettabile.** È la formula letterale della sezione 4.3 (pesi di oggi applicati ai W rendimenti passati). |
| 12 | Prima decisione alla riga W | **Accettabile.** Servono W rendimenti; tutte le finestre sono disponibili prima del 1998. |
| 13 | k di P6 sull'intera convalida | **Accettabile.** Così Σ_y a_y = ln(1+R_s) − ln(1+R_b) sulla convalida, con lo stesso segno del ΔCAGR_b di P1b: è coerente con lo scopo di P6, che misura quanto il vantaggio dipende da un solo anno. |
| 14 | M2 con TBILL come cassa a 0% | **Accettabile.** È equivalente a TBILL costante a 1 (sezione 2.4). |

Nessuna delle 14 richiede la v1.1. L'unico motivo per una v1.1 è il punto 1, trovato in questa
revisione. Se si fa la v1.1, conviene metterci anche la forma esatta del punto 9 e le letture dei
punti 5 e 7.

## Seconda verifica (27 novembre 2026, sul codice corretto)

Ho riletto il codice corrente: `bot2_core.py` delle 14:13, `bot2_run.py` delle 14:13, `bot2_fam_eh.py`
delle 14:09 e i test. Non mi sono fidato del rapporto dei costruttori. Il protocollo è la v1.1, con
SHA-256 `62e75a50fb57b029d8a4b8b460b47542f908dc6bd9b697fc5195851d3afc950f`; lo stesso hash è scritto
in `bot2_fam_eh.py`, `bot2_run.py` e nei tre file di test. Le prove nuove sono in
`rev_bot2_probe3.py` nello scratchpad e usano solo dati sintetici.

**Verdetto della seconda verifica: via libera al giro delle fasi 3-4** (`bot2_run.py`). Restano due
correzioni, da fare prima della fase 5 (holdout), che non toccano i numeri del giro (punti S3 e S2b
qui sotto).

| # | Controllo | Esito |
|---|---|---|
| S1 | `benchmark_b` con N(k) | **Corretto.** In M2, `cfd_notional` (righe 801-808) vale 0 per k ≤ 1, 2(k−1) per 1 < k ≤ 2 e k per k > 2, come la v1.1. È continuo in 1 e in 2. Il ramo M1 (riga 796) è identico alla v1.0. Prova S1: su un mercato casuale con IRX anche negativo, la differenza tra `benchmark_b` e la mescola giornaliera della sezione 3, ricostruita da `build_instruments` + `exposure_weights` (k da 0,3 a 3, compresi 1 ± 1e−6 e 2 ± 1e−6), è al massimo 1,7e−16, in M1 e M2, in base e in stress. Il test `test_benchmark_b_equals_the_instrument_mix_of_section_3` **non è tautologico**: confronta la formula chiusa con i rendimenti degli strumenti sintetici, cioè due codici diversi. La v1.0 lo avrebbe fallito per k ∈ (1, 2) in M2. Azzera `c_cfd` per togliere il costo di riazzeramento, coerente con "senza costi di negoziazione". |
| S2 | Marcatore e altre strade verso il 2020+ | **Marcatore corretto.** `load_snapshot(holdout=True)` controlla le finaliste, verifica l'hash dell'istantanea e crea `bot2_holdout.json` con `open(..., "x")` **prima** di leggere il CSV. La seconda lettura viene rifiutata (prova S2). Un hash sbagliato non consuma l'unica lettura. **S2b, minore, da fare prima della fase 5:** `core.rs.load_prices()`, `rs._download()` e `rs.simulate()` restano raggiungibili. Il primo carica l'istantanea più recente senza verificarne l'hash, il terzo usa il motore senza guardie. Oggi nessun file `bot2_*.py` li chiama: ho cercato `load_prices`, `read_csv`, `_download` e import diretti di `robustezza_strategie`. `bot2_run.py` usa solo `core.rs.build`, `rs.cfg_key` e `rs.FAMILIES` sulla tabella già tagliata e simula con `core.simulate_targets`, che è protetto. Il controllo statico (`_bypass_violations`) però non vieta quelle chiamate. Correzione: aggiungere alla lista vietata le chiamate `load_prices`, `_download`, `read_csv`, `run_research`, `main` e `simulate` sull'oggetto `rs`, più gli import diretti di `robustezza_strategie` fuori da `bot2_core.py`. |
| S3 | `write_finalists`, `check_holdout_access`, impronta | **Migliorato ma ancora aggirabile, da correggere prima della fase 5.** Ora vengono rifiutati: lista vuota, più di 2 voci, DSR < 0,95, famiglie doppie, file scritto con `write_output`, file modificato senza ricalcolare l'impronta. L'impronta però è un hash pubblico, non un sigillo. Prova S3: un `bot2_finaliste.json` fatto a mano, con una famiglia inesistente "Z", la configurazione "Z9", DSR dichiarato 0,99 e l'impronta ricalcolata in una riga, **apre l'holdout**. Lo stesso vale per una chiamata diretta a `write_finalists` con numeri inventati: niente lega il file all'esito della fase 4. Manca anche l'ora, che la sezione 8 chiede ("hash di questo protocollo e ora"). Correzione: `write_finalists` deve leggere il JSON della fase 4 (con hash del protocollo e dell'istantanea verificati) e copiare da lì `fase4.finalists`. Deve rifiutare se `stop.stop` è vero, se una famiglia non è in {A, B, D, E} o se `frozen_config` non è un ID di quella famiglia. Deve salvare l'SHA-256 del file della fase 4 e `written_at`. `check_holdout_access` deve poi verificare che quel file esista ancora con lo stesso hash e che le finaliste coincidano. Non cambia nessun numero del giro. |
| S4 | `Data.__post_init__` e difesa in profondità | **Corretto.** `build_data` taglia `raw` al 2019-12-31 **prima** di `assemble_table`, quindi il riempimento in avanti non pesca nel 2020. `Data` rifiuta tabella o righe grezze oltre il 2019 senza l'autorizzazione interna, e rifiuta `holdout=True` senza autorizzazione. `build_instruments` e `simulate_targets` rifiutano date tardive senza autorizzazione (prova S4). `bot2_run.py` carica con `load_snapshot(folder=...)` senza holdout, `check_inputs` rifiuta `holdout` o date oltre il 2019, e le 50 prove si costruiscono su `data.table`, già tagliata. Non vedo un percorso del giro verso dati del 2020 o successivi. `market_of` non ha guardie, ma senza rendimenti di strategia non produce nulla di valutabile. |
| S5 | `p3_check` | **Corretto e coerente con la sezione 8.** Lettura 1: congelata riscelta con lo stress, P1a e P1b in stress. Lettura 2: la congelata **della base** (`stress[fe.frozen]`, quella che andrebbe all'holdout) con costi e benchmark di stress su 1998 → 2019-12-31, più il P1b del walk-forward in stress. P3 vale solo se valgono **entrambe**: è più severo della lettura letterale e coerente con P7, che valuta la stessa congelata anche in stress. La docstring dice "P1a e P1b della congelata", ma il P1b usato è quello del walk-forward in stress, come in `READINGS["P3"]`: è giusto, perché P1b è definito sulla serie walk-forward. |
| S6 | Regressioni | **Nessuna.** Hash aggiornati in modo coerente. M1 invariato (S1 e `test_benchmark_b_m1_is_untouched_by_the_v1_1_correction`). CC1-CC3 usano il ramo M1, quindi non cambiano. |

Test: ho rieseguito io i 5 file `tests/test_bot2_*.py`: **444 PASS** in 133 s, nessun fallimento.

## Note di processo

- Come da incarico, questa revisione ha scritto solo questo file. Non ho aggiornato
  `AGENT_COORDINATION.md`: lo deve annotare il coordinatore (registro, esito, grafo Graphify non
  usato).
- Verifica (skill verification-loop, sui soli file bot2):

  | Fase | Esito |
  |---|---|
  | Compilazione | non applicabile |
  | Tipi | non eseguita (pyright non installato) |
  | Ruff | PASS |
  | Test | PASS: 353/353 sui 4 file dell'incarico, più 43/43 di `test_bot2_run.py` |
  | Copertura | non misurata (pytest-cov assente) |
  | Sicurezza | PASS: nessuna chiave, nessun import da `broker/`, `bot/`, `agents/` o `llm` |
  | Modifiche | solo questo documento |
  | Accettazione sull'ambiente reale | non applicabile |
