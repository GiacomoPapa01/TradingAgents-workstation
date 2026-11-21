// Page "backtest": pick one of your rules and the tickers, fetch their price series, run it on the past.
import { jobError, runJob } from "../pagekit.js";
import { drawData, drawReport, drawSweep } from "./backtest_view.js";

export const meta = { key: "backtest", title: "Backtest" };

const CHOICE_LABELS = { none: "Mai", monthly: "Ogni mese", quarterly: "Ogni trimestre", yearly: "Ogni anno" };
const DEFAULT_MULTI = "SPY,QQQ,TLT,GLD";

export async function mount(root, ctx) {
  const { ui, api } = ctx;
  const q = ctx.query;
  const disposers = [];
  const form = ui.h("div", { class: "stack" });
  const filesBox = ui.h("div", { class: "stack" });
  const dataBox = ui.h("div", { class: "stack" });
  const out = ui.h("div", { class: "stack" });
  const saveBox = ui.h("div", { class: "stack" });
  const sweepBox = ui.h("div", { class: "stack" });
  ui.render(root, ui.h("div", { class: "page" },
    ui.pageHead({ title: "Backtest", subtitle: "Scegli una regola (tua o pronta) e i titoli: la pagina scarica le serie storiche dei prezzi che mancano e prova la regola sul passato, con i costi, accanto al comprare e tenere." }),
    ui.card({ title: "Regola e dati", body: form }), filesBox, dataBox, out, saveBox, sweepBox));
  ui.render(form, ui.skeleton({ lines: 4 }));

  let registry, folder = "", loadErrors = [], savedRows = [];
  try {
    const [reg, saved] = await Promise.all([
      api.get("/api/strategies", undefined, { signal: ctx.signal }),
      api.get("/api/strategies/saved", undefined, { signal: ctx.signal }),
    ]);
    registry = reg.strategies; folder = reg.folder; loadErrors = reg.errors || []; savedRows = saved.strategies;
  } catch (err) {
    if (!ctx.signal.aborted) ui.render(form, ui.errorCard(err, { onRetry: ctx.retry }));
    return () => {};
  }
  const byKey = Object.fromEntries(registry.map((s) => [s.key, s]));
  let editing = savedRows.find((x) => x.id === q.get("id") && byKey[x.key]) || null;

  // The starting values: the saved strategy being edited, else the address, else sensible defaults.
  let current = editing ? editing.key : (byKey[q.get("s")] ? q.get("s") : "sma_trend");
  const saved = {};
  if (editing) Object.entries(editing.params).forEach(([k, v]) => { saved[k] = String(v); });
  else for (const part of (q.get("p") || "").split(",")) { const [k, v] = part.split(":"); if (k && v !== undefined) saved[k] = v; }
  const fromAddress = (q.get("t") || "").split(",").filter(Boolean);
  const initialTickers = editing ? editing.tickers : fromAddress;
  let single = (initialTickers[0] || ctx.state.ticker || "SPY").toUpperCase();
  let multi = initialTickers.length > 1 ? initialTickers.slice() : DEFAULT_MULTI.split(",");

  const strategy = ui.select(registry.map((s) => [s.key, `${s.label}${s.source ? " · tua" : ""}${s.scope === "multi" ? " (più titoli)" : ""}`]), current, { onChange: () => { current = strategy.value; drawForm(); } });
  const start = ui.h("input", { type: "date", value: q.get("dal") || "" });
  const end = ui.h("input", { type: "date", value: q.get("al") || "" });
  const capital = ui.number({ value: q.get("cap") || "", min: 1, max: 1e9, step: 1000, placeholder: "come nel tuo profilo" });
  const benchmark = ui.h("input", { type: "text", value: q.get("bench") || "", placeholder: "facoltativo, es. SWDA.MI" });
  const fees = ui.h("input", { type: "checkbox", checked: q.get("costi") !== "0" });
  const tax = ui.number({ value: q.get("tasse") || "", min: 0, max: 60, placeholder: "0" });
  const saveName = ui.h("input", { type: "text", maxlength: "60", placeholder: "es. Momentum ETF", "aria-label": "Nome della strategia", value: editing ? editing.name : "" });
  const budget = ui.number({ value: editing ? editing.budget_usd : 1000, min: 1, max: 1e9, step: 100 });
  let controls = {};
  let tickersOf = () => [single];
  let lastRun = null;

  function paramControl(p) {
    const value = saved[p.name] !== undefined ? saved[p.name] : p.default;
    if (p.choices && p.choices.length) return ui.select(p.choices.map((c) => [c, CHOICE_LABELS[c] || c]), value);
    if (p.min === null && p.max === null) return ui.h("input", { type: "text", value: value || "", placeholder: "es. TLT" });
    return ui.number({ value, min: p.min, max: p.max, step: p.step });
  }
  const paramValue = (p, el) => {
    if (el.tagName === "SELECT") return el.value;
    if (p.min === null && p.max === null) return el.value.trim().toUpperCase();
    return Number.isFinite(el.numberValue) ? el.numberValue : p.default;
  };
  const params = () => Object.fromEntries(byKey[current].params.map((p) => [p.name, paramValue(p, controls[p.name])]));

  function drawForm() {
    const s = byKey[current];
    controls = Object.fromEntries(s.params.map((p) => [p.name, paramControl(p)]));
    let tickers;
    if (s.scope === "multi") {
      const list = ui.tickerList({ value: multi, onChange: (v) => { multi = v; } });
      tickersOf = () => list.getValue();
      tickers = ui.field("Titoli tra cui la regola sceglie", list, "i prezzi mancanti vengono scaricati da Yahoo Finance");
    } else {
      const input = ui.h("input", { type: "text", value: single, spellcheck: "false", "aria-label": "Ticker" });
      input.addEventListener("input", () => { single = input.value.trim().toUpperCase(); });
      tickersOf = () => [single];
      tickers = ui.field("Titolo", input, "un solo ticker, es. SPY o ENI.MI: i prezzi mancanti vengono scaricati da Yahoo Finance");
    }
    ui.render(form,
      ui.grid(2, ui.field("Regola", strategy), tickers),
      ui.h("p", { class: "small" }, s.description, s.source ? ui.h("span", { class: "muted" }, ` (file ${s.source})`) : null),
      s.params.length ? ui.grid(4, ...s.params.map((p) => ui.field(p.label, controls[p.name], p.max !== null && p.max <= 1 ? "frazione: 0,10 = 10%" : undefined))) : null,
      ui.grid(4, ui.field("Dal", start, "vuoto = dall'inizio dei prezzi"), ui.field("Al", end, "vuoto = fino a oggi"),
        ui.field("Capitale iniziale", capital), ui.field(ui.term("benchmark", "Indice di confronto"), benchmark)),
      ui.grid(4, ui.field("Tasse sui guadagni (%)", tax, "stima: in Italia 26"),
        ui.field("Commissioni", ui.h("label", { class: "row small" }, fees, "applica i costi del broker"))),
      ui.h("div", { class: "btn-row" }, ui.button("Esegui il backtest", { primary: true, onClick: run })));
    [dataBox, out, saveBox, sweepBox].forEach((b) => ui.clear(b));
    lastRun = null;
  }

  // ---------------------------------------------------------------- your own rule files
  function drawFiles() {
    const own = registry.filter((s) => s.source);
    const reload = async () => {
      try { await api.post("/api/strategies/reload", {}, { signal: ctx.signal }); ctx.retry(); } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    };
    ui.render(filesBox, ui.card({
      title: "Le tue regole", subtitle: own.length ? `${own.length} caricate dalla cartella ${folder}` : `Nessuna ancora: la cartella è ${folder}`,
      actions: ui.button("Rileggi i file", { small: true, onClick: reload, title: "Dopo aver salvato una modifica ai file nella cartella" }),
      body: ui.h("div", { class: "stack" },
        loadErrors.map((e) => ui.notice("bad", `Il file ${e.file} non si carica: ${e.error}`)),
        ui.h("p", { class: "small muted" }, "Per una regola tua copia esempio_momentum.py nella cartella, cambiala e premi «Rileggi i file»: compare nell'elenco delle regole con i suoi parametri.")),
    }));
  }

  // ---------------------------------------------------------------- run
  const baseBody = () => {
    const body = { key: current, tickers: tickersOf(), fees: fees.checked };
    if (start.value) body.start = start.value;
    if (end.value) body.end = end.value;
    if (Number.isFinite(capital.numberValue)) body.initial = capital.numberValue;
    if (benchmark.value.trim()) body.benchmark = benchmark.value.trim();
    if (Number.isFinite(tax.numberValue)) body.tax_rate = tax.numberValue / 100;
    return body;
  };

  async function run() {
    disposers.splice(0).forEach((fn) => fn());
    [dataBox, saveBox, sweepBox].forEach((b) => ui.clear(b));
    const p = params();
    ctx.setQuery({ s: current, t: tickersOf().join(","), p: Object.entries(p).filter(([, v]) => v !== "").map(([k, v]) => `${k}:${v}`).join(",") || null,
      dal: start.value || null, al: end.value || null, cap: capital.value || null, bench: benchmark.value.trim() || null, costi: fees.checked ? null : "0", tasse: tax.value || null, id: editing ? editing.id : null });
    try {
      const r = await runJob(out, ctx, "/api/backtest/run", { ...baseBody(), params: p }, "Scarico i prezzi e provo la regola");
      if (ctx.signal.aborted) return;
      lastRun = { params: p, tickers: tickersOf(), key: current };
      drawData(ctx, dataBox, r.data);
      drawReport(ctx, out, r, { benchmarkLabel: benchmark.value.trim().toUpperCase(), disposers });
      drawSave();
      drawSweep(ctx, sweepBox, byKey[current], () => ({ ...baseBody(), params: p }), disposers, { auto: q.get("auto") === "2" });
    } catch (err) { jobError(out, ctx, err); }
  }

  // ---------------------------------------------------------------- keep it
  async function save() {
    try {
      const row = await api.post("/api/strategies/saved", { id: editing ? editing.id : undefined, name: saveName.value, key: lastRun.key, tickers: lastRun.tickers, params: lastRun.params, budget_usd: budget.numberValue }, { signal: ctx.signal });
      editing = row;
      ui.toast(`Strategia «${row.name}» salvata.`);
      drawSave();
    } catch (err) { ui.toast(err.message, { tone: "bad", timeout: 8000 }); }
  }
  function drawSave() {
    ui.render(saveBox, ui.card({
      title: "Tieni questa strategia", subtitle: "Salvala con un nome e il budget che le assegni: poi da «Strategie» la trasformi negli ordini per eToro.",
      body: ui.h("div", { class: "stack" },
        ui.grid(3, ui.field("Nome", saveName, editing ? `modifichi «${editing.name}»` : "per ritrovarla in «Strategie»"),
          ui.field("Budget in dollari", budget, "quanto assegni a questa strategia su eToro"),
          ui.h("div", { class: "btn-row", style: "align-self:end" }, ui.button(editing ? "Aggiorna la strategia salvata" : "Salva la strategia", { primary: true, onClick: save }))),
        editing ? ui.h("a", { class: "btn small", href: "#/strategie" }, "Vai a Le mie strategie") : null),
    }));
  }

  drawForm();
  drawFiles();
  if (q.get("auto")) run();
  return () => disposers.forEach((fn) => fn());
}
