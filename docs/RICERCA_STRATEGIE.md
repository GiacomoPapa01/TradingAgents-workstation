# Ricerca strategie

Aggiornato il 21 novembre 2026, seconda tappa: costi eToro verificati sul
sito, universo allargato a circa 650 strumenti, prova di un classificatore
(anche una rete neurale) che riconosce i trade buoni.

Tutto quello che c'è qui sotto viene da dati Yahoo veri, senza modelli
linguistici e senza ordini. Gli script sono nella cartella `research/`
(vedi l'ultimo paragrafo).

## In breve

1. **Costi.** Per un cliente italiano gli ETF americani (SPY, QQQ) passano
   come CFD: circa **0,34%** tra entrata e uscita, non lo 0,04% che avevo
   usato. I CFD su indici costano circa lo **0,03%**, più circa il 9% annuo per
   ogni notte tenuta. Le cripto costano il **2,04%**.
2. **Universo allargato (650 strumenti).** I risultati brillanti della prima
   esplorazione venivano in gran parte dalla scelta dei titoli col senno di
   poi. Sulle 513 azioni USA il breakout rende meno del semplice "essere nel
   mercato" (−0,9% a trade) e va bene solo sul 15% dei titoli. La regola più
   solida è il **rimbalzo sulla banda di Bollinger nel trend, sugli ETF UCITS
   europei**: 69% di trade vincenti, +0,68% netto a trade, +0,33% oltre il
   mercato, positiva in entrambi i periodi e su 20 ETF su 25.
3. **Classificatore (anche rete neurale).** L'ho costruito e provato: 3
   modelli, 425.000 esempi, validazione anno per anno dal 2019 al 2026. Il
   segnale è debole ma c'è nella parte alta delle previsioni. Sulle azioni USA,
   nel 10% di casi più promettenti, il take profit arriva prima dello stop nel
   58-60% dei casi invece del 53%, con un netto di +0,5/+0,9% a trade invece di
   +0,26%. Lo stesso succede su ETF UCITS e CFD indici. È però **instabile**:
   nel 2023 non aiuta, nel 2026 fa peggio del caso. La rete neurale non batte
   gli alberi e si fida troppo di sé. Sulle cripto nessun modello arriva al
   62% che servirebbe per pagare i costi.
4. **Intraday (5-15 minuti).** Ha senso, come costi, solo sui CFD su indici
   (e in parte valute e oro). Il segnale è ancora tutto da trovare e lo storico
   intraday disponibile è corto.
5. **Piano rivisto** al paragrafo 6: prima il motore a trade singoli, poi la
   regola Bollinger su ETF UCITS e indici, il classificatore come filtro in
   laboratorio, la gestione del rischio e infine il demo eToro.

---

## 1. Le tue idee, messe in ordine

| Cosa hai detto | Nome tecnico | Come funziona, in breve |
|---|---|---|
| "swing operations" | **Swing trading** | Posizioni da 2 a 20 giorni. Due sottofamiglie opposte: *comprare il ribasso dentro un trend* (mean reversion) e *comprare la rottura* (breakout). |
| "catturare la volatilità" | **Volatility breakout / squeeze** | Dopo un periodo in cui il prezzo si muove poco (bande di Bollinger strette), spesso arriva un movimento forte: si entra quando rompe. |
| | **Dimensionamento per volatilità** | Decide *quanto* comprare: più lo strumento è nervoso, più piccola la posizione. |
| "regime bullish o bearish" | **Filtro di regime** | Un interruttore che decide *quando* le altre strategie possono lavorare (esempio: prezzo sopra la media a 200 giorni). In regime ribassista: liquidità, difensivi o short (su eToro solo via CFD). |
| "cattura del momento" | **Momentum** | *Time-series* (segui il trend dello strumento) e *cross-section* (tieni gli N strumenti più forti). |
| "vol nelle cripto" | **Trend following cripto** | Trend lunghi e violenti; per i costi va fatto su barre giornaliere. |
| "take profit, stop loss, bande, 5 e 15 minuti sovrapposti" | **Gestione del trade + multi-timeframe** | Stop e target misurati in ATR (l'escursione media). Il grafico lungo dà la direzione, quello corto il punto di ingresso. |
| "una rete neurale che impara i segnali e piazza ordini con take profit e stop loss" | **Classificatore supervisionato + meta-labeling** | Il modello impara dallo storico la probabilità che un acquisto tocchi prima il take profit dello stop loss. Si entra solo quando la probabilità supera la soglia che paga i costi. Gli ordini partono con stop e target già impostati sul server eToro. |
| "mi basta il 51% delle volte" | **Win rate contro attesa** | Vedi sotto: dipende dai costi dello strumento. |

### Perché "51% di trade vincenti" non è la misura giusta

Conta l'**attesa per trade**:

> attesa = (% vincenti × guadagno medio) − (% perdenti × perdita media) − costi

Con take profit e stop loss alla stessa distanza (per esempio 1,5 ATR) la
percentuale che serve per andare in pari è:

> pareggio = 50% + costo ÷ (2 × distanza del target)

Esempi dai dati: azione USA con ATR mediano del 2,5% e costo 0,24% → pareggio
al **53%**. ETF USA come CFD (costo 0,34%) → **59%**. Cripto con ATR del 5,6% e
costo 2,04% → **62%**. Quindi il 51% basta
solo dove i costi sono minimi rispetto al movimento; altrove serve molto di
più. Una strategia da 40% di vincenti può essere ottima (vince molto quando
vince), una da 70% può perdere soldi.

Secondo test, più severo: **battere il semplice "essere nel mercato"**. Se
compro SPY a caso per 5 giorni guadagno già in media circa lo 0,3%, perché SPY
sale. La colonna "oltre il mercato" delle tabelle toglie questo effetto.

---

## 2. Costi eToro, verificati sul sito il 21 novembre 2026

Fonti: [commissioni](https://www.etoro.com/trading/fees/),
[spread dei CFD](https://www.etoro.com/trading/fees/cfd-spreads/),
[costi notturni](https://www.etoro.com/trading/fees/cfd-overnight-fees/),
[conversione](https://www.etoro.com/trading/fees/conversion/). Il modello usato
negli script è `research/costi_etoro.py`.

| Strumento | Costo per lato | Giro completo (entrata + uscita) | Notte, posizione long | Note |
|---|---|---|---|---|
| Azioni USA (reali) | $1 o $2 + spread | 0,24% su $1.000; 0,14% su $2.000 | nessuno | per l'Italia la cifra esatta ($1 o $2) non era leggibile: da verificare |
| Azioni Italia (reali) | $1 o $2 + spread | circa 0,30% su $1.000 | nessuno | spread di borsa stimato |
| ETF UCITS europei (reali) | zero commissioni + spread | circa 0,10% | nessuno | spread di borsa stimato |
| ETF USA come SPY, QQQ (CFD per i clienti UE) | **0,15%** + spread | **circa 0,34%** | nessuno senza leva | eToro: "alcuni" ETF in acquisto sono eseguiti come CFD; per i clienti UE sono quelli americani |
| Cripto (reali) | **1%** | **2,04%** | nessuno | |
| CFD indici (S&P 500, Nasdaq 100, DAX) | da 0,007% | circa 0,03% | **circa 9% annuo** (0,024% a notte, venerdì ×3) | gli spread pubblicati sono i minimi |
| CFD valute (EUR/USD) | da 0,005% | circa 0,02% | circa 3% annuo | |
| CFD oro, argento | da 0,01-0,03% | circa 0,06% | circa 9% annuo | |
| CFD petrolio, gas | da 0,04-0,1% | circa 0,16% | variabile, a volte a favore | |

Conversione EUR ↔ USD: 0,75%, che si paga su depositi e prelievi.

Il costo notturno l'ho ricavato dalle cifre per unità pubblicate da eToro,
divise per il prezzo del 21 novembre (esempio S&P 500: 1,67 $ per unità a notte
÷ 6.910 punti ≈ 0,024% a notte ≈ 8,8% annuo). Cambia ogni giorno.

**Cosa cambia rispetto alla prima analisi:**

1. **Avevo sottostimato il costo degli ETF americani**: avevo usato lo 0,04%,
   per un cliente italiano è circa lo 0,34%. Per lo swing sugli ETF servono gli
   ETF UCITS europei (reali, zero commissioni) oppure i CFD sugli indici.
2. **I CFD su indici, valute e oro sono gli strumenti più economici per
   operazioni brevi.** Chiusi in giornata non pagano la notte, ed è lì che
   l'idea dei 5 e 15 minuti ha senso sul piano dei costi. Tenuti più giorni
   invece la notte pesa: 10 giorni costano circa lo 0,3%. La leva è
   facoltativa: va tenuta a 1.
3. **Cripto: solo strategie lente**, con pochi trade all'anno.
4. **Azioni: la commissione fissa pesa meno sugli ordini grandi** ($1 su
   $2.000 è lo 0,05% per lato).
5. Tutte le cifre vanno ricalibrate con l'endpoint eToro dei costi ipotetici
   (`POST /api/v2/trading/info/demo/costs`). Restituisce spread, commissione,
   notte e weekend di un ordine prima di inviarlo. Serve la chiave API.

---

## 3. Cosa dicono i dati

### 3.1 Il "carattere" degli strumenti (prima esplorazione, 25 strumenti dal 2016)

Il *variance ratio* a 20 giorni dice se i movimenti tendono a proseguire
(sopra 1) o a rientrare (sotto 1). Questo non dipende dai costi.

| Gruppo | Variance ratio 20g | Carattere | Famiglia adatta |
|---|---|---|---|
| Indici e tech (SPY 0,79, QQQ 0,76, XLK 0,73, MSFT 0,68) | < 1 | i ribassi tendono a rientrare | mean reversion |
| Cripto (BTC 1,13, ETH 1,15, SOL 1,17, XRP 1,30), TSLA 1,12, XLE 1,11 | > 1 | i movimenti proseguono | trend following, breakout |

Effetto regime (rendimento annuo sopra o sotto la media a 200 giorni): BTC
+74% contro −2%, ETH +65% contro −43%, NVDA +59% contro −22%. Su SPY invece
+13% contro +16%: sugli indici il filtro riduce le oscillazioni, non migliora
il rendimento.

### 3.2 Le cinque regole swing sull'universo allargato

Strumenti: 513 azioni USA (S&P 500 + Nasdaq-100), 40 azioni italiane (FTSE
MIB), 35 ETF USA e 25 ETF UCITS (lista `etf_core`), 15 cripto, 17 CFD (8
indici, 5 valute, oro, argento, petrolio, gas). Barre giornaliere dal 2012,
costi del paragrafo 2 (notte inclusa per i CFD). Le regole sono quelle della
prima esplorazione: A breakout 20 giorni, B pullback RSI(2), C rimbalzo sulla
banda di Bollinger bassa, tutte nel trend (sopra la media a 200); D squeeze di
volatilità; E controllo con entrate a caso e take profit = stop loss.

| Regola | Strumenti | Trade | Vincenti | Netto a trade | Oltre il mercato | Fino al 2020 → dal 2021 (oltre il mercato) | Titoli con valore positivo |
|---|---|---|---|---|---|---|---|
| C Bollinger | **ETF UCITS** | 880 | 69% | **+0,68%** | **+0,33%** | +0,26% → +0,40% | **20 su 25** |
| C Bollinger | Azioni Italia | 1.238 | 64% | +0,67% | +0,08% | −0,19% → +0,37% | 20 su 40 |
| C Bollinger | CFD indici | 411 | 64% | +0,33% | 0,00% | +0,12% → −0,15% | 4 su 8 |
| C Bollinger | Azioni USA | 17.462 | 62% | +0,49% | −0,16% | −0,08% → −0,29% | 41% |
| B RSI(2) | CFD indici | 976 | 66% | +0,13% | −0,06% | −0,13% → +0,03% | 1 su 8 |
| B RSI(2) | ETF UCITS | 2.236 | 63% | +0,10% | −0,09% | −0,21% → +0,02% | 7 su 25 |
| A breakout | Azioni USA | 27.724 | 41% | +0,77% | **−0,93%** | −0,82% → −1,10% | **15%** |
| A breakout | Cripto | 597 | 41% | +3,62% | +0,56% | **+4,03% → −1,09%** | 9 su 15 |
| D squeeze | Azioni USA | 14.175 | 39% | +0,43% | −1,01% | −0,89% → −1,16% | 18% |
| E caso | Azioni USA | 144.934 | 54% | +0,15% | −0,30% | | 7% |
| E caso | Cripto | 3.615 | 51% | −1,67% | −3,11% | | 0 su 15 |

Cosa si impara:

- **Il senno di poi gonfia tutto.** Nella prima esplorazione il breakout sui
  titoli ad alto beta faceva +2,2% oltre il mercato. Su tutte le azioni USA fa
  −0,9%, e anche quest'ultimo dato è ancora gonfiato, perché l'elenco S&P 500
  è quello di oggi, senza i titoli usciti o falliti.
- **Il breakout sulle cripto ha smesso di funzionare** dopo il 2020: da
  +4,0% a −1,1% oltre il mercato.
- **L'unica regola solida è il rimbalzo di Bollinger nel trend, sugli ETF
  UCITS**, e in parte sulle azioni italiane. Il guadagno è piccolo (+0,3% a
  trade oltre il mercato) e investe poco del tempo, quindi va fatta girare su
  molti strumenti insieme.
- Molti trade vincenti non bastano: B RSI(2) vince 6 volte su 10 sulla
  maggior parte degli strumenti e quasi ovunque rende meno del mercato.

### 3.3 Intraday: quanto costa un giro rispetto al movimento di una barra

Barre orarie degli ultimi 730 giorni e a 15 minuti degli ultimi 60 (Yahoo). Il
valore è il costo di entrata + uscita in giornata (senza notte), diviso il
movimento tipico (massimo − minimo) di una barra. Sotto 0,3 è sostenibile,
sopra 1 il costo si mangia più di una barra intera.

| Strumento | Barra 1 ora | Barra 15 minuti |
|---|---|---|
| CFD indici (S&P 500, Nasdaq 100, DAX, FTSE MIB, Euro Stoxx 50...) | **0,08-0,13** | **0,12-0,25** |
| CFD oro, argento | 0,10-0,18 | 0,21-0,36 |
| CFD valute (EUR/USD, USD/JPY...) | 0,16-0,25 | 0,35-0,62 |
| CFD petrolio, gas | 0,21-0,29 | 0,46-0,51 |
| NVDA, AAPL (azioni reali, $1.000) | 0,26-0,44 | 0,63-0,87 |
| SPY, QQQ (CFD ETF 0,34%) | 0,85-1,19 | 1,67-2,57 |
| BTC | 4,7 | 9,8 |

Quindi l'idea dei 5-15 minuti, su eToro, ha senso **solo sui CFD su indici**,
e in parte su oro e valute. Lo stesso indice preso come ETF (SPY) costa circa
10 volte di più. Restano due problemi. Il segnale: l'autocorrelazione delle
barre è vicina a zero, e il rimbalzo sulle bande orarie già provato rendeva
quasi zero anche senza costi (SPY +0,08% a trade). I dati: con 60 giorni di barre a 15 minuti
non si può validare niente.

---

## 4. La rete neurale che riconosce i segnali: è fattibile?

**Costruirla sì: il prototipo c'è già** (`research/fattibilita_classificatore.py`).
Il punto è se impara qualcosa di vero.

**Come l'ho provata.**

- *Domanda posta al modello*: "se compro domani all'apertura con take profit
  a +1,5 ATR e stop loss a −1,5 ATR, entro 20 barre tocco prima il take
  profit?". È esattamente la tua idea di operare con take profit e stop loss.
- *Cosa vede il modello*: 29 caratteristiche note alla chiusura del giorno.
  Momentum su 6 finestre, distanza dalle medie a 20/50/200, pendenza, RSI(2)
  e RSI(14), Bollinger, ATR, rapporto di volatilità, distanza dai massimi e
  minimi a un anno, posizione nel canale, volumi e OBV, ADX, gap, contesto di
  mercato (SPY e VIX).
- *Modelli*: regressione logistica (il più semplice), gradient boosting
  (alberi di decisione) e rete neurale MLP a due strati (64 e 32 neuroni).
- *Validazione onesta*: per ogni anno dal 2019 al 2026 il modello impara
  solo dagli anni precedenti, con un distacco di 35 giorni, e viene giudicato
  sull'anno dopo, che non ha mai visto. 425.000 esempi, uno ogni 5 giorni per
  strumento.
- *Uso*: si prende il 10% dei casi a cui il modello dà più probabilità,
  dentro ogni classe di strumenti e ogni anno, e si guarda come sarebbero
  andati, al netto dei costi eToro.

**Risultati per classe di strumenti (test 2019-2026)**, come "% take profit
prima dello stop / netto medio a trade":

| Classe | Pareggio | Tutti i casi | Logistica, 10% migliore | Alberi, 10% migliore | Rete neurale, 10% migliore |
|---|---|---|---|---|---|
| Azioni USA | 53% | 53,4% / +0,26% | 58,3% / +0,53% | 59,1% / +0,71% | **60,4% / +0,92%** |
| ETF UCITS | 53% | 54,7% / +0,16% | 59,2% / +0,44% | **62,5% / +0,54%** | 62,0% / +0,32% |
| CFD indici | 55% | 54,3% / +0,12% | 58,5% / +0,43% | **60,4% / +0,47%** | 61,6% / +0,34% |
| Azioni Italia | 54% | 52,3% / +0,01% | **57,4% / +0,38%** | 56,3% / +0,37% | 55,0% / +0,14% |
| ETF USA (CFD) | 59% | 54,1% / −0,07% | 57,6% / +0,01% | 57,0% / +0,07% | 64,7% / +0,42% |
| CFD valute | 54% | 48,1% / −0,02% | 49,8% / +0,07% | 52,7% / +0,11% | 47,3% / +0,03% |
| CFD oro, argento | 54% | 55,5% / +0,07% | 51,2% / −0,19% | 58,5% / +0,01% | 58,5% / +0,37% |
| CFD petrolio, gas | 51% | 50,9% / +0,10% | 45,8% / −1,05% | 42,2% / −1,26% | 48,2% / +0,39% |
| Cripto | **62%** | 48,5% / −1,95% | 50,3% / −1,52% | 56,1% / −0,24% | 48,0% / −2,18% |

**Risultati anno per anno** (tutte le classi tranne le cripto):

| Anno | Tutti i casi | Alberi, 10% migliore | Rete neurale, 10% migliore |
|---|---|---|---|
| 2019 | 58,5% / +0,46% | 60,3% / +0,43% | 67,3% / +1,09% |
| 2020 | 54,6% / +0,80% | 57,4% / +1,05% | 64,9% / +1,68% |
| 2021 | 53,6% / +0,11% | 68,2% / +1,07% | 64,7% / +1,04% |
| 2022 | 48,1% / −0,23% | 61,4% / +1,25% | 63,5% / +1,08% |
| 2023 | 52,6% / +0,08% | 50,0% / −0,21% | 50,7% / −0,10% |
| 2024 | 54,1% / +0,15% | 68,0% / +1,27% | 60,9% / +0,64% |
| 2025 | 55,3% / +0,42% | 64,8% / +1,00% | 62,4% / +1,15% |
| 2026 (fino a novembre) | 50,2% / −0,11% | **36,9% / −1,12%** | 45,3% / −0,35% |

**Cosa significa:**

- **Un segnale debole c'è, ma solo nella parte alta.** Come capacità
  generale di distinguere i casi buoni dai cattivi i tre modelli sono appena
  sopra il caso: l'AUC, dove 0,5 è il caso e 1 la perfezione, vale 0,51. Il
  vantaggio sta tutto nel 10% di casi più promettenti: +3/+8 punti di take
  profit e +0,1/+0,7% netto a trade su azioni USA, ETF UCITS, CFD indici e
  azioni italiane. Sulle azioni USA è meglio di tutte le regole del paragrafo
  3.2, sugli ETF UCITS è simile alla regola C.
- **Non funziona tutti gli anni.** Aiuta in 5-6 anni su 8. Nel 2023 è nullo,
  nel 2026 la scelta degli alberi è stata molto peggio del caso (37% invece del
  50%). I mercati cambiano e un modello allenato sul passato può sbagliare
  proprio quando cambia il regime.
- **La rete neurale non è più brava degli alberi e si fida troppo di sé.**
  Quando dice "85%" la realtà è 57%, quando dice "13%" la realtà è 53%. La sua
  probabilità non si può usare così com'è per decidere quanto investire: va
  calibrata. La logistica è la più modesta ma anche la più onesta (dice 60%,
  la realtà è 53%).
- **Cosa guarda il modello** (pesi della logistica, tutti piccoli): RSI basso,
  cioè titolo ipervenduto, alza la probabilità; mercato (SPY) molto sopra la
  sua media a 200 la abbassa; trend direzionale positivo (ADX: +DI sopra −DI)
  la alza. In pratica sembra imparare "compra i ribassi dentro un trend sano",
  la stessa logica della regola C.
- **Cripto: no.** Nessun modello arriva al 62% che servirebbe per pagare il 2%
  di costo.

**Attenzione, il risultato è ancora ottimista per tre motivi:**

1. **Titoli sopravvissuti**: l'S&P 500 di oggi contiene solo chi è andato
   bene. "Compra i ribassi" funziona per forza su chi poi si è ripreso.
2. La soglia del 10% migliore l'ho calcolata dentro ogni anno di test. Nella
   realtà va fissata prima, sui dati passati.
3. I casi dello stesso giorno sono legati tra loro (se il mercato crolla,
   crollano tutti): i 425.000 esempi valgono come molti meno esempi
   indipendenti.

**Verdetto.** Vale la pena continuare, come *filtro* sopra una regola e
dentro un motore di portafoglio realistico. Non è pronto per soldi veri.
Non serve una rete più grande: servono dati senza bias, una soglia fissata in
anticipo, la calibrazione delle probabilità e soprattutto il livello di
rischio, che tiene in vita il conto negli anni come il 2026.

---

## 5. Come sarebbe fatto il bot

L'idea è realizzabile, ma come catena di pezzi separati, ognuno verificabile
da solo, e non come una rete che decide tutto:

1. **Dati.** Il giornaliero c'è già (store Yahoo). L'intraday storico è
   scarso: Yahoo dà 60 giorni di barre a 15 minuti e 730 giorni di barre
   orarie, eToro al massimo 1.000 candele per richiesta, le più recenti. Per
   un vero intraday serve raccogliere i dati ogni giorno da noi, oppure una
   fonte storica per indici e valute (da individuare).
2. **Caratteristiche.** Momentum su più finestre, distanza dalle medie,
   pendenza, RSI, Bollinger, ATR, volumi e OBV, ADX, massimi e minimi a un
   anno, contesto di mercato (SPY, VIX). Sono 29 e sono già nello script.
3. **Candidati.** Una regola semplice propone i trade (breakout, pullback).
4. **Filtro (meta-labeling).** Il classificatore stima la probabilità che
   quel trade tocchi prima il take profit. Si entra solo se supera la soglia di
   pareggio dello strumento, più un margine.
5. **Rischio, indipendente dal modello.** Dimensione massima per posizione,
   numero massimo di posizioni, spesa massima al giorno, perdita massima al
   giorno e alla settimana, stop dopo N perdite di fila, interruttore
   generale. Nessuna uscita del modello può superare questi limiti.
6. **Esecuzione eToro.** L'API accetta ordini a mercato o *mit*, che scattano
   quando il prezzo tocca un livello e sono utili per i breakout. Accetta già
   lo **stop loss** (fisso o mobile) e il **take profit**. Stop e target
   restano sul server eToro, quindi proteggono la posizione anche a PC spento.
   Esiste anche un endpoint per spostarli dopo. L'esito si controlla con
   `orders:lookup`. Il limite è di 20 ordini al minuto. Il codice attuale del
   progetto non usa ancora stop e target: va esteso.
7. **Registro.** Ogni decisione, anche i trade scartati, va scritta su file,
   per confrontare il comportamento reale con il backtest.
8. **Isolamento.** Prima il conto demo. Poi eventualmente un *agent
   portfolio* eToro: un portafoglio virtuale dell'algoritmo che copi con una
   cifra fissa, con le posizioni replicate in proporzione, così il bot non tocca
   il resto del conto. Da approfondire.

Regola del progetto: **nessun ordine reale senza la tua conferma esplicita.**
Sul demo il bot può lavorare da solo, se lo autorizzi. Sul conto reale
prepara il lotto di ordini con stop e target già calcolati e tu confermi.

---

## 6. Piano rivisto

Nessuna fase usa modelli linguistici, quindi **niente costo di token**: solo
dati Yahoo e calcolo sul tuo PC.

**Fase 0 — Esplorazione** ✅ Costi verificati, universo allargato, prototipo
del classificatore.

**Fase 1 — Motore a trade singoli** (in `tradingagents/quant/`, con test).
Ingresso il giorno dopo il segnale; stop, target e stop mobile in ATR; costi
per classe di strumento, notte dei CFD compresa; massimo N posizioni con
capitale condiviso. Metriche: % vincenti, attesa, profit factor, drawdown,
"oltre il mercato", divisione per periodi. Collegato poi alla pagina
Backtest. È la base: le prove di oggi contano i segnali, non un portafoglio
vero.

**Fase 2 — Dati più puliti.** Storico dei componenti dell'S&P 500, cioè anche
i titoli usciti e falliti, per togliere il bias dei sopravvissuti (fonte da
trovare). Poi aggiungere DAX, CAC 40 ed Euro Stoxx 50, già in elenco. Da
subito, raccolta giornaliera delle barre intraday dei CFD su indici, per avere
uno storico nostro.

**Fase 3 — Strategia 1 (regola): rimbalzo Bollinger nel trend** su ETF UCITS,
azioni italiane ed europee e CFD indici, come portafoglio con massimo 5-10
posizioni. Piccola griglia di parametri, validazione per periodi.

**Fase 4 — Laboratorio del classificatore**, come filtro sopra la Strategia 1
e sopra il breakout (meta-labeling). Soglia fissata sui dati passati,
probabilità calibrate, valutazione per data e non per riga. Confronto tra
logistica, alberi e rete neurale; la rete solo se batte gli altri in modo
stabile. Serve scikit-learn nel progetto.

**Fase 5 — Rischio ed esecuzione.** Limiti indipendenti dal modello,
interruttori, registro delle decisioni. Il broker eToro va esteso con stop
loss, take profit, stop mobile e ordini *mit*. L'endpoint dei costi serve a
ricalibrare `research/costi_etoro.py`. Tutto prima sul demo.

**Fase 6 — Demo eToro per 1-3 mesi.** Il bot gira ogni giorno sul conto demo;
confronto continuo tra risultati reali e backtest.

**Fase 7 — Intraday sui CFD indici** (e oro, EUR/USD), quando avremo almeno
qualche mese di dati nostri e se le fasi 3-4 hanno dato qualcosa.

**Fase 8 — Conto reale**, con una cifra piccola e la tua conferma su ogni
lotto di ordini.

### Criteri per dire "questa strategia funziona"

1. Attesa **positiva dopo i costi** in entrambi i periodi (fino al 2020 e dal
   2021).
2. **Batte il semplice "essere nel mercato"** e la scelta a caso.
3. Profit factor **≥ 1,3** e **almeno 100 trade**.
4. Funziona sulla **maggioranza** degli strumenti del gruppo, non su pochi.
5. I parametri vicini funzionano quasi uguale.
6. Drawdown massimo sopportabile per te.
7. Per il classificatore: il miglioramento c'è nella **maggior parte degli
   anni**, con la soglia fissata prima, e la probabilità detta dal modello
   corrisponde a quella vera.

### Trappole da tenere a mente

- **Senno di poi e titoli sopravvissuti**: il caso del breakout lo ha appena
  mostrato (+2,2% sui titoli scelti a mano, −0,9% su tutto l'S&P 500). Per un
  modello è ancora più insidioso, perché impara proprio "i ribassi si
  recuperano".
- **I mercati cambiano**: il breakout cripto valeva +4% fino al 2020 e −1%
  dopo; il classificatore ha sbagliato tutto nel 2026. Serve un controllo
  continuo e un interruttore che fermi il bot quando smette di funzionare.
- **Troppe prove**: provando abbastanza varianti se ne trova sempre una che
  "avrebbe funzionato". Poche varianti, decise prima, verificate su anni non
  usati.
- **Probabilità troppo sicure**: la rete neurale dice 85% quando è 57%. Se ne
  usassimo la probabilità per decidere quanto investire, rischieremmo troppo.
- **Costi**: spread più larghi nei momenti di panico, conversione EUR/USD,
  costo notturno dei CFD. Lo slippage qui è zero: nella realtà no.
- **Tasse in Italia**: 26% sulle plusvalenze di azioni ed ETF; sulle cripto
  l'aliquota è salita al 33% dal 2026. eToro è un intermediario estero, quindi
  le plusvalenze si dichiarano da soli. Da verificare con un commercialista.
- **Leva e short**: sui CFD la leva è facoltativa e va tenuta a 1. Lo short
  su eToro è sempre un CFD.

---

## 7. Revisione esterna e valutazioni (21 novembre 2026)

Revisione della ricerca con occhi freschi, con l'obiettivo di definire **3 algoritmi
separati** da implementare uno alla volta con fondi limitati.

### 7.1 Giudizio sulla ricerca

**Punti forti:**

- I costi sono onesti: la scoperta che gli ETF USA passano come CFD per i
  clienti UE (0,34% invece di 0,04%) ha cambiato la classifica degli strumenti.
  Senza questa correzione le prove sarebbero state inutilmente ottimiste.
- L'universo allargato (650 strumenti) ha smontato il senno di poi: il breakout
  da +2,2% su titoli scelti a mano fa −0,9% sull'intero S&P 500. Questo è il
  risultato più importante della ricerca.
- La validazione anno per anno del classificatore è corretta (walk-forward con
  embargo di 35 giorni, nessun dato futuro nei training set).
- I criteri per "funziona" (§6) sono ragionevoli: due periodi, batte il
  mercato, PF ≥ 1,3, funziona sulla maggioranza dei titoli.
- L'unica regola che passa tutti i criteri è stata identificata chiaramente
  (Bollinger nel trend su ETF UCITS).

**Punti deboli e rischi aperti:**

| Problema | Impatto | Cosa fare |
|---|---|---|
| **Bias dei sopravvissuti**: l'S&P 500 è quello di oggi, senza i titoli usciti o falliti | Gonfia tutte le regole "compra il ribasso", anche la Bollinger sulle azioni USA | Fase 2 del piano: servono i componenti storici (Wikipedia li ha, oppure CRSP lite). Sugli ETF UCITS il problema è minore (meno delisting) |
| **Soglia del 10% migliore calcolata nel test** | Il risultato del classificatore è ottimista di un margine sconosciuto | Per la produzione va fissata sui dati passati e poi applicata "cieca" al periodo di test |
| **2026: il classificatore sbaglia tutto** (alberi al 37%, peggio del caso) | Un anno cattivo basta per bruciare i guadagni di cinque | Serve un **interruttore**: se il modello sbaglia N trade di fila o il drawdown supera X, si ferma automaticamente |
| **Nessun test di portafoglio reale** | I trade sono contati uno alla volta; 10 segnali nello stesso giorno → 10 posizioni correlate → 1 crollo le colpisce tutte | Il motore `quant/engine.py` c'è già ma la ricerca non lo usa: le prove future devono simulare un portafoglio con capitale condiviso |
| **Slippage zero** | Nella realtà lo spread si allarga nei momenti peggiori (proprio quando la Bollinger segnala) | Aggiungere un margine di slippage (es. 0,05%) al costo del giro in tutti i backtest |
| **Tasse non modellate** | 26% sulle plusvalenze (33% cripto dal 2026) → il netto scende di un quarto | Va aggiunto nei backtest, almeno come stima |
| **Correlazione tra posizioni non considerata** | 5 ETF europei che danno segnale lo stesso giorno sono quasi la stessa scommessa | Servono un limite di correlazione (> 0,8 → non entrare) oppure un budget di rischio giornaliero |

### 7.2 I 3 algoritmi proposti

Dato che i fondi sono limitati e 3 agenti sono più che sufficienti, la proposta
è di **3 algoritmi indipendenti**, ognuno con il suo universo di strumenti, le
sue regole e il suo profilo di rischio. L'ordine è di priorità di
implementazione.

#### Algoritmo 1 — "Rimbalzo nel trend" (ETF UCITS + azioni europee) 🟢 PRIORITÀ ALTA

- **Strumenti**: 25 ETF UCITS europei (costo ~0,10%) + 40 azioni FTSE MIB (~0,30%)
- **Logica**: regola C della ricerca — chiusura sotto la banda di Bollinger
  bassa, sopra la SMA 200; uscita alla SMA 20 o stop a 2,5 ATR o max 15 giorni
- **Risultati dalla ricerca**: 69% vincenti, +0,68% netto a trade, +0,33% oltre
  il mercato, stabile in entrambi i periodi, 20/25 ETF positivi
- **Dimensionamento**: max 5 posizioni, ~200€ ciascuna su un conto da 1.000€.
  Stop a 2,5 ATR (circa 4-5% per posizione → rischio max ~10€ a trade)
- **Nessun costo notturno** (azioni/ETF reali, non CFD)
- **Perché per primo**: è l'unica regola che ha passato tutti i criteri. I costi
  sono i più bassi, non c'è leva, non servono dati che non abbiamo
- **Griglia parametri da provare**: SMA 150/200/250 per il trend, Bollinger
  1,8/2,0/2,2 σ, stop 2,0/2,5/3,0 ATR. Poche varianti, decise prima
- **Filtro consigliato**: non entrare se il VIX è sopra 30 o se l'ATR dell'ETF
  è > 2× la sua media a 60 giorni. La regola assume un ritorno alla media, che
  funziona solo se il mercato non è in crash

#### Algoritmo 2 — "Intraday veloce" (CFD su indici) 🟡 PRIORITÀ MEDIA

- **Strumenti**: CFD su 3-5 indici (S&P 500, Nasdaq 100, DAX), costo ~0,03%
  per giro — il più basso in assoluto
- **Logica**: da definire. La ricerca dice che il segnale non c'è ancora
  (autocorrelazione ~0, Bollinger orario rendeva quasi zero)
- **Durata posizione**: ore, chiusa in giornata → niente costo notturno (che
  sarebbe il 9% annuo)
- **Rischio**: leva a 1, max 1-2 posizioni
- **Perché al secondo**: i costi sono perfetti ma **non ci sono dati storici**
  (solo 60 giorni di barre a 15 min da Yahoo) e **non c'è un segnale provato**
- **Prerequisiti**: raccolta automatica giornaliera delle barre da Yahoo/eToro,
  poi studio di pattern specifici (vedi sotto)
- **Spunti per il segnale** (tutti da validare con almeno 200-300 trade):
  1. *Opening Range Breakout*: la prima mezzora forma un range; entri alla
     rottura verso il trend giornaliero. Molto studiato, pochi parametri.
  2. *VWAP reversion*: prezzo torna verso il VWAP dopo uno spike. Serve
     calcolare il VWAP dalle barre.
  3. *Gap fill*: l'apertura è sopra/sotto la chiusura precedente; spesso il gap
     si chiude nelle prime ore. Funziona meglio sui CFD su indici perché
     l'overnight è determinato dal pre-market.
  4. *Volume spike + ritracciamento*: un picco di volume intraday seguito da un
     calo del prezzo verso il VWAP → entrata long. Richiede dati volume
     intraday affidabili.

#### Algoritmo 3 — "Trend cripto lento" (BTC, ETH, SOL) 🔴 PRIORITÀ BASSA

- **Strumenti**: BTC-USD, ETH-USD, SOL-USD (costo **2,04%** per giro)
- **Logica**: trend following puro — il variance ratio dice che le cripto
  proseguono (VR > 1). Serve catturare movimenti grandi (>10%) per pagare il 2%
  di costi
- **Risultati dalla ricerca**: il breakout faceva +4% fino al 2020, **−1%
  dopo**. Il classificatore non arriva al 62% necessario. **Nessuna regola
  testata funziona nel recente**
- **Durata posizione**: settimane-mesi, 3-8 trade/anno per strumento, stop
  mobile largo (2-3 ATR), target lontano (5+ ATR)
- **Rischio**: max 1 posizione per cripto. Con la volatilità delle cripto
  (ATR ~5,6%), lo stop a 2 ATR è circa l'11%
- **Perché per ultimo**: i costi sono altissimi, nessuna regola funziona nel
  recente, e il classificatore non aiuta. Servono **movimenti del 10%+** solo
  per pareggiare
- **Alternativa seria**: non fare cripto su eToro. Binance costa 0,1% per giro,
  Kraken 0,16%. A quei costi le regole della ricerca tornerebbero a funzionare.
  Se i fondi sono limitati, meglio concentrare tutto sull'Algoritmo 1

### 7.3 Spunti aggiuntivi non coperti dalla ricerca

**Correlazione tra posizioni.** Se 5 ETF UCITS danno segnale lo stesso giorno
(capita: i mercati europei sono molto correlati), 5 posizioni che perdono
insieme non sono 5 trade indipendenti. Due soluzioni:
- Un limite di correlazione: se l'ETF X è correlato > 0,8 con un ETF già in
  portafoglio, non entrare.
- Un budget di rischio giornaliero: max 1% di perdita al giorno su tutte le
  posizioni combinate.

**Regime switch automatico.** La SMA 200 come filtro è lenta (ci mette mesi a
girare). Si può aggiungere un filtro veloce di panico:
- Se il VIX sale sopra 30 → non aprire posizioni nuove.
- Se il VIX sale sopra 40 → chiudi tutto.
- Se l'ETF perde più del 3% in un giorno → pausa di 3 giorni.
- Se lo spread eToro si allarga oltre 2× il solito → aspetta.

**Dimensionamento per volatilità (position sizing).** La ricerca usa €1.000
fissi. Meglio: posizione = budget_rischio / stop_loss_in_€. Se il budget di
rischio è €10 a trade e lo stop è al 5%, la posizione è €200. Se l'ATR è alto
(azione volatile), entri con meno. Questo è il "dimensionamento per volatilità"
citato nel §1.

**Classificatore come filtro, non come generatore.** La ricerca lo propone già,
ma va ribadito: il classificatore **non genera trade**. La regola C li genera,
il classificatore **filtra quelli con probabilità sotto soglia**. Questo lo
rende utile anche se l'AUC è solo 0,51: basta che tagli i trade peggiori. Va
aggiunto **dopo** che l'Algoritmo 1 gira, nella Fase 4.

**Registro e confronto continuo.** Ogni trade (eseguito o scartato) va
registrato con: data, ticker, segnale, probabilità del classificatore (se
presente), prezzo di entrata/uscita, stop, target, esito, motivo dell'uscita.
Il confronto tra il backtest e il demo è l'early warning: se il demo rende
sistematicamente meno del backtest, c'è un costo nascosto (slippage, spread più
larghi, ritardo nell'esecuzione).

**Tasse e costi nascosti.** Le plusvalenze in Italia sono tassate al 26% (33%
cripto dal 2026). eToro è un intermediario estero, quindi le plusvalenze si
dichiarano da soli. Questo va modellato nei backtest: il rendimento lordo non è
quello che resta in tasca. La conversione EUR/USD al 0,75% pesa su depositi e
prelievi, non sui singoli trade, ma va contata sul risultato finale.

### 7.4 Piano rivisto con i 3 algoritmi

**Fase 1 (settimane 1-4):** motore a trade singoli con portafoglio (max 5
posizioni, capitale condiviso), collegato a `quant/engine.py`. Backtest
dell'Algoritmo 1 con la griglia parametri. Validazione per periodi e per
strumento.

**Fase 2 (settimane 5-12):** demo eToro con Algoritmo 1 → il bot gira ogni
giorno, scrive un registro, confronto continuo con il backtest. In parallelo:
raccolta automatica giornaliera delle barre intraday dei CFD su indici.

**Fase 3 (mese 4+):** ricerca del segnale intraday con i dati raccolti → se si
trova qualcosa, backtest dell'Algoritmo 2. Decisione sull'Algoritmo 1: se il
demo conferma il backtest, si passa al conto reale con una cifra piccola.

**Fase 4 (opzionale):** Algoritmo 3 (cripto) solo se c'è margine e solo se si
trova un broker con costi più bassi, oppure si tiene un approccio puramente di
holdout (compra e tieni BTC sopra la SMA 200, niente swing).

### 7.5 Conclusione

L'energia va tutta sull'**Algoritmo 1 (Bollinger su ETF UCITS)**. È l'unica
regola che ha passato tutti i criteri della ricerca. Non richiede dati che non
abbiamo, non ha costi notturni, non ha leva. L'infrastruttura
(`quant/engine.py`, `quant/strategies.py`) è già pronta.

Gli altri due algoritmi non sono pronti: l'intraday non ha un segnale e non ha
dati storici sufficienti; le cripto su eToro costano troppo. Raccogliere i dati
intraday in background ha senso, investirci tempo ora no. Il classificatore va
aggiunto come filtro sopra l'Algoritmo 1 quando questo gira, non prima.

---

## 8. Rifare le analisi

```
.venv\Scripts\python.exe research\esplorazione_strategie.py <cartella>
.venv\Scripts\python.exe research\fattibilita_classificatore.py <cartella>
```

Il primo script è la prima esplorazione (25 strumenti) e gira in un paio di
minuti. Il secondo copre universo allargato, regole, classificatore e costi
intraday: circa 9 minuti, scarica tutto da Yahoo e non tocca lo store della
dashboard. Il secondo richiede scikit-learn, che non è tra le dipendenze del
progetto (`pip install scikit-learn`). I costi sono in
`research/costi_etoro.py`.
