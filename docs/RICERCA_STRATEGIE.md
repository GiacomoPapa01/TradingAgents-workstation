# Ricerca strategie — esplorazione iniziale (21 novembre 2026)

Obiettivo: capire quali strategie hanno senso su azioni, ETF e cripto
**con i costi di eToro**, scegliere da quale partire e avere un piano di
lavoro che arrivi ad algoritmi automatici testati.

Tutto quello che c'è qui sotto viene da dati Yahoo veri, senza modelli AI e
senza ordini. Lo script che produce i numeri è
`research/esplorazione_strategie.py` (vedi in fondo come rifarlo).

---

## 1. Le tue idee, messe in ordine

| Cosa hai detto | Nome tecnico | Come funziona, in breve |
|---|---|---|
| "swing operations" | **Swing trading** | Posizioni da 2 a 20 giorni. Due sottofamiglie opposte: *comprare il ribasso dentro un trend* (mean reversion) e *comprare la rottura* (breakout). |
| "catturare la volatilità" | **Volatility breakout / squeeze** | Dopo un periodo in cui il prezzo si muove poco (bande di Bollinger strette), spesso arriva un movimento forte: si entra quando rompe. |
| | **Dimensionamento per volatilità** | Non è una strategia di ingresso: decide *quanto* comprare. Più lo strumento è nervoso, più piccola la posizione. |
| "regime bullish o bearish" | **Filtro di regime** | Un interruttore che decide *quando* le altre strategie possono lavorare. Esempio: prezzo sopra la media a 200 giorni = rialzista. In regime ribassista: liquidità, difensivi, oppure short (su eToro solo via CFD, con costi notturni). |
| "cattura del momento" | **Momentum** | *Time-series* (segui il trend dello strumento stesso) e *cross-section* (tieni gli N strumenti più forti del gruppo). Il secondo esiste già nel motore (`momentum`, `dual_momentum`). |
| "vol nelle cripto" | **Trend following cripto** | Le cripto hanno trend lunghi e violenti. Vedi sotto perché va fatto su barre giornaliere e non a 5 minuti. |
| "take profit, stop loss, bande, 5 e 15 minuti sovrapposti" | **Gestione del trade + multi-timeframe** | Stop e target misurati in ATR (l'escursione media giornaliera). Multi-timeframe = il grafico lungo dà la direzione, quello corto il punto di ingresso. |
| "mi basta il 51% delle volte" | **Win rate vs attesa** | Vedi il paragrafo 2: il 51% da solo non basta e non serve. |

### Perché "51% di trade vincenti" non è la misura giusta

Quello che conta è l'**attesa per trade**:

> attesa = (% vincenti × guadagno medio) − (% perdenti × perdita media) − costi

Tre esempi reali dall'analisi, al netto dei costi:

- **Breakout sulle cripto**: vince solo il 46% delle volte, ma quando vince fa
  +26% e quando perde −11%. Attesa **+6,3% a trade**.
- **Pullback RSI(2) sugli ETF indice**: vince il 71% delle volte, ma vince
  poco (+1,3%) e perde di più (−2,1%). Attesa **+0,33% a trade**.
- **Entrata a caso con take profit = stop loss** (il "controllo"): sugli ETF
  vince il 56%, ma solo perché il mercato è salito per 10 anni. Sulle cripto
  vince il 50% e perde **−1,9% a trade**, cioè quasi esattamente il costo eToro.

Quindi: una strategia da 40% di vincenti può essere ottima e una da 70% può
essere inutile. L'obiettivo giusto è **attesa positiva dopo i costi, che regge
su periodi diversi e su più strumenti**.

C'è poi un secondo test, più severo: **battere il semplice "essere nel
mercato"**. Se compro SPY a caso per 5 giorni guadagno già in media circa lo 0,3%,
perché SPY sale. La colonna "oltre il mercato" delle tabelle toglie questo
effetto: è il vero valore aggiunto della regola.

---

## 2. Cosa dicono i dati

Strumenti analizzati (25): indici ETF SPY, QQQ, IWM; settori XLK, XLE, XLF,
XLU, SMH; difensivi TLT, GLD; azioni grandi AAPL, MSFT, AMZN, GOOGL, META;
azioni ad alto beta NVDA, TSLA, AMD, PLTR, COIN, MSTR; cripto BTC, ETH, SOL,
XRP. Barre giornaliere dal 2016, orarie degli ultimi 2 anni, a 15 minuti degli
ultimi 60 giorni.

Costi di un giro completo (entrata + uscita) secondo la tabella eToro del
progetto (`quant/costs.py`): ETF **0,04%**, azioni **0,24%** su una posizione
da $1.000 (la commissione fissa di $1 per lato pesa di più sulle cifre
piccole), cripto **2,04%**.

### 2.1 Ogni strumento ha un "carattere"

Il *variance ratio* a 20 giorni dice se i movimenti tendono a proseguire
(sopra 1) o a rientrare (sotto 1).

| Gruppo | Variance ratio 20g | Carattere | Famiglia adatta |
|---|---|---|---|
| Indici e settori tech (SPY 0,79, QQQ 0,76, XLK 0,73, MSFT 0,68) | < 1 | i ribassi tendono a rientrare | mean reversion (comprare i ribassi) |
| Cripto (BTC 1,13, ETH 1,15, SOL 1,17, XRP 1,30), TSLA 1,12, XLE 1,11 | > 1 | i movimenti proseguono | trend following, breakout |

**Effetto regime** (rendimento annuo quando il prezzo è sopra o sotto la
media a 200 giorni):

| Strumento | Sopra la media | Sotto la media | Lettura |
|---|---|---|---|
| BTC | +74% | −2% | il filtro di regime è decisivo |
| ETH | +65% | −43% | idem |
| SOL | +152% | −35% | idem |
| NVDA | +59% | −22% | forte |
| MSTR | +48% | −28% | forte |
| SPY | +13% (vol 13%) | +16% (vol 34%) | sugli indici il filtro **non** migliora il rendimento: riduce le oscillazioni. I rimbalzi più forti avvengono proprio sotto la media. |

### 2.2 Cinque regole swing provate trade per trade

Regole (segnale sulla chiusura, ingresso all'apertura del giorno dopo, stop e
target controllati su massimi e minimi, un trade alla volta per strumento):

- **A — Breakout 20 giorni nel trend**: chiusura sopra il massimo degli ultimi
  20 giorni e sopra la media a 200. Uscita con stop mobile a 3 ATR o sotto il
  minimo di 10 giorni.
- **B — Pullback RSI(2) nel trend**: RSI a 2 giorni sotto 10, prezzo sopra la
  media a 200. Esce quando chiude sopra la media a 5; stop 3 ATR, massimo 10
  giorni.
- **C — Rimbalzo sulla banda di Bollinger bassa** nel trend. Esce alla media a
  20; stop 2,5 ATR, massimo 15 giorni.
- **D — Squeeze di volatilità**: bande strette (15% più basso degli ultimi 6
  mesi), poi chiusura sopra la banda alta. Stop mobile 2,5 ATR.
- **E — Controllo**: ingressi a caso, take profit = stop loss = 1,5 ATR.

Risultati al netto dei costi, 2016-oggi:

| Regola | Gruppo | Trade | Vincenti | Attesa netta | Oltre il mercato | Giorni medi |
|---|---|---|---|---|---|---|
| A breakout | Cripto | 164 | 46% | **+6,35%** | **+3,0%** | 16 |
| A breakout | Azioni alto beta | 211 | 43% | **+6,04%** | **+2,2%** | 18 |
| D squeeze | Azioni alto beta | 105 | 47% | +4,38% | +1,2% | 15 |
| C Bollinger | Difensivi (TLT, GLD) | 37 | 78% | +1,41% | +1,1% | 9 |
| C Bollinger | Settori ETF | 154 | 70% | +0,98% | +0,4% | 8 |
| B RSI(2) | Azioni alto beta | 381 | 66% | +1,14% | +0,2% | 4 |
| B RSI(2) | Indici ETF | 267 | **71%** | +0,33% | +0,1% | 4 |
| A breakout | Indici ETF | 140 | 49% | +1,09% | −0,5% | 26 |
| B RSI(2) | Cripto | 288 | 48% | −1,28% | −2,2% | 4 |
| E caso | Indici ETF | 668 | 56% | +0,34% | 0,0% | 6 |
| E caso | Cripto | 961 | 50% | −1,86% | −3,3% | 7 |

Tenuta nel tempo (oltre il mercato, 2016-2020 → 2021-oggi):

- Breakout cripto: +7,3% → +1,2%. Funziona ancora, ma molto meno di prima.
- Breakout alto beta: +1,8% → +2,5%. Regge.
- RSI(2) indici: −0,0% → +0,2%. Debole ma stabile, con il 68-73% di vincenti.
- Bollinger settori: +0,2% → +0,5%. Regge.
- Breakout su indici e azioni grandi: negativo in entrambi i periodi.

Esposizione media: B e C sono investite solo l'8-12% del tempo su ciascuno
strumento. Da sole rendono poco all'anno. Diventano interessanti **facendole
girare su un paniere ampio**, così il capitale libero viene usato da un altro
strumento che dà segnale.

### 2.3 Intraday (5, 15 minuti, 1 ora): cosa costa davvero

Rapporto tra costo di un giro e movimento tipico di **una** barra:

| Strumento | Barra 15 min | Barra 1 ora |
|---|---|---|
| BTC | il costo vale **9,8 barre** | 4,7 barre |
| ETH | 7,5 barre | 3,1 barre |
| SOL / XRP | 5,8 barre | 2,8-3,0 barre |
| AAPL, MSFT (posizione $1.000) | 0,85 barre | 0,45 barre |
| NVDA, TSLA | 0,6 barre | 0,22-0,26 barre |
| SPY | 0,30 barre | 0,14 barre |
| SMH | 0,11 barre | 0,06 barre |

Test del rimbalzo sulle bande di Bollinger **orarie** (ultimi 2 anni), con e
senza il filtro del trend giornaliero, cioè la tua idea di sovrapporre i
timeframe:

- **Cripto**: al lordo il segnale è appena positivo (BTC vince il 54%,
  +0,07% a trade). Dopo il 2% di costo vince **il 4-21%** dei trade e in
  media perde circa il 2% a trade. È impraticabile su eToro.
- **ETF**: l'attesa è vicina a zero anche **senza** costi (SPY +0,08%,
  QQQ +0,02%).
- Il filtro giornaliero taglia le perdite peggiori (QQQ: peggior trade da
  −5,5% a −1,8%; SMH da −7,6% a −3,6%) e migliora SMH e XLK. Peggiora però
  AMZN, XLE e TLT. Non è un vantaggio solido.

Conclusione: **su eToro l'intraday sulle cripto è escluso dai costi**. Sulle
azioni è molto difficile con posizioni piccole. Sugli ETF il segnale semplice
non c'è. Il multi-timeframe resta un'idea valida come *filtro*, non come
fonte di guadagno da sola. A questo si aggiungono i limiti tecnici: Yahoo dà
solo 60 giorni di barre a 15 minuti, e l'API eToro accetta al massimo 20
scritture (ordini, chiusure) al minuto.

---

## 3. Strumenti candidati per ogni strategia

| Strategia | Strumenti | Perché | Attenzione |
|---|---|---|---|
| **1. Pullback nel trend** (RSI 2, Bollinger) | ETF: SPY, QQQ, IWM, XLK, XLF, XLU, SMH, GLD e gli altri di `etf_core` (60 in tutto) | carattere mean reverting, costo quasi zero, molti vincenti | guadagno piccolo per trade: serve un paniere ampio |
| **2. Breakout / squeeze con stop ATR** | Azioni ad alto beta: NVDA, AMD, TSLA, PLTR, MSTR, COIN; SMH | trend forti, volatilità alta, effetto regime marcato | **distorsione del senno di poi**: questi titoli li ho scelti perché oggi sono vincenti. Va rifatto su Nasdaq-100 e S&P 500 interi |
| **3. Trend / regime cripto** su barre giornaliere | BTC, ETH (poi SOL, XRP) | variance ratio > 1, effetto regime fortissimo | costo 2% a giro: pochi trade l'anno; il vantaggio si è ridotto dopo il 2020 |
| **4. Regime e difensivi** | GLD, XLU come parcheggio in regime ribassista | GLD +10,5% l'anno dal 2016 con volatilità bassa | da verificare come si comportano quando SPY è sotto la media (Fase 5); TLT è andato male (−0,8% l'anno dal 2016) |
| **5. Intraday / multi-timeframe** | solo ETF liquidi (SPY, QQQ, SMH) | unico gruppo con costi bassi rispetto alla barra | rimandato: nessun vantaggio visto, pochi dati |

---

## 4. Piano di attacco

Ogni fase è senza modelli AI: **zero costo di token**, solo dati Yahoo e
calcolo locale.

**Fase 0 — Esplorazione** ✅ (questo documento).

**Fase 1 — Motore a trade singoli.** Il motore di backtest attuale ragiona a
pesi di portafoglio giornalieri e non conosce stop loss e take profit del
singolo trade. Serve un modulo `quant/` che porti nel progetto il simulatore
dello script: ingresso il giorno dopo, stop/target/stop mobile in ATR, costi
eToro, un massimo di N posizioni aperte con capitale condiviso. Deve dare
come metriche % vincenti, attesa, profit factor, drawdown, esposizione,
"oltre il mercato" e la divisione in periodi. Con test, poi collegato alla
pagina Backtest.

**Fase 2 — Strategia 1: pullback nel trend sugli ETF.** È la più vicina al
tuo "51%": vince 2 volte su 3, costa poco ed è la meno rischiosa. Prova su
tutti i 60 ETF di `etf_core` come portafoglio (max 5 posizioni). Una piccola
griglia di parametri (soglia RSI 5/10/15, uscita a media 5 o 10, con o senza
stop). Validazione su periodi separati.

**Fase 3 — Strategia 2: breakout con stop ATR sulle azioni.** Prova su
Nasdaq-100 e S&P 500 interi, non sui titoli scelti a mano, per togliere la
distorsione del senno di poi. Aggiunta del dimensionamento per volatilità.

**Fase 4 — Strategia 3: trend cripto giornaliero.** BTC ed ETH, regime a 200
giorni, breakout, pochi trade l'anno. Va rifatta la verifica dei costi eToro
per le cripto, perché il 2% a giro è la variabile più importante.

**Fase 5 — Livello di regime.** Un interruttore comune (media 200, VIX,
ampiezza del mercato) che decide quale strategia è attiva e quanto capitale
riceve.

**Fase 6 — Intraday e multi-timeframe**, solo se le fasi precedenti
funzionano e solo sugli ETF.

**Fase 7 — Prova su conto demo eToro** per 1-3 mesi, con il flusso di
proposte già esistente: ogni ordine richiede la tua conferma esplicita. Il
denaro vero arriva solo dopo.

### Criteri per dire "questa strategia funziona"

Una strategia passa alla fase successiva solo se:

1. l'attesa è **positiva dopo i costi** in entrambi i periodi (2016-2020 e
   2021-oggi);
2. **batte il semplice "essere nel mercato"** (colonna "oltre il mercato" > 0);
3. il profit factor è **≥ 1,3** e ci sono **almeno 100 trade**;
4. funziona sulla **maggioranza** degli strumenti del gruppo, non su uno solo;
5. i parametri vicini funzionano quasi uguale (se va bene solo con RSI 9 e
   non con 8 e 10, è un caso);
6. il drawdown massimo è sopportabile per te.

---

## 5. Trappole da tenere a mente

- **Senno di poi nella scelta dei titoli**: NVDA, PLTR e MSTR fanno sembrare
  geniale qualsiasi strategia long. Per questo servono gli universi interi.
- **Ottimizzazione eccessiva**: con abbastanza parametri si trova sempre una
  regola che "avrebbe funzionato". Pochi parametri, griglie piccole, periodi
  separati.
- **Mercato in rialzo**: dal 2016 le azioni USA sono salite molto e ogni
  regola long sembra buona. Il controllo E serve proprio a misurarlo.
- **Costi**: spread più largo nei momenti di panico, conversione EUR/USD,
  costi notturni se si usano CFD o leva. Lo slippage qui è zero: nella realtà
  no.
- **Tasse in Italia**: 26% sulle plusvalenze di azioni ed ETF; sulle cripto
  l'aliquota è salita al 33% dal 2026. eToro è un intermediario estero, quindi
  le plusvalenze si dichiarano da soli. Questi punti vanno verificati con un
  commercialista.
- **Short**: su eToro lo short è sempre un CFD, con costo notturno. Per ora
  il regime ribassista si gestisce stando fuori dal mercato o sui difensivi.

---

## 6. Rifare l'analisi

```
.venv\Scripts\python.exe research\esplorazione_strategie.py <cartella_output>
```

Scarica tutto da Yahoo in un paio di minuti. Non tocca lo store
dei dati della dashboard. Scrive `profili.csv`, `trade.csv`,
`strategie_per_gruppo.csv`, `strategie_per_periodo.csv`, `intraday.csv`,
`bollinger_orario.csv` e `riepilogo.md`. Senza argomento scrive in
`research/output/`.

Nota tecnica: nel file `bollinger_orario.csv` la colonna `giorni_medi` conta
**ore** (barre orarie), non giorni.
