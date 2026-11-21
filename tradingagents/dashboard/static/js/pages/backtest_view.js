// How a backtest is shown: figures, charts, orders table and the honest parameter test.
import { chart, csvDownload, jobError, metricsTable, notes, runJob, tableRows } from "../pagekit.js";

export const METRICS = [["sharpe", "Indice di Sharpe"], ["sortino", "Indice di Sortino"], ["cagr", "Rendimento annuo"], ["calmar", "Rendimento su ribasso"], ["max_drawdown", "Ribasso massimo"]];
const SIDE = { buy: "Acquisto", sell: "Vendita" };
const STATUS_TONE = { "scaricato ora": "ok", "già sul disco": "", "non riuscito": "bad" };

/** The price series that were used: where each one comes from, how far it goes, what limits the window. */
export function drawData(ctx, box, data) {
  const { ui, fmt } = ctx;
  const w = data.window;
  ui.render(box, ui.card({
    title: "Serie storiche usate",
    subtitle: `Periodo comune dal ${fmt.date(w.start)} al ${fmt.date(w.end)}: ${fmt.int(w.days)} giorni di borsa, prezzi in ${data.currency} corretti per i dividendi`,
    body: ui.h("div", { class: "stack" },
      ui.table({ columns: [
        { key: "ticker", label: "Titolo", render: (r) => ui.h("a", { href: `#/grafici/${encodeURIComponent(r.ticker)}` }, r.ticker) },
        { key: "first", label: "Prezzi dal", format: (v) => (v ? fmt.date(v) : fmt.NA) },
        { key: "last", label: "Al", format: (v) => (v ? fmt.date(v) : fmt.NA) },
        { key: "rows", label: "Giorni", num: true, format: (v) => fmt.int(v) },
        { key: "status", label: "Stato", render: (r) => ui.pill(r.status, r.status.includes("non riuscito") ? "warn" : STATUS_TONE[r.status] || "") }],
      rows: data.rows, empty: "Nessun dato." }),
      data.notes.map((t) => ui.notice("info", t)),
      data.rows.some((r) => r.status.includes("non riuscito"))
        ? ui.notice("warn", "Per qualche titolo l'aggiornamento da Yahoo non è riuscito: il test usa i prezzi già sul disco, che potrebbero non arrivare a oggi.") : null),
  }));
}

/** The result of one backtest: verdict, figures, charts, comparison table and orders. */
export function drawReport(ctx, out, r, { benchmarkLabel, disposers }) {
  const { ui, fmt } = ctx;
  const m = r.metrics, b = r.baseline_metrics, bm = r.benchmark_metrics;
  const cur = r.currency;
  const pct = (x) => fmt.pct(x, { signed: true });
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
    ui.card({ title: "Confronto", body: metricsTable(ctx, [{ label: r.label, metrics: m }, { label: hold, metrics: b }, bm ? { label: benchmarkLabel, metrics: bm } : null]) }),
    ui.card({ title: `Ordini (${fmt.int(r.trades_total)})`, subtitle: r.trades_truncated ? "Sono mostrati solo i più recenti" : "",
      actions: ui.button("Scarica CSV", { small: true, onClick: () => csvDownload(`ordini_${r.key}.csv`, tradeColumns.map((c) => ({ key: c.key, label: c.label })), trades) }),
      body: ui.table({ columns: tradeColumns, rows: trades, sort: { key: "date", dir: "desc" }, maxHeight: 360, empty: "La regola non ha mai operato in questo periodo." }) }),
    notes(ctx, r.notes));
  const eq = [{ name: r.label, dates: r.twr.dates, values: r.twr.values }, { name: hold, dates: r.baseline_twr.dates, values: r.baseline_twr.values }];
  if (r.benchmark_twr) eq.push({ name: benchmarkLabel, dates: r.benchmark_twr.dates, values: r.benchmark_twr.values });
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

function suggestions(p) {
  const d = Number(p.default);
  const clamp = (x) => Math.min(p.max, Math.max(p.min, x));
  const round = (x) => (p.step >= 1 ? Math.round(x) : Math.round(x * 100) / 100);
  return [...new Set([0.5, 0.75, 1, 1.25, 1.5].map((k) => round(clamp(d * k))))].join(", ");
}

/** The honest parameter test: choose on the first part of the history, judge on the rest. */
export function drawSweep(ctx, box, spec, baseBody, disposers, { auto = false } = {}) {
  const { ui, fmt } = ctx;
  const pct = (x) => fmt.pct(x, { signed: true });
  const numeric = spec.params.filter((p) => !(p.choices && p.choices.length) && p.min !== null);
  if (!numeric.length) { ui.clear(box); return; }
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
      const r = await runJob(result, ctx, "/api/backtest/sweep", { ...baseBody(), grid, metric: metric.value }, "Provo le combinazioni di parametri");
      const key = r.metric;
      const isPct = key === "cagr" || key === "max_drawdown";
      const show = (x) => (isPct ? fmt.pct(x, { signed: true }) : fmt.num(x, 2));
      const label = (row) => Object.entries(row.params).map(([k, v]) => `${k}=${v}`).join(", ");
      const plot = ui.h("div");
      ui.render(result,
        ui.notice(r.rank_correlation > 0.3 && r.best_train.beat_baseline_test ? "ok" : "warn", r.verdict),
        ui.h("p", { class: "small muted" }, `${fmt.int(r.n_trials)} combinazioni provate${r.truncated ? ` (su ${fmt.int(r.n_combinations)}: le altre sono state tagliate)` : ""}. Addestramento dal ${fmt.date(r.windows.train_start)} al ${fmt.date(r.windows.train_end)}, prova dal ${fmt.date(r.windows.test_start)} al ${fmt.date(r.windows.test_end)}.`),
        plot,
        ui.table({ columns: [
          { key: "rank_train", label: "Posto in addestramento", num: true }, { key: "rank_test", label: "Posto in prova", num: true },
          { key: "params", label: "Parametri", value: label, render: (x) => label(x) },
          { key: "train", label: "Addestramento", num: true, value: (x) => x.train[key], format: (v, x) => show(x.train[key]) },
          { key: "test", label: "Prova", num: true, value: (x) => x.test[key], format: (v, x) => show(x.test[key]) },
          { key: "ret", label: "Rendimento in prova", num: true, value: (x) => x.test.total_return, format: (v, x) => pct(x.test.total_return) },
          { key: "dd", label: "Ribasso max in prova", num: true, value: (x) => x.test.max_drawdown, format: (v, x) => fmt.pct(x.test.max_drawdown) }],
        rows: r.rows, sort: { key: "rank_train", dir: "asc" }, maxHeight: 380,
        caption: `Compra e tieni nel periodo di prova: ${show(r.baseline.test[key])} (rendimento ${pct(r.baseline.test.total_return)}, ribasso massimo ${fmt.pct(r.baseline.test.max_drawdown)}).` }));
      chart(ctx, plot, "scatter", { points: r.rows.map((x) => ({ x: x.train[key], y: x.test[key], label: label(x), group: "Combinazioni di parametri" })),
        highlight: [{ x: r.baseline.train[key], y: r.baseline.test[key], label: "Compra e tieni" }],
        xLabel: "Addestramento", yLabel: "Prova", xFormat: isPct ? "pct" : (x) => fmt.num(x, 2), yFormat: isPct ? "pct" : (x) => fmt.num(x, 2), height: 320, label: "Risultato in addestramento contro risultato in prova" }, disposers);
    } catch (err) { jobError(result, ctx, err); }
  };
  ui.render(box, ui.card({ title: "La prova onesta dei parametri", subtitle: "I parametri si scelgono sulla prima parte della storia e si giudicano sulla parte successiva, che la regola non ha mai visto",
    body: ui.h("div", { class: "stack" },
      ui.grid(4, ...numeric.map((p) => ui.field(p.label, inputs[p.name], "valori separati da virgola")), ui.field("Misura", metric)),
      ui.h("div", { class: "btn-row" }, ui.button("Prova i parametri", { primary: true, onClick: go })), result) }));
  if (auto) go();
}
