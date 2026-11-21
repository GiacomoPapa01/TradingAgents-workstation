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
| 2026-11-21 | Codex | `main.py` avvia la dashboard e inoltra gli argomenti del terminale. | `main.py` | `python main.py --help`, compilazione, Ruff e 67 test dashboard PASS. Pyright non installato. |
| 2026-11-21 | Codex | Riparati cache, retry e fallback Yahoo Finance per prezzi e notizie. | `tradingagents/yfinance_runtime.py`, `tradingagents/__init__.py`, `tradingagents/dataflows/stockstats_utils.py`, `tradingagents/dataflows/yfinance_news.py`, `.gitignore` | Prezzi AAPL e notizie AAPL verificati; 14 test mirati PASS. Il grafo Graphify e' datato 2026-11-20. |
| 2026-11-21 | Claude Haiku | Rimossa integrazione Alpha Vantage dalla dashboard di ricerca. | `tradingagents/dashboard/research_sources.py`, `tests/test_research_sources.py`, `.env` | Eliminate funzioni `_alpha_vantage_auth` e `_test_alpha_vantage`, entry da registry, label; modificati 3 test che facevano riferimento ad Alpha Vantage (ora usano FRED); rimosso ALPHA_VANTAGE_API_KEY da .env. 35 test PASS. |
