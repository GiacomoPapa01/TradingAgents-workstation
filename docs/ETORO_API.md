# Integrazione eToro

Questa pagina descrive come la workstation parla con eToro: che cosa fa, che
cosa non fa, come creare le chiavi, quali protezioni ci sono e da quale pagina
della documentazione ufficiale viene ogni richiesta.

Fonte unica: la documentazione ufficiale eToro salvata in
`~/.tradingagents/dev/etoro_docs/` (documento OpenAPI 3.0.1
`api-reference__openapi.json`, versione 1.415.0, server
`https://public-api.etoro.com`, più le guide citate sotto). Le operazioni
"v1 market-open-orders" e "limit-orders" sono deprecate e non vengono usate.

Codice: `tradingagents/broker/etoro.py` (il client) e
`tradingagents/broker/orders.py` (anteprima, protezioni, conferma, invio).
Test: `tests/test_broker_etoro.py`, `tests/test_broker_orders.py`; nessun test
contatta eToro.

## Che cosa fa

* Legge il tuo profilo (nome utente e permessi della chiave), le posizioni
  aperte con nome, prezzo attuale, valore, profitto e peso, e la liquidità
  disponibile.
* Cerca gli strumenti per nome o simbolo.
* Compra uno strumento **a mercato, senza leva**, indicando un importo in dollari
  (oppure le unità, solo per strumenti sicuramente quotati in dollari). Se
  richiesto, nello stesso ordine mette uno **stop loss fisso** e un **take
  profit** (livelli calcolati dal prezzo 'ask' dell'anteprima, campi
  `stopLossRate`, `takeProfitRate`, `stopLossType: fixed`).
* Chiude una posizione intera o una parte (in unità).
* Prima di ogni ordine mostra un'anteprima con prezzo, unità stimate, costi
  stimati da eToro, liquidità prima e dopo, e avvisi. L'ordine parte solo
  dopo la tua conferma esplicita.
* Segue l'ordine per 20 secondi e ti dice se è eseguito, rifiutato o ancora in
  attesa (per esempio a mercato chiuso).
* Scrive ogni passaggio in un registro (senza le chiavi).

## Che cosa non fa (di proposito)

* Niente vendite allo scoperto, niente leva, niente stop mobile (trailing),
  niente ordini limite o "market if touched", niente CopyTrader.
* Non reinvia mai un ordine da sola: né dopo un errore, né dopo un timeout.
* Non salva mai le chiavi su disco, non le scrive nei log e non le manda
  alla pagina web.
* Non opera sul conto reale se non lo abiliti tu nel file `.env`.

## Come creare le chiavi

Dalla guida ufficiale "Authentication" (`core__getting-started__authentication.md`)
e da "Authentication & API Keys Deep Dive"
(`builders/learn_authentication-and-api-keys.md`). Ogni chiave vale per **un
solo ambiente**: Demo oppure Real.

**Prima una chiave Demo (consigliato):**

1. Accedi al tuo conto eToro. Nel menu laterale apri **Settings** (Impostazioni),
   poi **Trading**.
2. Scorri fino alla sezione **API Key Management** e premi **Create New Key**.
3. Nella finestra "Key Generation":
   * **Key Name**: un nome qualsiasi, per esempio `workstation-demo`;
   * **Environment**: scegli **Demo**;
   * **Permissions**: scegli **Write** (con **Read** puoi solo leggere il
     portafoglio; per inviare ordini serve Write);
   * **Security** (facoltativo): puoi limitare la chiave a certi indirizzi IP
     ("IPS Whitelist") o darle una data di scadenza ("Expiration Date").
   Premi **Generate Key**.
4. Inserisci il codice di verifica che ricevi via SMS (se non arriva entro una
   decina di secondi usa "Try via Phone Call").
5. La nuova chiave compare nell'elenco "Generated Keys": copiala con l'icona
   **Copy**. È la tua `ETORO_USER_KEY`. La guida "Deep Dive" avverte di copiare
   subito sia la **Public API Key** (`ETORO_API_KEY`) sia la **User Key**: la
   User Key viene mostrata una sola volta.

**Poi, solo se e quando vuoi, una chiave Real**: stessi passi scegliendo
**Real** come ambiente. Una chiave Demo non funziona sul conto reale e
viceversa.

Tratta la User Key come una password: chi ha entrambe le chiavi può fare
ordini a tuo nome. La guida consiglia di ruotarle (crearne di nuove e
cancellare le vecchie) circa ogni 90 giorni.

## Variabili da mettere nel file `.env`

```
ETORO_API_KEY=la_tua_public_api_key
ETORO_USER_KEY=la_tua_user_key
ETORO_ENV=demo                 # demo (predefinito) oppure real
ETORO_MAX_ORDER_USD=500        # tetto per singolo ordine, in dollari (predefinito 500)
# ETORO_ALLOW_REAL_TRADING=1   # solo quando vuoi davvero ordini sul conto reale
# ETORO_ALLOW_CFD=1            # solo se accetti che uno strumento venga comprato come CFD
```

Il file `.env` non va mai condiviso né messo sotto controllo di versione.
Con `ETORO_ENV=real` senza `ETORO_ALLOW_REAL_TRADING=1` la workstation legge
il conto reale ma blocca ogni ordine.

## Le protezioni

Ogni regola ferma l'ordine con un messaggio (`GuardError`) che spiega quale
regola è scattata.

| Regola | Quando scatta |
| --- | --- |
| `real_not_allowed` | ambiente reale senza `ETORO_ALLOW_REAL_TRADING=1` |
| `cap` | importo (o unità × prezzo) sopra `ETORO_MAX_ORDER_USD` |
| `cash` | importo più commissioni e margine di sicurezza sopra la liquidità disponibile |
| `not_tradable` | eToro non permette ora di aprire (o chiudere) posizioni, o non c'è una configurazione senza leva |
| `minimum` | importo sotto il minimo di eToro per quello strumento |
| `fractional` | strumento che si compra solo a unità intere |
| `sizing` | strumento che accetta solo unità o solo importo; unità su uno strumento non sicuramente in dollari |
| `cfd_not_allowed` | l'unico modo di comprare senza leva è un CFD e `ETORO_ALLOW_CFD` non è 1 |
| `instrument` | simbolo e identificativo non corrispondono, o strumento sconosciuto |
| `no_price` | eToro non fornisce ora un prezzo per lo strumento |
| `maximum` | unità stimate sopra il massimo per ordine indicato da eToro |
| `ticket` | ordine scritto male: importo o unità mancanti, entrambi, zero, negativi o non numerici |
| `position` | chiusura di una posizione che non c'è, di un CopyTrader, di più unità di quelle aperte, oppure con un ordine di chiusura già in attesa per la stessa posizione |
| `token_unknown`, `token_expired`, `token_used`, `token_mismatch` | codice di conferma sconosciuto, scaduto (vale 120 secondi), già usato, o creato per un altro ordine o un altro ambiente |
| `changed` | tra anteprima e invio le condizioni dello strumento sono cambiate |
| `audit` | il registro non si può scrivere: senza registro l'ordine non parte |
| `not_configured` | mancano le chiavi nel file `.env` |

Il tetto per ordine non si applica alle chiusure (chiudere riduce il rischio);
tutte le altre regole pertinenti sì.

Se su uno strumento c'è già un tuo ordine di acquisto in attesa, l'anteprima
lo segnala tra gli avvisi: serve a non comprare due volte quando la risposta a
un ordine precedente è andata persa.

Gli interruttori `ETORO_ALLOW_REAL_TRADING` e `ETORO_ALLOW_CFD` valgono solo
se scritti esattamente `1`; qualunque altro valore (`0`, `true`, `si`) li
lascia spenti.

Il codice di conferma è casuale (`secrets.token_urlsafe`), resta solo in
memoria insieme all'ordine, all'ora dell'anteprima e alla scadenza, e si può
usare una volta sola. All'invio tutte le regole vengono ricontrollate.

## Operazioni usate

Tutte le richieste portano le intestazioni `x-api-key`, `x-user-key` e un
`x-request-id` (UUID nuovo per ogni richiesta), come richiesto dalla guida
"Authentication". Le richieste con corpo JSON portano anche
`Content-Type: application/json`. I parametri lista nella query sono
separati da virgole (`style: form`, `explode: false` nel documento OpenAPI).

Le GET vengono tentate al massimo 3 volte in tutto in caso di 429 o di errore
5xx, con attesa crescente (1 s, 2 s) o quella indicata da `Retry-After` se non
supera 60 s. POST e DELETE non vengono mai ripetute, nemmeno dopo un errore,
un timeout o un reindirizzamento (i reindirizzamenti non vengono mai seguiti,
così le chiavi non partono verso altri indirizzi).

Una risposta di successo il cui corpo non è un oggetto JSON (testo, lista,
`null`) diventa un errore "risposta inattesa". Dopo una POST, questo errore,
un timeout, un errore di rete, un 429, un 5xx o un reindirizzamento (3xx)
contano come **esito incerto**: l'ordine potrebbe essere arrivato, quindi si
verifica e non si reinvia.

| Operazione | Metodo | Percorso reale | Percorso demo | Campi inviati | Campi letti | Limite | Fonte |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `me` | GET | `/api/v1/me` | uguale | nessuno | `username`, `scopes` | 60/60 s, quota predefinita condivisa | `api-reference__identity__get-authenticated-user-profile.md` |
| `portfolio` | GET | `/api/v1/trading/info/portfolio` | `/api/v1/trading/info/demo/portfolio` | nessuno | tutta la risposta (solo client) | 60/60 s condivisa con pnl | `api-reference__trading--real__get-portfolio-breakdown.md`, `api-reference__trading--demo__get-demo-portfolio-breakdown.md` |
| `pnl` | GET | `/api/v1/trading/info/real/pnl` | `/api/v1/trading/info/demo/pnl` | nessuno | `clientPortfolio.credit`; `positions[]`: `positionID`, `instrumentID`, `units`, `amount`, `openRate`, `openDateTime`, `isBuy`, `leverage`, `settlementTypeID`, `mirrorID`, `totalFees`, `unrealizedPnL.pnL`, `unrealizedPnL.exposureInAccountCurrency`; `ordersForOpen[].amount`, `.mirrorId`; `orders[].amount`; `ordersForClose[].positionId`, `.orderId`; `mirrors`; `accountCurrencyId` | 60/60 s condivisa con portfolio | `api-reference__trading--{real,demo}__get-account-pnl-and-portfolio-details.md`, `core__guides__calculate-available-cash.md`, `core__guides__calculate-equity.md`, `core__guides__calculate-profit-loss.md` |
| `instruments` | GET | `/api/v2/market-data/instruments` | uguale | query `instrumentsIds` oppure `symbols` (mai insieme), `pageSize=100`, `pageToken` | `results[]`: `instrumentId`, `displayName`, `type`, `symbol`, `exchangeId`; `pagination.hasNext`, `pagination.nextPageToken`; 404 = nessuno strumento (lista vuota) | 120/60 s condivisa dati di mercato | `api-reference__market-data__search-for-securities-instruments-by-id-or-symbol.md` |
| `search` | GET | `/api/v2/market-data/instruments/search` | uguale | query `query` (1-100 caratteri), `limit` (1-50) | `results[]` | 120/60 s condivisa | `api-reference__market-data__search-instruments-by-free-text-query.md` |
| `rates` | GET | `/api/v2/market-data/rates` | uguale | query `instrumentIds` (max 1000) | `results[]`: `instrumentId`, `bid`, `ask`, `date`, `quoteType`; 206 = solo alcuni, 404 = nessuno | 120/60 s condivisa | `api-reference__market-data__retrieve-bidask-rates-for-one-or-more-instruments.md` |
| `exchanges` | GET | `/api/v1/market-data/exchanges` | uguale | nessuno | `exchangeInfo[]`: `exchangeID`, `exchangeDescription` (letto una volta per sessione) | 120/60 s condivisa | `api-reference__market-data__list-supported-exchanges.md` |
| `eligibility` | POST | `/api/v2/trading/info/eligibility` | `/api/v2/trading/info/demo/eligibility` | `instrumentIds` e/o `symbols` (max 100 in tutto), `currency: "USD"` | `eligibilities[]`: `instrumentId`, `allowOpenPosition`, `allowClosePosition`, `allowPartialClosePosition`, `allowEntryOrders`, `allowExitOrders`, `minPositionExposure`, `maxUnitsPerOrder`, `unitsQuantityType`, `allowedOrderQuantityType`, `additionalBufferPercent`, `requiresW8Ben`, `leverageConfigs[]` (`settlementType`, `direction`, `leverageValues`, `isPotential`, `minPositionAmount`) | 20/60 s dedicata | `api-reference__trading--{real,demo}__check-instrument-trading-eligibility.md` |
| `costs` | POST | `/api/v2/trading/info/costs` | `/api/v2/trading/info/demo/costs` | lo stesso corpo dell'ordine | `costs[]`: `costType`, `value`, `currency`; `lastUpdated` | 20/60 s dedicata | `api-reference__trading--{real,demo}__get-what-if-trading-cost-breakdown.md` |
| `create_order` | POST | `/api/v2/trading/execution/orders` | `/api/v2/trading/execution/demo/orders` | `action: "open"`, `transaction: "buy"`, `instrumentId`, `orderType: "mkt"`, `leverage: 1`, uno tra (`amount` + `orderCurrency: "usd"`) e `units`, `settlementType` solo se serve (vedi sotto) | `orderId` (registrati anche `token` e `referenceId`) | 20/60 s condivisa esecuzione | `api-reference__trading--{real,demo}__create-an-order.md`, `core__guides__market-orders.md` |
| `order_lookup` | GET | `/api/v2/trading/info/orders:lookup` | `/api/v2/trading/info/demo/orders:lookup` | query `orderId` oppure `referenceId` (mai insieme) | `orderId`, `status.id`, `status.name`, `status.errorCode`, `status.errorMessage`, `asset.settlementType`, `totalCosts`, `positionExecutions[]` (`positionId`, `state`, `investedAmountCurrency`, `remainingUnits`, `openingData.units`, `.avgPrice`, `.fees`, `.taxes`, `.executionTime`) | 60/60 s condivisa info ordini | `api-reference__trading--{real,demo}__get-order-information-and-position-details.md` |
| `close_position` | POST | `/api/v1/trading/execution/market-close-orders/positions/{positionId}` | `/api/v1/trading/execution/demo/market-close-orders/positions/{positionId}` | reale `InstrumentId`, demo `InstrumentID`; `UnitsToDeduct` solo per una chiusura parziale | `orderForClose.orderID` | 20/60 s condivisa esecuzione | `api-reference__trading--real__close-position-by-units.md`, `api-reference__trading--demo__close-demo-position-by-units.md` |
| `close_order` | GET | `/api/v1/trading/info/real/close-orders/{orderId}` | `/api/v1/trading/info/demo/close-orders/{orderId}` | nessuno | `statusID`, `proceeds`, `errorCode`, `errorMessage`, `positions[]` (`positionID`, `units`, `rate`, `amount`, `occurred`) | 60/60 s condivisa info ordini | `api-reference__trading--{real,demo}__get-close-order-information-and-closed-position-details.md` |
| `cancel_order` | DELETE | `/api/v2/trading/execution/orders/{orderId}` | `/api/v2/trading/execution/demo/orders/{orderId}` | nessuno | `token` (solo client, la scrivania non lo usa) | 20/60 s condivisa esecuzione | `api-reference__trading--{real,demo}__cancels-an-order-before-it-is-executed.md` |

La tabella è anche nel codice (`OPERATIONS` in `etoro.py`): il percorso viene
scelto solo da lì in base all'ambiente configurato, e un controllo finale
(`check_environment`) blocca qualunque percorso dell'altro ambiente prima che
la richiesta parta: con `ETORO_ENV=demo` ogni percorso di trading senza
`/demo/` viene rifiutato, con `ETORO_ENV=real` ogni percorso con `/demo/`.

`settlementType` nell'ordine: dalla risposta di eligibility si guardano le
configurazioni con `direction` "long" e leva 1. Se c'è solo "real" il campo
non viene inviato; se ci sono più tipi e "real" è tra questi si invia
`"real"`; se c'è solo "cfd" l'ordine è bloccato salvo `ETORO_ALLOW_CFD=1`
(e allora il campo non viene inviato).

Errori: il client riconosce i tre formati di errore del documento ufficiale:
`apiErrorEnvelope` (`{"success": false, "error": {"code", "message"}}`),
`gatewayErrorEnvelope` (`{"errorCode", "errorMessage"}`, per 401 e 422 del
gateway) e `ProblemDetails` (`{"title", "detail", "status"}`, usato dalle
operazioni di trading). Ogni errore diventa un `EtoroError` con stato HTTP,
codice, messaggio in italiano e `x-request-id`, ripulito dalle chiavi.

## Ciclo di vita di un ordine

1. **Anteprima** (`OrderDesk.preview`): strumento (`instruments`),
   configurazione (`eligibility`), prezzo (`rates`), borsa (`exchanges`),
   costi stimati (`costs`), liquidità (`pnl`). Si applicano le protezioni e si
   crea il codice di conferma (120 secondi, uso singolo).
2. **Conferma**: la pagina o il terminale chiedono di digitare la parola
   mostrata (`COMPRA` o `CHIUDI`).
3. **Invio** (`OrderDesk.submit`): si ricontrolla tutto, si scrive la riga
   `submit` nel registro, si invia **una sola** POST con un nuovo UUID come
   `x-request-id`.
4. **Verifica**: ogni secondo, per al massimo 20 secondi, si legge
   `orders:lookup?referenceId=<x-request-id>` finché lo stato è finale.
5. **Esito**: eseguito, eseguito in parte, rifiutato (con il motivo di eToro),
   annullato, scaduto, oppure ancora in attesa (per esempio "in attesa
   dell'apertura del mercato"): in quel caso l'ordine è vivo, non va reinviato,
   e lo stato si può controllare più tardi con `order_status`.
6. **Risposta persa** (timeout, errore di rete, risposta illeggibile, 3xx,
   429 o 5xx dopo la POST): non si reinvia nulla. Si cerca l'ordine con il
   `referenceId`; se non si trova la risposta lo dice chiaramente ("non
   reinviarlo, controlla su eToro") e mostra il riferimento, con cui la
   verifica si può ripetere più tardi (`order_status(reference_id=...)`).
   Per le chiusure, che si verificano solo con il numero d'ordine, si legge il
   conto (`pnl`): ordine di chiusura in attesa, posizione sparita o ancora
   aperta. Finché c'è un ordine di chiusura in attesa per quella posizione,
   una nuova chiusura viene bloccata.

Una risposta 200 alla POST vuol dire solo "ricevuto", non "eseguito"
(documentazione di create-an-order e close-position-by-units).

## Stati degli ordini

| id | Nome eToro | Significato | Ordine di apertura | Ordine di chiusura |
| --- | --- | --- | --- | --- |
| 1 | Received | ricevuto | in corso | in corso |
| 2 | Placed | inviato al mercato | in corso | in corso |
| 3 | Filled | eseguito | finale | finale |
| 4 | Rejected | rifiutato (motivo in `errorCode`/`errorMessage`) | finale | finale |
| 5 | PartiallyFilled | eseguito in parte | finale (eseguito) | in corso |
| 6 | PendingCancel | annullamento in corso | in corso | in corso |
| 7 | Canceled | annullato | finale | finale |
| 8 | Expired | scaduto | finale | finale |
| 9 | CanceledPartiallyFilled | annullato dopo un'esecuzione parziale | finale | finale |
| 10 | RejectedPartiallyFilled | rifiutato dopo un'esecuzione parziale | finale | finale |
| 11 | WaitingForMarket | in attesa dell'apertura del mercato | in corso | in corso |
| 12 | PendingTriggeredRate | in attesa del prezzo di attivazione | in corso | — |

Fonti: descrizione di create-an-order (apertura) e campo `statusID` di
close-orders (chiusura).

## Posizioni e simboli Yahoo

`OrderDesk.positions()` unisce le posizioni del P&L con `instruments` (simbolo
e nome) e `rates` (bid attuale). **Valore** = `amount` + `unrealizedPnL.pnL`
e **profitto** = `unrealizedPnL.pnL`, entrambi in dollari come li fornisce
eToro: la conversione unità × prezzo in dollari per gli strumenti non in
dollari non è documentata e non viene fatta. **Liquidità disponibile** =
`credit` − (somma di `ordersForOpen[].amount` con mirror id 0 + somma di
`orders[].amount`), la formula della guida "Calculate Available Cash".

`yahoo_symbol` traduce uno strumento eToro nel ticker Yahoo usato dal resto
della workstation solo quando è certo: azioni ed ETF quotati su una borsa la
cui descrizione eToro inizia con "NASDAQ" o "NYSE" (ma non contiene
"Euronext") e con simbolo di 1-5 lettere restano uguali; le cripto diventano
`<COIN>-USD` (es. `BTC` → `BTC-USD`) solo per le monete che il resto della
workstation traduce già così (BTC, ETH, SOL, XRP, ADA, DOGE, LTC, BCH, DOT,
AVAX, LINK): Yahoo elenca molte altre monete con ticker che hanno un numero
in più (per esempio `SUI20947-USD`), quindi `<COIN>-USD` potrebbe essere
un'altra moneta. Per tutto il resto la funzione restituisce `None` e puoi
correggere a mano con il file `<cartella broker>/symbol_map.json`
(predefinita `~/.tradingagents/broker/symbol_map.json`):

```json
{"ENI.MI": "ENI.MI", "BRK.B": "BRK-B", "2001": "ENI.MI"}
```

La chiave è il simbolo eToro oppure l'`instrumentId`; il valore è il ticker
Yahoo.

## Registro

Ogni anteprima, invio (`submit`), chiusura (`close`), risposta (`response`) ed
errore (`error`) diventa una riga JSON in
`<cartella broker>/audit-AAAA-MM.jsonl` con: ora (`ts`), evento, ambiente,
richiesta (`ticket`), corpo inviato (`order`), `request_id`, stato HTTP
(`http_status`), corpo della risposta (`body`) ed esito. Prima di scrivere si
tolgono tutti i campi il cui nome contiene "key", "secret", "password",
"authorization", "cookie" o "token", e ogni testo che contenga le chiavi
viene ripulito. Se la riga `submit` non si può scrivere, l'ordine non parte.

## Test di conformità

`tests/fixtures/etoro_openapi_subset.json` contiene le 23 operazioni usate
(entrambi gli ambienti) ritagliate dal documento OpenAPI ufficiale con gli
schemi risolti (senza esempi e senza le credenziali dimostrative che il
documento pubblica). Il test `test_every_request_conforms_to_the_official_openapi`
esegue ogni richiesta che il client sa costruire, nei due ambienti, e
controlla metodo, percorso, intestazioni obbligatorie, nomi e tipi dei
parametri di query, campi del corpo, campi obbligatori, valori ammessi e
campi che si escludono a vicenda.

## Punti non documentati

Dove la documentazione tace o si contraddice è stata scelta la strada più
prudente.

1. **Quale regolamento sceglie eToro se `settlementType` manca** e lo
   strumento ha sia "real" sia "cfd" a leva 1: non è scritto. Si invia
   `"real"` esplicitamente; lo si omette solo se è l'unica possibilità.
2. **Maiuscole nei valori di eligibility**: lo schema dice `cfd`, `long`,
   `fractional`, `all`; l'esempio mostra `CFD`, `LONG`, `FractionalUnits`,
   `Both`. Il confronto ignora maiuscole e minuscole; un `unitsQuantityType`
   non riconosciuto è trattato come "solo unità intere" quando indichi le
   unità (acquisto o chiusura parziale) e produce un avviso negli acquisti
   per importo.
3. **Valuta del prezzo prima dell'ordine**: né `instruments` né `rates`
   indicano la valuta. Le unità stimate (importo / ask) si mostrano solo per
   strumenti sicuramente in dollari (azioni ed ETF USA, cripto); gli ordini in
   unità sono permessi solo per quelli.
4. **Commissioni sopra o dentro l'importo**: non è detto se
   `transactionFee` e `sdrt` si pagano in più dell'importo. Nel controllo
   della liquidità vengono aggiunte; spread e ricarico sono già nel prezzo
   (lo dice la descrizione di `costType`).
5. **`additionalBufferPercent`**: la documentazione dice che fa riservare
   fondi in più, non quanti per un ordine per importo. La percentuale viene
   aggiunta alla liquidità richiesta.
6. **Nomi dei campi del P&L**: lo schema usa `positionID`, `instrumentID`,
   `mirrorID`, gli esempi `positionId`, `instrumentId`, `pnL` fuori da
   `unrealizedPnL`; le guide leggono `credits`, `ordersForOpen` e `mirrorID`
   al primo livello, lo schema `clientPortfolio.credit` e `mirrorId`. Il
   codice legge `clientPortfolio` e accetta entrambe le grafie; un ordine
   senza mirror id viene contato come manuale (liquidità più bassa, mai più
   alta).
7. **Stato 5 (eseguito in parte)**: finale per gli ordini di apertura
   (create-an-order), "in corso" per le chiusure (close-orders). Si segue
   ciascuna pagina.
8. **Chiusura con risposta persa**: close-orders si interroga solo con il
   numero d'ordine, e non è documentato che `orders:lookup?referenceId=`
   trovi gli ordini di chiusura v1. Si legge il conto (`ordersForClose`,
   posizioni) e non si reinvia mai.
9. **Grafia del campo strumento nella chiusura**: `InstrumentId` sul reale,
   `InstrumentID` sul demo, come negli schemi; la guida market-orders usa
   `InstrumentId`.
10. **Simbolo e identificativo insieme**: l'esempio della guida market-orders
    li invia entrambi, mentre il documento OpenAPI dice che inviarli insieme
    viene rifiutato. Si invia solo `instrumentId`.
11. **Ricerca e prezzi v1**: le guide usano `GET /api/v1/market-data/search`
    e `GET /api/v1/market-data/instruments/rates`; qui si usano le operazioni
    v2 previste dal contratto (`instruments`, `instruments/search`, `rates`).
12. **Limiti di frequenza**: la pagina "Rate Limits" indica 60 richieste al
    minuto per i dati di mercato, l'OpenAPI 120 ogni 60 secondi. In tabella
    c'è il valore della singola operazione; il codice non fa raffiche.
13. **`Retry-After`**: non compare nel documento OpenAPI, solo nella guida
    "Rate Limits & 429 Handling" (`builders/learn_rate-limits-and-429-handling.md`);
    viene rispettato se è un numero di secondi fino a 60.
14. **Identificativi delle borse USA**: non sono documentati numeri fissi. Si
    legge la descrizione da `/api/v1/market-data/exchanges` e si considerano
    USA solo le borse che iniziano con "NASDAQ" o "NYSE" e non contengono
    "Euronext" (ipotesi); tutto il resto si corregge con `symbol_map.json`.
15. **Simboli delle cripto**: si assume che il simbolo eToro di una cripto sia
    il codice della moneta (`BTC`), come nell'esempio della guida
    market-orders. La traduzione automatica vale solo per le monete elencate
    sopra; le altre e i simboli che finiscono con una valuta (es. `BTCEUR`)
    non vengono tradotti.
16. **Idempotenza di `x-request-id`**: create-an-order lo chiede "per
    l'idempotenza" ma non dice che reinviare lo stesso id non duplica
    l'ordine. Non si reinvia mai.
17. **Dove si trova la Public API Key** nel sito: la pagina "Authentication"
    parla solo della User Key generata; la guida "Deep Dive" dice di copiare
    entrambe. Se non la trovi accanto alla User Key, chiedi al supporto eToro.
18. **Errore con chiave dell'ambiente sbagliato**: ogni chiave vale per un
    ambiente, ma il codice d'errore restituito non è documentato; il client
    spiega il 401 citando anche questa possibilità.
19. **Ordini a mercato chiuso**: `allowEntryOrders` indica se sono accettati;
    se è falso l'anteprima avvisa. Lo stato 11 (in attesa del mercato) viene
    riportato come ordine vivo.
20. **Credenziali dimostrative**: il documento OpenAPI pubblica una coppia di
    chiavi di prova nella descrizione degli schemi di sicurezza. Non vengono
    usate né copiate nel fixture.
