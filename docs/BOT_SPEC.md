# Bot "Rimbalzo nel trend" su ETF UCITS — specifica (Fase 1)

Stato: **approvata il 27 novembre 2026** con le decisioni della sezione 16.
Universo e costi aggiornati con la verifica di sola lettura sul conto demo
eToro dello stesso giorno (`docs/BOT_READINESS.md`, sezione 6).

Fonti: `docs/RICERCA_STRATEGIE.md` (sezione 3.2, regola C, e sezione 7.2,
algoritmo 1), `docs/BOT_READINESS.md` (Fase 0, 27 novembre 2026),
`tradingagents/broker/orders.py`, documentazione ufficiale eToro salvata in
`~/.tradingagents/dev/etoro_docs/`.

---

## 1. Cosa fa e cosa non fa

**Fa:**

- ogni sera, dopo la chiusura delle borse europee, legge le barre giornaliere
  di 11 ETF UCITS e decide quali comprare e quali vendere;
- scrive le decisioni come **proposte d'ordine** in un file e in un registro;
- la mattina dopo, all'apertura, invia le proposte al **conto demo** eToro,
  sempre attraverso il cancello di conferma esistente
  (anteprima → codice monouso → invio);
- mette su ogni acquisto uno **stop loss** e un **take profit** che restano sul
  server eToro;
- si ferma da solo (interruttore) se il drawdown supera una soglia, se le
  perdite di fila sono troppe, se l'esposizione tocca il tetto o se qualcosa
  non torna.

**Non fa:**

- nessun ordine sul conto reale: in questo codice **la modalità reale non
  esiste**. L'esecutore rifiuta qualunque ambiente diverso da `demo`;
- nessuna chiamata a modelli linguistici e nessuna API a pagamento. Solo
  regole e numeri, dati Yahoo gratuiti e l'API eToro;
- niente leva, niente vendite allo scoperto, niente CFD (se eToro offre un ETF
  solo come CFD, quell'ETF è escluso);
- non tocca posizioni che non ha aperto lui.

---

## 2. Da dove viene la regola e cosa aspettarsi, onestamente

La regola C della ricerca (chiusura sotto la banda di Bollinger bassa, sopra
la media a 200 giorni) sugli ETF UCITS ha dato: 880 trade, 69% vincenti,
**+0,68% netto a trade**, **+0,33% oltre il mercato**, positiva in entrambi i
periodi e su 20 ETF su 25.

Tre cose rendono quei numeri **più ottimisti** di quello che vedremo:

1. **Costi più alti.** La ricerca usava circa lo 0,10% a giro senza
   slippage. Lo scenario base qui è lo **0,35% a giro** (commissione 0,15% più
   0,025% di spread e slippage per lato), finché la commissione vera non è
   misurata su una posizione chiusa (sezione 8). Con questi costi i +0,68%
   diventano circa **+0,43%** e i +0,33% oltre il mercato circa **+0,08%**.
   Allo stress dello **0,40%** diventano circa +0,38% e **+0,03%**, quasi zero.
   **Il criterio "sopra il mercato" è quindi a rischio.** Se la commissione si
   rivelerà assente, vale lo scenario ottimistico (0,10% a giro, solo
   informativo).
2. **Doppioni.** I 25 ETF della ricerca contengono lo stesso indice più volte
   (quattro S&P 500, quattro MSCI World, ecc.). Qui ne tengo uno per indice:
   11 strumenti, quindi meno trade e meno "conferme" indipendenti.
3. **Portafoglio vero.** La ricerca contava i trade uno a uno. Qui ci sono al
   massimo 3 posizioni con capitale condiviso: alcuni segnali verranno
   scartati.

C'è anche un limite che nessun backtest risolve: la regola è stata scelta
**dopo** aver visto anche gli anni 2021-2026. Il periodo di test non è quindi
del tutto "nuovo". L'unico dato davvero nuovo sarà il demo.

Ordine di grandezza (stima a spanne, da verificare): circa 25 trade l'anno ×
300 € × 0,4-0,6% ≈ **30-45 € l'anno su 1.000 €**, prima delle tasse (26%). Il bot sta
in liquidità gran parte del tempo: un semplice "compra e tieni" di un ETF
mondiale renderà quasi certamente di più in valore assoluto negli anni di
rialzo. Il bot ha senso solo se batte il mercato **a parità di tempo
investito** (criterio 1).

---

## 3. Architettura

Ogni modulo fa una cosa sola e si può provare da solo. Lo stesso codice di
segnale e rischio serve al backtest e al bot vero.

```
           ┌───────────── sera, dopo le 19:00 ─────────────┐
 Yahoo ──► │ 1 DATI  ──►  2 SEGNALE  ──►  3 RISCHIO e TAGLIA │ ──► proposte-AAAA-MM-GG.json
 (barre    │ market_data   bb_rule        bot_risk           │     + registro
 giorn.)   └──────────────────────────────────────────────────┘
                                                                   │
           ┌──────────── mattina, 09:15-10:30 ──────────────┐     ▼
 eToro ◄── │ 6 ADATTATORE ◄── 5 CANCELLO DI ◄── 4 PROPOSTA   │ ◄── rilettura e
 (DEMO)    │   broker demo      CONFERMA         rivalidata   │     ricontrollo limiti
           │ (OrderDesk)      (anteprima,                     │
           │                   codice, CONFERMO)              │
           └──────────────────────────────────────────────────┘
                        │
                        ▼
               7 REGISTRO e STATO  (ogni decisione, anche i segnali scartati)
```

| # | Modulo | File (nuovi salvo dove indicato) | Fase |
|---|---|---|---|
| — | Simulatore per trade, walk-forward | `tradingagents/quant/trade_sim.py`, `tradingagents/quant/walkforward.py` | 2 |
| 1 | Dati (backtest) | dentro `scripts/bot_backtest.py`, istantanea dati in `~/.tradingagents/bot/data/` | 3 |
| 2 | Segnale | `tradingagents/quant/bb_rule.py` | 3 |
| 3 | Rischio, taglia, interruttore | `tradingagents/quant/bot_risk.py` | 3 |
| 1 | Dati (bot vero) | `tradingagents/bot/market_data.py` | 4 |
| 4 | Proposta, configurazione | `tradingagents/bot/proposals.py`, `tradingagents/bot/config.py` | 4 |
| 5-6 | Cancello e adattatore demo | `tradingagents/bot/executor.py` sopra `broker/orders.py` | 4 |
| — | Stop loss e take profit nel broker | **modifica** di `tradingagents/broker/orders.py` e `tradingagents/broker/etoro.py` | 4 |
| 7 | Registro e stato | `tradingagents/bot/journal.py`, `tradingagents/bot/state.py` | 4 |
| — | Comandi | `tradingagents/bot/runner.py`, `tradingagents/bot/__main__.py` | 4 |
| — | Cartella del bot | **modifica** di `tradingagents/paths.py` (`bot_dir()`) | 4 |

Il motore esistente `quant/engine.py` lavora per pesi di portafoglio sulla
chiusura e non sa gestire stop e target dentro la giornata: non lo modifico,
il simulatore per trade è un modulo nuovo.

**Separazione voluta:** `trade_sim`, `bb_rule` e `bot_risk` non importano
nulla da `broker/`. Solo `bot/executor.py` parla con `OrderDesk`. Un test lo
verifica leggendo il codice (sezione 14).

---

## 4. Universo

Un ETF per indice. Ogni listing è stato verificato sul conto demo il 27
novembre 2026: esiste su eToro come **strumento reale** (non CFD), si compra
a frazioni con minimo 10 $, **non ha commissione fissa** e il prezzo eToro
coincide con l'ultimo prezzo Yahoo dello stesso listing (rapporto tra 0,998 e
1,000).

| Indice | eToro (id) | Serie Yahoo | Valuta | Storia dal | Costo per lato misurato |
|---|---|---|---|---|---|
| MSCI World | IWDA.NV (15518) | IWDA.AS | EUR | 2012 | 0,017% |
| S&P 500 | CSPX.L (3434) | CSPX.L | USD | 2012 | 0,011% |
| Nasdaq 100 | CNDX.L (8015) | CNDX.L | USD | 2012 | 0,026% |
| Emergenti IMI | EIMI.L (15435) | EIMI.L | USD | 2014 | 0,043% |
| DAX | DAXEX.DE (3401) | EXS1.DE | EUR | 2012 | 0,026% |
| Stoxx Europe 600 | SXXPIEX.DE (3399) | EXSA.DE | EUR | 2012 | 0,031% |
| World Small Cap | IUSN.DE (10564) | IUSN.DE | EUR | 2018 | 0,034% |
| All-World High Dividend | VGWD.DE (10560) | VGWD.DE | EUR | 2017 | 0,026% |
| Oro fisico | IGLN.L (15440) | IGLN.L | USD | 2012 | 0,017% |
| Obbligazioni globali EUR hedged | EUNA.DE (10586) | EUNA.DE | EUR | 2017 | 0,040% |
| Titoli di Stato area euro (Yield Plus) | XY4P.DE (10614) | XY4P.DE | EUR | 2012 | 0,023% |

Scartati: SXR8.DE, IS3N.DE, PPFB.DE, VUSA.NV, WGLD.L (commissione fissa di
1 $ per lato, circa 0,3% su 350 $); EXIE.DE (prezzo diverso: è un altro
strumento); 8PSG.DE (serie Yahoo con picchi falsi del 40% nel 2013-2014);
MEUD.PA (storia dal 2024); CSNDX.MI (salto anomalo nel 2012); i listing di
Borsa Italiana (non offerti da eToro); XGLE.DE (non offerto, sostituito da
XY4P.DE, sempre titoli di Stato dell'area euro); doppioni di indice
(VWCE, SWDA, EUNL e simili).

Regole:

- uno strumento entra nel backtest quando ha almeno 200 barre (serve la media
  a 200). Nessuna esclusione decisa guardando i risultati;
- segnale, stop e target si calcolano sul prezzo nella valuta del listing,
  come li vede eToro. Il risultato in euro dei quattro listing in dollari
  passa per il cambio EUR/USD giornaliero di Yahoo (`EURUSD=X`);
- prima di ogni invio l'esecutore ricontrolla nell'anteprima che il listing
  sia ancora reale e senza commissione (sezione 9.2).

Dati: barre giornaliere Yahoo **corrette per i dividendi** (`auto_adjust`),
sia nel backtest sia nel bot. Stop e target sono in percentuale, quindi la
correzione non cambia i livelli inviati a eToro.

---

## 5. Il segnale

Calcolato alla chiusura del giorno t, solo con dati fino a t.

- `mid` = media semplice a 20 giorni della chiusura; `σ` = deviazione standard
  a 20 giorni; `lower = mid − k·σ`.
- `trend` = media semplice a 200 giorni.
- `ATR` = escursione media a 14 giorni (Wilder).

**Candidato d'acquisto** su uno strumento se tutte vere:

1. chiusura < `lower` (rimbalzo atteso);
2. chiusura > `trend` (siamo nel trend rialzista);
3. **filtro costi**: la distanza dalla chiusura a `mid` è almeno il doppio del
   costo di un giro dello scenario base, cioè **0,70%**. La soglia è fissa
   anche negli scenari di stress e ottimistico, così gli scenari cambiano solo
   i costi e non le decisioni. Serve a scartare i segnali sugli ETF obbligazionari, dove il
   rimbalzo atteso non paga le spese;
4. dati sani: barra presente, variazione del giorno entro ±15%, non un giorno
   "fermo" (volume zero e prezzo invariato);
5. lo strumento non ha già una posizione aperta né un'uscita in attesa.

**Ordine tra candidati** (se sono più dei posti liberi): prima quello più
sotto la banda, misurato in σ: `(lower − chiusura) / σ`. A parità, ordine
alfabetico. È una scelta fissata ora, non ottimizzata.

**Parametri fissi:** media trend 200, bande a 20 giorni, media di uscita 20,
ATR 14, tenuta massima 15 giorni.

**Griglia (9 combinazioni, fissata ora):**

| Parametro | Valori |
|---|---|
| ampiezza delle bande `k` | 1,8 / 2,0 / 2,2 |
| stop in ATR | 2,0 / 2,5 / 3,0 |

La media a 200 non è nella griglia perché l'hai indicata tu come filtro. La
ricerca proponeva anche 150 e 250: tenerla fissa riduce le prove (27 → 9) e
il rischio di trovare una combinazione fortunata.

---

## 6. Uscite e ordine degli eventi

| Uscita | Dove vive | Livello |
|---|---|---|
| **Stop loss** | sul server eToro, fisso | prezzo di ingresso × (1 − `sl%`), con `sl% = stop_ATR × ATR / chiusura`, limitato tra 1,5% e 4%. Con 2,5 ATR sugli ETF azionari vale tipicamente circa **2,6%** |
| **Take profit** | sul server eToro, fisso | prezzo di ingresso × (1 + `tp%`), con `tp%` = distanza dalla chiusura alla banda centrale `mid` il giorno del segnale, limitata tra 1% e 5% |
| **Ritorno alla media** | decisa dal bot la sera | chiusura > media a 20 giorni → vendita all'apertura successiva |
| **Tempo** | decisa dal bot la sera | 15 barre in posizione → vendita all'apertura successiva |

La regola della ricerca usciva "alla media a 20". La media scende mentre il
prezzo cala, quindi l'uscita alla media resta il modo principale di
incassare; il take profit sul server è un tetto per i rialzi rapidi e una
protezione se il bot non gira.

**Un giorno t, nel backtest e nel bot, nello stesso ordine:**

1. **Apertura t.** Prima le vendite decise la sera prima (media, tempo). Poi
   gli acquisti decisi la sera prima, con due controlli:
   - *salto in apertura*: se il prezzo di apertura è già sotto il livello dove
     andrebbe lo stop, o già sopra il take profit, l'acquisto salta;
   - *tetto*: si ricontrolla lo spazio sotto i 1.000 €; se non basta si riduce
     l'ordine, e sotto i 100 € si rinuncia.
2. **Durante t** (sul server eToro, nel backtest con massimo e minimo della
   barra): se il minimo tocca lo stop si esce allo stop; se il massimo tocca il
   target si esce al target. Se l'apertura è già oltre lo stop si esce
   all'apertura (perdita peggiore dello stop). **Se nella stessa barra sono
   toccati sia stop sia target, conta lo stop** (prudente, come nella ricerca).
3. **Chiusura t.** Si aggiornano i giorni in posizione (il giorno di ingresso
   conta come primo), si segnano le uscite per la mattina dopo, si calcolano
   i nuovi candidati e il rischio sceglie gli acquisti della mattina dopo.

Differenze dalla regola della ricerca, tutte volute per avere un backtest
uguale a ciò che il bot può davvero eseguire: uscita per tempo all'apertura
del giorno 16 invece che alla chiusura del 15; take profit sul server; filtro
costi; controllo del salto in apertura; limite di 3 posizioni e filtro di
correlazione.

---

## 7. Rischio e taglia

### 7.1 Limiti rigidi nel codice

In `quant/bot_risk.py` come costanti:

```python
HARD_BUDGET_EUR = 1000.0       # esposizione massima complessiva
HARD_MAX_POSITIONS = 3
HARD_MAX_POSITION_EUR = 300.0
HARD_MAX_NEW_PER_DAY = 3
MIN_ORDER_EUR = 100.0
```

La configurazione può solo **abbassarli**: un valore più alto fa fallire la
creazione della configurazione con un errore. Nessuna variabile d'ambiente,
nessun file e nessun parametro da riga di comando li può alzare. Un test lo
verifica.

### 7.2 Esposizione e tetto

- **Esposizione** = somma, sulle posizioni aperte dal bot, del maggiore tra
  costo d'acquisto e valore attuale, più gli ordini d'acquisto in attesa, più
  l'ordine nuovo.
- **Regola:** nessun ordine che porti l'esposizione oltre 1.000 €. Il
  controllo è ripetuto in tre punti indipendenti: quando il rischio crea la
  proposta (sera), quando l'esecutore la rilegge con le posizioni vere di
  eToro (mattina), e nel broker (`ETORO_MAX_ORDER_USD`, che ti consiglio di
  mettere a 400 per il demo).
- Il simulatore applica il tetto **anche da solo**, indipendentemente dal
  modulo di rischio: se una proposta lo supera, la blocca e lo annota.

### 7.3 Taglia

`taglia = min(30% × min(1.000 €, capitale attuale), 300 €, spazio sotto il tetto)`.
Frazione fissa, non Kelly. Dopo una perdita le posizioni si rimpiccioliscono;
dopo un guadagno non crescono oltre i 300 €. Tre posizioni piene fanno 900 €:
restano 100 € di margine per le oscillazioni di prezzo.

### 7.4 Cambio euro/dollaro

Il conto eToro è in dollari, il budget in euro. Si usa il cambio EUR/USD di
Yahoo con un **margine prudenziale del 2%**: le esposizioni in dollari si
convertono in euro come se l'euro valesse il 2% in meno (esposizione
sovrastimata) e gli ordini in euro si convertono in dollari con lo stesso
cambio ridotto (ordine sottostimato). Se il cambio ha più di 3 giorni, nessun
nuovo acquisto.

### 7.5 Correlazione

Non si apre una posizione se la correlazione a 60 giorni dei rendimenti
giornalieri con una posizione già aperta (o già scelta lo stesso giorno) è
sopra 0,8. In pratica S&P 500, Nasdaq e MSCI World difficilmente staranno in
portafoglio insieme, come DAX e Stoxx 600.

### 7.6 Interruttore automatico

| Scatta quando | Cosa fa |
|---|---|
| drawdown dal massimo del capitale del bot ≥ **7%** (70 €) | blocca i nuovi acquisti |
| **5 trade chiusi in perdita di fila** | blocca i nuovi acquisti |
| esposizione ≥ **1.000 €** (con 3 × 300 € può succedere solo con un rialzo dell'11% o per un'anomalia) | blocca i nuovi acquisti |
| esito di un ordine incerto (risposta persa), posizione sconosciuta, registro e eToro in disaccordo, dati scaduti | blocca tutto e chiede verifica |

Il blocco **resta attivo** finché non lo sblocchi tu
(`python -m tradingagents.bot riattiva`, scrivendo `RIATTIVA`). Le posizioni
aperte restano protette dai loro stop e target sul server. Le vendite per
media o tempo continuano (riducono il rischio), salvo il blocco per anomalia.

Nel backtest i criteri di accettazione si misurano **con l'interruttore
spento**, per giudicare la regola in sé. Riporto a parte quante volte sarebbe
scattato e cosa sarebbe successo con l'interruttore acceso (con sblocco
ipotetico dopo 20 giorni di borsa).

---

## 8. Costi, orari e latenza

**Costi nel modello, due scenari:**

| Scenario | Costo per lato | Spread e slippage per lato (sul prezzo) | Giro completo | Uso |
|---|---|---|---|---|
| **Base** | 0,15% | 0,025% | **0,35%** | giudizio e scelta dei parametri |
| **Stress** | 0,15% | 0,05% | **0,40%** | stessi parametri e stesse decisioni, costi più alti (criterio 9) |
| Ottimistico | 0 | 0,05% | 0,10% | solo informativo: se la commissione risulterà assente |

Aggiornato il 27/11 pomeriggio (prima era 0,20% base): vedi sotto.

Lo slippage peggiora il prezzo (acquisto più caro, vendita più economica); il
costo si paga sul controvalore. Nessun costo notturno (ETF reali, non CFD).
Tasse non incluse nei criteri; il report mostra anche una stima al 26%.

**Costi veri misurati** con l'endpoint eToro dei costi ipotetici (demo, 27
novembre 2026):

- spread di mercato tra **0,01% e 0,05% per lato**; ricarico di eToro e di
  cambio pari a zero; nessun costo notturno;
- **commissione:** il what-if stima una `transactionFee` dello **0,15% per
  lato** quando l'ordine non indica il tipo di regolamento (è il caso del
  broker per gli strumenti offerti solo come reali), e **nessuna** commissione
  se indica `settlementType: "real"`. Misurato su CSPX.L, IWDA.NV, DAXEX.DE,
  IUSN.DE a 100, 300 e 350 $, anche con stop e target;
- **ordine demo vero** (sessione parallela, confermato dall'utente): CSPX.L
  100 $, posizione reale, all'apertura commissioni 0,0 e `isDiscounted` true.
  Non sappiamo ancora se la commissione arriva alla chiusura: la posizione è
  aperta di proposito e alla chiusura si legge la storia delle operazioni.

Finché quella misura non c'è, lo scenario base assume la commissione dello
0,15%. Il report del backtest riporta la tabella completa.

**Orari (ora italiana):**

- **sera, dopo le 19:00**: decisione sulle barre di chiusura. Le borse di
  Milano, Xetra e Amsterdam chiudono alle 17:30-17:35; Yahoo pubblica con
  ritardo. Il bot rifiuta di decidere se è prima delle 19:00 o se l'ultima
  barra non è di oggi (la Fase 0 ha visto che di giorno Yahoo dà una barra
  parziale con la data di oggi);
- **mattina successiva, 09:15-10:30**: esecuzione. Non nei primi 15 minuti,
  quando lo spread è più largo. Una proposta vale solo per la prima sessione
  utile dello strumento ed entro 4 giorni di calendario; poi scade e viene
  registrata come scaduta. Gli ordini non partono a mercato chiuso, così lo
  stop non viene calcolato su un prezzo vecchio.

**Perché la latenza non conta:**

1. La decisione si basa su barre giornaliere chiuse: lo stesso segnale vale
   per tutta la sera e la mattina dopo. Un ritardo di secondi o minuti non
   cambia la decisione.
2. Il guadagno atteso è dell'ordine di qualche decimo di punto su 5-8 giorni di
   tenuta. Eseguire alle 09:20 o alle 10:20 invece che all'apertura sposta il
   prezzo in media di zero, con una dispersione intorno allo 0,2-0,3%: aggiunge
   rumore, non un costo sistematico. Il margine di slippage dello 0,05% e il
   confronto demo-backtest servono a misurarlo.
3. Al massimo 6 ordini al giorno (3 acquisti, 3 vendite) contro un limite eToro
   di 20 al minuto.
4. Stop e target vivono sul server eToro: proteggono la posizione anche a PC
   spento, senza dipendere dalla velocità del bot.
5. L'unico vincolo di tempo nel percorso è il codice di conferma, che vale 120
   secondi: anteprima e invio vanno fatti di seguito.

---

## 9. Proposta, cancello di conferma, adattatore demo

### 9.1 Percorso unico

```
segnale → rischio → proposta (file + registro)
        → esecutore: rilegge, rivalida tutto, ricontrolla tetto e posizioni vere
        → OrderDesk.preview(...)          ← guardie del broker, codice monouso 120 s
        → conferma (tu scrivi CONFERMO, vedi 9.3)
        → OrderDesk.submit(codice, ticket)  ← ricontrollo di tutte le guardie
        → eToro DEMO
```

Non esiste un'altra strada: nessun modulo del bot chiama direttamente il
client eToro, nessuno costruisce un client, nessuno usa librerie di rete. Le
vendite seguono lo stesso schema con `preview_close` / `submit_close` (parola
`CHIUDI`) e solo su posizioni aperte dal bot (identificate dal registro).

### 9.2 Cosa ricontrolla l'esecutore prima dell'anteprima

- ambiente del desk = `demo`, altrimenti errore e niente altro (controllato
  alla creazione e a ogni chiamata);
- la proposta è di oggi, non scaduta, su uno strumento dell'universo, per un
  importo tra 100 e 300 € e con stop e target nei limiti;
- l'esposizione vera, letta da eToro, più l'ordine resta sotto i 1.000 €;
- l'interruttore non è attivo;
- dopo l'anteprima: lo strumento è **reale** (non CFD) e il costo d'ingresso
  stimato da eToro (commissione più spread) non supera il costo per lato
  dello **scenario più caro su cui il backtest è stato giudicato**, cioè lo
  stress: **0,20% per lato**. Sopra quella cifra la strategia non è mai stata
  provata, quindi l'ordine viene scartato e registrato. Niente più soglia fissa
  dello 0,10%.

### 9.3 Chi conferma in demo (deciso)

**Di default conferma manuale.** Il bot mostra tutte le anteprime
(strumento, importo, stop, target, perdita massima allo stop in euro) e tu
scrivi `CONFERMO` nel terminale entro 120 secondi. Poi il bot invia gli ordini
uno alla volta e si ferma al primo errore.

**Opzione automatica, spenta di default:** `BOT_DEMO_AUTOCONFERMA=1` nel
`.env` fa confermare il bot da solo, **solo se l'ambiente è demo**; con
qualunque altro ambiente l'opzione è ignorata e il bot si rifiuta di partire.
Il passaggio da anteprima, codice e invio resta identico e il registro annota
"confermato in automatico (demo)". Nessuna modalità reale nel codice.

### 9.4 Stop loss e take profit nel broker (modifica alla Fase 4)

Oggi il broker invia solo acquisti a mercato senza stop e target, e il
controllo `check_open_order` rifiuta qualunque campo in più. La Fase 4
aggiunge, con la skill `llm-trading-agent-security`:

- `OrderTicket` con due campi facoltativi: stop e target **in percentuale**;
- nell'anteprima il broker li converte in livelli (`stopLossRate`,
  `takeProfitRate`, tipo `fixed`) dal prezzo attuale di eToro, li mette nel
  corpo dell'ordine e quindi nell'impronta del codice di conferma;
- all'invio il broker non ricalcola i livelli: usa quelli dell'anteprima e
  rifiuta se nel frattempo il prezzo è già sotto lo stop o sopra il target;
- limiti: stop tra 0,5% e 10% sotto il prezzo, target tra 0,5% e 20% sopra;
  solo acquisto, leva 1, solo stop fisso (niente stop mobile);
- **senza stop e target il comportamento resta identico a oggi**: la
  dashboard non cambia. Tutti i test esistenti devono restare verdi.

Mettere stop e target **dentro** l'ordine, e non dopo con l'endpoint di
modifica, evita qualche secondo di posizione scoperta e una seconda scrittura
fuori dal cancello.

### 9.5 Chiavi e registri

- chiavi solo dal `.env`, lette dal broker esistente; il bot non le vede mai;
- il registro del broker già cancella i valori delle chiavi; il registro del
  bot riceve solo risultati del broker. Un test con chiavi finte verifica che
  non compaiano in nessun file scritto;
- nessun testo esterno (nomi di strumenti, notizie) guida decisioni: la regola
  usa solo numeri.

### 9.6 Riconciliazione

A ogni avvio il bot confronta il registro con le posizioni eToro:

- posizione del registro non più su eToro → chiusa da stop o target sul
  server: registrata come uscita (prezzo stimato dal livello se eToro non lo
  fornisce, segnato come "stimato");
- posizione su eToro su uno strumento dell'universo ma non nel registro → non
  è del bot: ignorata, con un avviso;
- ordine con esito incerto → interruttore per anomalia, nessun reinvio.

**Esito dell'ordine dopo l'invio (difetto trovato il 27/11).** Sul demo la
ricerca `GET /api/v2/trading/info/demo/orders:lookup` ha risposto 404 per 12
tentativi su un ordine eseguito davvero, quindi il broker lo ha dato per
"incerto". Correzione (Fase 4, nel broker): se la ricerca risponde 404, il
broker cerca nel P&L del conto la posizione con lo stesso `orderID`
dell'ordine inviato; se la trova, l'esito è "eseguito" con quella posizione.
Se non la trova entro il tempo massimo, l'esito resta incerto: nessun
reinvio, interruttore per anomalia. Il registro del bot salva sempre
`orderID` e `positionID`, e il bot gestisce solo le posizioni del proprio
registro (il conto demo ne contiene altre 63 non sue).

### 9.7 Protezioni aggiunte dopo la revisione di sicurezza (27 novembre)

Una revisione indipendente (Opus, sola lettura) ha trovato tre difetti gravi
e cinque medi, nessuno critico; tutti corretti e coperti da test:

- **ordine "in volo"**: prima di ogni invio lo stato registra l'ordine
  (proposta, strumento, importo) e segna la proposta come inviata. Se il giro
  si interrompe (Ctrl-C, errore, processo chiuso), al giro successivo quel
  ordine resta contato nel tetto e nei posti e l'interruttore scatta per
  anomalia: non viene mai rimandato da solo;
- **ordini in attesa o eseguiti in parte**: restano nello stato come
  "in sospeso", contano nel tetto e nei posti, e si chiariscono al giro
  successivo leggendo l'ordine su eToro;
- **un solo comando alla volta**: `decidi`, `esegui` e `riattiva` prendono un
  file di blocco (`bot.lock` nella cartella del bot); se esiste, il comando non
  parte e spiega come toglierlo a mano dopo aver controllato;
- **riconciliazione prudente**: una posizione che sparisce dal P&L viene data
  per chiusa da eToro solo se manca una sola posizione, la lista è leggibile e
  le barre mostrano che stop o target sono stati toccati; altrimenti resta nel
  conto e l'interruttore scatta;
- **cambio EUR/USD**: accettato solo tra 0,85 e 1,45 e entro il 3% dall'ultimo
  usato (regola sospesa se l'ultimo ha più di 7 giorni); massimo assoluto di
  **435 $ per ordine**; `esegui` non parte se `ETORO_MAX_ORDER_USD` è sopra
  435 (va messo **`ETORO_MAX_ORDER_USD=400`** nel `.env`);
- **costi sconosciuti**: un'anteprima senza voci di costo, o con una voce
  d'ingresso in un'altra valuta e diversa da zero, fa scartare l'ordine;
- **ricostruzione dal P&L**: esclude le posizioni già aperte su quello
  strumento prima dell'invio e quelle aperte più di 120 secondi prima;
- **conferma**: `CONFERMO` va scritto in un terminale interattivo (niente
  conferma da un comando in pipe); l'autoconferma rilegge la variabile
  d'ambiente a ogni invio;
- **`riattiva`** mostra gli ordini in volo e in sospeso e chiede una seconda
  parola, **`SCARTO`**, per toglierli dallo stato: va usata solo dopo aver
  verificato su eToro che non esistono (altrimenti resterebbero fuori dal
  tetto);
- limite di 3 acquisti per **giorno di calendario**, non per giro; una sola
  proposta per strumento nello stesso giro; stato validato al caricamento.

Secondo giro della revisione (stesso giorno), nessun problema critico o grave
residuo; corretti anche i medi rimasti:

- **cambio incrociato con eToro**: prima di ogni acquisto il bot legge il
  cambio EUR/USD di eToro (strumento 1, sola lettura); se differisce da quello
  di Yahoo di più dell'1%, o non è leggibile, niente acquisti quella mattina
  (le vendite continuano). Gli ordini si dimensionano con il **più basso** dei
  due cambi. Questo vale anche al primo giro, quando non c'è un cambio salvato;
- **un ordine in volo si attribuisce una posizione solo se** è sullo stesso
  strumento, non esisteva prima dell'anteprima, è stata aperta tra 2 minuti
  prima e 10 minuti dopo l'invio e l'importo investito è entro ±5% di quello
  inviato; altrimenti resta irrisolto e l'interruttore resta attivo (così un
  tuo acquisto a mano non viene mai preso per del bot);
- un ordine **eseguito in parte** si chiarisce come eseguito, al costo
  effettivamente investito;
- `riattiva` mostra le posizioni vere su eToro e chiede **`SCARTO` per un
  ordine alla volta**; per una posizione del bot sparita da eToro che non si
  può dimostrare chiusa, chiede **`CHIUSA`** per registrarla come chiusa a mano
  (prezzo stimato all'ultima chiusura, segnato come stima). Senza una lettura
  affidabile di eToro non offre né l'una né l'altra.

---

## 10. Registro delle decisioni e stato

**Registro** (`~/.tradingagents/bot/registro-AAAA-MM.jsonl`, solo aggiunte):
una riga per evento, con `run_id`, ora, fase (sera / mattina /
riconciliazione) ed evento:

| Evento | Campi principali |
|---|---|
| `candidato` | ticker, data, chiusura, lower, mid, σ, ATR, profondità, sl%, tp% |
| `scartato` | ticker, motivo (posti finiti, tetto, correlazione, filtro costi, dati, salto in apertura, interruttore) |
| `proposta` | id, tipo (acquisto/vendita), ticker, importo in € e $, cambio usato, esposizione prima e dopo |
| `anteprima` | id, prezzo eToro, livelli stop/target, costi stimati da eToro, avvisi |
| `conferma` | id, chi ha confermato (tu / automatico demo) |
| `invio` / `esito` | id, request id, order id, position id, prezzo eseguito, stato |
| `uscita` | id, motivo (stop, target, media, tempo, server), prezzo, risultato netto in € |
| `interruttore` / `riattivazione` | motivo, drawdown, perdite di fila, esposizione |

Ogni riga riporta anche il **prezzo che il backtest avrebbe usato** (apertura
Yahoo) accanto a quello vero: serve a misurare lo slippage reale e a capire
presto se il demo rende meno del backtest.

**Stato** (`~/.tradingagents/bot/stato.json`, scrittura atomica): posizioni
aperte del bot, massimo del capitale, perdite di fila, interruttore.

**Proposte** (`~/.tradingagents/bot/proposte-AAAA-MM-GG.json`): scritte la
sera, lette la mattina. Se il file viene modificato a mano, l'esecutore
rivalida comunque tutto (9.2).

---

## 11. Backtest: metodo

### 11.1 Simulatore (Fase 2)

Un trade per riga, giorno per giorno sul calendario unito degli strumenti
(ogni strumento si muove solo nei suoi giorni di borsa), nell'ordine della
sezione 6. Unità frazionarie. Capitale iniziale 1.000 €, liquidità senza
interessi. Esposizione e capitale calcolati a ogni chiusura, in euro: i
listing in dollari si convertono con il cambio EUR/USD di chiusura del giorno
(segnali, stop e target restano sul prezzo in dollari).

### 11.2 Periodi e selezione cieca

- **Addestramento:** 1 gennaio 2013 – 31 dicembre 2020.
- **Test:** 1 gennaio 2021 – ultima barra completa.

Ogni periodo parte da zero con 1.000 € (gli indicatori usano lo storico
precedente, che è passato e quindi lecito).

Procedura, decisa ora:

1. le 9 combinazioni girano **solo sull'addestramento**;
2. per ogni combinazione si calcola il risultato netto in euro e si fa la
   **media con le combinazioni vicine** nella griglia (così vince una zona
   stabile, non un punto fortunato). Vince la media più alta; a parità, la più
   vicina al centro (k 2,0, stop 2,5). Sono ammesse solo combinazioni con
   almeno 100 trade;
3. la scelta viene **scritta su file** (`selezione.json`, con l'impronta dei
   dati) **prima** di far girare il test;
4. il test gira una volta sola con quella combinazione.

### 11.3 Walk-forward anno per anno

Per ogni anno da 2017 a 2026: scelta con la stessa procedura su tutti gli
anni precedenti (dal 2013), applicazione cieca sull'anno. Ne esce una serie
di 10 anni tutti "fuori campione" (il 2026 è parziale).

### 11.4 Confronti

- **Mercato:** portafoglio a pesi uguali degli stessi ETF, ribilanciato ogni
  mese, senza costi (favorevole al mercato).
- **Mercato a pari esposizione:** il rendimento del mercato moltiplicato per
  la quota media del budget che il bot ha tenuto investita in quel periodo.
- **Caso:** 200 bot che comprano a caso nei giorni con chiusura sotto la media
  a 20 e sopra la media a 200, con la stessa frequenza dei segnali veri per
  strumento, le stesse uscite, la stessa taglia e gli stessi costi. Misura se
  la banda di Bollinger aggiunge qualcosa al semplice "compra un ribasso nel
  trend".

### 11.5 Sensibilità (solo informazione, non decide nulla)

Costi allo 0,20% a giro; filtro "niente acquisti con VIX sopra 30"
(suggerito dalla revisione esterna, ma i dati della ricerca sono
contraddittori); interruttore acceso.

---

## 12. Criteri di accettazione

I criteri 1-8 si misurano nello **scenario base (0,35% a giro)**, con
interruttore spento e parametri scelti sull'addestramento. Il criterio 9 usa
lo scenario di stress. Ogni criterio viene riportato con il valore misurato,
non solo con sì/no, e il report mostra anche i criteri 1-8 sotto stress.

**Richiesti da te:**

| # | Criterio | Soglia |
|---|---|---|
| 1a | Sopra il mercato, per trade | rendimento netto medio a trade meno "stare nello stesso ETF per lo stesso numero di giorni" (rendimento medio giornaliero del periodo × giorni) **> 0** sia in addestramento sia in test |
| 1b | Sopra il mercato, portafoglio | rendimento annuo composto netto del bot **>** quello del mercato a pari esposizione, sia in addestramento sia in test |
| 2 | Stabilità anno per anno (walk-forward 2017-2026) | anni positivi **≥ 6 su 10**; anno peggiore **≥ −6%** del budget (−60 €); somma degli anni **senza l'anno migliore > 0** |
| 3 | Drawdown massimo | **≤ 10%** del budget (100 €) in ciascun periodo |
| 4 | Numero minimo di trade | **≥ 100** in addestramento e **≥ 100** in test; sotto, il giudizio è "prove insufficienti" (FAIL) |

**Aggiunti da me** (dai criteri della ricerca, sezione 6):

| # | Criterio | Soglia |
|---|---|---|
| 5 | Profit factor in test | **≥ 1,3** |
| 6 | Batte il caso | risultato del test **≥ 75° percentile** dei 200 bot casuali |
| 7 | Ampiezza | **≥ 60%** degli strumenti con almeno 5 trade in test hanno risultato netto positivo |
| 8 | Robustezza dei parametri | **≥ 6 delle 9** combinazioni positive in addestramento |

**Aggiunto da te:**

| # | Criterio | Soglia |
|---|---|---|
| 9 | Tenuta allo stress | risultato netto in euro **> 0** con i costi di stress (0,40% a giro), sia in addestramento sia in test |

Esiti possibili:

- **PASS**: criteri 1-9 superati. Il demo è una validazione vera; dopo 1-3
  mesi si confrontano i risultati con il backtest. Il passaggio al reale resta
  una decisione tua, separata.
- **NON PRONTO PER IL REALE**: criteri 1-8 superati ma criterio 9 no. La
  strategia regge solo se i costi veri restano bassi.
- **FAIL**: almeno uno dei criteri 1-8 non superato.

In ogni caso il demo si fa come **prova tecnica** del percorso ordini (tua
decisione). Se l'esito non è PASS, il report lo dichiara in apertura: il demo
non è una prova che la strategia guadagni.

---

## 13. Interfacce

Firme indicative; i nomi possono cambiare in implementazione, il
comportamento no.

```python
# quant/trade_sim.py  (Fase 2)
@dataclass(frozen=True)
class CostModel:
    fee_per_side: float = 0.0005        # scenario base: 0,05% del controvalore
    slippage_per_side: float = 0.0005   # 0,05% sul prezzo

BASE_COSTS = CostModel(fee_per_side=0.0015, slippage_per_side=0.00025)   # 0,35% a giro
STRESS_COSTS = CostModel(fee_per_side=0.0015, slippage_per_side=0.0005)  # 0,40% a giro
OPTIMISTIC_COSTS = CostModel(fee_per_side=0.0, slippage_per_side=0.0005) # 0,10%, informativo
# trade_sim definisce oggi BASE_COSTS = 0,20%: lo script del backtest passa i costi
# espliciti; l'allineamento della costante è a carico della Fase 3b.

@dataclass(frozen=True)
class EntryOrder:                       # decisa alla chiusura t, eseguita all'apertura t+1
    ticker: str
    signal_date: pd.Timestamp
    signal_close: float
    size_eur: float
    sl_pct: float
    tp_pct: float
    rank: float

class Rule(Protocol):                   # Fase 3: BollingerRule
    def prepare(self, ohlcv: pd.DataFrame) -> pd.DataFrame: ...
    def candidates(self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp) -> list[Candidate]: ...
    def exit_reason(self, row: pd.Series, position: OpenPosition) -> str | None: ...   # "media" | "tempo"

class Selector(Protocol):               # Fase 3: bot_risk.select
    def select(self, candidates: list[Candidate], book: BookView,
               date: pd.Timestamp) -> tuple[list[EntryOrder], list[Rejection]]: ...

def simulate(data: Mapping[str, pd.DataFrame], rule: Rule, selector: Selector, *,
             costs: CostModel, start: str, end: str, budget_eur: float = 1000.0,
             max_positions: int = 3, max_position_eur: float = 300.0,
             breaker: CircuitBreaker | None = None) -> TradeSimResult: ...
# il simulatore applica da sé tetto, numero di posizioni e taglia massima

@dataclass
class TradeSimResult:
    trades: pd.DataFrame      # ticker, signal_date, entry_date, exit_date, fill, exit_price,
                              # units, cost_eur, pnl_eur, ret_net, days, reason
    equity: pd.Series         # € a ogni chiusura
    exposure: pd.Series       # € a ogni chiusura
    rejected: pd.DataFrame    # date, ticker, motivo
    halts: list[dict]
    def metrics(self, market: pd.Series | None = None) -> dict: ...

# quant/walkforward.py  (Fase 2)
def grid_points(grid: Mapping[str, Sequence[float]]) -> list[dict]: ...
def evaluate_grid(run: Callable[[dict, str, str], TradeSimResult], points: list[dict],
                  start: str, end: str) -> pd.DataFrame: ...
def pick_by_neighbourhood(results: pd.DataFrame, grid: Mapping[str, Sequence[float]],
                          min_trades: int = 100) -> dict: ...
def anchored_yearly(run, grid, first_year: int, last_year: int, origin: str) -> pd.DataFrame: ...

# quant/bb_rule.py  (Fase 3)
@dataclass(frozen=True)
class RuleParams:
    bb_period: int = 20; bb_k: float = 2.0; trend_sma: int = 200; exit_sma: int = 20
    atr_period: int = 14; sl_atr: float = 2.5; sl_min: float = 0.015; sl_max: float = 0.04
    tp_min: float = 0.01; tp_max: float = 0.05; max_hold: int = 15
    min_target_vs_cost: float = 2.0; max_daily_move: float = 0.15

@dataclass(frozen=True)
class Candidate:
    ticker: str; date: pd.Timestamp; close: float; lower: float; mid: float
    sigma: float; atr: float; sl_pct: float; tp_pct: float; depth: float

# quant/bot_risk.py  (Fase 3)
HARD_BUDGET_EUR, HARD_MAX_POSITIONS, HARD_MAX_POSITION_EUR, HARD_MAX_NEW_PER_DAY, MIN_ORDER_EUR

@dataclass(frozen=True)
class RiskLimits:            # __post_init__: errore se un valore supera il limite rigido
    budget_eur: float = 1000.0; max_positions: int = 3; max_position_eur: float = 300.0
    position_fraction: float = 0.30; corr_window: int = 60; corr_max: float = 0.80
    fx_margin: float = 0.02

def size_eur(capital_eur: float, exposure_eur: float, limits: RiskLimits) -> float: ...
def select(candidates, book, returns: pd.DataFrame, limits: RiskLimits) -> tuple[list, list]: ...

class CircuitBreaker:        # stesso oggetto nel backtest e nel bot
    def __init__(self, dd_halt: float = 0.07, max_losing_streak: int = 5,
                 budget_eur: float = 1000.0): ...
    def update(self, capital_eur: float, closed: list, exposure_eur: float) -> str | None: ...
    @property
    def halted(self) -> bool: ...
    def reset(self, typed: str) -> None: ...     # solo con "RIATTIVA"

# bot/executor.py  (Fase 4)
class DemoExecutor:
    def __init__(self, desk: OrderDesk, journal: Journal, limits: RiskLimits): ...  # errore se non demo
    def preview_all(self, proposals: list[Proposal]) -> list[Previewed]: ...
    def send(self, previewed: list[Previewed], *, typed: str) -> list[dict]: ...  # typed == "CONFERMO"

# comandi (Fase 4)
#   python -m tradingagents.bot decidi     (sera, dopo le 19:00)
#   python -m tradingagents.bot esegui     (mattina, 09:15-10:30, solo demo)
#   python -m tradingagents.bot stato
#   python -m tradingagents.bot riattiva
```

---

## 14. Test per fase (skill `python-testing`)

Nessun test usa la rete: dati sintetici, client eToro finto.

**Fase 2, prima del codice:**

- trade calcolati a mano su serie inventate: ingresso all'apertura dopo il
  segnale, uscita alla media, uscita per tempo al giorno 16;
- costi: un giro su 300 € costa circa 0,60 € nello scenario base e 1,20 €
  sotto stress, con il dettaglio di costo e slippage;
- conversione in euro dei listing in dollari con un cambio noto;
- stop che scatta col minimo, target che scatta col massimo, apertura già
  oltre lo stop (uscita all'apertura), stop e target nella stessa barra
  (vince lo stop);
- salto in apertura che fa saltare l'acquisto;
- **tetto mai superato**: migliaia di scenari casuali (segnali ovunque, prezzi
  che salgono) con verifica a ogni giorno che esposizione ≤ 1.000 €, posizioni
  ≤ 3 e ogni posizione ≤ 300 €; un selettore "disonesto" che propone 5 × 500 €
  viene fermato dal simulatore;
- nessuna informazione dal futuro: cambiare i prezzi dopo il giorno t non
  cambia nessuna decisione presa fino a t;
- walk-forward: date dei periodi senza sovrapposizioni, scelta per media dei
  vicini su una griglia finta con risultato noto.

**Fase 3:** segnale su serie con banda e media note; filtro costi; filtro dati;
ordine dei candidati; taglia (300, 30% del capitale, spazio residuo, sotto 100
→ niente); correlazione; limiti rigidi non alzabili; interruttore (drawdown,
perdite di fila, esposizione, sblocco solo con la parola giusta).

**Fase 4:** broker con stop e target (corpo dell'ordine, impronta, livelli
fissati all'anteprima, rifiuto se il prezzo è già oltre, comportamento
invariato senza stop e target); esecutore che rifiuta un desk `real`; nessun
invio senza `CONFERMO`; codice scaduto; tetto ricontrollato con posizioni vere;
CFD scartato; riconciliazione; chiavi finte mai scritte nei file; **test che
legge il codice** del bot e fallisce se trova chiamate dirette al client
eToro, costruzione di client, librerie di rete o import di `broker/` fuori da
`bot/executor.py`.

**Fase 5:** suite completa, Ruff, script di backtest, revisione di sicurezza,
`verification-loop` con esito PASS/FAIL così com'è.

---

## 15. Scelte fatte al posto tuo

| Scelta | Valore | Perché |
|---|---|---|
| Universo | 11 ETF, uno per indice, listing verificati su eToro (sezione 4) | i doppioni falsano conteggi e correlazione; scartati i listing con commissione fissa |
| Taglia | min(30% del capitale fino a 1.000 €, 300 €, spazio sotto il tetto); minimo 100 € | frazione fissa come chiesto; si riduce dopo le perdite |
| Slippage | 0,05% **per lato** (non per giro), in entrambi gli scenari | lettura prudente della tua richiesta |
| Filtro costi | soglia fissa 0,40% anche sotto stress | lo stress deve cambiare i costi, non le decisioni |
| Controllo costi all'invio | costo d'ingresso eToro ≤ 0,10% per lato | il doppio dello scenario base |
| Stop | 2,0/2,5/3,0 ATR, limitato a 1,5%-4% | 2,5 ATR ≈ 2,6% sugli ETF azionari, il dato della ricerca |
| Take profit | distanza dalla banda centrale al segnale, limitata a 1%-5% | è l'obiettivo naturale della regola |
| Griglia | k 1,8/2,0/2,2 × stop 2,0/2,5/3,0 = 9 | media a 200 fissa come da tua indicazione |
| Scelta dei parametri | media con le combinazioni vicine | premia le zone stabili |
| Periodi | addestramento 2013-2020, test 2021-oggi | stessa divisione della ricerca |
| Correlazione | massimo 0,8 su 60 giorni | dalla revisione esterna |
| Interruttore | drawdown 7%, 5 perdite di fila, esposizione al tetto, anomalie; sblocco manuale | sotto la soglia di accettazione del 10% |
| Orari | decisione dopo le 19:00, esecuzione 09:15-10:30 | barra di chiusura sicura, spread di apertura evitato |
| Cambio | margine prudenziale del 2% | il tetto è in euro, il conto in dollari |
| Criteri 5-8 | profit factor, caso, ampiezza, robustezza | dai criteri della ricerca |

---

## 16. Decisioni prese (27 novembre 2026)

1. **Costi:** doppio scenario. Base allo 0,20% a giro (stima della ricerca
   con slippage), stress allo 0,40%. Costo vero misurato con l'endpoint
   what-if su ogni ETF dell'universo e riportato nel report (sezioni 4 e 8).
2. **Conferma in demo:** `CONFERMO` scritto a mano ogni mattina, più
   un'opzione automatica solo demo, spenta di default (sezione 9.3). Nessuna
   modalità reale nel codice.
3. **Demo anche con backtest non superato:** sì, come prova tecnica, e il
   report dichiara che non è una prova di redditività.
4. **Criteri:** soglie della sezione 12 accettate, più il criterio 9
   (risultato netto positivo anche a 0,40%, altrimenti "non pronto per il
   reale").
5. **Chiavi demo:** le mette l'utente nel `.env`; non vanno mai stampate né
   scritte nei registri. Presenti dal 27 novembre (`ETORO_ENV=demo`).
6. **Aggiornamento del 27 novembre pomeriggio** (istruzioni dell'utente
   arrivate tramite la sessione parallela che ha fatto il primo ordine demo):
   costo base 0,35% a giro finché la commissione vera non è misurata, stress
   0,40%, 0,10% solo come scenario ottimistico informativo; controllo dei costi
   all'invio legato al backtest invece che a una soglia fissa; riconciliazione
   degli ordini dal P&L quando la ricerca dell'ordine risponde 404; stop e
   rapporto all'utente prima di qualsiasi altro ordine demo.

---

## 17. Fuori perimetro in questa fase

Modalità reale; classificatore e filtri statistici; intraday e CFD; cripto;
azioni italiane (la revisione esterna le include nell'algoritmo 1, ma costano
di più e su posizioni da 300 € la commissione fissa pesa); programmazione
automatica degli orari (il bot si lancia a mano o, più avanti, con
l'Utilità di pianificazione di Windows); pagina nella dashboard; portafoglio
agente eToro.
