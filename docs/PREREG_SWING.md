# Preregistrazione: ricerca swing trading per un bot da 1000 EUR (solo demo)

27 novembre 2026. Documento della fase 0, da congelare **prima** del primo backtest. Il coordinatore
calcola lo sha256 di questo file e lo registra insieme allo sha256 di
`~/.tradingagents/ricerca/swing/snapshot-20261127/manifest.json`. Dopo il congelamento il file non
si modifica: ogni cambiamento è una nuova versione, con un nuovo hash, e tutte le configurazioni già
provate restano nel conteggio N.

Solo ricerca: nessun ordine, nemmeno sul conto demo, nessun import da `tradingagents/broker/`, nessun
LLM durante i calcoli. Il codice nuovo va solo in `research/swing_*.py` e `tests/test_swing_*.py`.

## In breve

- **Prove totali N = 40**: 5 famiglie × 8 varianti. I controlli C1 e C2, gli scenari di costo, le
  dimensioni di posizione, gli sfasamenti del calendario e i vicini a ±20% non sono prove, perché non
  si usano per scegliere. Bollinger non si rifà.
- **Blocchi**: riscaldamento 2005, addestramento 2006-01-03 → 2014-12-31, convalida 2015-01-02 →
  2019-12-31, holdout 2020-01-02 → 2026-11-25, aperto **una sola volta** e solo per 1-2 finaliste.
- **Caso che decide**: posizione da 200 EUR, al massimo 5 posizioni, costi base, commissione azioni
  **$2** per lato. Su un'azione USA questo fa **1,91% a giro**. Un ETF USA (CFD) costa 0,39% a giro.
- **Soglie principali**: Sharpe deflazionato ≥ 0,95 con N = 40; reality check max-t significativo
  al 5% familywise e SPA con p ≤ 0,05; C1 battuto con p ≤ 0,01; Sharpe superiore di almeno 0,10 al migliore
  tra SPY e C2 (entrambi a pari volatilità); almeno 5 sotto-periodi positivi su 7.
- **Aspettativa dichiarata**: l'esito più probabile è nullo. Le ragioni sono nella sezione 0.2.

## 0. Scopo, aspettativa, regole

### 0.1 Domanda

Esiste una regola swing solo lunga (tenuta di 2-20 sedute), eseguibile su eToro con 1000 EUR e
posizioni da 100-400 EUR? Al netto dei costi, che dipendono dalla dimensione della posizione, deve
battere sia il compra e tieni dello stesso universo sia l'SPY a pari volatilità, e farlo **fuori
campione**.

### 0.2 Aspettativa (da riportare all'utente, non da nascondere)

1. `docs/RESEARCH_2026-11-27.md`: 50 configurazioni, nessuna promossa. Il risultato nullo è valido.
2. `docs/BOT_BACKTEST.md`: il rimbalzo di Bollinger sugli ETF UCITS è **FAIL** allo 0,35% a giro. Il
   rendimento oltre lo stesso ETF negli stessi giorni è −0,018% a trade in addestramento e +0,047% in
   test.
3. Con 200 EUR a posizione e $2 per lato, un trade su un'azione deve rendere **più dell'1,91% lordo**
   solo per andare in pari. Per una tenuta di 2-10 giorni su titoli molto grandi è un margine raro. Le
   famiglie su azioni (F1 su G1, F5 e la parte azionaria di F2) quasi certamente non passano sotto i
   400 EUR a posizione. Le includiamo perché l'utente vuole conoscere la soglia, e perché la
   commissione per l'Italia ($1 o $2) non è ancora verificata.
4. Le soglie della sezione 6 sono severe di proposito. Con 40 prove e 14 anni di dati, l'eccesso
   sull'SPY a pari volatilità (la serie d di 6.1) deve avere uno Sharpe intorno a 0,9-1,1 l'anno
   (esempio in 6.6). Una soglia più bassa produrrebbe falsi positivi.

### 0.3 Cosa vuol dire "guardare l'holdout"

È vietato, prima che esista il file di congelamento delle finaliste (sezione 5.3), eseguire su date
dal 2020-01-02 in poi qualsiasi regola F1-F5, C1 o C2, o calcolare statistiche di rendimento di una
strategia. Sono ammessi solo i controlli automatici di qualità dei dati della sezione 1.5, che non
calcolano rendimenti di strategia. Chi viola la regola invalida la ricerca, e il coordinatore lo
dichiara nel report.

## 1. Universo e dati

### 1.1 Gruppi (elenco chiuso, deciso dall'utente prima di qualsiasi risultato)

| Gruppo | Strumenti | n | Come si comprano su eToro | Note sulla storia |
|---|---|---|---|---|
| G1 azioni USA | AAPL MSFT NVDA AMZN GOOGL META AVGO TSLA JPM V MA UNH XOM JNJ PG HD COST WMT KO PEP MRK ABBV LLY CVX BAC CRM ORCL NFLX AMD ADBE CSCO TMO MCD ABT DIS CAT GE IBM QCOM TXN INTU AMGN HON LOW NKE SBUX BA T VZ PFE INTC | 50 | azioni reali, commissione fissa in $ + spread | quotate più tardi: MA (2006), V (2008), AVGO (2009), TSLA (2010), META (2012), ABBV (2013) |
| G2 ETF settoriali USA | XLK XLF XLE XLV XLY XLP XLI XLU XLB XLRE XLC | 11 | CFD per i clienti UE, 0,15% per lato | XLRE dal 2015-10, XLC dal 2018-06 |
| G3 ETF indice, paese e materie prime | SPY QQQ IWM DIA EFA EEM VGK EWJ EWG EWZ FXI TLT IEF GLD SLV USO | 16 | CFD per i clienti UE, 0,15% per lato | VGK dal 2005-03, SLV e USO dal 2006-04 |
| G4 UCITS (gruppo separato) | CSPX.L IWDA.AS EIMI.L CNDX.L EXS1.DE VGWD.DE XY4P.DE EXSA.DE IGLN.L IUSN.DE EUNA.DE | 11 | reali, 0,15% per lato (what-if misurato) + spread misurato | dal 2012; EIMI dal 2014, VGWD ed EUNA dal 2017, IUSN dal 2018 |

Il compito parla di "10 UCITS", ma l'elenco ne contiene 11. Si usano tutti e 11, come nello snapshot
e in `docs/BOT_BACKTEST.md`.

Universi delle famiglie: **U_A** = G1 ∪ G2 ∪ G3 (77 strumenti), **U_E** = G2 ∪ G3 (27 ETF), **U_S** = G1
(50 azioni). G4 si usa solo per la prova di trasferibilità della sezione 5.4.

### 1.2 Serie ausiliarie, non negoziate

- `^VIX` (file `_VIX.csv`): solo la chiusura, come filtro di F3.
- `SPY`: filtro di trend di F3 e benchmark. È anche uno strumento di G3.
- `CSPX.L`: benchmark del solo gruppo G4.
- `^IRX` (file `_IRX.csv`) è nello snapshot ma **non si usa**. La liquidità rende 0%, sia per la
  strategia sia per i benchmark, e la leva dei benchmark a pari volatilità non paga finanziamento.
  Entrambe le scelte favoriscono il benchmark, quindi sono prudenti.

### 1.3 Snapshot

- Percorso: `~/.tradingagents/ricerca/swing/snapshot-20261127/`, con un file `<TICKER>.csv` per
  strumento (`^` diventa `_`), la sottocartella `ucits/` per G4, `manifest.json` con lo sha256 di
  ogni file e `qualita.csv`. Fonte: Yahoo, `Ticker.history(auto_adjust=True)`, quindi OHLC rettificati
  per split e dividendi.
- **Ultima barra usata: 2026-11-25** per G1-G3 e le serie ausiliarie. Il 26/11 è il Ringraziamento
  (borsa chiusa) e il 27/11 è una mezza seduta ancora in corso al momento dello scaricamento, quindi
  esclusa. Per G4 vale l'ultima barra comune ≤ 2026-11-25.
- Nessun accesso alla rete durante i calcoli: tutti i giri leggono solo lo snapshot. Se si riscarica,
  è un altro snapshot e va congelato di nuovo prima di usarlo.

### 1.4 Ammissibilità di uno strumento nel giorno t

1. Almeno 252 barre valide fino a t compreso. Serve a riscaldare la SMA200 e il momentum a 60 giorni.
2. G1-G3: mediana di Close × Volume sulle ultime 20 barre ≥ 20 milioni di $. Le posizioni da 100-400
   EUR sono comunque meno di un milionesimo del volume giornaliero.
3. G4: nessun filtro di volume, perché il volume Yahoo dei listing LSE e Xetra non è affidabile. Al
   suo posto vale la regola delle barre piatte (1.5, punto 3).

### 1.5 Qualità dei dati (prima del primo giro, decisa solo su criteri di dato e mai sui rendimenti)

1. **Barra non valida**: un prezzo ≤ 0 o mancante, oppure Low > min(Open, Close) o High < max(Open,
   Close) per più dello 0,1% relativo. Sotto lo 0,1% la barra si corregge: Low = min(Low, Open,
   Close) e High = max(High, Open, Close). Per G1-G3 è non valida anche una barra con Volume = 0.
   Su una barra non valida non si eseguono acquisti né vendite, non si valutano stop e non nascono
   segnali. La posizione resta aperta e il valore resta quello dell'ultima chiusura valida.
2. Uno strumento con più dello 0,5% di barre non valide in un blocco è escluso da quel blocco, e
   l'esclusione si registra prima del giro.
3. **Barre piatte (G4)**: Open = High = Low = Close e Volume = 0, come nelle prime barre di CSPX.L.
   Valgono come barre non valide. Se in un blocco sono più del 5%, lo strumento è escluso da quel
   blocco.
4. **Salti sospetti**: |Open_t / Close_{t−1} − 1| > 8% mentre l'SPY, nello stesso giorno, si muove
   meno del 2%. In più, ogni salto oltre il 25% già segnato in `qualita.csv` (per esempio NVDA il
   2026-11-23 a +31,5%). L'agente dei dati li confronta con gli eventi societari. Uno scorporo
   (spin-off) non rettificato da Yahoo si corregge moltiplicando l'OHLC precedente per
   Open_t / Close_{t−1} del giorno dell'evento. Gli scorpori da verificare sono ABT→ABBV (2013),
   HON→Garrett e Resideo (2018), PFE→Viatris (2020), MRK→Organon (2021), IBM→Kyndryl (2021),
   T→WBD (2022), GE→GEHC (2023) e GE→GEV (2024): le date vanno lette dalla fonte, non da qui. I salti
   per gli utili sono veri e restano. USO nell'aprile 2020 (raggruppamento 1:8): controllare che la
   serie sia rettificata.

### 1.6 Survivorship bias (dichiarato: **distorsione ottimistica, forte su G1**)

- I 50 titoli sono le grandi capitalizzazioni del **2026**: vincitori noti a posteriori. Comprare i
  ribassi (F1, F5) su titoli che sappiamo essere sopravvissuti e cresciuti è la situazione **più
  favorita** da questo bias: ogni ribasso del campione è stato, per costruzione, recuperato. Anche le
  rotture (F2) ne beneficiano, perché i titoli del campione sono quelli i cui trend sono continuati.
- Il bias è **più forte nell'holdout**: la scelta fatta nel 2026 premia proprio chi è salito nel
  2020-2026 (NVDA, AVGO, LLY, ...). Per le azioni, quindi, nemmeno l'holdout è pulito.
- Gli ETF di G2 e G3 sono quasi privi di survivorship: nessuno è stato chiuso. Resta un bias lieve di
  scelta, perché sono quelli diventati grandi e liquidi.
- **Come si tratta** (regole fissate ora):
  1. Il benchmark decisivo per le famiglie su azioni è **C2 sullo stesso universo di sopravvissuti**
     (compra e tieni a pesi uguali dei 50), oltre all'SPY. Il C2 assorbe la deriva dovuta alla
     sopravvivenza. Battere solo l'SPY, con un universo di sopravvissuti, non dimostra nulla.
  2. Anche C1 (ingresso casuale) usa gli stessi titoli, quindi beneficia della stessa deriva.
  3. Criterio di concentrazione G8 (sezione 8): togliendo il titolo con il P&L migliore, il risultato
     deve restare positivo.
  4. Ogni risultato su G1 si riporta con l'etichetta "**ottimistico (survivorship)**". Un universo
     ricostruito alla data (le grandi del 2005, comprese le fallite) non è disponibile su Yahoo: resta
     un limite (sezione 11).

## 2. Famiglie, griglie e numero di prove

### 2.1 Regole comuni a tutte le famiglie

- Solo lungo, nessuna leva, nessun target di profitto.
- Segnali calcolati sulla chiusura t, con dati ≤ t. Esecuzione secondo la sezione 3.
- "Tenuta H" è il numero di chiusure in posizione. La vendita avviene all'apertura dopo la H-esima
  chiusura.
- Le uscite di regola (tempo, SMA5, ribilanciamento) contano solo da 2 chiusure in posizione in su.
  Gli stop valgono da subito.
- La priorità decide chi entra quando i segnali sono più dei posti liberi. A parità decide l'ordine
  alfabetico del ticker.
- Gli indicatori sono definiti esattamente nella sezione 10.5.

### 2.2 F1: pullback nel trend (universo dato dalla griglia)

Condizione di trend fissa: Close_t > SMA200_t. Nessuno stop. Priorità: RSI(2) più basso per il
trigger RSI; calo percentuale a 3 giorni più forte per il trigger dei 3 ribassi.

| ID | Trigger | Uscita | Universo |
|---|---|---|---|
| F1-1 | RSI(2) < 10 | Close > SMA5, al più tardi dopo 10 chiusure | U_S |
| F1-2 | RSI(2) < 10 | Close > SMA5, al più tardi dopo 10 chiusure | U_E |
| F1-3 | RSI(2) < 10 | a tempo, H = 5 | U_S |
| F1-4 | RSI(2) < 10 | a tempo, H = 5 | U_E |
| F1-5 | 3 chiusure consecutive in calo | Close > SMA5, al più tardi dopo 10 chiusure | U_S |
| F1-6 | 3 chiusure consecutive in calo | Close > SMA5, al più tardi dopo 10 chiusure | U_E |
| F1-7 | 3 chiusure consecutive in calo | a tempo, H = 5 | U_S |
| F1-8 | 3 chiusure consecutive in calo | a tempo, H = 5 | U_E |

### 2.3 F2: rottura di Donchian (U_A)

Entrata: Close_t > massimo degli High da t−N a t−1. Stop iniziale fisso m × ATR14_t sotto il prezzo
d'ingresso. Uscita a tempo dopo H chiusure. Nessun filtro di trend. Priorità: (Close_t − canale) /
ATR14_t, dal valore più alto.

| ID | N | m (ATR) | H |
|---|---|---|---|
| F2-1 | 20 | 2,0 | 10 |
| F2-2 | 20 | 2,0 | 20 |
| F2-3 | 20 | 3,0 | 10 |
| F2-4 | 20 | 3,0 | 20 |
| F2-5 | 55 | 2,0 | 10 |
| F2-6 | 55 | 2,0 | 20 |
| F2-7 | 55 | 3,0 | 10 |
| F2-8 | 55 | 3,0 | 20 |

### 2.4 F3: rimbalzo da ipervenduto sugli ETF con filtro VIX e trend (U_E)

Entrata se valgono insieme:

1. Close_t < min(Close_{t−1}, …, Close_{t−4}), cioè la chiusura più bassa di 5 sedute;
2. VIX_t ≥ (1 + v) × SMA10(VIX)_t;
3. il filtro di trend della griglia, se presente.

Uscita a tempo dopo H chiusure. Stop di emergenza fisso a 3 × ATR14_t, uguale per tutte le varianti.
Priorità: Close_t / Close_{t−5} − 1, dal più negativo.

| ID | v | Filtro di trend | H |
|---|---|---|---|
| F3-1 | 5% | SPY: Close > SMA200 | 5 |
| F3-2 | 5% | SPY: Close > SMA200 | 10 |
| F3-3 | 5% | nessuno | 5 |
| F3-4 | 5% | nessuno | 10 |
| F3-5 | 10% | SPY: Close > SMA200 | 5 |
| F3-6 | 10% | SPY: Close > SMA200 | 10 |
| F3-7 | 10% | nessuno | 5 |
| F3-8 | 10% | nessuno | 10 |

F1 su U_E e F3 sono parenti stretti del Bollinger già bocciato. Le aspettative su di loro sono basse.

### 2.5 F4: rotazione per momentum (U_E)

Ogni H sedute del calendario del portafoglio (sezione 3.6), sulla chiusura:

1. si ordinano gli ETF ammissibili per Close_t / Close_{t−L} − 1;
2. si tengono solo quelli con valore > 0 (filtro assoluto fisso);
3. l'insieme obiettivo sono i primi k.

All'apertura seguente si vende ciò che è uscito dall'insieme e si compra ciò che è entrato. Chi resta
nell'insieme **non si tocca** e non paga costi. Nessuno stop. Se gli ETF con momentum positivo sono
meno di k, i posti restano in liquidità. Un ETF che resta tra i primi può superare le 20 sedute di
tenuta: è ammesso, perché venderlo e ricomprarlo alla stessa apertura costerebbe solo commissioni. La
distribuzione delle tenute si riporta.

| ID | L | k | H |
|---|---|---|---|
| F4-1 | 20 | 3 | 5 |
| F4-2 | 20 | 3 | 10 |
| F4-3 | 20 | 5 | 5 |
| F4-4 | 20 | 5 | 10 |
| F4-5 | 60 | 3 | 5 |
| F4-6 | 60 | 3 | 10 |
| F4-7 | 60 | 5 | 5 |
| F4-8 | 60 | 5 | 10 |

### 2.6 F5: inversione di breve sulle azioni nel trend lungo (U_S)

Stessa meccanica di ribilanciamento di F4. Ogni H sedute, tra le azioni ammissibili con Close_t >
SMA200_t, si ordinano per Close_t / Close_{t−L} − 1 crescente. L'insieme obiettivo sono i k
peggiori. Nessuno stop.

| ID | L | k | H |
|---|---|---|---|
| F5-1 | 5 | 3 | 5 |
| F5-2 | 5 | 3 | 10 |
| F5-3 | 5 | 5 | 5 |
| F5-4 | 5 | 5 | 10 |
| F5-5 | 10 | 3 | 5 |
| F5-6 | 10 | 3 | 10 |
| F5-7 | 10 | 5 | 5 |
| F5-8 | 10 | 5 | 10 |

### 2.7 Controlli (non sono prove)

- **C1, ingresso casuale con la stessa durata e la stessa frequenza.** Si prende il registro dei trade
  della configurazione e lo si sposta in blocco di s sedute, con s casuale (algoritmo esatto in 6.4).
  Lo stesso spostamento vale per tutti gli strumenti, e ogni trade conserva strumento, durata, tipo
  di uscita e costi. Così si mantengono la frequenza, la concorrenza tra posizioni e l'affollamento
  dei segnali nei giorni di panico. Si confronta solo *quando* si entra. Un'estrazione indipendente
  per ogni trade, invece, romperebbe l'affollamento e darebbe valori p troppo ottimistici.
- **C2, compra e tieni a pesi uguali** sull'universo della configurazione (U_S, U_E, U_A o G4).
  - Contiene gli strumenti ammissibili a fine mese, ribilanciati a 1/n sulla chiusura dell'ultima
    seduta del mese. Non paga costi, il che lo favorisce.
  - Uno strumento entra al primo fine mese dopo essere diventato ammissibile.
  - Si usa in due versioni:
    - **a pari esposizione**: rendimento giornaliero × ē, dove ē è l'esposizione media della
      strategia;
    - **a pari volatilità**: rendimento giornaliero × σ_strategia / σ_C2.
- **SPY a pari volatilità** (CSPX.L per G4): rendimento giornaliero × w, con w = σ_strategia /
  σ_SPY calcolato sullo stesso blocco. Senza costi e senza finanziamento se w > 1. Con la liquidità a
  0%, batterlo equivale ad avere uno Sharpe più alto.
- **Bollinger: controllo negativo già bocciato, non si rifà.** Si usa solo come riferimento noto:
  una famiglia di rimbalzo sugli ETF che non fa chiaramente meglio di quei numeri è, di fatto, la
  stessa cosa.

### 2.8 Conteggio

**N = 40** (F1-1 … F5-8), il numero usato nella correzione decisiva. Come sensibilità, solo per
informazione, si riporta anche **N = 54**: le 40, più le 9 combinazioni del bot Bollinger, più le 5
regole swing esplorate il 21/11 (`docs/RICERCA_STRATEGIE.md`).

Le seguenti varianti **non** contano come prove e **non** possono servire a scegliere:

- gli scenari di costo e la commissione $1/$2;
- le dimensioni di posizione 100 e 400 EUR;
- gli sfasamenti del calendario di F4 e F5;
- i vicini a ±20%;
- il ritardo di una seduta in più;
- la prova su G4.

Ogni altro giro va aggiunto a N e dichiarato.

## 3. Regole di esecuzione (senza lookahead)

### 3.1 Ordine degli eventi nella seduta t

È lo stesso ordine di `tradingagents/quant/trade_sim.py`.

1. **Apertura di t.**
   1. Si vendono all'Open_t le posizioni segnate per l'uscita alla chiusura t−1.
   2. Si eseguono gli acquisti decisi alla chiusura t−1, nell'ordine di priorità, con i controlli di
      3.3 e 3.4.
   Le vendite vengono prima degli acquisti, e i posti liberati sono subito riutilizzabili.
2. **Durante t (stop).** Lo stop è fisso, stop = prezzo d'ingresso × (1 − sl_pct). Si controllano
   solo le posizioni con barra valida in t.
   - Se la posizione **non** è entrata oggi e Open_t ≤ stop, l'uscita è all'**Open_t**: il salto
     oltre lo stop si paga per intero.
   - Altrimenti, se Low_t ≤ stop, l'uscita è al prezzo di stop.
   - Nel giorno d'ingresso conta solo Low_t ≤ stop, perché l'apertura è il prezzo d'ingresso.
   - Non ci sono target, quindi non esiste il caso "stop e target nella stessa barra". Se una
     variante futura li aggiunge, vince lo stop.
3. **Chiusura di t.**
   1. Le chiusure in posizione aumentano di 1.
   2. Le posizioni si valutano a Close_t.
   3. Si valutano le uscite di regola, che si eseguono all'apertura di t+1.
   4. Si calcolano i segnali nuovi solo sugli strumenti senza posizione aperta e senza ordine in
      attesa. Uno strumento con un'uscita segnata è ancora "in posizione", quindi il primo
      riacquisto possibile è un segnale alla chiusura dopo la vendita.
   5. Si creano gli ordini, fino ai posti liberi.

### 3.2 Limiti del portafoglio

| Parametro | Valore |
|---|---|
| Capitale iniziale per blocco | 1000 EUR, liquidità a 0% |
| Dimensione per posizione P | **200 EUR (decisiva)**; 100 e 400 EUR solo informative |
| Posizioni contemporanee K | 5 con P = 200; 10 con P = 100; 2 con P = 400 |
| Tetto per titolo | 1 posizione per ticker, nessun incremento successivo, al massimo P EUR |
| Leva, vendite allo scoperto | nessuna |
| Contabilità | **nominale fisso, senza capitalizzazione**: ogni posizione vale P anche dopo guadagni o perdite |
| Liquidità insufficiente | dimensione = min(P, (liquidità − F_eur) / (1 + f)); rifiutato se sotto 0,5 × P |
| Posti liberi alla chiusura t | K − (posizioni aperte − uscite segnate) |
| F4 e F5 con k > K (P = 400) | si comprano solo i primi K dell'insieme obiettivo |

### 3.3 Salti all'apertura

- **Acquisto con stop** (F2, F3): se Open_{t+1} ≤ Close_t × (1 − sl_pct), l'ordine si annulla
  ("salto in apertura") e si registra tra gli scarti. È la stessa regola di `trade_sim`.
- **Acquisto senza stop** (F1, F4, F5): si compra all'Open_{t+1} qualunque sia il salto. È un rischio
  della regola, e resta a suo carico.
- Le uscite di regola e a tempo avvengono all'apertura successiva, qualunque sia il salto.
- I fine settimana e le festività sono semplici salti tra una barra e la successiva: nessun
  trattamento speciale.

### 3.4 Barre mancanti

Se lo strumento non ha una barra valida in t+1, l'ordine d'acquisto si **annulla**, senza
riportarlo alla seduta dopo, e si registra come scarto. Questo differisce da `trade_sim`, che riporta
l'ordine. L'uscita segnata, invece, si esegue alla prima apertura valida successiva.

### 3.5 Confini dei blocchi

- Ogni giro parte senza posizioni, con 1000 EUR. Il primo segnale è alla chiusura della prima seduta
  del blocco.
- All'ultima chiusura del blocco le posizioni ancora aperte si chiudono a Close, **pagando i costi di
  uscita**, con `open_at_end = True`.
- Il giro "addestramento + convalida" è **un solo giro continuo** dal 2006-01-03 al 2019-12-31, non
  la somma di due giri.
- Nella fase di selezione i dati si **troncano al 2019-12-31 prima di calcolare gli indicatori**.

### 3.6 Calendario di F4 e F5

- Il calendario del portafoglio sono le date dell'SPY nel blocco, numerate da 0.
- Il ribilanciamento cade alla chiusura delle sedute j con (j − o) mod H = 0, dove o è lo
  sfasamento.
- **Sfasamento decisivo: o = 0.** Come robustezza si provano anche o ∈ {0, 1, 2, 3, 4} per H = 5 e
  o ∈ {0, 2, 4, 6, 8} per H = 10 (criterio G10).

### 3.7 Ritardo come sensibilità

Si rifà ogni candidata con l'ingresso all'Open_{t+2}. Il risultato si riporta e non decide nulla.

## 4. Modello dei costi

### 4.1 Formula per lato (frazioni, non percentuali)

```
ingresso:  prezzo_eseguito = Open × (1 + s_g + q)
           commissione     = P × f_g + F_g / K_FX                   [EUR]
           unità           = P / prezzo_eseguito
uscita:    prezzo_eseguito = rif × (1 − s_g − q)        rif = Open, prezzo di stop o Close a fine blocco
           incasso         = unità × prezzo_eseguito
           commissione     = incasso × f_g + F_g / K_FX
P&L netto  = incasso − commissione_uscita − P − commissione_ingresso
lordo      = P × (rif_uscita / Open_ingresso − 1)                    [nessun costo]
costo      = lordo − P&L netto
```

- s_g: mezzo spread per lato del gruppo g, oppure dello strumento per G4.
- q: slittamento all'apertura. Il bot vero esegue minuti dopo l'apertura Yahoo.
- f_g: commissione proporzionale.
- F_g: commissione fissa in $ per lato.
- **K_FX = 1,10 $ per EUR**, fisso. Pesare la commissione fissa sulla posizione è una questione di
  costi di oggi, non di cambio storico. Uno scarto del ±10% sul cambio cambia il peso della
  commissione di ∓10%, e lo scenario di stress lo copre.

### 4.2 Parametri per gruppo e scenario

| Gruppo | Voce | Ottimistico | **Base** | Stress (+30% su ogni voce) |
|---|---|---|---|---|
| G1 azioni USA | s | 0,010% | 0,020% (`MARKET_SPREAD`, `research/costi_etoro.py`) | 0,026% |
| | q | 0 | 0,025% | 0,0325% |
| | f | 0 | 0 | 0 |
| | F | $1 | **$2** (decisivo); $1 riportato come "base-$1" | $2,60 |
| G2, G3 ETF USA come CFD | s | 0,010% | 0,020% | 0,026% |
| | q | 0 | 0,025% | 0,0325% |
| | f | 0,15% (contrattuale) | 0,15% | 0,195% |
| | F | 0 | 0 | 0 |
| G4 UCITS | s | 0,5 × misurato | misurato (tabella 4.3) | 1,3 × misurato |
| | q | 0 | 0,025% | 0,0325% |
| | f | 0 (commissione 0,0 vista all'apertura sul demo) | 0,15% (what-if misurato) | 0,195% |

**Cambio EUR/USD.** Per trade costa 0: il what-if eToro misura "ricarico di cambio zero"
(`docs/BOT_BACKTEST.md`, §9). Una tantum, lo 0,75% al deposito e lo 0,75% al prelievo pesano sul
totale del periodo negli scenari base e stress (−15 EUR in tutto). Lo scenario ottimistico non li
conta. Questa voce non entra nelle statistiche per trade né nei test, e si riporta a parte. Costo
notturno: 0, perché si comprano azioni reali e CFD senza leva (`costi_etoro.py`).

Rispetto a `docs/BOT_BACKTEST.md` (0,35% a giro sugli UCITS) questo modello è più prudente di 0,02-0,09
punti a giro, perché conta separatamente spread e slittamento.

### 4.3 Spread misurati per G4 (per lato, il massimo tra spread e costo d'ingresso di `BOT_BACKTEST.md` §9)

CSPX.L 0,011% · IWDA.AS 0,017% · CNDX.L 0,026% · EIMI.L 0,043% · EXS1.DE 0,026% · EXSA.DE 0,031% ·
IUSN.DE 0,034% · VGWD.DE 0,026% · IGLN.L 0,018% · EUNA.DE 0,043% · XY4P.DE 0,034%.

### 4.4 Costo a giro risultante (andata e ritorno, prima della variazione del nozionale)

| Strumento | P = 100 EUR | **P = 200 EUR** | P = 400 EUR |
|---|---|---|---|
| Azione USA, base $2 | 3,73% | **1,91%** | 1,00% |
| Azione USA, base $1 | 1,91% | 1,00% | 0,54% |
| Azione USA, stress ($2,60) | 4,84% | 2,48% | 1,30% |
| Azione USA, ottimistico ($1) | 1,84% | 0,93% | 0,47% |
| ETF USA (CFD), base | 0,39% | 0,39% | 0,39% |
| ETF USA (CFD), stress / ottimistico | 0,51% / 0,32% | 0,51% / 0,32% | 0,51% / 0,32% |
| UCITS, base (da CSPX a EIMI) | 0,37-0,44% | 0,37-0,44% | 0,37-0,44% |

### 4.5 Soglia di dimensione

Per ogni configurazione, dai trade dell'addestramento + convalida:

- g = rendimento lordo medio per trade;
- x = rendimento lordo medio oltre la deriva dello strumento, cioè la media di (lordo_i / P − μ_i ×
  giorni_i), con μ_i il rendimento giornaliero medio dello strumento nel blocco;
- c_p = la parte proporzionale per lato (s + q + f).

```
P*_0   = 2 × F_eur / (g − 2 c_p)     sotto questa dimensione il trade medio perde
P*_exc = 2 × F_eur / (x − 2 c_p)     sotto questa dimensione non batte il tenere lo stesso titolo
```

Il denominatore deve essere > 0; altrimenti la riga dice "nessuna dimensione conviene". Si riportano
entrambe le soglie con F = $1 e con F = $2. **P\*_exc è la soglia sotto cui la strategia non
conviene.** Esempio: con g = 0,8% su un'azione e c_p = 0,045%, si ottiene P\*_0 = 512 EUR con $2 e
256 EUR con $1.

### 4.6 Caso decisivo

Tutti i criteri della sezione 8 si valutano con **P = 200, K = 5, costi base, F = $2**, salvo quando il
criterio nomina lo stress. Le dimensioni 100 e 400, l'ottimistico e il base-$1 si riportano e non
decidono. Si possono cambiare solo con le decisioni della sezione 11.2, prese **prima** del primo
giro.

## 5. Blocchi di dati

### 5.1 Date

| Blocco | Da | A | Sedute (circa) | Uso |
|---|---|---|---|---|
| Riscaldamento | 2005-01-03 | 2005-12-30 | 252 | solo indicatori |
| Addestramento | 2006-01-03 | 2014-12-31 | 2265 | griglia completa; scelta di una variante per famiglia |
| Convalida | 2015-01-02 | 2019-12-31 | 1258 | conferma fuori campione delle 5 scelte |
| Addestramento + convalida | 2006-01-03 | 2019-12-31 | 3523 | cancelli G1-G10, correzione per test multipli |
| **Holdout** | 2020-01-02 | 2026-11-25 | 1736 | **una sola volta**, solo le 1-2 finaliste congelate |

Gli strumenti quotati dopo il 2005 entrano quando diventano ammissibili (1.4).

### 5.2 Perché queste date (la proposta regge e non serve correggerla)

- **L'addestramento contiene il mercato orso lungo** del 2008 (−55% dell'S&P 500), il rimbalzo del
  2009, il 2010 e la crisi dell'euro del 2011.
- **La convalida contiene regimi diversi**: il 2015-16 (petrolio e Cina), la bassa volatilità del
  2017 e il Q4 2018 (−19,8%).
- **L'holdout contiene regimi assenti prima del 2020**:
  - il crollo più rapido della storia (COVID, −34% in 23 sedute);
  - il 2022, con l'inflazione, i tassi da 0 al 4,5% e azioni e obbligazioni in calo insieme (TLT
    −31%): un regime che dal 2006 al 2019 non esiste, perché i bond coprivano le azioni;
  - il 2023-25, con il rialzo concentrato su poche mega-capitalizzazioni.
- **Alternative scartate.**
  - Holdout 2018-2026: lascerebbe alla convalida solo il 2015-2017, senza un vero periodo di stress.
  - Addestramento 2006-2012, convalida 2013-2017 e holdout 2018-2026: la convalida sarebbe un solo
    lungo rialzo calmo.
- **Contaminazione dichiarata.** Il 2016-2026 è già stato guardato con regole swing simili su 25
  strumenti (`docs/RICERCA_STRATEGIE.md`, 21/11), e il 2021-2026 con il Bollinger. L'holdout è vergine
  per queste griglie e per questo universo, **non** per la scelta delle famiglie. Il solo test davvero
  nuovo resterà il demo in avanti (11.2, punto 5).

### 5.3 Protocollo dell'holdout

1. **Fase A**: tutte le 40 configurazioni in addestramento, convalida e addestramento + convalida, nel
   caso decisivo.
2. **Scelta per famiglia, solo sull'addestramento.**
   - Punteggio: S_c = 0,5 × Sharpe_c + 0,5 × media degli Sharpe dei vicini di Hamming 1 (le varianti
     che differiscono in un solo parametro: 3 vicini in una griglia 2×2×2).
   - Sono ammesse solo le varianti con almeno 150 trade e almeno 40 settimane distinte con un
     ingresso.
   - A parità entro 1e-9 vince l'ID più basso. Se nessuna variante è ammessa, la famiglia è scartata
     per "prove insufficienti".
   - `pick_by_neighbourhood` di `walkforward.py` **non si usa**: con griglie binarie tutti i punti
     sono vicini di tutti, e la scelta degenera.
3. **Fase B**: sulle ≤ 5 scelte si fanno i cancelli G1-G10 (sezione 8).
4. **Finaliste**: tra le scelte che passano tutti i cancelli si tengono le **2 con il DSR più alto**,
   al più una per famiglia.
   - Con `walkforward.freeze_selection` si scrive
     `~/.tradingagents/ricerca/swing/finaliste.json` (modalità "x", senza sovrascrittura). Il file
     contiene i parametri, l'impronta `data_fingerprint` dei dati dal 2005-01-03 al 2019-12-31 e lo
     sha256 di questo documento.
   - **Se nessuna scelta passa, l'holdout NON si apre.** L'esito è nullo e l'holdout resta riservato
     per una preregistrazione futura.
5. **Fase C.** Il caricatore dei dati rifiuta le date ≥ 2020-01-02, a meno che esistano sia
   `finaliste.json` sia il flag `--apri-holdout`. Un solo giro calcola tutto:
   - le finaliste in ogni scenario e dimensione;
   - C1 e C2;
   - i sotto-periodi;
   - la prova su G4.
   Il giro scrive `holdout_aperto.json` con data e ora. Un secondo giro è ammesso solo per un difetto
   del motore che non tocca la logica delle regole: va dichiarato con il diff, e restano riportati
   entrambi i risultati.

### 5.4 G4 (UCITS): solo trasferibilità, informativa

Con le storie che partono nel 2012-2018, G4 non ha un addestramento utilizzabile, quindi non si usa
per scegliere nulla. Se una finalista è una regola su ETF (F1 su U_E, F2, F3, F4), la si rifà
**congelata** su G4 nella convalida 2015-2019 e, all'apertura dell'holdout, nel 2020-2026. Si usano i
costi UCITS e CSPX.L come benchmark. Il risultato si riporta e non decide. Per i segnali europei
della chiusura t valgono VIX e SPY della stessa data di calendario, che si conoscono prima
dell'apertura europea di t+1. Se la borsa USA era chiusa, vale l'ultimo valore ≤ t.

## 6. Correzione per test multipli

### 6.1 Serie usate

- r_{k,t} = ΔEquity_t / 1000: il rendimento giornaliero della configurazione k a capitale fisso.
- d_{k,t} = r_{k,t} − w_k × r_{SPY,t}, con w_k = sd(r_k) / sd(r_SPY) sul blocco: l'eccesso sull'SPY a
  pari volatilità. La media di d è positiva se e solo se Sharpe_k > Sharpe_SPY.
- Tutti i test usano **serie giornaliere di portafoglio, non i singoli trade**. I trade si
  sovrappongono e si affollano negli stessi giorni (un'ondata di ribassi apre 5 posizioni
  correlate), quindi trattarli come indipendenti sovrastima la significatività.

### 6.2 Sharpe deflazionato (Bailey e López de Prado, 2014), sulla serie d

```
SR   = media(d) / sd(d)                      giornaliero, non annualizzato
V    = varianza campionaria (ddof=1) degli SR giornalieri delle N = 40 configurazioni, stesso blocco
γ    = 0.5772156649 (costante di Eulero-Mascheroni)
SR0  = sqrt(V) × [ (1−γ) × Φ⁻¹(1 − 1/N) + γ × Φ⁻¹(1 − 1/(N·e)) ]
       con N = 40 il fattore tra parentesi vale 2,19; con N = 54 vale 2,31
ρ_j  = autocorrelazione campionaria di d al ritardo j
VIF  = max(1, 1 + 2 × Σ_{j=1..20} (1 − j/21) × ρ_j)     finestra di Bartlett, 20 = tenuta massima
T_eff = T / VIF
z    = (SR − SR0) × sqrt(T_eff − 1) / sqrt(1 − γ3 × SR + (γ4 − 1)/4 × SR²)
       γ3 = asimmetria, γ4 = curtosi (non in eccesso, normale = 3) di d
DSR  = Φ(z)
```

Il VIF corregge l'autocorrelazione dovuta alle posizioni tenute più giorni e ai cluster di trade.
Con ρ negativi resta 1, il che è prudente. **Soglia: DSR ≥ 0,95**. N resta 40 anche se le varianti
sono correlate: N efficace non si stima, e anche questo è prudente. Il DSR sulla serie assoluta r si
riporta solo come informazione.

### 6.3 Reality check e SPA (White 2000; Hansen 2005) con bootstrap stazionario

- Si usa il bootstrap stazionario di Politis e Romano (1994), con blocco medio L = 20 sedute,
  B = 2000 replicazioni, e **gli stessi indici per tutte le 40 serie e per l'SPY**, così da
  conservare le correlazioni.
- Algoritmo esatto (sezione 10.6). Per la replicazione b:
  - `starts = rng.integers(0, T, size=T)`, poi `u = rng.random(size=T)`;
  - i_0 = starts[0], e per j ≥ 1: i_j = starts[j] se u[j] < 1/L, altrimenti (i_{j−1} + 1) mod T.
- Si ricalcola d̄*_{k,b} = media di d_k sugli indici della replicazione. Si pone ω_k² =
  (1/B) Σ_b (√T (d̄*_{k,b} − d̄_k))² e t_k = √T × d̄_k / ω_k.
- **Reality check a passo singolo (max-t)**:
  - M*_b = max_k √T (d̄*_{k,b} − d̄_k) / ω_k;
  - la configurazione k è significativa al 5% familywise se t_k > quantile 0,95 di {M*_b}.
- **SPA di Hansen (versione consistente)**:
  - T_SPA = max(0, max_k t_k);
  - Z*_{k,b} = d̄*_{k,b} − d̄_k × 1{ d̄_k ≥ −(ω_k/√T) × sqrt(2 ln ln T) };
  - T*_b = max(0, max_k √T Z*_{k,b} / ω_k);
  - p_SPA = quota di T*_b ≥ T_SPA.
- **Soglie**: la finalista deve passare il max-t, e p_SPA ≤ 0,05. Come sensibilità si riportano i
  risultati con L = 60, che non decidono.

### 6.4 Test contro C1 (spostamenti circolari)

Dati del blocco con T sedute (date SPY, indici 0..T−1). Per ogni trade si conoscono:

- e = indice della seduta d'ingresso;
- x = indice della seduta d'uscita;
- il tipo d'uscita: "apertura" (regola, tempo, ribilanciamento), "intraday" (stop) o "fine blocco".

Algoritmo:

1. Spostamenti possibili: S = {252, …, T − 252}. Se ne estraggono R = min(1000, |S|), senza
   ripetizione, con `rng.choice(S, size=R, replace=False)`.
2. Per ogni s: e' = (e + s) mod T e x' = e' + (x − e).
3. Il trade spostato si scarta se x' > T − 1 (nessun trade scavalca la fine del blocco) o se lo
   strumento non ha una barra valida in e' o in x'.
4. Ingresso all'Open di e'. Uscita all'Open di x' se il tipo è "apertura", alla Close di x' se è
   "intraday" o "fine blocco". Costi con la stessa formula, P = 200 e lo stesso scenario.
5. Statistica: m(s) = rendimento netto medio per trade dei trade tenuti. Si riporta la quota scartata;
   oltre il 10% va segnalata.
6. p_C1 = (1 + #{m(s) ≥ m_reale}) / (R + 1).
7. **Soglie**: p_C1 ≤ 0,01 in addestramento + convalida (Bonferroni sulle 5 scelte per famiglia), e
   p_C1 ≤ 0,025 nell'holdout (Bonferroni su 2 finaliste).

### 6.5 Holdout

Nell'holdout non si rifà la correzione su 40 prove, perché si valutano solo le ≤ 2 finaliste
congelate. Si chiede invece la probabilità che lo Sharpe sia positivo:

```
PSR = Φ( SR × sqrt(T_eff − 1) / sqrt(1 − γ3 × SR + (γ4 − 1)/4 × SR²) )   sulla serie assoluta r
```

con T_eff come in 6.2. **Soglia: PSR ≥ 0,90.**

### 6.6 Ordine di grandezza della soglia (esempio, non decide)

- Supponiamo che lo scarto tipo degli Sharpe annui tra le 40 prove sia 0,30. Allora SR0 = 2,19 ×
  0,30 = 0,66 l'anno.
- Con 14 anni e VIF = 1, l'errore standard dello Sharpe annuo è circa √(1/14) = 0,27.
- DSR ≥ 0,95 richiede quindi SR(d) ≥ 0,66 + 1,645 × 0,27 ≈ **1,10 l'anno**. Con uno scarto tipo di
  0,20 servirebbe circa 0,88.
- Nell'holdout (6,9 anni), PSR ≥ 0,90 richiede uno Sharpe assoluto di circa 1,28 × √(1/6,9) ≈ 0,49.

## 7. Metriche (per configurazione, blocco, scenario e dimensione)

| Metrica | Definizione |
|---|---|
| Rendimento netto per trade | media e mediana di ret_net = P&L netto / P |
| Oltre la deriva per trade | media di (ret_net − μ_strumento × giorni) |
| Rendimento annualizzato | 252 × media(r_t), a capitale fisso; anche il CAGR di Equity_t come riferimento |
| Sharpe | √252 × media(r_t) / sd(r_t), con la liquidità a 0 |
| Profit factor | somma dei P&L netti positivi / |somma dei negativi| |
| Hit rate | quota di trade con P&L netto > 0 |
| Numero di trade | totale, settimane ISO distinte con almeno un ingresso, trade per anno |
| Tempo in mercato | quota di sedute con almeno una posizione alla chiusura; esposizione media ē = media(valore investito / 1000) |
| Max drawdown | max (picco − Equity_t) / picco, con Equity_t = 1000 + P&L cumulato valutato alla chiusura |
| Mesi sott'acqua | la durata più lunga, in mesi (giorni / 30,44), tra un picco e il primo ritorno al picco, più il totale dei mesi sotto il picco; "non recuperato" se il blocco finisce prima |
| Peggior mese | min sui mesi di calendario di (Equity a fine mese − Equity a fine mese precedente) / 1000 |
| Costo totale | somma dei costi in EUR; in % del lordo se il lordo è > 0, altrimenti "lordo ≤ 0: i costi aggravano una perdita"; anche in % del capitale per anno |
| Tenuta | mediana e 90° percentile delle chiusure in posizione |
| Concentrazione | quota di P&L del miglior trade, del miglior 5% dei trade, del miglior ticker e del miglior anno |
| Per gruppo | le righe sopra divise per G1, G2 e G3 nelle famiglie miste (F2); solo informative, vietato promuovere a posteriori un sotto-universo |
| Benchmark | Sharpe e rendimento di SPY e C2, a pari volatilità e a pari esposizione; max drawdown dell'SPY a pari volatilità |
| Soglie di dimensione | P\*_0 e P\*_exc con $1 e con $2 (4.5) |

Il drawdown **non** è un criterio di scarto: l'utente accetta drawdown alti. Ma max drawdown, mesi
sott'acqua e peggior mese vanno riportati per ogni riga.

## 8. Criteri di promozione (fissati ora)

### 8.1 Cancelli prima dell'holdout

Sulla scelta di ogni famiglia, caso decisivo, giro continuo dal 2006-01-03 al 2019-12-31, salvo dove
è scritto "convalida".

| # | Criterio | Soglia |
|---|---|---|
| G1 | Numero di trade | ≥ 150 in addestramento e ≥ 75 in convalida; settimane distinte con un ingresso ≥ 40 in addestramento e ≥ 20 in convalida |
| G2 | Batte i benchmark | Sharpe − max(Sharpe_SPY, Sharpe_C2) ≥ **+0,10** l'anno; lo stesso scarto > 0 **nella sola convalida**; rendimento annualizzato > ē × rendimento di C2 |
| G3 | Sharpe deflazionato | DSR(d) ≥ **0,95**, con N = 40 |
| G4 | Reality check | t_k > quantile 0,95 del max-t bootstrap sulle 40 prove, e p_SPA ≤ **0,05** |
| G5 | Batte il caso (C1) | p_C1 ≤ **0,01** |
| G6 | Tenuta allo stress | con i costi di stress, rendimento netto > 0 e Sharpe > Sharpe_SPY |
| G7 | Sotto-periodi (prima parte) | rendimento netto > 0 in ≥ 4 delle 5 finestre W1-W5; eccesso Σd > 0 in ≥ 3 delle 5 |
| G8 | Non dipende da pochi trade | togliendo i ⌈5% n⌉ trade con il P&L netto più alto, il P&L netto totale resta > 0; togliendo tutti i trade del ticker migliore resta > 0; nessun anno di calendario porta più del 50% del P&L netto |
| G9 | Stabilità ±20% | ogni vicino a un parametro per volta (8.4) ha Sharpe ≥ 0,75 × quello della scelta e P&L netto > 0 |
| G10 | Calendario (solo F4 e F5) | Sharpe > Sharpe_SPY in ≥ 4 dei 5 sfasamenti (3.6) |

Finestre (sotto-periodi):

| Finestra | Periodo | Blocco |
|---|---|---|
| W1 | 2006-2008 | addestramento + convalida |
| W2 | 2009-2011 | addestramento + convalida |
| W3 | 2012-2014 | addestramento + convalida |
| W4 | 2015-2017 | addestramento + convalida |
| W5 | 2018-2019 | addestramento + convalida |
| W6 | 2020-2022 | holdout |
| W7 | 2023-01-01 → 2026-11-25 | holdout |

Il rendimento di una finestra è Σ r_t / 1000 nella finestra. Per l'eccesso si usa il w dell'intero
blocco.

### 8.2 Criteri dell'holdout

Un solo giro, sulle ≤ 2 finaliste, caso decisivo.

| # | Criterio | Soglia |
|---|---|---|
| H1 | Numero di trade | ≥ 100; settimane distinte con un ingresso ≥ 30 |
| H2 | Batte i benchmark | Sharpe > max(Sharpe_SPY, Sharpe_C2), stima puntuale; rendimento > ē × rendimento di C2 |
| H3 | Sharpe credibilmente positivo | PSR(r) ≥ **0,90** |
| H4 | Batte il caso (C1) | p_C1 ≤ **0,025** |
| H5 | Tenuta allo stress | rendimento netto > 0 con i costi di stress |
| H6 | Sotto-periodi (totale) | rendimento netto > 0 in ≥ **5 delle 7** finestre W1-W7; eccesso > 0 in ≥ 4 delle 7 |
| H7 | Non dipende da pochi trade | togliendo il miglior 5% dei trade dell'holdout, P&L netto > 0 |

### 8.3 Esiti possibili

- **Promossa a demo**: G1-G10 e H1-H7 tutti superati. Se passano entrambe le finaliste, si propone
  per prima quella con il DSR più alto prima dell'holdout. **Non** si sceglie in base all'holdout.
  "Promossa" vuol dire solo un demo in avanti, con la spec da scrivere sotto
  `llm-trading-agent-security`: nessun ordine senza conferma esplicita dell'utente.
- **Scartata nell'holdout**: è un esito valido, si riporta così com'è. Le regole non si ritoccano
  per farle passare.
- **Nessuna finalista**: l'holdout non si apre (5.3, punto 4).

### 8.4 Vicini a ±20%, un parametro alla volta

Gli interi si arrotondano al valore intero più vicino diverso dal centro.

| Famiglia | Parametri perturbati (centro → vicini) |
|---|---|
| F1 | soglia RSI 10 → 8, 12 (oppure ribassi consecutivi 3 → 2, 4); SMA200 → 160, 240; SMA5 → 4, 6; tetto 10 → 8, 12 (oppure H 5 → 4, 6). Il periodo dell'RSI resta 2: un ±20% non dà un intero diverso |
| F2 | N 20 → 16, 24 (oppure 55 → 44, 66); m 2,0 → 1,6, 2,4 (oppure 3,0 → 2,4, 3,6); H 10 → 8, 12 (oppure 20 → 16, 24); ATR 14 → 11, 17 |
| F3 | v 5% → 4%, 6% (oppure 10% → 8%, 12%); SMA10 del VIX → 8, 12; finestra del minimo 5 → 4, 6; H 5 → 4, 6 (oppure 10 → 8, 12); SMA200 dell'SPY → 160, 240 (se c'è il filtro); stop 3 → 2,4, 3,6 ATR |
| F4 | L 20 → 16, 24 (oppure 60 → 48, 72); k 3 → 2, 4 (oppure 5 → 4, 6); H 5 → 4, 6 (oppure 10 → 8, 12) |
| F5 | L 5 → 4, 6 (oppure 10 → 8, 12); k 3 → 2, 4 (oppure 5 → 4, 6); H 5 → 4, 6 (oppure 10 → 8, 12); SMA200 → 160, 240 |

## 9. Audit dei bias (lista per il revisore)

| # | Bias | Controllo | Superato se |
|---|---|---|---|
| 1 | Lookahead nei segnali | Test di troncamento: per 200 date t casuali (seme fisso), segnali e priorità calcolati con i dati completi e con i dati troncati a t | identici in tutte le date, per tutte le famiglie |
| 2 | Indicatori ricalcolati con dati futuri | Nessuna normalizzazione sull'intero campione (z-score, ranghi nel tempo, quantili globali); le medie di Wilder partono dalla prima barra della serie, non dall'inizio del blocco | revisione del codice e test 1 |
| 3 | Ritardo di esecuzione | Nessun riempimento al Close_t di un segnale calcolato su Close_t; ingresso ≥ Open_{t+1} | test: un segnale alla t non produce mai entry_date ≤ t |
| 4 | Rettifiche e dividendi | Serie `auto_adjust`; indicatori e stop su prezzi rettificati, cioè in versione total return (il bot vero dovrà usare la stessa serie, 11.1); scorpori controllati (1.5, punto 4) | elenco degli eventi controllati allegato al report |
| 5 | Survivorship | Dichiarato (1.6); per G1 il benchmark decisivo è C2 sui sopravvissuti; criterio G8 sul ticker migliore | etichetta "ottimistico" su ogni riga di G1 |
| 6 | Costi su ogni cambio | Ogni ingresso e ogni uscita paga, comprese le uscite di fine blocco e i cambi di rotazione; chi resta in F4 e F5 non paga | Σ costi giornalieri = Σ costi del registro dei trade, entro 1e-9 EUR |
| 7 | Salti | Stop superati in apertura riempiti all'Open; ingresso annullato se l'apertura è già oltre lo stop (3.3) | test sintetico con una barra in salto |
| 8 | Volume e liquidità | Barre con volume zero non eseguibili (G1-G3); filtro dei 20 milioni di $; barre piatte di G4 (1.5) | conteggio degli scarti per motivo nel report |
| 9 | Data snooping sull'universo | Universo chiuso dall'utente prima dei risultati; esclusioni solo per qualità del dato, registrate prima del giro | nessun ticker aggiunto o tolto dopo il primo giro |
| 10 | Data snooping sulle famiglie | Contaminazione 2016-2026 dichiarata (5.2); N = 54 riportato come sensibilità | dichiarazione presente nel report |
| 11 | Fuga dall'holdout | Il caricatore rifiuta le date ≥ 2020-01-02 senza `finaliste.json` e `--apri-holdout` | test: chiamata senza flag → eccezione |
| 12 | Fuga nella scelta per famiglia | Scelta ricalcolata con i dati troncati al 2014-12-31 | stessa scelta, stessa impronta |
| 13 | Barre parziali | Ultima barra 2026-11-25; nessuna barra datata il giorno dello scaricamento | controllo sul manifest |
| 14 | Allineamento degli orari | VIX e SPY della stessa data per i segnali USA; per G4 il valore ≤ t (5.4) | revisione del codice |
| 15 | Conteggio delle prove | Ogni giro registrato in `~/.tradingagents/ricerca/swing/registro_giri.jsonl` (config, blocco, scenario, data e ora) | numero di giri di selezione = 40 × blocchi dichiarati |
| 16 | Benchmark favoriti | SPY e C2 senza costi e senza finanziamento; liquidità a 0 per tutti | revisione |
| 17 | Posizioni a cavallo dei blocchi | Liquidate alla fine del blocco con i costi; nessun riporto | test |

## 10. Specifica del motore (per chi implementa e per la replica indipendente)

### 10.1 Dati in ingresso

- Un CSV per strumento con l'intestazione esatta `Date,Open,High,Low,Close,Volume`, date ISO
  `YYYY-MM-DD` in ordine crescente, senza duplicati, valori float64 con il punto decimale.
- I nomi dei file usano `_` al posto di `^`.
- Le serie ausiliarie hanno lo stesso formato: di `_VIX.csv` si usa solo Close.
- La replica usa **gli stessi file**: va verificato lo sha256 del manifest.

### 10.2 Interfaccia

Modulo nuovo `research/swing_engine.py`. Non modifica `tradingagents/quant/` e ne riusa solo le
funzioni pure (`walkforward.data_fingerprint`, `walkforward.freeze_selection`, `quant.metrics`).

```python
@dataclass(frozen=True)
class GroupCost:                 # frazioni per lato, F in $
    spread: float; slippage: float; fee_pct: float; fee_fixed_usd: float

@dataclass(frozen=True)
class SwingCosts:
    by_group: Mapping[str, GroupCost]           # "G1", "G2", "G3", "G4"
    by_ticker_spread: Mapping[str, float]       # solo G4 (tabella 4.3)
    usd_per_eur: float = 1.10
    scenario: str = "base"                      # "ottimistico" | "base" | "base-1usd" | "stress"

class SwingRule(Protocol):
    family: str; config_id: str; params: Mapping[str, float | str]
    def prepare(self, ohlcv: pd.DataFrame, aux: Mapping[str, pd.Series]) -> pd.DataFrame: ...
        # aggiunge solo colonne causali (valore in t dipende da righe <= t)
    def entries(self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp
                ) -> list[tuple[str, float, float | None]]: ...
        # (ticker, priorità crescente = prima, sl_pct o None)   [F1-F3]
        # F2 passa il valore cambiato di segno ("dal più alto")
    def exit_flag(self, row: pd.Series, bars_held: int) -> str | None: ...   # "tempo" | "sma5"
    def target_set(self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp
                   ) -> list[str]: ...                                       # [F4-F5]

def simulate_swing(
    data: Mapping[str, pd.DataFrame], aux: Mapping[str, pd.Series], groups: Mapping[str, str],
    rule: SwingRule, costs: SwingCosts, *, start: str, end: str,
    size_eur: float = 200.0, max_positions: int = 5, capital_eur: float = 1000.0,
    rebalance_offset: int = 0, entry_delay: int = 1, holdout_unlocked: bool = False,
) -> SwingResult      # .trades, .daily, .rejected  (DataFrame, colonne sotto)
```

Funzioni separate, pure e deterministiche:

- `c1_shift_test(trades, calendar, data, costs, seed_key) -> dict`: restituisce m_reale, la
  distribuzione di m(s), p e la quota scartata;
- `stationary_bootstrap_indices(T, B, L, seed_key) -> np.ndarray`;
- `deflated_sharpe(d, sr_trials, N) -> dict`;
- `reality_check(D, B, L, seed_key) -> dict`;
- `benchmarks(...)`.

### 10.3 Registro dei trade (una riga per trade, in quest'ordine)

`config_id, family, block, scenario, size_eur, offset, ticker, group, signal_date, entry_date,
exit_date, entry_idx, exit_idx, exit_type, reason, priority, ref_entry, fill_entry, ref_exit,
fill_exit, units, notional_eur, gross_pnl_eur, spread_eur, slippage_eur, fee_pct_eur,
fee_fixed_eur, cost_total_eur, pnl_eur, ret_gross, ret_net, excess_ret, bars_held, sl_pct,
open_at_end`

- `exit_type` ∈ {apertura, intraday, fine_blocco}.
- `reason` ∈ {tempo, sma5, ribilanciamento, stop, fine periodo}.
- `entry_idx` ed `exit_idx` sono indici del calendario SPY del blocco.
- Le colonne di `trade_sim.TRADE_COLUMNS` compaiono con lo stesso nome dove esistono (`ticker`,
  `signal_date`, `entry_date`, `exit_date`, `units`, `pnl_eur`, `ret_net`, `reason`, `open_at_end`).

Registro giornaliero: `date, equity_eur, cash_eur, exposure_eur, n_positions, pnl_eur_day,
costs_eur_day, r_t`.

Registro degli scarti: `date, ticker, reason`, con reason ∈ {salto in apertura, posti, liquidità,
barra mancante, duplicato}.

### 10.4 Uscite su disco

`~/.tradingagents/ricerca/swing/giri/<AAAAMMGG-hhmmss>/`, con i file
`trades_<config>_<blocco>_<scenario>_P<size>_o<offset>.csv`, gli omonimi `daily_*.csv`,
`metriche.json` e `registro_giri.jsonl`.

### 10.5 Indicatori (definizioni esatte, su barre valide dello strumento)

- **SMA_n(t)**: media semplice di Close da t−n+1 a t. Non definita con meno di n barre.
- **RSI(2), Wilder.**
  - Δ_t = C_t − C_{t−1}, U = max(Δ, 0), D = max(−Δ, 0).
  - La prima media (AU, AD) è la media semplice dei primi n valori di U e D.
  - Poi AU_t = ((n−1) AU_{t−1} + U_t) / n, e lo stesso per AD.
  - RSI = 100 − 100 / (1 + AU/AD). Se AD = 0 e AU > 0, RSI = 100; se AU = AD = 0, RSI = 50.
- **ATR(14), Wilder.**
  - TR della prima barra = H − L. In seguito TR_t = max(H_t − L_t, |H_t − C_{t−1}|, |L_t − C_{t−1}|).
  - La prima ATR è la media dei primi 14 TR; poi ATR_t = (13 ATR_{t−1} + TR_t) / 14.
  - sl_pct = m × ATR14_t / Close_t, con lo stop a fill × (1 − sl_pct).
- **Canale di Donchian**: U_t = max(H_{t−N}, …, H_{t−1}). Il segnale è Close_t > U_t.
- **3 ribassi**: C_t < C_{t−1} < C_{t−2} < C_{t−3}.
- **Minimo a 5 sedute (F3)**: C_t < min(C_{t−1}, …, C_{t−4}).
- **Momentum e inversione**: C_t / C_{t−L} − 1, sulle barre dello strumento.
- **VIX**: SMA10 delle chiusure del VIX ≤ t.
- Tutte le medie di Wilder partono dalla prima barra della serie nello snapshot. Il loro valore non
  dipende dal blocco.

### 10.6 Semi e generatori

- Generatore: `numpy.random.default_rng(np.random.SeedSequence(chiave))`, con
  `chiave = [20261127, scopo, famiglia, configurazione, blocco]`.
- scopo: 1 = C1, 2 = bootstrap, 3 = date del test di troncamento.
- famiglia: 1-5 (per il bootstrap, che riguarda tutte e 40 le configurazioni, vale 0).
- configurazione: 1-8 (0 per il bootstrap).
- blocco: 1 = addestramento, 2 = convalida, 3 = addestramento + convalida, 4 = holdout.
- Ordine delle chiamate:
  - C1: una sola chiamata `rng.choice(S, size=R, replace=False)`;
  - bootstrap: per b = 0..B−1, prima `rng.integers(0, T, size=T)` e poi `rng.random(size=T)`.

### 10.7 Tolleranze della replica indipendente

La replica la scrive un altro agente, leggendo **solo** questo documento e i dati. Si confrontano le
finaliste, 2 configurazioni scelte a caso con il seme di scopo 3, e i rispettivi C1.

| Grandezza | Tolleranza |
|---|---|
| Numero di trade; elenco (ticker, signal_date, entry_date, exit_date, reason) | identici |
| ret_net per trade | 1e-9 assoluto |
| P&L netto totale | 1e-6 relativo (1e-6 EUR assoluto se \|totale\| < 1 EUR) |
| Sharpe, DSR, PSR | 1e-6 assoluto |
| p_C1, p_SPA, quantile max-t | identici con lo stesso protocollo dei semi (10.6); con un generatore diverso, ±0,01 su p_C1 e ±0,02 su p_SPA, con la differenza dichiarata |
| Scarti per motivo | conteggi identici |

Qualsiasi differenza oltre la tolleranza si risolve **prima** dell'apertura dell'holdout. Se riguarda
una finalista, l'holdout resta chiuso finché non è risolta.

### 10.8 Test obbligatori (in `tests/test_swing_*.py`, con la skill `python-testing`)

1. Il test di troncamento (audit 1).
2. Il costo di un trade sintetico con P = 200, $2 e K_FX = 1,10: 1,8182 EUR di commissione fissa per
   lato, a mano.
3. Lo stop superato in apertura e lo stop toccato nella barra.
4. L'ordine annullato per barra mancante.
5. Il caricatore che rifiuta l'holdout.
6. Uno spostamento C1 con un calendario sintetico di 600 sedute.
7. Il DSR su una serie sintetica con risultato calcolato a mano.
8. La coerenza con `trade_sim`: su dati sintetici senza barre mancanti, con F = 0 e una regola solo a
   tempo, il motore swing e `trade_sim.simulate` con lo stesso costo proporzionale danno gli stessi
   trade e P&L entro 1e-9.

## 11. Cosa non è modellato e cosa decide l'utente

### 11.1 Non modellato (ogni voce può solo peggiorare i numeri, salvo dove indicato)

- **Tasse italiane.**
  - C'è il 26% sulle plusvalenze. Sugli ETF i guadagni sono redditi di capitale e non compensano
    le minusvalenze (redditi diversi); su azioni e CFD i guadagni sono redditi diversi e le perdite
    si compensano entro 4 anni.
  - Con eToro, broker estero, si è in regime dichiarativo: quadri RW e RT, e IVAFE dello 0,2% l'anno
    sul valore.
  - Lo swing realizza a ogni uscita, mentre il compra e tieni rimanda le tasse: lo svantaggio fiscale
    è sistematico e non è nei criteri.
- **Cambio realizzato.** I rendimenti si calcolano nella valuta dello strumento, come se fossero in
  EUR. La variazione EUR/USD sulle posizioni in $ non c'è, né per la strategia né per i benchmark.
- **Ritenute sui dividendi.** I prezzi rettificati reinvestono il dividendo lordo, ma sulle azioni USA
  la ritenuta è del 15-30%, e sui CFD c'è un aggiustamento del dividendo. L'effetto è dell'ordine
  dello 0,01% per trade.
- **Liquidità intraday ed esecuzione.**
  - Il riempimento è all'Open di Yahoo. Il bot vero esegue minuti dopo, e alle 15:30 italiane gli
    spread possono essere più larghi: lo slittamento di 0,025% per lato è una stima.
  - Gli stop reali eToro possono scivolare diversamente.
  - Gli indicatori su serie rettificate differiscono di poco da quelli sui prezzi grezzi che mostra
    eToro, soprattutto vicino agli stacchi di dividendo.
- **Costi non verificati**:
  - la commissione delle azioni per l'Italia ($1 o $2);
  - se SPY, QQQ e gli altri ETF USA si eseguano davvero come CFD;
  - se la commissione dello 0,15% sugli UCITS compaia alla chiusura (posizione demo lasciata aperta
    apposta, `docs/BOT_BACKTEST.md` §9);
  - la valuta del conto (USD o EUR) e il costo di conversione per ogni trade, se il conto è in EUR.
- **Universo alla data.** Mancano i titoli usciti dall'indice o falliti (1.6).
- **Annunci degli utili.** Non si escludono: i salti per gli utili restano nel rischio delle regole
  senza stop.

### 11.2 Decisioni dell'utente

Da prendere **prima del congelamento**. Senza risposta valgono i predefiniti.

1. **Commissione azioni**: predefinito $2 come caso decisivo. Se l'utente verifica sul conto reale
   che è $1, il caso decisivo diventa base-$1 per tutte le famiglie.
2. **Dimensione decisiva**: predefinito P = 200 con 5 posizioni. In alternativa P = 400 con 2
   posizioni: commissione fissa dimezzata, ma molta più concentrazione. La scelta vale per tutte le
   famiglie e non si cambia dopo aver visto i risultati.
3. **Valuta del conto** (USD o EUR) e costo di conversione per trade: se c'è, va aggiunto ai costi
   per lato prima del giro.
4. **Survivorship**: se una famiglia su azioni passa, l'utente accetta un risultato etichettato come
   ottimistico, oppure chiede prima un universo ricostruito alla data (fuori da questa ricerca).
5. **Demo in avanti** come vero test nuovo, dopo un'eventuale promozione: almeno 6 mesi o 40 trade
   chiusi (vale il primo dei due che si raggiunge). La regola deve essere identica a quella
   congelata. L'esito va confrontato con l'intervallo al 90% del bootstrap per trade dell'holdout.
6. **Tasse**: se vanno modellate prima del demo (26% e asimmetria tra ETF e azioni), è un lavoro a
   parte e non cambia questo protocollo.
