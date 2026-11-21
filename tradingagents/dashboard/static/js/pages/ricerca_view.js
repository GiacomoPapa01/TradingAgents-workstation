// One research run: execution monitor, report and sources. Polls the backend while the run is live;
// a finished run is read from the archive, so a browser refresh loses nothing.
import { RATING_CLASS, RATING_IT, STATUS_IT, facts, isLive, profileLabel, statusPill, usdOrNA } from "./ricerca_common.js";

const POLL_MS = 3000;

const TOOL_LABEL = {
  get_stock_data: "Prezzi", get_indicators: "Indicatori tecnici", get_verified_market_snapshot: "Verifica dei prezzi",
  get_news: "Notizie sul titolo", get_global_news: "Notizie globali", get_insider_transactions: "Operazioni degli insider",
  get_macro_indicators: "Dati macro", get_prediction_markets: "Mercati di previsione", get_fundamentals: "Fondamentali",
  get_balance_sheet: "Stato patrimoniale", get_cashflow: "Flussi di cassa", get_income_statement: "Conto economico",
  fetch_stocktwits_messages: "Messaggi StockTwits", fetch_reddit_posts: "Post Reddit",
};
// Which data tools each analyst can reach (from the engine's graph), to show the evidence behind its report.
const ANALYST_TOOLS = {
  market: ["get_stock_data", "get_indicators", "get_verified_market_snapshot"],
  sentiment: ["get_news", "fetch_stocktwits_messages", "fetch_reddit_posts"],
  news: ["get_news", "get_global_news", "get_insider_transactions", "get_macro_indicators", "get_prediction_markets"],
  fundamentals: ["get_fundamentals", "get_balance_sheet", "get_cashflow", "get_income_statement"],
};
const ORIGIN = {
  retrieved: ["Dato del fornitore", "accent"],
  calculated: ["Calcolato internamente", "outline"],
  ai: ["Interpretazione AI", "warn"],
};
const OUTCOME = { ok: ["Ricevuto", "ok"], empty: ["Nessun dato", "warn"], error: ["Errore", "bad"] };
const FIELD_LABELS = { "Executive Summary": "In sintesi", "Investment Thesis": "Tesi", "Price Target": "Target", "Time Horizon": "Orizzonte" };
const CATEGORY_IT = {
  market_data: "Dati di mercato", technical_indicators: "Indicatori tecnici", fundamentals: "Fondamentali",
  financial_statements: "Bilanci", news: "Notizie", insider: "Insider", economic: "Economia", social: "Sentiment social",
};

const safeUrl = (u) => (/^https?:\/\//i.test(String(u || "")) ? u : null);
const hostOf = (u) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return ""; } };

export async function mountRun(root, ctx, id, config) {
  const { ui, api, fmt } = ctx;
  const host = ui.h("div", { class: "page" });
  ui.render(root, host);
  let stopped = false;
  let pollTimer = null;
  let clockTimer = null;
  let signature = "";
  let activeTab = "report";
  let rec = null;
  let failures = 0;
  const head = ui.h("div", { class: "stack" });
  const body = ui.h("div");
  ui.render(host, head, body);

  const elapsedNode = ui.h("span", null, "");
  const clock = () => {
    if (!rec) return;
    const start = rec.started_at ? new Date(rec.started_at).getTime() : NaN;
    elapsedNode.textContent = isLive(rec) && Number.isFinite(start) ? fmt.seconds((Date.now() - start) / 1000) : fmt.seconds(rec.seconds);
  };

  function warningsOf(sources) {
    const tally = new Map();
    for (const s of sources || []) {
      if (s.status === "ok") continue;
      const key = `${s.tool}|${s.provider}|${s.status}`;
      const row = tally.get(key) || { ...s, n: 0 };
      row.n += 1;
      tally.set(key, row);
    }
    return [...tally.values()];
  }

  function drawHead() {
    const live = isLive(rec);
    const stages = rec.stages || (config && config.stages) || [];
    const step = rec.status === "done" ? stages.length : Number.isFinite(rec.step) ? rec.step : 0;
    const warnings = warningsOf(rec.sources);
    const profile = profileLabel(config, rec.profile);
    const execution = ui.card({
      title: "Esecuzione",
      actions: statusPill(ui, rec.status),
      body: ui.h("div", { class: "stack" },
        facts(ui, [
          ["ID esecuzione", ui.h("code", null, rec.id)],
          ["Titolo", `${rec.ticker} (${rec.asset_type === "crypto" ? "cripto" : "azione/ETF"})`],
          ["Flusso di ricerca", `${profile}${rec.models ? " · " + rec.models.replaceAll(";", ", ") : ""}`],
          ["Avvio", rec.started_at ? fmt.dateTime(rec.started_at) : null],
          ["Fine", rec.finished_at ? fmt.dateTime(rec.finished_at) : null],
          ["Durata", elapsedNode],
          ["Fase", rec.stage || STATUS_IT[rec.status]],
          ["Costo stimato dell'API", rec.status === "done" || rec.status === "error" ? usdOrNA(fmt, rec.cost_usd) : null],
          ["Token", rec.tokens_in || rec.tokens_out ? `${fmt.int(rec.tokens_in)} in · ${fmt.int(rec.tokens_out)} out` : null],
        ]),
        stages.length ? ui.steps(stages, step, { error: rec.status === "error" }) : null,
        live ? (() => { const bar = ui.progress({ label: "Esecuzione in corso" }); bar.indeterminate(rec.stage || "In corso…"); return bar; })() : null,
        live ? ui.h("p", { class: "small muted" },
          "Il motore espone solo la fase in corso, non una percentuale: l'avanzamento è per fasi. ",
          "Una ricerca non si può annullare e le altre restano in coda (una alla volta).") : null,
        rec.status === "error" ? ui.notice("bad", `La ricerca si è interrotta: ${rec.error || "errore sconosciuto"}`) : null,
        warnings.length ? ui.notice("warn", [
          ui.h("p", null, ui.h("b", null, "Dati non ricevuti da alcune fonti"), " (il motore prosegue senza):"),
          ui.h("ul", null, warnings.map((w) => ui.h("li", null,
            `${TOOL_LABEL[w.tool] || w.tool} · ${w.provider_label}: ${w.status === "error" ? "errore" : "nessun dato"}${w.n > 1 ? ` (${w.n} volte)` : ""}`,
            w.error ? ` - ${w.error}` : ""))),
        ]) : null),
    });
    const back = ui.h("a", { href: "#/ricerca" }, "← Nuova ricerca");
    ui.render(head,
      ui.pageHead({
        title: `${rec.ticker} · ricerca del ${fmt.date(rec.date)}`,
        subtitle: ui.h("span", null, "ID ", ui.h("code", null, rec.id)),
        actions: [back, rec.status === "done" ? ui.h("a", { href: `/api/agents/analyses/${encodeURIComponent(rec.id)}/report.md`, download: "" }, "Scarica il rapporto (.md)") : null],
      }),
      execution);
    clock();
  }

  // --------------------------------------------------------------- report

  function evidenceFor(key) {
    const tools = ANALYST_TOOLS[key];
    if (!tools) return null;
    const seen = [];
    for (const tool of tools) {
      const rows = (rec.sources || []).filter((s) => s.tool === tool);
      if (!rows.length) continue;
      const ok = rows.filter((s) => s.status === "ok").length;
      const bad = rows.length - ok;
      const providers = [...new Set(rows.map((s) => s.provider_label))].join(", ");
      seen.push(ui.h("li", null,
        ui.pill(bad && !ok ? "non ricevuto" : bad ? "in parte" : "ricevuto", bad && !ok ? "bad" : bad ? "warn" : "ok"),
        ` ${TOOL_LABEL[tool] || tool} · ${providers}`));
    }
    if (!seen.length) return ui.h("p", { class: "small muted" }, "Nessuna richiesta di dati tracciata per questo rapporto.");
    return ui.h("div", { class: "evidence" }, ui.h("div", { class: "small muted" }, "Dati su cui poggia (vedi la scheda Fonti):"), ui.h("ul", { class: "evidence-list" }, seen));
  }

  function reportPanel() {
    const html = rec.html || {};
    const labels = rec.labels || {};
    const pipeline = (config && config.pipeline) || [];
    const have = new Set(Object.keys(html));
    const out = [];
    out.push(ui.h("div", { class: "provenance" },
      ui.h("div", { class: "chips" },
        ui.pill(ORIGIN.retrieved[0], ORIGIN.retrieved[1]), ui.pill(ORIGIN.calculated[0], ORIGIN.calculated[1]), ui.pill(ORIGIN.ai[0], ORIGIN.ai[1])),
      ui.h("p", { class: "small muted" },
        "Tutto il testo dei rapporti qui sotto è scritto da modelli linguistici a partire dai dati raccolti: è interpretazione, non un fatto verificato. ",
        "L'origine di ogni dato (fornitore, orario di recupero, articoli) è nella scheda Fonti.")));
    if (rec.status === "done") {
      const f = rec.fields || {};
      const known = Object.keys(FIELD_LABELS).filter((k) => f[k]);
      out.push(ui.card({
        title: "Conclusione del Portfolio manager",
        subtitle: ui.h("span", null, ui.pill(ORIGIN.ai[0], ORIGIN.ai[1])),
        body: ui.h("div", { class: "decision" },
          ui.h("div", null, ui.h("span", { class: ["rating", RATING_CLASS[rec.rating] || "hold"] },
            RATING_IT[rec.rating] || rec.rating || fmt.NA, ui.h("small", null, rec.rating || ""))),
          known.map((k) => ui.h("p", null, ui.h("b", null, FIELD_LABELS[k] + ". "), f[k])),
          ui.h("div", { class: "meta" },
            ui.h("span", null, "Prezzo al momento della ricerca: ", ui.h("b", null, fmt.money(rec.price, rec.currency)))),
          ui.notice("info", "È un'opinione generata da modelli linguistici, che possono sbagliare: non è un ordine né una consulenza.")),
      }));
    }
    if (!have.size) {
      out.push(ui.empty(isLive(rec) ? "Nessun rapporto ancora" : "Nessun rapporto salvato",
        isLive(rec) ? "I primi rapporti compaiono man mano che gli analisti finiscono." : "Questa ricerca non ha prodotto rapporti.", null, { icon: "≡" }));
    }
    const groups = pipeline.length ? pipeline : [{ stage: "Rapporti", agents: Object.keys(html).map((k) => ({ key: k, label: labels[k] || k })) }];
    for (const g of groups) {
      const present = g.agents.filter((a) => have.has(a.key));
      if (!present.length) continue;
      out.push(ui.h("h3", { class: "report-stage" }, g.stage));
      out.push(ui.h("div", null, present.map((a) => ui.h("details", { class: "fold", open: a.key === "final" || undefined },
        ui.h("summary", null, a.label, " ", ui.pill(ORIGIN.ai[0], ORIGIN.ai[1])),
        ui.h("div", { class: "fold-body" }, evidenceFor(a.key), ui.h("div", { class: "md-body", html: html[a.key] }))))));
    }
    if (rec.position_text) {
      out.push(ui.h("details", { class: "fold" }, ui.h("summary", null, "Cosa è stato detto agli agenti sulla tua posizione"),
        ui.h("div", { class: "fold-body pre-text" }, rec.position_text)));
    }
    return ui.h("div", { class: "stack" }, out);
  }

  // --------------------------------------------------------------- sources

  function articlesNode(items) {
    if (!items || !items.length) return null;
    return ui.h("details", { class: "mini-fold" },
      ui.h("summary", null, `${items.length} articoli`),
      ui.h("ul", { class: "articles" }, items.map((a) => {
        const url = safeUrl(a.url);
        return ui.h("li", null,
          url ? ui.h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, a.title || url) : (a.title || "(senza titolo)"),
          ui.h("div", { class: "small muted" },
            [a.publisher || "editore n/d",
              a.published_at ? "pubblicato " + fmt.dateTime(a.published_at) : "data di pubblicazione non disponibile",
              url ? hostOf(url) : "link non disponibile"].join(" · ")));
      })));
  }

  function sourcesPanel() {
    const sources = rec.sources || [];
    if (!sources.length) {
      return ui.notice("info", isLive(rec)
        ? "Le fonti compaiono man mano che gli agenti richiedono dati."
        : "Per questa ricerca non è stato registrato nessun recupero di dati: o è precedente al tracciamento delle fonti, o il motore non ha richiesto dati esterni. I rapporti non cambiano.");
    }
    const byProvider = new Map();
    for (const s of sources) {
      const row = byProvider.get(s.provider) || { label: s.provider_label, ok: 0, empty: 0, error: 0, last: "" };
      row[s.status] = (row[s.status] || 0) + 1;
      if (!row.last || s.requested_at > row.last) row.last = s.requested_at;
      byProvider.set(s.provider, row);
    }
    const summary = ui.table({
      label: "Fornitori usati in questa ricerca", empty: "Nessun fornitore.",
      columns: [
        { key: "label", label: "Fornitore" },
        { key: "ok", label: "Ricevuti", num: true },
        { key: "empty", label: "Senza dati", num: true },
        { key: "error", label: "Errori", num: true },
        { key: "last", label: "Ultimo recupero", render: (r) => (r.last ? fmt.dateTime(r.last) : fmt.NA) },
      ],
      rows: [...byProvider.values()],
    });
    const detail = ui.table({
      label: "Recuperi di dati", empty: "Nessun recupero.",
      columns: [
        { key: "seq", label: "#", num: true },
        { key: "origin", label: "Origine", render: (s) => ui.pill(...ORIGIN[s.kind] || ORIGIN.retrieved) },
        { key: "provider_label", label: "Fornitore", render: (s) => {
          const url = safeUrl(s.reference_url);
          return url ? ui.h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, s.provider_label) : s.provider_label;
        } },
        { key: "tool", label: "Dato", render: (s) => ui.h("div", null, TOOL_LABEL[s.tool] || s.tool,
          ui.h("div", { class: "small muted" }, CATEGORY_IT[s.category] || s.category)) },
        { key: "args", label: "Richiesta", render: (s) => ui.h("span", { class: "small" }, Object.entries(s.args || {}).map(([k, v]) => `${k}: ${v}`).join(" · ")) },
        { key: "status", label: "Esito", render: (s) => ui.h("div", null, ui.pill(...(OUTCOME[s.status] || ["n/d", "na"])),
          s.error ? ui.h("div", { class: "small muted" }, s.error) : null, articlesNode(s.items)) },
        { key: "requested_at", label: "Recuperato il", render: (s) => ui.h("div", null, fmt.dateTime(s.requested_at),
          ui.h("div", { class: "small muted" }, `${s.duration_s} s${s.as_of ? " · dati fino al " + fmt.date(s.as_of) : ""}`)) },
      ],
      rows: sources,
    });
    const ai = (rec.models || "").split(";").filter(Boolean);
    return ui.h("div", { class: "stack" },
      ui.h("p", { class: "small muted" }, "Un recupero = una richiesta a un fornitore fatta dal motore durante questa ricerca. ",
        "L'orario è quello del recupero; la data di pubblicazione c'è solo quando il fornitore la fornisce."),
      summary, detail,
      ui.h("div", { class: "notice info" }, ui.h("div", { class: "notice-body" },
        ui.pill(ORIGIN.ai[0], ORIGIN.ai[1]), ` I rapporti degli agenti${ai.length ? " sono scritti da " + ai.join(", ") : ""}. `,
        "Citano e interpretano i dati sopra: non sono una fonte esterna e non vanno letti come fatti verificati.")));
  }

  function drawBody() {
    const reportsLen = Object.values(rec.reports || {}).reduce((n, t) => n + String(t).length, 0);
    const sig = [rec.status, reportsLen, (rec.sources || []).length].join("|");
    if (sig === signature) return;
    signature = sig;
    ui.render(body, ui.tabs([
      { key: "report", label: "Rapporto", render: () => reportPanel() },
      { key: "fonti", label: `Fonti (${(rec.sources || []).length})`, render: () => sourcesPanel() },
    ], { active: activeTab, onChange: (k) => { activeTab = k; }, label: "Rapporto e fonti" }));
  }

  async function tick() {
    if (stopped) return;
    try {
      rec = await api.get(`/api/agents/analyses/${encodeURIComponent(id)}`, undefined, { signal: ctx.signal });
      failures = 0;
      drawHead();
      drawBody();
    } catch (err) {
      if (stopped || err.code === "aborted") return;
      if (!rec) {
        ui.render(head, ui.errorCard(err, { title: "Ricerca non disponibile", onRetry: () => tick() }));
        return;
      }
      failures += 1;
      ui.toast(`Non riesco ad aggiornare lo stato (${err.message}). Riprovo…`, { tone: "warn" });
    }
    if (!stopped && (!rec || isLive(rec))) pollTimer = setTimeout(tick, failures > 2 ? POLL_MS * 3 : POLL_MS);
  }

  clockTimer = setInterval(clock, 1000);
  await tick();
  return () => {
    stopped = true;
    clearTimeout(pollTimer);
    clearInterval(clockTimer);
  };
}
