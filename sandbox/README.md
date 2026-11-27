# Sandbox di ricerca

Area separata per la **ricerca** (idee, backtest, prove su dati storici). Serve a non confondere ciò che
esplora con ciò che muove soldi o fa parte del prodotto.

Aperta il 2026-11-27. Il registro dei lavori resta `AGENT_COORDINATION.md`.

## Regole (verificate da `tests/test_sandbox_isolation.py`)

1. **Un tema = una cartella**: `sandbox/<tema>/` con dentro codice, note e, a fine lavoro, `RISULTATO.md`.
2. **Solo ricerca**: nessun import da `tradingagents.broker`, `tradingagents.bot`, `tradingagents.agents`,
   `tradingagents.graph`, `tradingagents.llm_clients`; nessun client LLM; nessun nome che piazzi ordini
   (`OrderDesk`, `OrderTicket`, `DemoExecutor`, `EtoroClient`...). Il test fallisce se succede.
3. **Si possono usare** i moduli di calcolo: `tradingagents.market`, `tradingagents.quant`, `tradingagents.paths`,
   pandas, numpy, yfinance.
4. **Nessuna modifica a `tradingagents/`** da qui. Se un risultato merita di diventare codice, si promuove
   con un lavoro separato (registrato in `AGENT_COORDINATION.md`, con test) e non dalla sandbox.
5. **Dati e output pesanti fuori dal repo**: in `~/.tradingagents/ricerca/<tema>/`.
   Nella cartella del tema restano solo codice e note piccole.
6. **Prima di guardare i risultati si congela il protocollo** (ipotesi, parametri, criteri di successo,
   holdout) in `PREREG.md` del tema; l'holdout si guarda una volta sola.
7. **Promozione**: un'idea esce dalla sandbox solo con esito dichiarato in `RISULTATO.md`
   (promossa / scartata / da rifare) e con la voce in **Completato** del registro.

## Come iniziare un tema nuovo

1. Leggi `AGENT_COORDINATION.md` e aggiungi una riga in **In corso** con `sandbox/<tema>/` come file riservati.
2. Crea `sandbox/<tema>/` e, se serve, `PREREG.md`.
3. Scrivi il codice nella cartella; i test del codice di ricerca vanno in `tests/test_sandbox_<tema>_*.py`.
4. A fine lavoro scrivi `RISULTATO.md` e sposta la riga in **Completato**.

## Indice dei temi

| Tema | Dove | Stato |
|---|---|---|
| (nessuno ancora: i nuovi temi partono qui) | | |

### Ricerche nate prima della sandbox (restano dove sono)

Non spostate, perché altre sessioni le hanno ancora riservate in `AGENT_COORDINATION.md`. Vanno trattate come
sandbox a tutti gli effetti.

| Ricerca | File |
|---|---|
| Costi eToro, strategie, classificatore (2026-11-21) | `research/costi_etoro.py`, `research/esplorazione_strategie.py`, `research/fattibilita_classificatore.py`, `docs/RICERCA_STRATEGIE.md` |
| Robustezza strategie dal dual momentum (2026-11-27) | `research/robustezza_strategie.py`, `docs/RESEARCH_2026-11-27.md` |
| Ricerca bot 2 | `docs/PROMPT_RICERCA_BOT2.md`, `docs/PREREG_BOT2.md`, `docs/DATI_BOT2.md`, `research/bot2_*.py` |
| Swing bot | `research/swing_*.py`, `docs/PREREG_SWING.md` |

### Non è sandbox (codice di prodotto, non toccare da una ricerca)

`tradingagents/bot/`, `tradingagents/broker/`, `tradingagents/quant/` (moduli già testati, solo da importare),
`scripts/bot_backtest.py`, `docs/BOT_*.md`.
