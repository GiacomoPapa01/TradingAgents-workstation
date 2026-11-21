# Guida alla workstation

La workstation è una pagina web che gira sul tuo computer. Scarica i dati di
mercato gratuiti di Yahoo Finance, li conserva sul disco e li usa per grafici,
report sulle aziende, simulazioni di portafoglio, strategie, classifiche e un
consulente a regole fisse. **Nessuna di queste funzioni usa modelli di
linguaggio a pagamento**: l'unica parte che costa è l'analisi con gli agenti
nella pagina Titolo, ed è sempre tu a farla partire, con il costo stimato
mostrato prima.

Tutto ciò che vedi descrive il passato o è una stima con ipotesi dichiarate:
nessuna pagina prevede i prezzi. Nei test di questo progetto né gli agenti né
le regole attive hanno battuto il semplice comprare e tenere un fondo indice
ampio. Il confronto con quell'alternativa è presente in ogni pagina apposta.

## Avvio

```bash
.venv\Scripts\python.exe scripts\dashboard.py          # apre http://127.0.0.1:8765
.venv\Scripts\python.exe scripts\dashboard.py --port 9000 --no-browser
```

La pagina risponde solo dal tuo computer (indirizzo 127.0.0.1). I dati stanno
in `C:\Users\<tu>\.tradingagents\`:

| Cartella | Contenuto |
|---|---|
| `market` | prezzi, anagrafica, bilanci, calendari, composizione dei fondi |
| `advisor` | profilo, posizioni, diario, portafogli salvati |
| `dashboard` | archivio delle analisi con gli agenti |
| `broker` | registro degli ordini eToro (un file al mese, senza chiavi) |
| `strategies` | i file delle tue strategie (`.py`) e le strategie salvate (`mie_strategie.json`) |

Ogni cartella si può spostare con le variabili `TRADINGAGENTS_HOME` o
`TRADINGAGENTS_MARKET_DIR`, `..._ADVISOR_DIR`, `..._DASHBOARD_DIR`,
`..._BROKER_DIR` nel file `.env`.

## Il primo giorno

1. **Dati**: nella scheda *Scarica* scrivi i tuoi titoli (per esempio
   `SPY, MSFT, NVDA, JNJ, JPM, XOM, PG, ASML, GLD, TLT, SWDA.MI`) e premi
   *Scarica*. Per un indice intero usa la chiocciola: `@ftse_mib`, `@dax`,
   `@sp500`, `@etf_core`. Le liste personali si scrivono con il cancelletto
   (`#preferiti`) e si creano nella scheda *Liste e universi*.
2. **Consulente → Profilo**: valuta, capitale, versamento mensile, orizzonte,
   profilo di rischio, ribasso massimo che sei disposto a sopportare, peso
   massimo di un singolo titolo, indice di confronto (di solito `SWDA.MI`),
   aliquota sulle plusvalenze (26% in Italia).
3. **Consulente → Posizioni**: inserisci quello che possiedi (ticker, quantità,
   prezzo medio di carico) e la liquidità. Se colleghi eToro puoi importarle
   dalla pagina eToro.
4. **Consulente → Revisione**: la lista delle cose da considerare, in ordine
   di importanza, con il motivo di ognuna.

## Le pagine

**Titolo** – la scheda rapida di un ticker: prezzo, rendimenti, rischio,
valutazione, dividendo, prossimi conti, controlli con il ragionamento scritto,
un calcolatore della quantità da comprare. Da qui parte anche l'analisi con
gli agenti (a pagamento, facoltativa).

**Grafici** – tutto lo storico disponibile. Candele o linea, scala
logaritmica, rendimento con dividendi, pannello della distanza dal massimo,
indicatori (medie mobili, Bollinger, RSI, MACD, ATR, volumi e altri) che si
aggiungono e si modificano con un clic, confronto con altri titoli in
percentuale, segni per dividendi (D), frazionamenti (F) e conti trimestrali
(U), tabelle degli eventi e dei dati con esportazione CSV. Le scelte restano
nell'indirizzo della pagina, quindi un grafico si può salvare nei preferiti.

**Azienda** – il report di un'azienda: sintesi in cinque pilastri (qualità dei
conti, valutazione, crescita, tendenza, rischio), salute dei bilanci con
Piotroski, Altman e Beneish e i segnali d'allarme, conti degli ultimi anni con
i grafici, valutazione rispetto alla propria storia, un DCF di cui puoi
cambiare ogni ipotesi con la tabella di sensibilità, dividendi, per gli ETF la
composizione, eventi in arrivo. *Scarica il rapporto* produce un file markdown.

**Portafoglio**
- *Simula*: scegli titoli e pesi e vedi com'è andato quel mix, con
  ribilanciamento, versamenti mensili, commissioni, tasse e conversione nella
  tua valuta, accanto all'indice di confronto: valore nel tempo, distanza dal
  massimo, rendimento per anno, contributo di ogni titolo, comportamento nelle
  crisi passate, esposizione per settore e valuta (gli ETF vengono scomposti),
  correlazioni. *Salva questo portafoglio* lo ritrova la volta dopo.
- *Ottimizza*: sei metodi per distribuire i pesi uno accanto all'altro, la
  frontiera efficiente e la **prova fuori campione**: a ogni ribilanciamento il
  metodo vede solo il passato, poi si misura com'è andata davvero contro i pesi
  uguali.
- *Combinazioni*: prova tutte le combinazioni di k titoli presi da un elenco,
  sceglie i pesi su una prima parte della storia e li giudica sulla parte
  successiva, mai vista. Il verdetto dice quanto della classifica è
  sopravvissuto.
- *Proiezione*: migliaia di futuri possibili (Monte Carlo) con il ventaglio dei
  risultati, la probabilità di finire sotto il versato e il ribasso da mettere
  in conto. Di base usa un rendimento atteso prudente scelto da te, non la media
  storica.

**Strategie** – undici regole (comprare e tenere, trend con media mobile,
incrocio di medie, RSI, rotture, volatilità obiettivo, mix fisso, rotazione sui
più forti, momentum doppio, pesi inversi alla volatilità, minima varianza)
provate sul passato con i costi, sempre contro il comprare e tenere. Per un
solo titolo il grafico mostra dove la regola avrebbe comprato e venduto. *La
prova onesta dei parametri* sceglie i parametri sulla prima parte della storia
e li giudica sul resto.

### Le tue strategie e gli ordini su eToro

Il menu ha cinque voci: **Mercato** (scheda, grafici, azienda, screener),
**Strategie**, **Portafoglio** (conto eToro, simulazioni, consulente), **Agenti**
e **Dati**.

1. *Scrivere una regola tua.* Nella cartella `strategies` (di solito
   `~/.tradingagents/strategies`) c'è `esempio_momentum.py`: copialo, cambia
   nome interno, parametri e logica. Una regola riceve i prezzi e restituisce i
   pesi voluti (0-1, somma al massimo 1, il resto è liquidità). Premi *Rileggi
   i file* nella pagina Strategie: la regola compare con i suoi parametri. Un
   file con un errore viene segnalato e non ferma gli altri.
2. *Provarla e salvarla.* Nel **Backtest** (Strategie > Backtest) scegli
   regola, titoli, parametri, periodo (Dal/Al) e capitale. Premi *Esegui il
   backtest*: la pagina scarica da Yahoo Finance i prezzi che mancano o hanno
   più di 24 ore, poi prova la regola con i costi contro il comprare e tenere.
   La tabella *Serie storiche usate* mostra per ogni titolo da quando ci sono i
   prezzi e da dove vengono, e spiega quale titolo (o quale tasso di cambio)
   accorcia il periodo comune. Se un aggiornamento fallisce si usano i prezzi
   già sul disco e te lo dice. Poi *Salva la strategia* con un nome e un budget
   in dollari: compare in *Le mie strategie*, da cui si rifà la prova o si
   modifica.
3. *Gli ordini di oggi.* *Ordini di oggi* calcola la posizione che la regola
   vuole adesso e la confronta con quello che hai su eToro (solo i titoli di
   quella strategia): ne escono acquisti e vendite. Prima si inviano le
   vendite, poi si ricalcola e si inviano gli acquisti. Ogni ordine passa
   dall'anteprima di eToro (costi, liquidità, tetto per ordine) e da una
   conferma tua; sul conto reale devi scrivere CONFERMO. Senza chiavi eToro il
   piano è solo una simulazione da conto vuoto.
4. *Ordini semplici.* Un acquisto singolo a mercato si fa da Portafoglio >
   Conto eToro > Nuovo ordine.

Non far lavorare due strategie sugli stessi titoli: vedrebbero le stesse
posizioni sul conto e si contraddirebbero (la pagina te lo segnala).

**Screener** – mette in classifica un elenco (un universo, una tua lista o
tutto il disco) secondo un criterio pronto (qualità a prezzo ragionevole,
dividendi sostenibili, tendenza forte, difensivo, valore) o pesi scelti da te
su 26 fattori. Filtri per tipo di strumento, salute minima, volatilità massima,
dividendo minimo. I primi dieci si possono simulare con un clic. Lo screener
usa solo i dati già scaricati: i titoli mancanti sono elencati.

**Consulente** – regole fisse e spiegate, applicate al tuo profilo.
- *Revisione*: azioni da considerare con priorità (pesi oltre il limite,
  ribasso storico oltre quello che sopporti, conti fragili, troppe azioni per
  il tuo profilo, troppa valuta estera…), cosa va bene, diagnosi completa.
- *Prima di comprare*: scrivi ticker e importo. Ottieni il verdetto (procedi,
  riduci, aspetta, evita) con i motivi, l'importo suggerito dalle tue regole,
  i controlli uno per uno, l'effetto sul portafoglio e le domande da farsi
  prima di premere il pulsante.
- *Ribilancia*: le operazioni per tornare ai pesi obiettivo, con commissioni e
  tasse stimate, gli ordini troppo piccoli saltati e quanto servirebbe per
  arrivarci solo con i versamenti, senza vendere. *Dove metto il versamento?*
  indirizza il prossimo versamento verso ciò che è sottopeso.
- *Diario*: annota ogni decisione con la tesi, i rischi e una data di
  revisione; il diario la confronta con l'indice da quel giorno.

**Dati** – scaricamento, liste, archivio con lo stato di ogni titolo
(aggiornato, da aggiornare, errore) e la possibilità di eliminarlo.

**eToro** – vedi sotto.

## eToro

La pagina usa l'API pubblica ufficiale di eToro (documentata in
[ETORO_API.md](ETORO_API.md)). Senza chiavi mostra solo come crearle.

1. Su eToro: *Impostazioni → Trading → API Key Management → Create New Key*.
   Scegli l'ambiente **Demo** per iniziare e il permesso *Write* se vuoi
   inviare ordini.
2. Nel file `.env` del progetto:
   ```
   ETORO_API_KEY=...
   ETORO_USER_KEY=...
   ETORO_ENV=demo
   ```
3. Riavvia la dashboard.

Le protezioni, tutte nel codice del server e non aggirabili dalla pagina:
- ogni ordine richiede prima l'anteprima (prezzo, costi, liquidità, avvisi);
  la conferma vale una volta sola e scade dopo due minuti;
- sul conto reale bisogna scrivere **COMPRA** (o **CHIUDI**) e gli ordini veri
  restano bloccati finché non aggiungi `ETORO_ALLOW_REAL_TRADING=1`;
- tetto per ordine `ETORO_MAX_ORDER_USD` (500 dollari se non lo cambi); leva e
  CFD esclusi salvo `ETORO_ALLOW_CFD=1`;
- un ordine non viene mai ripetuto in automatico; se la risposta si perde,
  *Controlla lo stato* usa il riferimento salvato nel registro;
- le chiavi non vengono mai mostrate né scritte nel registro.

Solo acquisti e chiusure a mercato senza leva. La parte eToro è stata
costruita sulla documentazione ufficiale senza poterla provare su un conto:
la prima volta usa il demo.

## Limiti da conoscere

- I dati di Yahoo Finance sono gratuiti, in ritardo e a volte incompleti
  (soprattutto bilanci di società europee piccole e composizione dei fondi).
  Il prezzo del giorno in corso, se scaricato a mercato aperto, è provvisorio
  fino al giorno dopo.
- Gli universi (FTSE MIB, S&P 500, …) sono i componenti di oggi: usarli sul
  passato favorisce chi è sopravvissuto.
- Le commissioni predefinite imitano eToro: 1 dollaro fisso per ordine sulle
  azioni, nulla di fisso sugli ETF, uno spread dello 0,02%, l'1% sulle
  criptovalute e lo 0,75% sul cambio. Se il tuo intermediario è diverso puoi
  cambiarle nel campo `costs` del file `advisor/profile.json` (per esempio
  `"costs": {"stock_commission": 2.95}`); la pagina Profilo non le mostra
  ancora.
- Le tasse sono una stima semplice (aliquota sulle plusvalenze realizzate);
  minusvalenze pregresse, bollo e regimi fiscali particolari non sono gestiti.

## Ricerca AI (menu "Ricerca AI")

Tre pagine sul motore degli agenti, senza modificarlo: **Ricerca** (nuova ricerca, monitor di esecuzione, rapporto), **Archivio** (tutte le ricerche salvate) e **Fonti dati** (stato reale dei fornitori).

- Avvio: `python scripts/dashboard.py`, poi menu *Ricerca AI*. Una ricerca costa denaro e va confermata; si può seguire anche dopo un refresh (`#/ricerca/<id>`).
- Ogni ricerca salva le **fonti** usate (fornitore, orario di recupero, articoli con editore, link e data di pubblicazione quando il fornitore la dà) nel campo `sources` del suo file JSON. Le ricerche precedenti non le hanno.
- *Fonti dati* prova ogni fornitore con richieste reali: implementato, in uso, configurato, autenticato e testato sono fatti distinti. Per il modello linguistico la prova usa 1 solo token. Stato in `~/.tradingagents/dashboard/research/provider_health.json`.
- API aggiunte: `GET /api/research/config`, `GET /api/research/target?ticker=`, `GET /api/research/providers`, `POST /api/research/providers/test` (job). Il resto riusa `/api/agents/*`.
