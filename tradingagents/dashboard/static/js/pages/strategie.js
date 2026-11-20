// Page "strategie": try a trading rule on past prices next to buy-and-hold, then test its parameters out of sample.
import { chart, csvDownload, jobError, metricsTable, notes, runJob, tableRows } from "../pagekit.js";

export const meta = { key: "strategie", title: "Strategie" };

const CHOICE_LABELS = { none: "Mai", monthly: "Ogni mese", quarterly: "Ogni trimestre", yearly: "Ogni anno" };
const METRICS = [["sharpe", "Indice di Sharpe"], ["sortino", "Indice di Sortino"], ["cagr", "Rendimento annuo"], ["calmar", "Rendimento su ribasso"], ["max_drawdown", "Ribasso massimo"]];
const SIDE = { buy: "Acquisto", sell: "Vendita" };
const DEFAULT_MULTI = "SPY,QQQ,TLT,GLD";

export async function mount(root, ctx) {
  const { ui, api, fmt } = ctx;
  const q = ctx.query;
  const disposers = [];
  const pct = (x) => fmt.pct(x, { signed: true });
  const form = ui.h("div", { class: "stack" });
  const out = ui.h("div", { class: "stack" });
  const sweepBox = ui.h("div", { class: "stack" });
  ui.render(root, ui.h("div", { class: "page" },
    ui.pageHead({ title: "Strategie", subtitle: "Prova una regola di acquisto e vendita sui prezzi passati, sempre accanto al semplice comprare e tenere e con i costi inclusi." }),
    ui.card({ body: form }), out, sweepBox));
  ui.render(form, ui.skeleton({ lines: 4 }));

  let registry;
  try {
    registry = (await api.get("/api/strategies", undefined, { signal: ctx.signal })).strategies;
  } catch (err) {
    if (!ctx.signal.aborted) ui.render(form, ui.errorCard(err, { onRetry: ctx.retry }));
    return () => {};
  }
  const byKey = Object.fromEntries(registry.map((s) => [s.key, s]));
  let current = byKey[q.get("s")] ? q.get("s") : "sma_trend";
  const saved = {};
  for (const part of (q.get("p") || "").split(",")) { const [k, v] = part.split(":"); if (k && v !== undefined) saved[k] = v; }

  const strategy = ui.select(registry.map((s) => [s.key, `${s.label}${s.scope === "multi" ? " (più titoli)" : ""}`]), current, { onChange: () => { current = strategy.value; drawForm(); } });
  const start = ui.h("input", { type: "date", value: q.get("dal") || "" });
  const benchmark = ui.h("input", { type: "text", value: q.get("bench") || "", placeholder: "facoltativo, es. SWDA.MI" });
  const fees = ui.h("input", { type: "checkbox", checked: q.get("costi") !== "0" });
  const tax = ui.number({ value: q.get("tasse") || "", min: 0, max: 60, placeholder: "0" });
  let single = (q.get("t") || ctx.state.ticker || "SPY").split(",")[0].toUpperCase();
  let multi = (q.get("t") && q.get("t").includes(",") ? q.get("t") : DEFAULT_MULTI).split(",").filter(Boolean);
  let controls = {};
  let tickersOf = () => [single];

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
      tickers = ui.field("Titoli tra cui la regola sceglie", list);
    } else {
      const input = ui.h("input", { type: "text", value: single, spellcheck: "false", "aria-label": "Ticker" });
      input.addEventListener("input", () => { single = input.value.trim().toUpperCase(); });
      tickersOf = () => [single];
      tickers = ui.field("Titolo", input, "un solo ticker, es. SPY o ENI.MI");
    }
    ui.render(form,
      ui.grid(2, ui.field("Regola", strategy), tickers),
      ui.h("p", { class: "small" }, s.description),
      s.params.length ? ui.grid(4, ...s.params.map((p) => ui.field(p.label, controls[p.name], p.max !== null && p.max <= 1 ? "frazione: 0,10 = 10%" : undefined))) : null,
      ui.grid(4, ui.field("Dal", start), ui.field(ui.term("benchmark", "Indice di confronto"), benchmark), ui.field("Tasse sui guadagni (%)", tax, "stima: in Italia 26"),
        ui.field("Commissioni", ui.h("label", { class: "row small" }, fees, "applica i costi del broker"))),
      ui.h("div", { class: "btn-row" }, ui.button("Prova la regola", { primary: true, onClick: run })));
    drawSweep();
  }

  const baseBody = () => {
    const body = { key: current, tickers: tickersOf(), fees: fees.checked };
    if (start.value) body.start = start.value;
    return body;
  };

  async function run() {
    disposers.splice(0).forEach((fn) => fn());
    const p = params();
    ctx.setQuery({ s: current, t: tickersOf().join(","), p: Object.entries(p).filter(([, v]) => v !== "").map(([k, v]) => `${k}:${v}`).join(",") || null, dal: start.value || null, bench: benchmark.value.trim() || null, costi: fees.checked ? null : "0", tasse: tax.value || null });
    ui.render(out, ui.card({ body: ui.skeleton({ lines: 6, block: true }) }));
    try {
      const body = { ...baseBody(), params: p };
      if (benchmark.value.trim()) body.benchmark = benchmark.value.trim();
      if (Number.isFinite(tax.numberValue)) body.tax_rate = tax.numberValue / 100;
      draw(await api.post("/api/strategies/backtest", body, { signal: ctx.signal, timeout: 180000 }));
    } catch (err) { if (!ctx.signal.aborted) ui.render(out, ui.errorCard(err, { compact: true, onRetry: run })); }
  }

  function draw(r) {
    const m = r.metrics, b = r.baseline_metrics, bm = r.benchmark_metrics;
    const cur = r.currency;
    const money = (x) => fmt.money(x, cur, 0);
    const boxes = Object.fromEntries(["eq", "dd", "price", "w"].map((k) => [k, ui.h("div")]));
    const trades = tableRows(r.trades);
    const hold = "Compra e tieni";
    const tradeColumns = [
      { key: "date", label: "Data", format: (v) => fmt.date(v) }, { key: "ticker", label: "Titolo" },
      { key: "side", label: "Operazione", render: (x) => ui.pill(SIDE[x.side] || x.side, x.side === "buy" ? "ok" : "warn") },
      { key: "units", label: "Quantità", num: true, format: (v) => fmt.num(v, 2) }, { key: "price", label: "Prezzo", num: true, format: (v) => fmt.num(v, 2) },
      { key: "notional", label: "Controvalore", num: true, format: (v) => money(v) }, { key: "fee", label: "Costi", num: true, format: (v) => fmt.num(v, 2) },
      { key: "tax", label: "Tasse", num: true, format: (v) => fmt.num(v, 2) }];
    ui.render(out,
      ui.notice(r.beat_baseline ? "ok" : "warn", r.beat_baseline
        ? `Su questo storico la regola «${r.label}» ha fatto meglio del comprare e tenere dopo i costi: ${pct(m.cagr)} l'anno contro ${pct(b.cagr)}. È un risultato sul passato: verificalo qui sotto su un periodo non usato per scegliere i parametri.`
        : `Su questo storico la regola «${r.label}» NON ha battuto il comprare e tenere dopo i costi: ${pct(m.cagr)} l'anno contro ${pct(b.cagr)}. In cambio il ribasso massimo è stato ${fmt.pct(m.max_drawdown)} contro ${fmt.pct(b.max_drawdown)}.`),
      ui.stats([
        { label: "Valore finale", value: money(m.final_value), sub: `partendo da ${money(m.invested)}` },
        { label: "Rendimento annuo", term: "cagr", value: pct(m.cagr), sub: `${hold}: ${pct(b.cagr)}`, tone: m.cagr >= b.cagr ? "up" : "down" },
        { label: "Ribasso massimo", term: "max_drawdown", value: fmt.pct(m.max_drawdown), sub: `${hold}: ${fmt.pct(b.max_drawdown)}` },
        { label: "Indice di Sharpe", term: "sharpe", value: fmt.num(m.sharpe, 2), sub: `${hold}: ${fmt.num(b.sharpe, 2)}` },
        { label: "Tempo investito", value: fmt.pct(r.exposure, { digits: 0 }), sub: "il resto in liquidità" },
        { label: "Ordini e costi", term: "commissione", value: fmt.int(r.trades_total), sub: `costi ${money((m.fees || 0) + (m.taxes || 0))}` },
      ]),
      ui.card({ title: "Crescita di 1 investito", subtitle: `Dal ${fmt.date(m.start)} al ${fmt.date(m.end)}, in ${cur}, costi inclusi`, body: boxes.eq }),
      r.price ? ui.card({ title: `Prezzo di ${r.tickers[0]} con gli ordini della regola`, subtitle: "Triangoli verdi: acquisti. Triangoli rossi: vendite.", body: boxes.price }) : null,
      ui.grid(2, ui.card({ title: "Distanza dal massimo", body: boxes.dd }),
        ui.card({ title: r.tickers.length > 1 ? "Pesi nel tempo" : "Quota investita nel tempo", body: boxes.w })),
      ui.card({ title: "Confronto", body: metricsTable(ctx, [{ label: r.label, metrics: m }, { label: hold, metrics: b }, bm ? { label: benchmark.value.trim().toUpperCase(), metrics: bm } : null]) }),
      ui.card({ title: `Ordini (${fmt.int(r.trades_total)})`, subtitle: r.trades_truncated ? "Sono mostrati solo i più recenti" : "",
        actions: ui.button("Scarica CSV", { small: true, onClick: () => csvDownload(`ordini_${r.key}.csv`, tradeColumns.map((c) => ({ key: c.key, label: c.label })), trades) }),
        body: ui.table({ columns: tradeColumns, rows: trades, sort: { key: "date", dir: "desc" }, maxHeight: 360, empty: "La regola non ha mai operato in questo periodo." }) }),
      notes(ctx, r.notes));
    const eq = [{ name: r.label, dates: r.twr.dates, values: r.twr.values }, { name: hold, dates: r.baseline_twr.dates, values: r.baseline_twr.values }];
    if (r.benchmark_twr) eq.push({ name: benchmark.value.trim().toUpperCase(), dates: r.benchmark_twr.dates, values: r.benchmark_twr.values });
    chart(ctx, boxes.eq, "line", { series: eq, yFormat: (x) => fmt.num(x, 2), scale: "log", height: 320, label: "Crescita di 1 investito: regola contro comprare e tenere" }, disposers);
    chart(ctx, boxes.dd, "line", { series: [{ name: r.label, dates: r.drawdown.dates, values: r.drawdown.values }, { name: hold, dates: r.baseline_drawdown.dates, values: r.baseline_drawdown.values }], yFormat: "pct", baseline: 0, height: 240, label: "Distanza dal massimo precedente" }, disposers);
    chart(ctx, boxes.w, "line", { series: r.weights.columns.map((c) => ({ name: c, dates: r.weights.dates, values: r.weights.data[c] })), yFormat: "pct0", height: 240, label: "Quota del capitale investita in ogni titolo" }, disposers);
    if (r.price && ctx.charts && ctx.charts.TimeChart) {
      try {
        const tc = new ctx.charts.TimeChart(boxes.price, { height: 340, panes: [{ id: "main", weight: 1 }], preset: "MAX", label: `Prezzo di ${r.tickers[0]} con acquisti e vendite` });
        const known = new Set(r.price.dates);
        const shown = trades.filter((t) => known.has(t.date)).slice(-400);
        tc.setData({ dates: r.price.dates, panes: { main: { series: [{ type: "line", values: r.price.values, name: r.tickers[0] }], format: (x) => fmt.num(x, 2) } },
          markers: shown.map((t) => ({ date: t.date, pane: "main", kind: t.side === "buy" ? "buy" : "sell", label: t.side === "buy" ? "A" : "V", text: `${SIDE[t.side] || t.side} a ${fmt.num(t.price, 2)}` })) });
        disposers.push(() => tc.destroy());
      } catch (err) { console.warn(err); ui.render(boxes.price, ui.chartPlaceholder()); }
    }
  }

  // ---------------------------------------------------------------- parameter sweep
  function suggestions(p) {
    const d = Number(p.default);
    const clamp = (x) => Math.min(p.max, Math.max(p.min, x));
    const round = (x) => (p.step >= 1 ? Math.round(x) : Math.round(x * 100) / 100);
    return [...new Set([0.5, 0.75, 1, 1.25, 1.5].map((k) => round(clamp(d * k))))].join(", ");
  }
  function drawSweep() {
    const s = byKey[current];
    const numeric = s.params.filter((p) => !(p.choices && p.choices.length) && p.min !== null);
    if (!numeric.length) { ui.clear(sweepBox); return; }
    const inputs = Object.fromEntries(numeric.map((p) => [p.name, ui.h("input", { type: "text", value: suggestions(p), "aria-label": `Valori da provare per ${p.label}` })]));
    const metric = ui.select(METRICS, "sharpe");
    const result = ui.h("div", { class: "stack" });
    const go = async () => {
      const grid = {};
      for (const p of numeric) {
        const values = inputs[p.name].value.split(/[;,\s]+/).map((x) => parseFloat(x.replace(",", "."))).filter(Number.isFinite);
        if (values.length) grid[p.name] = values;
      }
      try {
        const r = await runJob(result, ctx, "/api/strategies/sweep", { ...baseBody(), grid, metric: metric.value }, "Provo le combinazioni di parametri");
        const key = r.metric;
        const isPct = key === "cagr" || key === "max_drawdown";
        const show = (x) => (isPct ? fmt.pct(x, { signed: true }) : fmt.num(x, 2));
        const label = (row) => Object.entries(row.params).map(([k, v]) => `${k}=${v}`).join(", ");
        const box = ui.h("div");
        ui.render(result,
          ui.notice(r.rank_correlation > 0.3 && r.best_train.beat_baseline_test ? "ok" : "warn", r.verdict),
          ui.h("p", { class: "small muted" }, `${fmt.int(r.n_trials)} combinazioni provate${r.truncated ? ` (su ${fmt.int(r.n_combinations)}: le altre sono state tagliate)` : ""}. Addestramento dal ${fmt.date(r.windows.train_start)} al ${fmt.date(r.windows.train_end)}, prova dal ${fmt.date(r.windows.test_start)} al ${fmt.date(r.windows.test_end)}.`),
          box,
          ui.table({ columns: [
            { key: "rank_train", label: "Posto in addestramento", num: true }, { key: "rank_test", label: "Posto in prova", num: true },
            { key: "params", label: "Parametri", value: label, render: (x) => label(x) },
            { key: "train", label: "Addestramento", num: true, value: (x) => x.train[key], format: (v, x) => show(x.train[key]) },
            { key: "test", label: "Prova", num: true, value: (x) => x.test[key], format: (v, x) => show(x.test[key]) },
            { key: "ret", label: "Rendimento in prova", num: true, value: (x) => x.test.total_return, format: (v, x) => pct(x.test.total_return) },
            { key: "dd", label: "Ribasso max in prova", num: true, value: (x) => x.test.max_drawdown, format: (v, x) => fmt.pct(x.test.max_drawdown) }],
            rows: r.rows, sort: { key: "rank_train", dir: "asc" }, maxHeight: 380,
            caption: `Compra e tieni nel periodo di prova: ${show(r.baseline.test[key])} (rendimento ${pct(r.baseline.test.total_return)}, ribasso massimo ${fmt.pct(r.baseline.test.max_drawdown)}).` }));
        chart(ctx, box, "scatter", { points: r.rows.map((x) => ({ x: x.train[key], y: x.test[key], label: label(x), group: "Combinazioni di parametri" })),
          highlight: [{ x: r.baseline.train[key], y: r.baseline.test[key], label: "Compra e tieni" }],
          xLabel: "Addestramento", yLabel: "Prova", xFormat: isPct ? "pct" : (x) => fmt.num(x, 2), yFormat: isPct ? "pct" : (x) => fmt.num(x, 2), height: 320, label: "Risultato in addestramento contro risultato in prova" }, disposers);
      } catch (err) { jobError(result, ctx, err); }
    };
    ui.render(sweepBox, ui.card({ title: "La prova onesta dei parametri", subtitle: "I parametri si scelgono sulla prima parte della storia e si giudicano sulla parte successiva, che la regola non ha mai visto",
      body: ui.h("div", { class: "stack" },
        ui.grid(4, ...numeric.map((p) => ui.field(p.label, inputs[p.name], "valori separati da virgola")), ui.field("Misura", metric)),
        ui.h("div", { class: "btn-row" }, ui.button("Prova i parametri", { primary: true, onClick: go })), result) }));
    if (q.get("auto") === "2") go();
  }

  drawForm();
  if (q.get("auto")) run();
  return () => disposers.forEach((fn) => fn());
}
