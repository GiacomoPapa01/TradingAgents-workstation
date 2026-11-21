// Page "grafici": the whole price history of an instrument with indicators and comparisons.
import { askTicker, loadInto, tickerFrom, tickerLinks } from "../pagekit.js";

export const meta = { key: "grafici", title: "Grafici" };

const DEFAULT_IND = "sma:50,sma:200";
const COMPARE_MAX = 6;
// Overlay lines on the price pane: warm/cool tones that stay apart from the green/red candles.
const OVERLAY_COLORS = ["s4", "s7", "s1", "s5", "s2", "s3"];
const SERIES_NAMES = { adx: "ADX", plus_di: "+DI", minus_di: "−DI", macd: "MACD", signal: "Segnale", k: "%K", d: "%D", hist: "Istogramma" };
const SERIES_COLORS = { plus_di: "up", minus_di: "down", signal: "s2", d: "s2" };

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
    total: q.get("totale") === "1",
    ind: parseInd(q.has("ind") ? q.get("ind") : DEFAULT_IND),
    cmp: parseInd(q.get("cmp")).map((t) => t.toUpperCase()).slice(0, COMPARE_MAX),
    events: new Set(parseInd(q.has("eventi") ? q.get("eventi") : "")),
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
  ui.render(root, ui.h("div", { class: "page" }, head,
    ui.card({ body: ui.h("div", { class: "stack" }, toolbar, chartBox, statsBox) })));

  const save = () => ctx.setQuery({
    range: st.range, tipo: st.type, totale: st.total ? "1" : null,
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
      let slot = 0;
      const nextColor = () => OVERLAY_COLORS[slot++ % OVERLAY_COLORS.length];
      for (const ind of overlays) {
        const out = ind.outputs;
        const label = indLabel([ind.key, ...Object.values(ind.params)].join(":"));
        const color = nextColor();
        if (out.upper && out.lower) {
          priceSeries.push({ type: "band", upper: out.upper, lower: out.lower, name: label, color, opacity: 0.08 });
          if (out.mid) priceSeries.push({ type: "line", values: out.mid, name: label + " (centro)", width: 1, color, dash: [4, 3] });
        } else {
          for (const [name, values] of Object.entries(out)) priceSeries.push({ type: "line", values, name: Object.keys(out).length > 1 ? `${label} ${name}` : label, width: 1.6, color });
        }
      }
    }
    // Volume bars take the colour of their session: green when it closed up, red when it closed down.
    const volumeColors = o.close.map((c, i) => (c >= (o.open[i] ?? c) ? "up" : "down"));
    const paneData = {
      price: { series: priceSeries, format: comparing ? undefined : money },
      volume: { series: [{ type: "bars", values: o.volume, name: "Volume", colors: volumeColors, opacity: 0.55 }], format: (v) => fmt.big(v) },
    };
    own.forEach((ind, i) => {
      const label = indLabel([ind.key, ...Object.values(ind.params)].join(":"));
      const entries = Object.entries(ind.outputs);
      let slot = 0;
      const series = entries.map(([name, values]) => {
        if (name === "hist") return { type: "bars", values, name: SERIES_NAMES[name], colors: values.map((v) => (v >= 0 ? "up" : "down")), opacity: 0.6 };
        const color = SERIES_COLORS[name] || ["s1", "s4", "s7"][slot++ % 3];
        return { type: "line", values, name: entries.length > 1 ? (SERIES_NAMES[name] || name) : label, width: 1.6, color };
      });
      const pane = { series, title: label };
      if (ind.key === "rsi") { pane.guides = [30, 70]; pane.range = [0, 100]; }
      if (ind.key === "stochastic") { pane.guides = [20, 80]; pane.range = [0, 100]; }
      if (ind.key === "adx") pane.guides = [25];
      if (ind.key === "realized_volatility" || ind.key === "roc") pane.format = "pct";
      paneData["ind" + i] = pane;
    });
    if (st.drawdown) paneData.dd = { series: [{ type: "area", values: data.drawdown, name: "Distanza dal massimo", color: "s8" }], format: "pct" };
    chart = new charts.TimeChart(chartBox, {
      height: 480 + own.length * 120 + (st.drawdown ? 110 : 0), panes, preset: st.range,
      scale: "linear", mode: comparing ? "percent" : "price",
      label: `Storico di ${ticker} (${data.name}) dal ${fmt.date(data.dates[0])} al ${fmt.date(data.dates[data.dates.length - 1])}. Il pulsante Tabella mostra gli stessi dati.`,
    });
    chart.setData({ dates: data.dates, panes: paneData, markers: comparing ? [] : markers() });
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

  async function reload() {
    await loadInto(chartBox, ctx, async () => {
      if (!registry.length) registry = (await api.get("/api/chart/indicators", undefined, { signal: ctx.signal })).indicators;
      return api.get(`/api/chart/${encodeURIComponent(ticker)}`, { indicators: st.ind.join(","), compare: st.cmp.join(",") }, { signal: ctx.signal, timeout: 120000 });
    }, (payload) => {
      data = payload;
      const sub = head.querySelector(".subtitle");
      if (sub) sub.textContent = `${data.name} · prezzi in ${data.currency} · storico dal ${fmt.date(data.first_date)} al ${fmt.date(data.last_date)}`;
      draw();
    }, { ticker });
  }

  await reload();
  return () => {
    clearTimeout(statsTimer);
    if (chart) chart.destroy();
    disposers.forEach((fn) => fn());
  };
}
