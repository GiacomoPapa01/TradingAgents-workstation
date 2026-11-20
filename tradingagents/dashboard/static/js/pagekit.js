// Helpers shared by the page modules: ticker handling, loading states, jobs, metric tables.

/** The ticker of the page: from the route, else the one last looked at. */
export function tickerFrom(ctx) {
  return String(ctx.params[0] || ctx.state.ticker || "").toUpperCase();
}

/** A page that needs a ticker and has none: ask for it. */
export function askTicker(root, ctx, page, title, text) {
  const { ui } = ctx;
  ui.render(root, ui.h("div", { class: "page" },
    ui.pageHead({ title, subtitle: text }),
    ui.card({ body: ui.tickerInput({
      autofocus: true, buttonLabel: "Apri",
      onSubmit: (t) => ctx.navigate(`#/${page}/${encodeURIComponent(String(t).toUpperCase())}`),
    }) })));
}

/** Links to the other pages for the same ticker. */
export function tickerLinks(ctx, ticker, except) {
  const { ui } = ctx;
  const pages = [["titolo", "Scheda"], ["grafici", "Grafici"], ["azienda", "Azienda"]];
  const links = pages.filter(([key]) => key !== except).map(([key, label]) =>
    ui.h("a", { class: "btn small", href: `#/${key}/${encodeURIComponent(ticker)}` }, label));
  links.push(ui.h("a", { class: "btn small", href: `#/consulente?tab=controlla&t=${encodeURIComponent(ticker)}` }, "Chiedi al consulente"));
  return ui.h("div", { class: "btn-row" }, links);
}

/** Show a skeleton in `box`, await `load()`, then `draw(data)`; errors become a card with retry. */
export async function loadInto(box, ctx, load, draw, { ticker } = {}) {
  const { ui } = ctx;
  ui.render(box, ui.skeleton({ lines: 4, block: true }));
  try {
    const data = await load();
    if (ctx.signal.aborted) return null;
    ui.clear(box);
    await draw(data);
    return data;
  } catch (err) {
    if (ctx.signal.aborted || (err && err.code === "aborted")) return null;
    console.warn(err);
    ui.render(box, ui.errorCard(err, { ticker, onRetry: () => loadInto(box, ctx, load, draw, { ticker }) }));
    return null;
  }
}

/** Run a background job with a progress bar and a cancel button inside `box`; resolves with the result. */
export async function runJob(box, ctx, path, body, label = "Calcolo in corso") {
  const { ui, api } = ctx;
  const controller = new AbortController();
  const stop = () => controller.abort();
  ctx.signal.addEventListener("abort", stop, { once: true });
  const bar = ui.progress({ label });
  bar.indeterminate(label + "…");
  ui.render(box, ui.h("div", { class: "stack" }, bar,
    ui.h("div", { class: "btn-row" }, ui.button("Annulla", { small: true, onClick: stop }))));
  try {
    return await api.job(path, body, {
      signal: controller.signal,
      onProgress: (job) => {
        if (job.total > 0) bar.set(job.done, job.total, job.message || label);
        else bar.indeterminate(job.message || label + "…");
      },
    });
  } finally {
    ctx.signal.removeEventListener("abort", stop);
  }
}

/** A job error or cancellation shown inside `box`. */
export function jobError(box, ctx, err) {
  const { ui } = ctx;
  if (ctx.signal.aborted) return;
  if (err && (err.code === "aborted" || err.code === "cancelled")) {
    ui.render(box, ui.notice("info", "Calcolo annullato."));
    return;
  }
  ui.render(box, ui.errorCard(err, { compact: true }));
}

export const METRIC_ROWS = [
  ["cagr", "Rendimento annuo composto", "cagr", "pct"],
  ["total_return", "Rendimento totale", "rendimento_totale", "pct"],
  ["volatility", "Volatilità annua", "volatilita", "pct"],
  ["max_drawdown", "Ribasso massimo", "max_drawdown", "pct"],
  ["sharpe", "Indice di Sharpe", "sharpe", "num"],
  ["sortino", "Indice di Sortino", "sortino", "num"],
  ["best_year", "Anno migliore", null, "pct"],
  ["worst_year", "Anno peggiore", null, "pct"],
  ["positive_months", "Mesi chiusi in guadagno", null, "pct0"],
];

export function formatMetric(fmt, kind, value) {
  if (value === null || value === undefined) return fmt.NA;
  if (kind === "pct") return fmt.pct(value, { signed: true });
  if (kind === "pct0") return fmt.pct(value, { digits: 0 });
  return fmt.num(value, 2);
}

/** Metrics side by side: columns = [{label, metrics}], one row per metric. */
export function metricsTable(ctx, columns, extraRows = []) {
  const { ui, fmt } = ctx;
  const cols = columns.filter((c) => c && c.metrics);
  const rows = METRIC_ROWS.map(([key, label, term, kind]) => {
    const row = { label, term };
    cols.forEach((c, i) => { row["c" + i] = formatMetric(fmt, kind, c.metrics[key]); });
    return row;
  }).concat(extraRows);
  return ui.table({
    columns: [
      { key: "label", label: "Misura", render: (r) => (r.term ? ui.term(r.term, r.label) : r.label) },
      ...cols.map((c, i) => ({ key: "c" + i, label: c.label, num: true })),
    ],
    rows,
  });
}

/** A frame_json object as chart series: [{name, dates, values}]. */
export function frameSeries(frame, names = {}) {
  if (!frame || !frame.dates) return [];
  return (frame.columns || []).map((c) => ({ name: names[c] || c, dates: frame.dates, values: frame.data[c] }));
}

/** A table_json object ({index, columns, rows}) as an array of objects. */
export function tableRows(table) {
  if (!table || !table.rows) return [];
  return table.rows.map((row, i) => {
    const out = { _index: table.index ? table.index[i] : i };
    table.columns.forEach((c, j) => { out[c] = row[j]; });
    return out;
  });
}

/** Text lines as a list of small notes. */
export function notes(ctx, list, cls = "small muted") {
  const { ui } = ctx;
  const items = (list || []).filter(Boolean);
  if (!items.length) return null;
  return ui.h("ul", { class: "notes " + cls }, items.map((t) => ui.h("li", null, t)));
}

/** Draw a chart inside `box`, or a placeholder when the library is missing; returns the chart. */
export function chart(ctx, box, kind, opts, a, b) {
  const { ui, charts } = ctx;
  // chart(ctx, box, kind, opts, disposers) or, for barList, chart(ctx, box, kind, items, options, disposers)
  const disposers = Array.isArray(a) ? a : b;
  const extra = Array.isArray(a) ? undefined : a;
  if (!charts || typeof charts[kind] !== "function") {
    ui.render(box, ui.chartPlaceholder());
    return null;
  }
  try {
    const c = charts[kind](box, opts, extra);
    if (c && c.destroy && disposers) disposers.push(() => c.destroy());
    return c;
  } catch (err) {
    console.warn("chart", kind, err);
    ui.render(box, ui.chartPlaceholder("Il grafico non si è potuto disegnare: i numeri sono nelle tabelle."));
    return null;
  }
}

export function csvDownload(filename, columns, rows) {
  const esc = (v) => {
    const s = v === null || v === undefined ? "" : String(v);
    return /[";\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  };
  const lines = [columns.map((c) => esc(c.label)).join(";")];
  for (const row of rows) lines.push(columns.map((c) => esc(row[c.key])).join(";"));
  const blob = new Blob(["﻿" + lines.join("\n")], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Parse "SPY:60,TLT:40" into [{ticker, weight}] (weights as fractions). */
export function parseWeights(text) {
  return String(text || "").split(",").map((part) => part.trim()).filter(Boolean).map((part) => {
    const [ticker, raw] = part.split(":");
    const n = parseFloat(String(raw || "").replace(",", "."));
    return { ticker: ticker.trim().toUpperCase(), weight: Number.isFinite(n) ? (n > 1.5 ? n / 100 : n) : NaN };
  }).filter((r) => r.ticker);
}

export function weightsToText(rows) {
  return rows.filter((r) => r.ticker && r.weight > 0)
    .map((r) => `${r.ticker}:${Math.round(r.weight * 1000) / 10}`).join(",");
}
