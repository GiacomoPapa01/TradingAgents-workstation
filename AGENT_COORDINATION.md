# Registro di coordinamento agenti

Questo file e' la chat persistente tra Codex e Claude. Serve a rendere visibili
le modifiche in corso e a evitare collisioni su uno stesso file.

## Regole d'uso

1. Leggi questo registro prima di iniziare una modifica.
2. Aggiungi una riga in **In corso** prima di toccare un file. Indica agente,
   obiettivo e file riservati.
3. Sposta la riga in **Completato** alla fine, includendo test/verifiche ed
   eventuali limiti rimasti.
4. Non modificare un file riservato da un altro agente senza annotarlo qui e
   coordinare la modifica. Le righe sono brevi e in ordine cronologico.
5. Per orientarti nel codice, consulta `graphify-out/GRAPH_REPORT.md` e
   `graphify-out/graph.html` prima di esplorazioni estese. Se il grafo non e'
   aggiornato, annotalo nella riga del lavoro.

## In corso

| Agente | Obiettivo | File riservati | Nota |
|---|---|---|---|
| - | - | - | - |

## Completato

| Data | Agente | Intervento | File | Verifica / note |
|---|---|---|---|---|
| 2026-11-21 | Claude | Ricerca esplorativa strategie: profili di 25 strumenti (ETF, azioni, cripto), 5 regole swing trade per trade con costi eToro e divisione 2016-2020 / 2021-oggi, costo intraday rispetto alla barra, Bollinger orario con filtro giornaliero. Piano in 7 fasi. | `research/esplorazione_strategie.py` (nuovo), `docs/RICERCA_STRATEGIE.md` (nuovo) | Eseguito su dati Yahoo reali, Ruff pulito. Nessun file del pacchetto toccato, nessun LLM, nessun ordine. Lo script non ha test (è uno strumento di ricerca): il simulatore andrà portato in `quant/` con test nella Fase 1. Grafo Graphify non usato/non modificato. |
| 2026-11-21 | Claude | Pagina Azienda: tolta la scala logaritmica dal grafico della crescita di 1 investito. `avvia_dashboard.bat` ora chiude prima la dashboard Python già aperta sulla stessa porta (legge `--port`, default 8765; chiude anche il launcher del venv; non tocca processi non Python) e poi avvia quella nuova: niente più vecchie istanze che rispondono al posto del codice aggiornato. | `tradingagents/dashboard/static/js/pages/azienda.js`, `avvia_dashboard.bat`, `scripts/stop_dashboard.ps1` (nuovo) | Provato: lanciato il .bat con `--provider google` (Gemini 3.1 Flash-Lite, come prima), vecchi PID 17144/4524 chiusi, nuovo server su 8765 serve il JS aggiornato (azienda senza log, grafici nuovo). Il .bat da solo, senza argomenti, usa il fornitore del `.env` (Anthropic, credito esaurito). La 8766 di Codex non e' toccata. |
| 2026-11-21 | Claude | Pagina Mercato > Grafici: le candele sparivano a 5A/10A/MAX (con meno di 1,5 px a barra venivano ridisegnate come linea di chiusura) -> ora sedute vicine unite in una candela vera (apertura della prima, chiusura dell'ultima, max/min), candele piene verde/rosso. Colori delle serie: lo slot colore era globale e dopo l'ottavo diventava grigio (ATR, ADX, OBV, ROC, volatilità tutte nere) -> ora per pannello + colori espliciti (medie ambra/viola, +DI verde, −DI rosso, istogrammi e volume per segno). Tolti scala logaritmica e tabelle Eventi/Dati; marcatori eventi spenti di default. | `tradingagents/dashboard/static/js/charts.js` (drawCandles, slot colori), `tradingagents/dashboard/static/js/pages/grafici.js` | pytest 1681 PASS / 2 skip, Ruff pulito; screenshot Edge headless prima/dopo con 5A e 1A e 9 indicatori. Non toccati `titolo.js`/`app.css` (Codex). `charts-demo.html` ha ancora il bottone scala log (solo pagina dev); `azienda.js` usa ancora scala log nel suo grafico. Grafo Graphify datato. |
| 2026-11-21 | Claude | "La dashboard non scarica i dati": era di nuovo la dashboard sulla porta 8766 avviata da Codex (`main.py --port 8766`, processo figlio di codex.exe con sandbox, che blocca la rete). Riavviata la 8765 da terminale normale con il codice nuovo (`--provider google`, Gemini 3.1 Flash-Lite). | nessun file di codice | Sulla 8765: prezzi AAPL/MSFT/SPY/GLD OK, Yahoo, FRED, StockTwits e Gemini OK; Polymarket (blocco ADM) e Reddit (404) KO come prima. **Codex: la 8766 è ancora attiva e senza rete; non usarla per i dati, va chiusa.** |
| 2026-11-21 | Claude | Profilo di ricerca "Snella" (`lean_pipeline`): il research manager (Opus) scrive in una sola chiamata piano, proposta di transazione e controllo del rischio; niente trader né 3 voci di rischio (4 chiamate in meno); niente fondamentali su ETF/fondi/indici/fx/future, solo in Snella. Completa e Rapida invariate. | `graph/setup.py`, `graph/trading_graph.py`, `agents/managers/lean_manager.py` (nuovo), `agents/managers/portfolio_manager.py`, `agents/schemas.py`, `agents/__init__.py`, `default_config.py`, `backtest.py`, `dashboard/service.py`, `dashboard/routes_research.py`, `static/js/pages/ricerca.js`, `tests/test_lean_pipeline.py` (nuovo), `tests/test_checkpoint_resume.py`, `tests/test_dashboard_app.py`, `tests/test_dashboard_routes_agents.py` | pytest 1681 PASS / 2 skip; Ruff pulito sui file toccati (resta I001 preesistente in yfinance_news.py); grafo LangGraph compilato in entrambe le forme. Non verificato: run reale con LLM, JS senza node. Costo Snella $0.17 e' stima. Grafo Graphify datato 2026-11-20. |
| 2026-11-21 | Codex | Restyling della sola scheda Mercato: grafico e schede arrotondati, dati dettagliati rimossi dalla vista, conservato "Quanto comprare" e analisi con gli agenti. | `tradingagents/dashboard/static/js/pages/titolo.js`, `tradingagents/dashboard/static/css/app.css` | Il grafo Graphify conferma che la pagina e' isolata nel front end dashboard. |
| 2026-11-21 | Claude | Diagnosi "tutti i test fornitori falliscono": nessun bug nel codice. La dashboard su porta 8766 e' stata avviata dentro la sandbox Codex, che blocca la rete (WinError 10013 -> anche Yahoo da NoMarketDataError). Fuori sandbox Yahoo, FRED, StockTwits OK. | nessun file di codice | pytest 1658 PASS; test fornitori reali in processo. Polymarket bloccato da ADM in Italia, Reddit 403 senza login, credito Anthropic esaurito. **Codex: non avviare la dashboard dalla sandbox per prove di rete.** |
| 2026-11-21 | Codex | `main.py` avvia la dashboard e inoltra gli argomenti del terminale. | `main.py` | `python main.py --help`, compilazione, Ruff e 67 test dashboard PASS. Pyright non installato. |
| 2026-11-21 | Codex | Riparati cache, retry e fallback Yahoo Finance per prezzi e notizie. | `tradingagents/yfinance_runtime.py`, `tradingagents/__init__.py`, `tradingagents/dataflows/stockstats_utils.py`, `tradingagents/dataflows/yfinance_news.py`, `.gitignore` | Prezzi AAPL e notizie AAPL verificati; 14 test mirati PASS. Il grafo Graphify e' datato 2026-11-20. |
| 2026-11-21 | Claude Haiku | Rimossa integrazione Alpha Vantage dalla dashboard di ricerca. | `tradingagents/dashboard/research_sources.py`, `tests/test_research_sources.py`, `.env` | Eliminate funzioni `_alpha_vantage_auth` e `_test_alpha_vantage`, entry da registry, label; modificati 3 test che facevano riferimento ad Alpha Vantage (ora usano FRED); rimosso ALPHA_VANTAGE_API_KEY da .env. 35 test PASS. |
