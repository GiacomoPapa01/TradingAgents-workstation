// Page "grafici": the whole price history of an instrument with indicators, comparisons and events.
import { askTicker, csvDownload, loadInto, tickerFrom, tickerLinks } from "../pagekit.js";

export const meta = { key: "grafici", title: "Grafici" };

const DEFAULT_IND = "sma:50,sma:200";
const COMPARE_MAX = 6;

function parseInd(text) {
  return String(text || "").split(",").map((t) => t.trim()).filter(Boolean);
}

export async function mount(root, ctx) {
  const { ui, api, fmt } = ctx;
  const ticker = tickerFrom(ctx);
  if (!ticker) {
    askTicker(root, ctx, "grafici", "Grafici", "Scrivi un ticker per vedere tutta la sua storia: prezzi, volumi, indicatori, dividendi e utili.");
    return () => {};
  }
  ctx.state.ticker = ticker;
  const disposers = [];
  const q = ctx.query;
  const st = {
    range: q.get("range") || "5A",
    type: q.get("tipo") === "linea" ? "linea" : "candele",
    scale: q.get("scala") === "log" ? "log" : "lin",
    total: q.get("totale") === "1",
    ind: parseInd(q.has("ind") ? q.get("ind") : DEFAULT_IND),
    cmp: parseInd(q.get("cmp")).map((t) => t.toUpperCase()).slice(0, COMPARE_MAX),
    events: new Set(parseInd(q.has("eventi") ? q.get("eventi") : "div,utili")),
    drawdown: q.get("dd") === "1",
  };
  let registry = [];
  let data = null;
  let chart = null;
  let statsTimer = null;

  const head = ui.pageHead({ title: `Grafici · ${ticker}`, subtitle: "Caricamento…", actions: tickerLinks(ctx, ticker, "grafici") });
  const toolbar = ui.h("div", { class: "stack" });
  const chartBox = ui.h("div", { class: "chart-host" });
  const statsBox = ui.h("div");
  const below = ui.h("div");
  ui.render(root, ui.h("div", { class: "page" }, head,
    ui.card({ body: ui.h("div", { class: "stack" }, toolbar, chartBox, statsBox) }), below));

  const save = () => ctx.setQuery({
    range: st.range, tipo: st.type, scala: st.scale, totale: st.total ? "1" : null,
    ind: st.ind.join(","), cmp: st.cmp.join(",") || null, eventi: [...st.events].join(","),
    dd: st.drawdown ? "1" : null,
  });

  function indLabel(token) {
    const [key, ...params] = token.split(":");
    const spec = registry.find((r) => r.key === key);
    return (spec ? spec.label : key) + (params.length ? " " + params.join(", ") : "");
  }

  function drawToolbar() {
    const seg = (items, current, onPick) => ui.h("div", { class: "btn-row" }, items.map(([value, label]) =>
      ui.button(label, { small: true, primary: value === current, onClick: () => onPick(value) })));
    const addInd = ui.select([["", "Aggiungi un indicatore…"], ...registry.map((r) => [r.key, r.label])], "", {
      ariaLabel: "Aggiungi un indicatore",
      onChange: (key, el) => {
        el.value = "";
        if (!key) return;
        const spec = registry.find((r) => r.key === key);
        const token = [key, ...(spec ? spec.params.map((p) => p.default) : [])].join(":");
        if (!st.ind.includes(token)) st.ind.push(token);
        save();
        reload();
      },
    });
    const indChips = ui.h("div", { class: "btn-row" }, st.ind.map((token) => ui.h("span", { class: "pill" }, indLabel(token), " ",
      ui.h("button", { type: "button", class: "linkish", "aria-label": `Modifica ${indLabel(token)}`, onClick: () => editInd(token) }, "✎"),
      ui.h("button", { type: "button", class: "linkish", "aria-label": `Togli ${indLabel(token)}`, onClick: () => { st.ind = st.ind.filter((t) => t !== token); save(); reload(); } }, "×"))));
    const cmpInput = ui.tickerInput({
      placeholder: "Confronta con… es. SPY", buttonLabel: "Aggiungi", label: "Titolo di confronto",
      onSubmit: (t) => {
        const sym = String(t).toUpperCase();
        if (sym && sym !== ticker && !st.cmp.includes(sym) && st.cmp.length < COMPARE_MAX) { st.cmp.push(sym); save(); reload(); }
      },
    });
    const cmpChips = ui.h("div", { class: "btn-row" }, st.cmp.map((t) => ui.h("span", { class: "pill" }, t, " ",
      ui.h("button", { type: "button", class: "linkish", "aria-label": `Togli ${t}`, onClick: () => { st.cmp = st.cmp.filter((x) => x !== t); save(); reload(); } }, "×"))));
    const toggle = (key, label) => ui.h("label", { class: "row small" },
      ui.h("input", { type: "checkbox", checked: st.events.has(key), onChange: (e) => { if (e.target.checked) st.events.add(key); else st.events.delete(key); save(); draw(); } }), label);
    ui.render(toolbar,
      ui.h("div", { class: "row spread" },
        seg([["candele", "Candele"], ["linea", "Linea"]], st.cmp.length ? "linea" : st.type, (v) => { st.type = v; save(); draw(); }),
        seg([["lin", "Scala lineare"], ["log", "Scala logaritmica"]], st.scale, (v) => { st.scale = v; save(); draw(); }),
        ui.h("label", { class: "row small", title: "Usa i prezzi rettificati: i dividendi si considerano reinvestiti." },
          ui.h("input", { type: "checkbox", checked: st.total, onChange: (e) => { st.total = e.target.checked; save(); draw(); } }), ui.term("prezzo_rettificato", "Rendimento totale")),
        ui.h("label", { class: "row small" },
          ui.h("input", { type: "checkbox", checked: st.drawdown, onChange: (e) => { st.drawdown = e.target.checked; save(); draw(); } }), ui.term("drawdown", "Distanza dal massimo")),
        ui.button("Scarica PNG", { small: true, onClick: () => { if (chart && chart.toPNG) chart.toPNG(`${ticker} · ${data ? data.name : ""}`); } })),
      ui.h("div", { class: "row" }, addInd, indChips),
      ui.h("div", { class: "row" }, cmpInput, cmpChips),
      ui.h("div", { class: "row" }, ui.h("span", { class: "small muted" }, "Segna sul grafico:"), toggle("div", "dividendi"), toggle("fraz", "frazionamenti"), toggle("utili", "risultati trimestrali")));
  }

  async function editInd(token) {
    const [key, ...values] = token.split(":");
    const spec = registry.find((r) => r.key === key);
    if (!spec || !spec.params.length) return;
    const inputs = spec.params.map((p, i) => ui.number({ value: values[i] ?? p.default, min: p.min, max: p.max, step: p.step }));
    const body = ui.h("div", { class: "stack" }, ui.h("p", { class: "small muted" }, spec.description),
      spec.params.map((p, i) => ui.field(p.label || p.name, inputs[i], `da ${fmt.num(p.min, 0)} a ${fmt.num(p.max, 0)}`)));
    const ok = await ui.modal({ title: spec.label, body, confirmLabel: "Applica" });
    if (!ok) return;
    const next = [key, ...inputs.map((el, i) => (Number.isFinite(el.numberValue) ? el.numberValue : spec.params[i].default))].join(":");
    st.ind = st.ind.map((t) => (t === token ? next : t));
    save();
    reload();
  }

  function markers() {
    const out = [];
    const ev = data.events || {};
    if (st.events.has("div")) for (const d of ev.dividends || []) out.push({ date: d.date, pane: "price", kind: "dividend", label: "D", text: `Dividendo ${fmt.money(d.amount, data.currency)}` });
    if (st.events.has("fraz")) for (const s of ev.splits || []) out.push({ date: s.date, pane: "price", kind: "split", label: "F", text: `Frazionamento ${fmt.num(s.ratio, 2)} a 1` });
    if (st.events.has("utili")) for (const e of ev.earnings || []) {
      const parts = ["Risultati trimestrali"];
      if (e.eps_reported !== null && e.eps_reported !== undefined) parts.push(`utile per azione ${fmt.num(e.eps_reported, 2)}`);
      if (e.surprise_pct !== null && e.surprise_pct !== undefined) parts.push(`sorpresa ${fmt.pct(e.surprise_pct, { signed: true })}`);
      out.push({ date: e.date, pane: "price", kind: "earnings", label: "U", text: parts.join(", ") });
    }
    return out;
  }

  function draw() {
    if (!data) return;
    drawToolbar();
    if (chart) { chart.destroy(); chart = null; }
    ui.clear(chartBox);
    const charts = ctx.charts;
    if (!charts || !charts.TimeChart) { ui.render(chartBox, ui.chartPlaceholder()); return; }
    const o = data.ohlcv;
    const comparing = st.cmp.length > 0 && data.compare.length > 0;
    const own = data.indicators.filter((i) => i.pane === "own");
    const overlays = data.indicators.filter((i) => i.pane === "price");
    const panes = [{ id: "price", weight: 4 }, { id: "volume", weight: 1 }];
    own.forEach((ind, i) => panes.push({ id: "ind" + i, weight: 1.3 }));
    if (st.drawdown) panes.push({ id: "dd", weight: 1.2 });
    const money = (v) => fmt.money(v, data.currency);
    const priceSeries = [];
    if (comparing) {
      priceSeries.push({ type: "line", values: o.adj_close, name: ticker, width: 2 });
      for (const c of data.compare) priceSeries.push({ type: "line", values: c.values, name: c.ticker, width: 1.5 });
    } else if (st.type === "candele" && !st.total) {
      priceSeries.push({ type: "candles", open: o.open, high: o.high, low: o.low, close: o.close, name: "Prezzo" });
    } else {
      priceSeries.push({ type: "line", values: st.total ? o.adj_close : o.close, name: st.total ? "Prezzo rettificato" : "Chiusura", width: 2 });
    }
    if (!comparing) {
      for (const ind of overlays) {
        const out = ind.outputs;
        const label = indLabel([ind.key, ...Object.values(ind.params)].join(":"));
        if (out.upper && out.lower) {
          priceSeries.push({ type: "band", upper: out.upper, lower: out.lower, name: label });
          if (out.mid) priceSeries.push({ type: "line", values: out.mid, name: label + " (centro)", width: 1 });
        } else {
          for (const [name, values] of Object.entries(out)) priceSeries.push({ type: "line", values, name: Object.keys(out).length > 1 ? `${label} ${name}` : label, width: 1.5 });
        }
      }
    }
    const paneData = {
      price: { series: priceSeries, format: comparing ? undefined : money },
      volume: { series: [{ type: "bars", values: o.volume, name: "Volume" }], format: (v) => fmt.big(v) },
    };
    own.forEach((ind, i) => {
      const label = indLabel([ind.key, ...Object.values(ind.params)].join(":"));
      const series = Object.entries(ind.outputs).map(([name, values]) =>
        (name === "hist" ? { type: "bars", values, name: "Istogramma" } : { type: "line", values, name: Object.keys(ind.outputs).length > 1 ? name : label, width: 1.5 }));
      const pane = { series };
      if (ind.key === "rsi") { pane.guides = [30, 70]; pane.range = [0, 100]; }
      if (ind.key === "stochastic") { pane.guides = [20, 80]; pane.range = [0, 100]; }
      if (ind.key === "realized_volatility" || ind.key === "roc") pane.format = "pct";
      paneData["ind" + i] = pane;
    });
    if (st.drawdown) paneData.dd = { series: [{ type: "area", values: data.drawdown, name: "Distanza dal massimo", color: "s8" }], format: "pct" };
    chart = new charts.TimeChart(chartBox, {
      height: 420 + own.length * 110 + (st.drawdown ? 100 : 0), panes, preset: st.range,
      scale: st.scale === "log" ? "log" : "linear", mode: comparing ? "percent" : "price",
      label: `Storico di ${ticker} (${data.name}) dal ${fmt.date(data.dates[0])} al ${fmt.date(data.dates[data.dates.length - 1])}. Il pulsante Tabella mostra gli stessi dati.`,
    });
    chart.setData({ dates: data.dates, panes: paneData, markers: comparing ? [] : markers() });
    if (st.scale === "log") chart.setScale("log");
    if (comparing) chart.setMode("percent");
    chart.setPreset(st.range);
    chart.on("range", (r) => {
      if (r.preset && r.preset !== st.range) { st.range = r.preset; save(); }
      clearTimeout(statsTimer);
      statsTimer = setTimeout(() => stats(r.from, r.to), 350);
    });
    const n = data.dates.length;
    stats(data.dates[Math.max(0, n - 1260)], data.dates[n - 1]);
  }

  async function stats(from, to) {
    try {
      const s = await api.get(`/api/chart/${encodeURIComponent(ticker)}/stats`, { start: from, end: to, offline: 1 }, { signal: ctx.signal });
      const m = s.summary;
      ui.render(statsBox,
        ui.h("div", { class: "small muted" }, `Periodo visibile: dal ${fmt.date(from)} al ${fmt.date(to)} (${fmt.int(s.rows)} sedute).`),
        ui.stats([
          { label: "Variazione del prezzo", value: fmt.pct(s.price_change, { signed: true }), tone: fmt.tone(s.price_change) },
          { label: "Rendimento totale", term: "rendimento_totale", value: fmt.pct(m.total_return, { signed: true }), tone: fmt.tone(m.total_return) },
          { label: "Rendimento annuo", term: "cagr", value: fmt.pct(m.cagr, { signed: true }) },
          { label: "Volatilità annua", term: "volatilita", value: fmt.pct(m.volatility) },
          { label: "Ribasso massimo", term: "max_drawdown", value: fmt.pct(m.max_drawdown) },
          { label: "Giorno migliore", value: fmt.pct(m.best_day, { signed: true }) },
          { label: "Giorno peggiore", value: fmt.pct(m.worst_day, { signed: true }) },
        ]));
    } catch (err) {
      if (!ctx.signal.aborted) ui.render(statsBox, ui.h("div", { class: "small muted" }, "Statistiche del periodo non disponibili."));
    }
  }

  function drawBelow() {
    const ev = data.events || {};
    const eventRows = [
      ...(ev.dividends || []).map((d) => ({ date: d.date, what: "Dividendo", detail: fmt.money(d.amount, data.currency) })),
      ...(ev.splits || []).map((s) => ({ date: s.date, what: "Frazionamento", detail: `${fmt.num(s.ratio, 2)} a 1` })),
      ...(ev.earnings || []).map((e) => ({ date: e.date, what: "Risultati trimestrali", detail: [e.eps_reported !== null && e.eps_reported !== undefined ? `utile per azione ${fmt.num(e.eps_reported, 2)}` : "in calendario", e.surprise_pct !== null && e.surprise_pct !== undefined ? `sorpresa ${fmt.pct(e.surprise_pct, { signed: true })}` : ""].filter(Boolean).join(", ") })),
    ].sort((a, b) => (a.date < b.date ? 1 : -1));
    const o = data.ohlcv;
    const last = Math.max(0, data.dates.length - 250);
    const priceRows = data.dates.slice(last).map((d, i) => ({ date: d, open: o.open[last + i], high: o.high[last + i], low: o.low[last + i], close: o.close[last + i], volume: o.volume[last + i] })).reverse();
    const priceCols = [
      { key: "date", label: "Data", format: (v) => fmt.date(v) },
      { key: "open", label: "Apertura", num: true, format: (v) => fmt.num(v, 2) },
      { key: "high", label: "Massimo", num: true, format: (v) => fmt.num(v, 2) },
      { key: "low", label: "Minimo", num: true, format: (v) => fmt.num(v, 2) },
      { key: "close", label: "Chiusura", num: true, format: (v) => fmt.num(v, 2) },
      { key: "volume", label: "Volume", num: true, format: (v) => fmt.big(v) },
    ];
    ui.render(below, ui.card({ body: ui.tabs([
      { key: "eventi", label: `Eventi (${eventRows.length})`, render: (panel) => void ui.render(panel, ui.table({
        columns: [{ key: "date", label: "Data", format: (v) => fmt.date(v) }, { key: "what", label: "Evento" }, { key: "detail", label: "Dettaglio" }],
        rows: eventRows, sort: { key: "date", dir: "desc" }, maxHeight: 420, empty: "Nessun dividendo, frazionamento o risultato trimestrale nel periodo caricato.",
      })) },
      { key: "dati", label: "Dati", render: (panel) => void ui.render(panel,
        ui.h("div", { class: "row spread" }, ui.h("span", { class: "small muted" }, "Ultime 250 sedute. Il file contiene tutto lo storico caricato."),
          ui.button("Scarica CSV", { small: true, onClick: () => csvDownload(`${ticker}-prezzi.csv`,
            [{ key: "date", label: "data" }, { key: "open", label: "apertura" }, { key: "high", label: "massimo" }, { key: "low", label: "minimo" }, { key: "close", label: "chiusura" }, { key: "adj", label: "chiusura_rettificata" }, { key: "volume", label: "volume" }],
            data.dates.map((d, i) => ({ date: d, open: o.open[i], high: o.high[i], low: o.low[i], close: o.close[i], adj: o.adj_close[i], volume: o.volume[i] }))) })),
        ui.table({ columns: priceCols, rows: priceRows, maxHeight: 420 })) },
    ]) }));
  }

  async function reload() {
    await loadInto(chartBox, ctx, async () => {
      if (!registry.length) registry = (await api.get("/api/chart/indicators", undefined, { signal: ctx.signal })).indicators;
      return api.get(`/api/chart/${encodeURIComponent(ticker)}`, { indicators: st.ind.join(","), compare: st.cmp.join(",") }, { signal: ctx.signal, timeout: 120000 });
    }, (payload) => {
      data = payload;
      const sub = head.querySelector(".subtitle");
      if (sub) sub.textContent = `${data.name} · prezzi in ${data.currency} · storico dal ${fmt.date(data.first_date)} al ${fmt.date(data.last_date)}`;
      draw();
      drawBelow();
    }, { ticker });
  }

  await reload();
  return () => {
    clearTimeout(statsTimer);
    if (chart) chart.destroy();
    disposers.forEach((fn) => fn());
  };
}
