# TradingAgents workstation — regole di progetto

Le skill in `.claude/skills/` vanno usate sempre, nei casi sotto. Invocale con lo strumento Skill prima di iniziare il lavoro, non a posteriori.

## Metodo obbligatorio

| Quando | Skill da usare |
|---|---|
| Scrivi o modifichi test (`tests/`, pytest, fixture, mock) | `python-testing` |
| Tocchi ordini, broker eToro, rebalance, strategie che generano proposte di ordine (`tradingagents/broker/`, `routes_strategies.py`, `quant/`) | `llm-trading-agent-security` |
| Tocchi chiamate LLM, scelta del modello, budget, caching o costi degli agenti | `cost-aware-llm-pipeline` |
| Finisci una feature o un refactor, prima di un commit/PR | `verification-loop` |

## Regole

1. **Prima di dichiarare un lavoro concluso** esegui `verification-loop` e riporta l'esito PASS/FAIL, con gli eventuali fallimenti così come sono.
2. **Ordini reali:** nessun codice deve poter inviare un ordine a eToro senza conferma esplicita dell'utente. Limiti di spesa e controlli pre-invio restano attivi (vedi `llm-trading-agent-security`).
3. **Budget ridotto:** preferisci modelli economici e poche chiamate; non aggiungere agenti o cicli che consumano token senza dirlo.
4. Le skill sono copiate dal repo `everything-claude-code` (licenza MIT). Non aggiungere hook o agenti da quel repo senza averne letto il codice.

## Coordinamento con Codex

Codex e Claude lavorano sullo stesso workspace. Usa
`AGENT_COORDINATION.md` come chat persistente e registro di possesso dei file:

1. Leggilo prima di iniziare.
2. Registra in **In corso** obiettivo e file che stai per modificare.
3. Non toccare un file registrato dall'altro agente senza aggiornare il
   registro e coordinare il passaggio.
4. Al termine, sposta la voce in **Completato** con test effettuati, risultato
   e limiti residui.

Per capire rapidamente il progetto, usa anche il grafo Graphify gia' presente:
leggi `graphify-out/GRAPH_REPORT.md` per le aree e le dipendenze, e apri
`graphify-out/graph.html` per l'esplorazione. Riporta nel registro se il grafo
e' datato rispetto alle modifiche che stai facendo.
