# Protocollo pre-registrato: ricerca bot 2 (drawdown alti accettati)

Versione 1.1 del 27 novembre 2026 (unica modifica rispetto alla 1.0: sezione 0.2). Scritto nella fase 0, prima di qualunque backtest di questa
ricerca. Mandato: `docs/PROMPT_RICERCA_BOT2.md`. Inventario dei dati: `docs/DATI_BOT2.md`.
Ricerca precedente: `docs/RESEARCH_2026-11-27.md` (50 configurazioni, nessuna promossa).

Convenzione di scrittura: nel testo i decimali hanno la virgola (0,15%), nelle formule e nei blocchi
di codice hanno il punto (0.0015). "pt" vuol dire punti percentuali all'anno.

---

## 0. Congelamento e regole d'uso

1. **Hash.** Prima della fase 2 il coordinatore calcola lo SHA-256 di questo file e lo scrive in
   `AGENT_COORDINATION.md` e nel report finale. Ogni script `research/bot2_*.py` scrive lo stesso
   hash nei propri file di output.
2. **Modifiche.** Dopo il congelamento non si cambia niente. Un errore materiale (refuso, data
   impossibile) si corregge solo **prima dell'inizio della fase 3**: nuova versione 1.1, nuovo hash,
   motivo scritto nel registro. Dall'inizio della fase 3 in poi non ci sono più modifiche. Un'idea
   nuova va in un nuovo protocollo, e il suo N parte da 78 (sezione 4.6).
   - **Versione 1.1, 27 novembre 2026, prima dell'inizio della fase 3.** Corretto solo il benchmark
     (b) in M2 (sezione 6). La 1.0 (SHA-256 `ff99596d067e39ebbe7ea8e6f78c40686f3ec9361608a37ad894eb7232995eea`)
     faceva pagare il costo notturno su tutto il nozionale k appena k > 1. La mescola della sezione 3
     lo paga invece su 2(k−1) per 1 < k ≤ 2. Così il benchmark costava più della strategia a pari
     esposizione (circa 8 pt all'anno con k appena sopra 1) e contraddiceva "la leva paga lo stesso
     finanziamento della strategia". Motivo: `docs/REVISIONE_BOT2_FASE2.md`, punto 1. M1, criteri,
     griglie, soglie, divisioni dei dati e N invariati.
3. **Istantanea dei prezzi.** Si usa solo
   `C:\Users\gaiak\.tradingagents\ricerca\prezzi_ricerca_20261125.csv`, con SHA-256
   `41da67d4f7f9099c57df4465c76548f7ecc3648983f4fd5cc412a7722945f6db`. Il caricatore verifica
   l'hash e si ferma se non coincide. Non si scaricano altri dati (decisione dell'utente).
4. **Holdout.** Nelle fasi 2, 3 e 4 il caricatore taglia i dati al **2019-12-31** compreso (sezione 10).
5. **Nessun LLM, nessun broker, nessun ordine.** Il codice di ricerca non importa nulla da
   `tradingagents/broker/`. Nessun file di `tradingagents/` viene modificato. Il codice nuovo sta in
   `research/bot2_*.py` e `tests/test_bot2_*.py`.

---

## 1. Obiettivo e politica

- **Obiettivo:** trovare una regola il cui **rendimento netto dei costi** batta, fuori campione,
  sia l'S&P 500 total return comprato e tenuto, sia lo stesso S&P 500 portato alla **stessa
  volatilità realizzata** della regola, con leva o con liquidità (sezione 6). Il secondo confronto
  corregge per l'esposizione. Senza di lui vincerebbe chi ha più beta o più leva, e quello non è un
  vantaggio della regola.
- **Drawdown.** Il calo massimo **non è un criterio di scarto**. Si riportano sempre: calo massimo,
  mesi sott'acqua più lunghi, peggior mese e peggior giorno (sezione 13). L'unico evento legato alle
  perdite che scarta una configurazione è la **rovina**, cioè il valore del portafoglio che arriva a
  zero, perché la regola non può più continuare.
- **Invariato:** solo ricerca e poi, se serve, solo demo. Nessun ordine senza conferma esplicita
  dell'utente. Budget di token ridotto: la pipeline è solo numerica.

---

## 2. Dati, strumenti e costi

### 2.1 Serie dell'istantanea (le uniche usate)

| Colonna | Ticker Yahoo | Contenuto | Prima data | Ultima data |
|---|---|---|---|---|
| `US` | `^SP500TR` | S&P 500 total return (indice, senza costi di gestione) | 1988-01-04 | 2026-11-25 |
| `INTL` | `VGTSX` | Vanguard Total International Stock, **fondo comune**, chiusure rettificate | 1996-04-29 | 2026-11-25 |
| `BOND` | `VBMFX` | Vanguard Total Bond Market, **fondo comune**, chiusure rettificate | 1986-12-11 | 2026-11-25 |
| `IRX` | `^IRX` | rendimento annuo in % del T-bill a 13 settimane (un tasso, non un prezzo) | 1985-01-02 | 2026-11-25 |

La mappatura delle colonne viene da `research/robustezza_strategie.py` (riga 46). Le rettifiche per
dividendi vengono da `yf.download(..., auto_adjust=True)` (riga 151): il CSV non lo dice.

### 2.2 Allineamento e liquidità

- **Tabella comune.** Si usa la funzione `assemble()` di `research/robustezza_strategie.py`: il
  calendario è quello dei giorni di borsa di `US`. `INTL`, `BOND` e `IRX` vengono riempiti in avanti
  per al massimo 5 giorni. Si scartano le righe prima della prima data di ogni serie. La tabella
  parte il 1996-04-29.
- **Indice dei T-bill** (`TBILL`), come in `tbill_index()`:
  `TBILL_t = TBILL_{t-1} * (1 + IRX_{t-1}/100 * dd_t/360)`, con `dd_t` = giorni di calendario tra
  le due righe. Rendimento privo di rischio del giorno: `rf_t = TBILL_t / TBILL_{t-1} - 1`.
- **IRX negativo.** Tra il 2020-03-19 e il 2020-03-27 ci sono 7 valori negativi (minimo −0,105 il
  2020-03-26). Si usano così come sono, senza pavimento: l'effetto è di circa −0,002% sull'indice.
  Cadono tutti nell'holdout.

### 2.3 Strumenti a leva sintetici (modello base M1, "ETF a leva giornaliero")

Per X ∈ {US, INTL, BOND} e livello k ∈ {2, 3} si costruisce, dalla prima riga della tabella comune
(valore 1 il 1996-04-29), la serie:

```
r_X,t   = X_t / X_{t-1} - 1
P_Xk,t  = P_Xk,t-1 * max(0, 1 + k*r_X,t - (k-1)*(rf_t + s*dd_t/365))
```

- Nomi: `US1 = US`, `US2`, `US3`, `INTL1 = INTL`, `INTL2`, `INTL3`, `BOND1 = BOND`, `BOND2`, `BOND3`.
- La leva si **riazzera ogni giorno**, come in un ETF a leva giornaliero. Il **decadimento** da
  volatilità nasce da solo dalla capitalizzazione giornaliera: non si aggiunge un termine a parte.
- **Finanziamento:** la parte presa a prestito, (k−1), paga il tasso privo di rischio più lo spread
  `s` (tabella 2.5).
- **Rovina:** se il fattore del giorno è ≤ 0, lo strumento vale 0 per sempre. La configurazione che
  lo detiene viene marcata "rovina" ed è scartata. Il motore del progetto vuole prezzi positivi,
  quindi per lui il prezzo resta fermo a 1e−12.
- Ogni portafoglio è fatto di strumenti con pesi di capitale ≥ 0 che sommano a 1 (TBILL compreso).
  Non c'è debito a livello di portafoglio: tutta la leva sta dentro gli strumenti. Così si riusa senza
  modifiche il motore `tradingagents.quant.engine.simulate`, come fa già `robustezza_strategie.py`.

### 2.4 Scenario eToro M2 (CFD), per l'implementabilità

Su eToro la leva verificata è quella dei CFD su indice (SPX500), con costo notturno sul **nozionale
intero**. La lettura del 2026-11-21 (`docs/RICERCA_STRATEGIE.md`, sezione 2) dà 1,67 $ per unità a
notte su 6.910 punti, cioè circa l'8,8% all'anno. L'IRX del 2026-11-20 era 4,122%. Ne viene un
ricarico di **m = 4,68%** all'anno sopra il tasso.

```
P_Xk_cfd,t = P_Xk_cfd,t-1 * max(0, 1 + k*r_X,t - k*(IRX_{t-1}/100 + m)*dd_t/365
                                   - c_cfd * k*(k-1)*|r_X,t| / (1 + k*r_X,t))
```

- L'ultimo termine è il costo del riazzeramento giornaliero della leva: il nozionale scambiato ogni
  giorno è k(k−1)|r|/(1+kr) del capitale.
- In M2 la liquidità **non rende** (sul conto eToro gli interessi non sono garantiti): `TBILL` è
  costante a 1. Le posizioni a leva 1 restano ETF reali, quindi senza costo notturno.
- Per INTL e BOND a leva si usa lo stesso `m`. È un'**ipotesi non verificata**: su eToro esistono
  solo i costi dei CFD su indici, valute e materie prime.
- I CFD pagano `c_cfd` per lato sul nozionale, cioè `k * c_cfd` sul capitale scambiato.

### 2.5 Costi (tutti dichiarati qui, nessun altro)

| Parametro | Base | Stress (+30%) | Fonte |
|---|---|---|---|
| `c`: costo per lato su ogni strumento non TBILL (US1-3, INTL1-3, BOND1-3), in % del valore scambiato | 0,15% | 0,195% | misurato su ETF UCITS reali, `docs/RESEARCH_2026-11-27.md` 0.4 |
| Ordini su `TBILL` | 0 | 0 | andare in liquidità costa solo la vendita |
| `s`: spread annuo sopra `rf` sulla parte a prestito (M1) | 1,00% | 1,30% | **stima** per ETF UCITS a leva (costo annuo 0,6-0,75% più lo spread dello swap), non verificata |
| `m`: ricarico annuo del CFD sopra IRX (M2) | 4,68% | 6,08% | eToro 2026-11-21, ricavato sopra |
| `c_cfd`: costo per lato sul nozionale del CFD (M2) | 0,03% | 0,039% | il doppio del minimo pubblicato già raddoppiato (0,015%) |
| Rendimento della liquidità | `rf` (M1) | `rf` (M1) | in M2 è 0 |

Lo stress moltiplica **insieme** per 1,3 tutti i costi della tabella: `c`, `s`, `m` e `c_cfd`
(`rf` resta invariato). Vale per le strategie e per i benchmark.

### 2.6 Limiti di implementabilità (dichiarati prima)

1. **`INTL` e `VBMFX` sono fondi comuni americani, non strumenti eToro.** Vanno sostituiti con ETF
   UCITS equivalenti (azioni ex-USA, obbligazioni aggregate) che **non sono verificati**. La fase 1
   deve mapparli. Se manca l'equivalente, la regola che li usa non è implementabile (sezione 8,
   criterio I).
2. **Nessun ETF a leva è nell'istantanea**, e nessun ETF UCITS a leva è stato verificato su eToro.
   Il modello M1 rappresenta un ETF a leva ipotetico. L'unica leva verificata è il CFD (M2).
3. **`^SP500TR` è un indice lordo:** niente costi di gestione e niente ritenuta del 15% sui
   dividendi USA, che un ETF UCITS paga (circa 0,2% all'anno). L'effetto è simmetrico tra strategia e
   benchmark (b). Favorisce invece di poco le strategie a leva rispetto al benchmark (a).
4. **Sincronia:** il NAV di `VGTSX` usa chiusure estere precedenti alla chiusura USA. Sui rendimenti
   giornalieri la correlazione con `US` risulta più bassa del vero. Tocca solo D5-D8 (stima della
   volatilità di portafoglio, che esce troppo bassa e porta a una leva un po' più alta del dovuto).

---

## 3. Convenzioni comuni a tutte le famiglie

- **Decisione:** sulla chiusura del giorno t, con dati fino a t compreso.
- **Esecuzione:** alla chiusura del giorno di borsa t+1 (`lag=1` nel motore). I nuovi pesi
  guadagnano dal rendimento del giorno t+2. Il costo si paga il giorno dell'esecuzione.
- **Contabilità a quote:** tra un'esecuzione e l'altra il motore tiene fisse le quote, quindi i pesi
  derivano. A ogni esecuzione compra e vende fino ai pesi obiettivo e paga `c` sul valore scambiato di
  ogni strumento non TBILL. Si usa il trucco dei `KINDS` di `robustezza_strategie.py`: gli strumenti
  sotto un tipo con commissione percentuale pura, TBILL sotto un tipo gratuito.
- **Inizio delle simulazioni:** ogni configurazione si simula **di continuo** dal 1998-01-02 (prima
  riga della finestra) con capitale 10.000. Gli indicatori si calcolano sulla tabella intera dal
  1996-04-29, così il 1998-01-02 sono tutti disponibili (12 mesi, SMA 200, W = 126). La posizione in
  vigore il 1998-01-02 si data a quel giorno ed è eseguita il giorno di borsa dopo, come
  `window_targets()`. Il primo giorno il capitale sta nella liquidità del motore a 0%.
- **Giorno di decisione delle regole mensili.** Base: **ultimo giorno di borsa del mese**
  (`st.period_ends`, come il 27/11). Varianti per il criterio P4: il **3°, 7°, 11° e 15°** giorno di
  borsa del mese. Se un mese ne ha meno di n (nel periodo il minimo è 15, a settembre 2001) si usa il
  suo ultimo giorno di borsa. Una finestra di J mesi va dal giorno di decisione del mese m−J a quello
  del mese m, nella stessa variante.
- **Regole mensili:** scrivono una riga di pesi obiettivo a **ogni** giorno di decisione, anche se
  la scelta non cambia. Così la deriva viene riportata al peso obiettivo e se ne paga il costo.
  **Regole giornaliere:** scrivono una riga solo quando lo stato cambia.
- **Esposizione continua ℓ** su un solo attivo X (D1-D4) o su un paniere (D5-D8). Si realizza
  mescolando due livelli vicini, così l'esposizione è esatta e continua attorno a 1 e a 2:

  | ℓ | Pesi di capitale |
  |---|---|
  | 0 ≤ ℓ ≤ 1 | ℓ in X1, 1−ℓ in TBILL |
  | 1 < ℓ ≤ 2 | 2−ℓ in X1, ℓ−1 in X2 |
  | 2 < ℓ ≤ 3 | 3−ℓ in X2, ℓ−2 in X3 |

  Per un paniere con pesi base w_i (somma 1), ogni attivo usa la stessa riga, con i pesi moltiplicati
  per w_i.
- **Leva intera k** (A, B, E): quando la regola è investita, tutto il capitale sta in Xk.

---

## 4. Famiglie e griglie (elenco chiuso)

### 4.1 Famiglia A: trend sull'S&P 500 con leva (9 configurazioni)

Investito: 100% in `USk`. Fuori: 100% in `TBILL`. I parametri del segnale sono quelli della
letteratura e non si cercano: la loro griglia è già stata provata il 27/11.

| ID | Segnale | Tipo | k | Uguale al 27/11 |
|---|---|---|---|---|
| A1 | `SMA50(US) > SMA200(US)` sulle chiusure fino a t (`st` `sma_cross`) | giornaliero | 1 | sì, `sma_cross fast=50,slow=200` |
| A2 | idem | giornaliero | 2 | – |
| A3 | idem | giornaliero | 3 | – |
| A4 | Donchian: entra se `C_t > max(C_{t-55..t-1})`, esce se `C_t < min(C_{t-20..t-1})`, altrimenti tiene lo stato (`st` `donchian`) | giornaliero | 1 | sì, `donchian entry=55,exit=20` |
| A5 | idem | giornaliero | 2 | – |
| A6 | idem | giornaliero | 3 | – |
| A7 | Momentum 12-1: investito se `US(m-1)/US(m-12) - 1 > TBILL(m-1)/TBILL(m-12) - 1` (come `tsmom_targets`, m = giorno di decisione) | mensile | 1 | sì, `tsmom lookback=12,skip=1` |
| A8 | idem | mensile | 2 | – |
| A9 | idem | mensile | 3 | – |

Fonti: Brock, Lakonishok, LeBaron (1992); Faith (2007); Moskowitz, Ooi, Pedersen (2012).

### 4.2 Famiglia B: leva solo sopra la media a 200 giorni (8 configurazioni)

Stato "sopra" o "sotto" rispetto a `SMA200(US)`.
- **Controllo giornaliero con banda dell'1%:** passa a "sopra" se `C_t > 1.01 * SMA200_t`, passa a
  "sotto" se `C_t < 0.99 * SMA200_t`, altrimenti tiene lo stato. Lo stato iniziale (primo giorno con
  SMA200) è "sopra" se `C > SMA200`.
- **Controllo mensile:** al giorno di decisione, "sopra" se `C > SMA200`, senza banda.
- Sopra: 100% `USk`. Sotto: 100% `US1` oppure 100% `TBILL`.

| ID | k sopra | Sotto | Controllo |
|---|---|---|---|
| B1 | 2 | US1 | giornaliero, banda 1% |
| B2 | 2 | US1 | mensile |
| B3 | 2 | TBILL | giornaliero, banda 1% |
| B4 | 2 | TBILL | mensile |
| B5 | 3 | US1 | giornaliero, banda 1% |
| B6 | 3 | US1 | mensile |
| B7 | 3 | TBILL | giornaliero, banda 1% |
| B8 | 3 | TBILL | mensile |

Fonte: Gayed, Bilello (2016), *Leverage for the Long Run*, SSRN (citata a memoria).

### 4.3 Famiglia D: volatility targeting e parità di rischio con leva (8 configurazioni)

Tutte mensili, esposizione massima 3, realizzata con la tabella della sezione 3.

- **D1-D4, volatility targeting su US:**
  `vol_t = std(r_US degli ultimi W giorni fino a t, ddof=1) * sqrt(252)`,
  `ℓ_t = min(3, σ* / vol_t)`.
- **D5-D8, parità di rischio con volatilità obiettivo su US, INTL e BOND:**
  `vol_i` come sopra per ciascun attivo, `w_i = (1/vol_i) / Σ_j (1/vol_j)`.
  `vol_p = std(Σ_i w_i * r_i,τ per gli ultimi W giorni τ, ddof=1) * sqrt(252)`, `g = min(3, σ* / vol_p)`.
  Esposizione sull'attivo i: `g * w_i`.

| ID | Regola | W (giorni) | σ* |
|---|---|---|---|
| D1 | vol targeting US | 21 | 15% |
| D2 | vol targeting US | 21 | 25% |
| D3 | vol targeting US | 63 | 15% |
| D4 | vol targeting US | 63 | 25% |
| D5 | parità di rischio | 63 | 10% |
| D6 | parità di rischio | 63 | 15% |
| D7 | parità di rischio | 126 | 10% |
| D8 | parità di rischio | 126 | 15% |

Fonti: Moreira, Muir (2017), *Volatility-Managed Portfolios*, Journal of Finance 72(4); Asness,
Frazzini, Pedersen (2012) (citate a memoria).

### 4.4 Famiglia E: dual momentum aggressivo, GEM con leva (8 configurazioni)

Regola del libro, come `gem_targets()`, con J = 12 mesi sul giorno di decisione:
- se il rendimento di `US` a 12 mesi supera quello di `TBILL`, investe nel migliore a 12 mesi tra
  `US` e `INTL`, con il livello k (`USk` oppure `INTLk`);
- altrimenti va sul ripiego.

| ID | k azioni | Ripiego | Uguale al 27/11 |
|---|---|---|---|
| E1 | 1 | BOND1 | sì, `gem lookback=12,fallback=BOND` |
| E2 | 2 | BOND1 | – |
| E3 | 3 | BOND1 | – |
| E4 | 1 | TBILL | sì, `gem lookback=12,fallback=TBILL` |
| E5 | 2 | TBILL | – |
| E6 | 3 | TBILL | – |
| E7 | 2 | BOND2 | – |
| E8 | 3 | BOND3 | – |

Fonte: Antonacci (2014).

### 4.5 Famiglia H: controllo negativo (1 configurazione)

| ID | Regola | Uguale al 27/11 |
|---|---|---|
| H1 | Rimbalzo di Bollinger nel trend su US, leva 1: `st.build_targets("bollinger_bounce", bb_period=20, bb_width=2.0, trend_period=200, exit_period=20, max_hold=15)` | sì, configurazione centrale del 27/11 |

H1 **non può essere promossa.** Attraversa tutta la pipeline per controllarla: se supera la soglia
corretta (P2), la pipeline è sospetta di un difetto e ci si ferma (sezione 9).

### 4.6 Aree saltate e conteggio N

| Area | Esito | Motivo |
|---|---|---|
| C. Momentum cross-sezionale (settori, paesi, azioni) | **SALTATA** | Nell'istantanea non ci sono ETF settoriali né per paese né azioni (`docs/DATI_BOT2.md` 2). Una rotazione fra le sole US, INTL e BOND sarebbe il GEM, già coperto da E. L'utente ha deciso di non scaricare altri dati |
| F. Concentrazione su azioni singole (650 dell'universo eToro) | **SALTATA** | Nessuna serie azionaria nell'istantanea. In più un universo di titoli che esistono oggi su eToro, senza i titoli usciti dal listino né la composizione storica, ha un survivorship bias alto e non correggibile: i risultati sarebbero ottimisti per costruzione e non distinguibili da un vantaggio vero |
| G. Criptovalute con trend | **SALTATA** | Nessuna cripto nell'istantanea. Nella cache del progetto c'è solo BTC-USD dal 2021-10-30 al 2026-10-31, 5 anni: troppo pochi per addestramento, convalida e holdout. Scegliere a posteriori la cripto sopravvissuta è a sua volta un bias. Il costo eToro (1% per lato) è verificato, i dati no |
| H. Mean reversion e Bollinger | solo controllo negativo | già FAIL (`docs/BOT_BACKTEST.md`, 27/11) |

**Conteggio:**

| | A | B | D | E | H | Totale |
|---|---|---|---|---|---|---|
| Configurazioni eseguite in questa ricerca | 9 | 8 | 8 | 8 | 1 | **34** |
| di cui identiche a una configurazione del 27/11 | 3 | 0 | 0 | 2 | 1 | 6 |
| Configurazioni nuove | 6 | 8 | 8 | 6 | 0 | **28** |

**N per la correzione per test multipli: N = 78** = 28 nuove + 50 del 27/11. Le 50 sono le 46
configurazioni di `FAMILIES` (righe 77-127 di `research/robustezza_strategie.py`, nell'ordine di
famiglie e griglie) più i 4 ensemble del 27/11 con le coppie fisse risk_parity+sma_cross,
risk_parity+tsmom, sma_cross+tsmom e gem+bollinger. Le coppie non si ricalcolano: si costruiscono
con `ensemble_targets()` sulle configurazioni centrali. Contarle è doveroso: sono prove fatte sugli
stessi dati e dagli stessi autori.

**Fuori dal conteggio** (non sono candidate):
- i **controlli di costruzione** CC1 (`US2` comprato e tenuto), CC2 (`US1` comprato e tenuto) e CC3
  (60/40 ribilanciato a fine mese, come il 27/11);
- le **varianti di robustezza** delle finaliste: stress, giorni di decisione, M2, ritardo +1, tasse.

Niente ensemble nuovi e niente famiglie aggiunte dopo aver visto i risultati.

---

## 5. Divisione dei dati

| Blocco | Date (estremi compresi) | Giorni di borsa | Mesi | Cali dell'S&P 500 TR oltre il 20% | Uso |
|---|---|---|---|---|---|
| Riscaldamento | 1996-04-29 → 1997-12-31 | – | – | – | solo indicatori |
| Addestramento iniziale | 1998-01-02 → 2002-12-31 | 1.256 | 60 | 2000-09-01 → 2002-10-09, −47,4% | prima scelta dei parametri, mai valutato fuori campione |
| Convalida | 2003-01-02 → 2019-12-31 | 4.279 | 204 | 2007-10-09 → 2009-03-09, −55,3% | walk-forward ancorato anno per anno, correzione per test multipli, criteri P1-P6 |
| **Holdout finale** | 2020-01-02 → 2026-11-25 | 1.735 | 83 | COVID 2020-02-19 → 2020-03-23, −33,8%; 2022-01-03 → 2022-10-12, −24,5% | **una sola valutazione**, solo per le 1-2 finaliste congelate |

**Regola per la scelta dei parametri** (solo sui dati fino al 2019-12-31):

1. Ogni configurazione si simula di continuo dal 1998-01-02 al 2019-12-31.
2. **Walk-forward ancorato per famiglia (A, B, D, E, H).** Per ogni anno y dal 2003 al 2019 si sceglie
   la configurazione della famiglia con il **ΔCAGR_b** più alto (sezione 6) sulla finestra
   1998-01-02 → (y−1)-12-31. k si calcola su quella stessa finestra. In caso di parità vince l'ID più
   basso. L'anno y usa i rendimenti giornalieri di quella configurazione, presi dalla sua simulazione
   continua.
3. **Costo del cambio.** Se la scelta cambia, il primo giorno dell'anno si toglie
   `c * Σ_i |w_nuova,i − w_vecchia,i|` sugli strumenti non TBILL, con i pesi detenuti da ciascuna
   configurazione all'ultimo giorno dell'anno prima (come `walk_forward()`).
4. **Configurazione congelata** per l'holdout: la scelta per il 2020, cioè la migliore per ΔCAGR_b
   sulla finestra 1998-01-02 → 2019-12-31, con il giorno di decisione base. Non si cambia più.

**Contaminazione dell'holdout, dichiarata.** L'holdout **non è vergine**. Il report del 27/11 ha
pubblicato gli anni 2020-2026 dell'S&P 500 e delle versioni a leva 1 di A1, A4, A7, E1, E4 e H1
(tabella T8), e chi scrive questo protocollo li ha letti. Per A ed E l'holdout è quindi una prova
debole: si sa già, per esempio, che A1 ha fatto −7,7% nel 2020 contro +18,4%. Gli unici dati davvero
nuovi saranno quelli raccolti dopo il 2026-11-25, nella demo.

---

## 6. Benchmark e cosa vuol dire "batte"

Siano `W` una finestra di giorni, `r_s,t` i rendimenti giornalieri netti della strategia e `r_US,t`
quelli di `US` negli stessi giorni.

- **(a) S&P 500 TR comprato e tenuto:** 100% `US1`, comprato alla chiusura del giorno prima di `W`
  pagando `c` una sola volta, poi tenuto.
- **(b) S&P 500 a pari volatilità:**
  `k_W = std(r_s,t su W, ddof=1) / std(r_US,t su W, ddof=1)`, e ogni giorno
  `r_b,t = k_W*r_US,t + (1 − k_W)*rf_t − max(k_W − 1, 0)*s*dd_t/365`.
  L'esposizione è costante e riazzerata ogni giorno, senza costi di negoziazione (favorisce il
  benchmark, quindi è prudente). Con k < 1 la parte 1−k rende `rf`, con k > 1 la leva paga lo stesso
  finanziamento della strategia. In M2:
  `r_b,t = k_W*r_US,t − N(k_W)*(IRX_{t-1}/100 + m)*dd_t/365` e liquidità a 0, con il nozionale CFD
  della mescola della sezione 3 `N(k) = 0` per k ≤ 1, `N(k) = 2*(k − 1)` per 1 < k ≤ 2 e `N(k) = k`
  per k > 2.
- **k si calcola sempre sulla stessa finestra del confronto**: addestramento nel walk-forward,
  convalida, holdout, ciascun sottoperiodo.
- **CAGR** su W: `exp(Σ_{t∈W} ln(1 + r_t) * 365.25 / D) − 1`, dove D sono i giorni di calendario
  dalla chiusura del giorno di borsa prima di W all'ultimo giorno di W.
- `ΔCAGR_a = CAGR_s − CAGR_(a)` e `ΔCAGR_b = CAGR_s − CAGR_(b)`, in pt.
- **"Batte" su W** vuol dire `ΔCAGR_a > 0` **e** `ΔCAGR_b > 0` sugli stessi giorni, con lo stesso
  scenario di costi.

---

## 7. Correzione per test multipli: Sharpe deflazionato

**Metodo unico:** *Deflated Sharpe Ratio* di Bailey e López de Prado (2014). Si applica
all'information ratio mensile della serie attiva contro il benchmark (b).

- **Serie attiva mensile** su 2003-01 → 2019-12 (T = 204):
  `a_m = R_s,m − R_b,m`, rendimenti semplici tra le ultime chiusure di borsa di ogni mese. Il primo
  mese parte dalla chiusura del 2002-12-31. k è calcolato sui giorni 2003-01-02 → 2019-12-31.
- **Prove** (n = 1..78): le 28 configurazioni nuove e le 50 del 27/11, ciascuna come simulazione
  continua a configurazione fissa, costi base, M1, ciascuna contro il proprio (b).
- **Serie da testare:** la serie walk-forward di ogni famiglia (A, B, D, E, H) sulla stessa finestra.

```
SR_hat = mean(a) / std(a, ddof=1)                       # non annualizzato
g3     = scipy.stats.skew(a, bias=True)
g4     = scipy.stats.kurtosis(a, fisher=False, bias=True)   # normale = 3
V      = var([SR_hat_n for n in 1..78], ddof=1)
rho    = matrice di correlazione di Pearson 78 x 78 delle serie attive mensili delle prove
N_eff  = clip(ceil(78**2 / sum_ij rho_ij**2), 10, 78)
EMC    = 0.5772156649                                   # costante di Eulero-Mascheroni
SR0    = sqrt(V) * ((1 - EMC) * Phi_inv(1 - 1/N_eff) + EMC * Phi_inv(1 - 1/(N_eff * e)))
DSR    = Phi((SR_hat - SR0) * sqrt(T - 1) / sqrt(1 - g3*SR_hat + (g4 - 1)/4 * SR_hat**2))
```

- **N effettivo:** è il rapporto di partecipazione degli autovalori della matrice di correlazione,
  `(Σλ)² / Σλ² = N² / Σ_ij ρ_ij²`. Vale N con prove indipendenti e 1 con prove identiche.
  - **Pavimento 10:** le idee distinte provate sono almeno 10 (le 7 famiglie del 27/11, gli ensemble,
    la leva con filtro di B, il volatility targeting di D).
  - **Tetto 78.** Si arrotonda per eccesso.
  - Si riportano N_eff e, solo come informazione, il DSR con N = 78 senza riduzione.
- **Livello:** α = 0,05 a una coda. **Supera la correzione se DSR ≥ 0,95.**
- **Repliche e seme:** nessuno. Il metodo è in forma chiusa e deterministico. L'unica parte casuale
  dei test (scelta delle date nei test anti-lookahead) usa il seme **20261127**.
- **Prudenza dichiarata.** La serie walk-forward è già fuori campione rispetto ai parametri della sua
  famiglia. Deflazionarla con tutte le 78 prove la tratta come il massimo di 78 tentativi: è un
  adattamento conservativo. La varianza V e la correlazione includono le prove a leva, che hanno un
  information ratio quasi uguale alla versione a leva 1.

---

## 8. Criteri di promozione, candidata, scarto

Tutte le misure sono con costi base e modello M1, salvo dove indicato.

| # | Criterio | Su cosa |
|---|---|---|
| P1a | La configurazione congelata batte (a) e (b) su 1998-01-02 → 2019-12-31 | addestramento + convalida (in campione) |
| P1b | La serie walk-forward batte (a) e (b) su 2003-01-02 → 2019-12-31 | convalida (fuori campione) |
| P2 | DSR della serie walk-forward ≥ 0,95 (sezione 7) | convalida |
| P3 | Rifacendo tutto con i costi di stress (griglia, walk-forward, benchmark) valgono ancora P1a e P1b | fino al 2019 |
| P4 | Rifacendo il walk-forward con il giorno di decisione al 3°, 7°, 11° e 15° giorno di borsa, P1b vale in **tutte e 4** le varianti, oltre che nella base. Le configurazioni giornaliere restano uguali | convalida |
| P5 | La convalida, divisa in 7 blocchi consecutivi di giorni di borsa (6 da 611 giorni e l'ultimo da 613, k ricalcolato in ogni blocco), ha `ΔCAGR_b > 0` in **almeno 5 blocchi su 7** | convalida |
| P6 | Sanità: (i) nessuna rovina in nessuna esecuzione; (ii) con `a_y = ln(1+R_s,y) − ln(1+R_b,y)` per gli anni 2003-2019, `max_y a_y ≤ 0.5 * Σ_y a_y` e `Σ_y a_y > 0` | convalida |
| P7 | **Holdout, una volta sola:** la configurazione congelata batte (a) e (b) su 2020-01-02 → 2026-11-25, con costi base **e** con costi di stress | holdout |
| P8 | La replica indipendente coincide entro le tolleranze della sezione 11 | tutto |
| P9 | Il red team finale non trova un difetto fatale: lookahead, costo non applicato, holdout guardato prima del congelamento, N contato male, replica fuori tolleranza, violazione di questo protocollo | tutto |
| I | **Implementabilità su eToro.** Ogni gamba ha un equivalente eToro verificato in fase 1 (US: CSPX.L, id 3434, già verificato; INTL e BOND: da verificare). In più, se l'esposizione supera 1, c'è un ETF UCITS a leva verificato su eToro per quella gamba **oppure** P1b e P7 valgono anche in M2 | tutto |

**Sul criterio P5, in esplicito.** "Positiva" vuol dire **meglio del benchmark a pari volatilità**,
non rendimento sopra zero. La lettura assoluta non distingue niente: l'S&P 500 comprato e tenuto ha
rendimento positivo in 6 blocchi di 4 anni su 7 tra il 1998 e il 2026. Il 27/11 ha mostrato che una
lettura così premia il semplice tenere meno azioni. La quota di blocchi con rendimento assoluto
positivo si riporta comunque, ma non decide.

**Condizioni globali** (valgono per tutta la ricerca, non per una sola strategia):
- G1: i controlli di costruzione rispettano le soglie del test 10 (sezione 12) **prima** che si
  stampi qualunque metrica di strategia;
- G2: H1 ha DSR < 0,95.

Se G1 o G2 falliscono, nessuna strategia si promuove: si cerca il difetto e lo si riporta.

**Esiti:**

| Esito | Condizione |
|---|---|
| **Scartata** | P1b non vale, oppure rovina |
| **Candidata non promossa** | vale P1b ma manca almeno uno tra P1a, P2, P3, P4, P5 e P6: non va all'holdout. Oppure è finalista ma manca P7, P8 o P9 |
| **Valida ma non implementabile su eToro** | valgono P1-P9, manca I |
| **Promossa a demo** | valgono P1-P9, I, G1 e G2 |

**Finaliste:** le famiglie con P1-P6 soddisfatti, al massimo 2. Se sono di più, si prendono le 2 con il
DSR più alto; a parità, quella con l'esposizione lorda media più bassa in convalida. Opus le scrive in
`C:\Users\gaiak\.tradingagents\ricerca\bot2_finaliste.json` con ID della famiglia, configurazione
congelata, hash di questo protocollo e ora. Poi non si toccano più.

Solo informativi, mai criteri: ritardo di esecuzione +1 giorno (`lag=2`), liquidità a 0% in M1,
tassa del 26% con il `tax_rate` del motore, i 7 regimi del 27/11, i 4 cali oltre il 20%.

---

## 9. Regola di arresto

1. Se nella fase 4 **nessuna** famiglia soddisfa P1-P6 (in particolare P2), **non si apre
   l'holdout**. Si scrive il risultato nullo in `docs/RESEARCH_<data>_bot2.md` e la ricerca finisce.
   L'holdout resta intatto per un'eventuale ricerca futura, che dovrà dichiarare questo tentativo.
2. Se fallisce G1 o G2, ci si ferma finché il difetto non è trovato e corretto. Se la correzione
   tocca codice già eseguito sulla griglia, si rifà tutta la fase 3 e lo si dichiara.
3. Dopo la fase 3 non si allarga la griglia e non si cambiano metriche, finestre o soglie.
4. Se la replica della fase 6 non coincide, la finalista decade. Non si corregge a posteriori,
   neanche se la causa è un'ambiguità di questo testo: la si riporta.

---

## 10. Accesso all'holdout

- Il caricatore di `research/bot2_*.py` restituisce di base solo le righe fino al 2019-12-31.
- I dati dopo il 2019-12-31 si leggono solo con un argomento esplicito `--holdout`. Lo script deve
  rifiutarsi se:
  - manca `bot2_finaliste.json`;
  - l'hash di questo protocollo scritto lì non è quello del file attuale;
  - esiste già un `bot2_holdout.json`.
- Il giro dell'holdout scrive `C:\Users\gaiak\.tradingagents\ricerca\bot2_holdout.json` con data e
  ora, poi Sonnet lo annota in `AGENT_COORDINATION.md`.
- Se dopo il giro si trova un errore **nel codice di valutazione** (non nella regola né nella
  configurazione), lo si corregge e si rifà il giro una volta. Nel report vanno **entrambi** i
  risultati e la causa.
- Se qualcuno legge dati dopo il 2019-12-31 prima del congelamento delle finaliste, la ricerca è
  invalidata e va scritto così nel report.

---

## 11. Replica indipendente (Fable)

Fable riceve solo questo protocollo, `bot2_finaliste.json` e l'istantanea, non il codice di Sonnet.
Reimplementa da zero le finaliste e i loro benchmark. La finalista decade se uno qualsiasi di questi
scarti supera la tolleranza:

| Misura | Tolleranza |
|---|---|
| Configurazione scelta dal walk-forward per ogni anno 2003-2020 | identica |
| Esito SI/NO di ciascun criterio P1-P7 e I | identico |
| CAGR in convalida (walk-forward) e nell'holdout | ±0,30 pt |
| ΔCAGR_a e ΔCAGR_b in convalida e nell'holdout | ±0,30 pt |
| Sharpe giornaliero annualizzato sui T-bill, `mean(r − rf)/std(r − rf)*sqrt(252)` | ±0,03 |
| Calo massimo | ±1,0 pt |
| k del benchmark (b) | ±0,02 |
| DSR | ±0,02, e dallo stesso lato di 0,95 |
| N_eff | ±2 |
| Numero di esecuzioni in convalida | ±max(2, 2%) |
| Correlazione dei rendimenti giornalieri tra le due implementazioni, 1998-2026 | ≥ 0,995 |

---

## 12. Lista di audit dei bias (per la revisione Opus della fase 2)

Ogni riga ha un test automatico in `tests/test_bot2_*.py`, scritto con la skill `python-testing`.
La revisione Opus avviene **prima** dei giri grandi, sul codice e non sulle conclusioni. Un bias
aperto blocca la fase 3.

| # | Bias | Rischio concreto qui | Test atteso | Esito richiesto |
|---|---|---|---|---|
| 1 | Lookahead | indicatori o giorni di decisione che usano dati dopo t | `test_bot2_lookahead`. (1) **Troncamento:** per ogni configurazione e per 20 date t estratte con seme 20261127, i pesi obiettivo datati ≤ t costruiti su `px.loc[:t]` coincidono con quelli costruiti sulla tabella intera. (2) **Perturbazione:** moltiplicando i prezzi dopo t per fattori casuali, i pesi ≤ t non cambiano | uguaglianza esatta |
| 2 | Ritardo di esecuzione | guadagnare il rendimento del giorno del segnale | `test_bot2_ritardo`: serie piatta con un salto del +10% al giorno j e una regola che segnala a j. Il NAV dei giorni j e j+1 non contiene il salto e l'esposizione parte alla chiusura di j+1. Tutte le chiamate al motore hanno `lag=1` | come descritto |
| 3 | Survivorship e scelta dell'universo | strumenti fuori dall'istantanea; S&P 500 scelto a posteriori (mercato migliore del periodo) | `test_bot2_universo`: le colonne usate sono solo US, INTL, BOND, TBILL e i loro sintetici; nessuna serie di C, F o G. La scelta dell'S&P 500 non è testabile: va nel report come bias a favore | sottoinsieme esatto |
| 4 | Dividendi e rettifiche | serie di prezzo invece che total return; file cambiato | `test_bot2_dati`: SHA-256 dell'istantanea uguale alla sezione 0; colonne esatte `US, INTL, BOND, IRX`; date di inizio e fine della tabella 2.1; nessun rendimento giornaliero oltre il 15% in valore assoluto (massimo fino al 2019: +11,58% di US il 2008-10-13) | tutto vero |
| 5 | Costi su ogni cambio | cambi di posizione o del walk-forward senza costo | `test_bot2_costi`: una regola che alterna n volte US1 e TBILL paga esattamente `c` × il valore scambiato di US1 (TBILL gratis); con lo stress paga esattamente 1,3 volte tanto; passare da US2 a US3 paga `c` su entrambe le gambe; il costo del cambio nel walk-forward è `c * Σ|Δw|` e si paga una sola volta | errore < 1e−9 del NAV |
| 6 | Ribilanciamento e deriva | ribilanciamento implicito gratuito | `test_bot2_ribilanciamento`: un 50/50 mensile su due attivi deriva tra le date come il rapporto dei prezzi; alla data di ribilanciamento paga `c * Σ|obiettivo − derivato| * NAV` | errore < 1e−9 |
| 7 | Leva sintetica | finanziamento, decadimento o rovina sbagliati | `test_bot2_leva`. (i) k=1 riproduce il sottostante. (ii) Con `rf=s=0` e r costante: `(1+k*r)^n`. (iii) Con +x/−x alternati: `((1+k*x)*(1-k*x))^(n/2) < 1`. (iv) r=0, IRX=4%, s=1%, lunedì (dd=3): fattore `1 − (k−1)*(0.04*3/360 + 0.01*3/365)`. (v) `k*r ≤ −1`: prezzo 0 per sempre e marca di rovina. (vi) Formula M2 con m e nozionale intero. (vii) Mescola della sezione 3: esposizione esatta, capitale che somma a 1, continuità in ℓ=1 e ℓ=2 | tutte le uguaglianze, errore < 1e−12 |
| 8 | Contabilità della liquidità | T-bill sbagliato, liquidità residua nel motore | `test_bot2_liquidita`: `TBILL` uguale al prodotto della formula 2.2; IRX negativo fa scendere l'indice; in M2 la liquidità è costante; i pesi obiettivo sommano a 1 e la liquidità del motore resta sotto 1e−9 del NAV dopo la prima esecuzione | tutto vero |
| 9 | Allineamento dei calendari | riempimenti lunghi, fine mese sbagliata | `test_bot2_calendario`: indice uguale ai giorni di borsa di US; nessun riempimento oltre 5 giorni; ultimo e n-esimo giorno di borsa corretti; mese con meno di n giorni → ultimo giorno; giorni di decisione invariati sotto troncamento | tutto vero |
| 10 | Costruzione del benchmark (b) | k o finanziamento sbagliati, che falsano tutto il confronto | `test_bot2_benchmark`. **CC1** (US2 comprato e tenuto, 1998-2019): k tra 1,98 e 2,02 e `|ΔCAGR_b| ≤ 0,10` pt. **CC2** (US1 comprato e tenuto): `|k − 1| ≤ 0,001` e `|ΔCAGR_a| ≤ 0,02` pt. Con k<1, (b) è uguale a `k*US + (1−k)*TBILL` ogni giorno | soglie indicate (condizione G1) |
| 11 | Walk-forward | scelta dell'anno y con dati dell'anno y | `test_bot2_walkforward`: troncando i dati al y-01-01 la scelta per y non cambia; il costo del cambio si paga una sola volta per cambio | tutto vero |
| 12 | Correzione per test multipli | formula o N sbagliati | `test_bot2_dsr`: DSR = 0,5 quando SR_hat = SR0; N_eff = N con correlazione identità e uguale al pavimento con correlazione tutta 1; SR0 cresce con N_eff; un caso numerico calcolato a mano | errore < 1e−9 |
| 13 | Accesso all'holdout | holdout guardato prima | `test_bot2_holdout_guard`: il caricatore di base non restituisce date dopo il 2019-12-31; `--holdout` si rifiuta nei tre casi della sezione 10 | tutto vero |
| 14 | Determinismo | risultati diversi a ogni giro | `test_bot2_determinismo`: due giri uguali danno lo stesso hash del JSON dei risultati | identico |
| 15 | Conteggio N | griglia nel codice diversa da questo protocollo | `test_bot2_griglia`: gli ID e i parametri nel codice sono esattamente i 34 della sezione 4; le 50 prove del 27/11 sono elencate; N = 78 | uguaglianza esatta |
| 16 | Controllo negativo | pipeline che "trova" vantaggi ovunque | in fase 4: H1 ha DSR < 0,95 (condizione G2) | vero |

**Ordine della fase 3:** prima i test, poi CC1-CC3 (G1), poi la griglia. Nessuna metrica di strategia
si stampa prima che G1 sia verde.

---

## 13. Metriche da riportare (per ogni configurazione e famiglia)

Per addestramento iniziale, convalida, 1998-2019 e, per le finaliste, holdout:

- CAGR netto, volatilità annua, Sharpe (sezione 11);
- ΔCAGR_a, ΔCAGR_b e k;
- calo massimo;
- **mesi sott'acqua:** il periodo più lungo dal massimo al primo giorno in cui il NAV lo riprende (o
  alla fine della finestra), in giorni / 30,44;
- peggior mese (da chiusura di fine mese a chiusura di fine mese) e peggior giorno;
- esposizione lorda media (Σ esposizioni degli attivi rischiosi);
- esecuzioni all'anno, costi pagati all'anno e finanziamento implicito all'anno, in % del NAV medio.

Per le famiglie servono in più: le scelte del walk-forward anno per anno, DSR, N_eff, l'esito di
P1-P6 e il risultato di ogni variante di robustezza.

**File di output** (non in git), ognuno con l'hash di questo protocollo e dell'istantanea:
`C:\Users\gaiak\.tradingagents\ricerca\bot2_fase3.json` (prove, metriche, walk-forward),
`bot2_fase4.json` (DSR, N_eff, finaliste), `bot2_finaliste.json` e `bot2_holdout.json`.

---

## 14. Cosa non è nel modello

- **Tasse italiane:** 26% sulle plusvalenze realizzate; sugli ETF le minusvalenze non compensano le
  plusvalenze. Le regole che entrano ed escono realizzano spesso e quindi ne sono penalizzate. C'è
  solo la sensibilità con `tax_rate`, senza l'asimmetria.
- **Cambio EUR/USD:** sia il rischio di cambio sia la conversione dello 0,75% su depositi e prelievi.
- **Strumenti reali.** I fondi comuni stanno al posto di ETF non verificati. Gli ETF a leva sono
  ipotetici. Non sono modellati il margine e la chiusura forzata dei CFD, né l'errore di replica di un
  ETF a leva vero.
- **Costi variabili.** Lo spread non cambia nei giorni di crisi e non c'è slittamento oltre `c`. Il
  ricarico m dei CFD è ricavato da un solo giorno.
- **Ritenute e costi di gestione** dell'indice (sezione 2.6, punto 3).
- **Un solo percorso storico:** 28,9 anni e 4 cali oltre il 20%.

---

## 15. Ipotesi nulla attesa

La ricerca del 27/11 ha provato 50 configurazioni su questi stessi dati: nessuna batte l'S&P 500 fuori
campione con significatività corretta. Le differenze di Sharpe dei candidati erano di 0,02-0,05 e un
60/40 fisso faceva lo stesso. Questa ricerca aggiunge soprattutto la **leva**. A parità di
volatilità, la leva **non crea** vantaggio: lo moltiplica se c'è, e intanto aggiunge costo di
finanziamento e decadimento. È quindi probabile che A, B ed E abbiano ΔCAGR_b vicino a zero o
negativo. D è l'unica famiglia con un meccanismo diverso (la volatilità si prevede meglio del
rendimento), ma il suo effetto pubblicato è piccolo rispetto alla soglia del DSR con T = 204 mesi.

Per avere DSR ≥ 0,95, anche con SR0 = 0 e rendimenti normali, serve uno SR_hat mensile di almeno
1,645/√203 ≈ 0,115, cioè un information ratio annuo contro (b) di circa 0,40. Con SR0 > 0, cioè
con più prove, ne serve di più. Nessuna regola del 27/11 ci si è avvicinata. Il risultato atteso è **nullo**: nessuna famiglia
supera P2, l'holdout resta chiuso, nessuna promozione. È un esito valido e va scritto così, con i
numeri, senza cercare una lettura più favorevole dopo averli visti.

---

## Riferimenti

Citati a memoria, salvo Antonacci (verificato in rete il 27/11, vedi `docs/RESEARCH_2026-11-27.md`).

- Bailey, D. H., López de Prado, M. (2014), *The Deflated Sharpe Ratio: Correcting for Selection
  Bias, Backtest Overfitting and Non-Normality*, Journal of Portfolio Management 40(5).
- Bailey, D. H., López de Prado, M. (2012), *The Sharpe Ratio Efficient Frontier*, Journal of Risk
  15(2) (rapporto di Sharpe probabilistico).
- Moreira, A., Muir, T. (2017), *Volatility-Managed Portfolios*, Journal of Finance 72(4).
- Gayed, M., Bilello, C. (2016), *Leverage for the Long Run*, SSRN.
- Asness, C., Frazzini, A., Pedersen, L. H. (2012), *Leverage Aversion and Risk Parity*, Financial
  Analysts Journal 68(1).
- Antonacci, G. (2014), *Dual Momentum Investing*, McGraw-Hill.
- Moskowitz, T., Ooi, Y. H., Pedersen, L. H. (2012), *Time Series Momentum*, Journal of Financial
  Economics 104(2).
- Brock, W., Lakonishok, J., LeBaron, B. (1992), *Simple Technical Trading Rules and the Stochastic
  Properties of Stock Returns*, Journal of Finance 47(5).
- Faith, C. (2007), *Way of the Turtle*, McGraw-Hill.
