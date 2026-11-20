// Page "screener": rank a list of instruments with a ready-made criterion or custom factor weights.
import { chart, csvDownload, jobError, notes, runJob } from "../pagekit.js";

export const meta = { key: "screener", title: "Screener" };

const KINDS = [["", "Tutti gli strumenti"], ["stock", "Solo azioni"], ["etf", "Solo ETF"], ["crypto", "Solo criptovalute"]];
const KIND_LABELS = { stock: "Azione", etf: "ETF", crypto: "Cripto", index: "Indice", fx: "Cambio", fund: "Fondo" };

export async function mount(root, ctx) {
  const { ui, api, fmt } = ctx;
  const q = ctx.query;
  const disposers = [];
  const form = ui.h("div", { class: "stack" });
  const out = ui.h("div", { class: "stack" });
  ui.render(root, ui.h("div", { class: "page" },
    ui.pageHead({ title: "Screener", subtitle: "Metti in classifica i titoli di un elenco secondo un criterio: qualità, prezzo, tendenza, dividendi, rischio. Usa i dati già sul tuo disco." }),
    ui.card({ body: form }), out));
  ui.render(form, ui.skeleton({ lines: 4 }));

  let meta_;
  try {
    meta_ = await api.get("/api/screener/meta", undefined, { signal: ctx.signal });
  } catch (err) {
    if (!ctx.signal.aborted) ui.render(form, ui.errorCard(err, { onRetry: ctx.retry }));
    return () => {};
  }
  const factorByKey = Object.fromEntries(meta_.factors.map((f) => [f.key, f]));
  const list = ui.tickerList({ value: (q.get("u") || "").split(",").filter(Boolean), placeholder: "NVDA, ENI.MI, @ftse_mib, #mia lista" });
  const presetKeys = Object.keys(meta_.presets);
  const preset = ui.select(presetKeys.map((k) => [k, meta_.presets[k].label]), presetKeys.includes(q.get("c")) ? q.get("c") : meta_.default_preset, { onChange: () => { custom = null; drawPreset(); } });
  const presetText = ui.h("p", { class: "small" });
  const kind = ui.select(KINDS, q.get("tipo") || "");
  const minHealth = ui.number({ value: q.get("salute") || "", min: 0, max: 100, placeholder: "nessuno" });
  const maxVol = ui.number({ value: q.get("vol") || "", min: 1, max: 200, placeholder: "nessuno" });
  const minYield = ui.number({ value: q.get("div") || "", min: 0, max: 30, step: 0.5, placeholder: "nessuno" });
  const weightsBox = ui.h("div", { class: "stack" });
  let custom = null; // {factor: weight in points} once the user edits the weights

  function drawPreset() {
    const p = meta_.presets[preset.value];
    presetText.textContent = p.description || "";
    const base = custom || Object.fromEntries(Object.entries(p.weights || {}).map(([k, w]) => [k, Math.round(w * 100)]));
    const groups = Object.entries(meta_.groups).map(([gkey, glabel]) => {
      const factors = meta_.factors.filter((f) => f.group === gkey);
      return ui.h("div", null, ui.h("h3", null, glabel), ui.grid(4, ...factors.map((f) => {
        const input = ui.number({ value: base[f.key] || 0, min: 0, max: 100, step: 1, onChange: () => { custom = custom || { ...base }; custom[f.key] = input.numberValue || 0; } });
        return ui.field(ui.h("span", { title: f.description }, f.label), input);
      })));
    });
    ui.render(weightsBox, ui.h("p", { class: "small muted" }, "Peso di ogni fattore in punti: conta il rapporto tra i pesi, non la somma. Zero = il fattore non conta. Passa il mouse sul nome per la spiegazione."), groups);
  }

  const sources = ui.h("div", { class: "btn-row" }, ui.h("span", { class: "small muted" }, "Elenchi pronti:"),
    meta_.universes.map((u) => ui.button(`${u.label} (${u.on_disk}/${u.count})`, { small: true, onClick: () => list.setValue(["@" + u.key]) })),
    meta_.watchlists.map((w) => ui.button(`#${w.name} (${w.count})`, { small: true, onClick: () => list.setValue(["#" + w.name]) })),
    ui.button(`Tutto il mio disco (${meta_.on_disk})`, { small: true, onClick: async () => {
      try { const s = await api.get("/api/data/status", undefined, { signal: ctx.signal }); list.setValue(s.rows.filter((r) => r.kind !== "fx" && r.kind !== "index").map((r) => r.ticker)); } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    } }));

  async function run() {
    disposers.splice(0).forEach((fn) => fn());
    const spec = list.getValue();
    if (!spec.length) { ui.render(out, ui.notice("warn", "Scegli un elenco pronto oppure scrivi i ticker da confrontare.")); return; }
    ctx.setQuery({ u: spec.join(","), c: preset.value, tipo: kind.value || null, salute: minHealth.value || null, vol: maxVol.value || null, div: minYield.value || null });
    const filters = {};
    if (kind.value) filters.kinds = [kind.value];
    const min = {}, max = {};
    if (Number.isFinite(minHealth.numberValue)) min.health_score = minHealth.numberValue;
    if (Number.isFinite(minYield.numberValue)) min.dividend_yield = minYield.numberValue / 100;
    if (Number.isFinite(maxVol.numberValue)) max.volatility = maxVol.numberValue / 100;
    if (Object.keys(min).length) filters.min = min;
    if (Object.keys(max).length) filters.max = max;
    const body = { tickers: spec, preset: preset.value, filters };
    if (custom) {
      const total = Object.values(custom).reduce((a, b) => a + (b > 0 ? b : 0), 0);
      if (!total) { ui.render(out, ui.notice("warn", "Con i pesi personalizzati almeno un fattore deve avere un peso maggiore di zero.")); return; }
      body.weights = Object.fromEntries(Object.entries(custom).filter(([, w]) => w > 0).map(([k, w]) => [k, w / total]));
    }
    try {
      draw(await runJob(out, ctx, "/api/screener/run", body, "Calcolo la classifica"), spec);
    } catch (err) { jobError(out, ctx, err); }
  }

  const cell = (kind_, v) => {
    if (v === null || v === undefined || Number.isNaN(v)) return fmt.NA;
    if (kind_ === "pct") return fmt.pct(v);
    if (kind_ === "flag") return v >= 0.5 ? "sì" : "no";
    if (kind_ === "score") return fmt.num(v, Number.isInteger(v) ? 0 : 1);
    return fmt.num(v, 2);
  };

  function draw(r, spec) {
    const rows = r.rows.map((row, i) => ({ ...row, rank: i + 1 }));
    const groups = [["punteggio", "Punteggi"], ...Object.entries(r.columns.reduce((acc, c) => { if (c.group !== "punteggio") acc[c.group] = meta_.groups[c.group] || c.group; return acc; }, {}))];
    const fixed = [
      { key: "rank", label: "N.", num: true },
      { key: "ticker", label: "Titolo", render: (x) => ui.h("a", { href: `#/titolo/${encodeURIComponent(x.ticker)}`, title: x.name || "" }, x.ticker) },
      { key: "name", label: "Nome", render: (x) => ui.h("span", { class: "small" }, (x.name || "").slice(0, 34)) },
      { key: "kind", label: "Tipo", format: (v) => KIND_LABELS[v] || v || fmt.NA },
      { key: "score", label: "Punteggio", num: true, render: (x) => ui.scoreBar(x.score) },
    ];
    const tableFor = (group) => {
      const cols = r.columns.filter((c) => c.group === group && c.key !== "score");
      return ui.table({ columns: [...fixed, ...cols.map((c) => ({ key: c.key, label: c.label, num: true, format: (v) => cell(c.fmt, v) })),
        group === "punteggio" ? { key: "note", label: "Nota", sortable: false, render: (x) => ui.h("span", { class: "small muted" }, x.note || "") } : null].filter(Boolean),
        rows, sort: { key: "rank", dir: "asc" }, maxHeight: 620, empty: "Nessuno strumento ha superato i filtri." });
    };
    const top = rows.slice(0, 10);
    const mix = top.length ? `#/portafoglio?tab=simula&auto=1&pesi=${encodeURIComponent(top.map((x) => `${x.ticker}:${Math.round(1000 / top.length) / 10}`).join(","))}` : null;
    const csvColumns = [{ key: "rank", label: "N." }, { key: "ticker", label: "Ticker" }, { key: "name", label: "Nome" }, { key: "kind", label: "Tipo" }, { key: "sector", label: "Settore" },
      ...r.columns.map((c) => ({ key: c.key, label: c.label }))];
    const box = ui.h("div");
    const used = Object.entries(r.weights || {}).sort((a, b) => b[1] - a[1]).map(([k, w]) => `${(factorByKey[k] || {}).label || k} ${fmt.pct(w, { digits: 0 })}`).join(" · ");
    ui.render(out,
      (r.missing || []).length ? ui.notice("warn", ui.h("span", null, `${r.missing.length} strumenti non sono sul disco e mancano dalla classifica (${r.missing.slice(0, 8).join(", ")}${r.missing.length > 8 ? "…" : ""}). `,
        ui.h("a", { href: `#/dati?tab=scarica&spec=${encodeURIComponent(spec.join(","))}` }, "Scaricali dalla pagina Dati"), " e riprova.")) : null,
      ui.card({ title: `${r.preset_label || "Pesi personalizzati"}: ${fmt.int(r.total)} strumenti in classifica`, subtitle: used,
        actions: ui.h("div", { class: "btn-row" },
          mix ? ui.h("a", { class: "btn small", href: mix }, `Simula i primi ${top.length} in parti uguali`) : null,
          ui.button("Scarica CSV", { small: true, onClick: () => csvDownload("classifica.csv", csvColumns, rows) })),
        body: ui.h("div", { class: "stack" }, box, ui.tabs(groups.map(([key, label]) => ({ key, label, render: (p) => void ui.render(p, tableFor(key)) })), { active: "punteggio" })) }),
      notes(ctx, r.notes));
    if (rows.length > 1) {
      chart(ctx, box, "scatter", { points: rows.filter((x) => Number.isFinite(x.volatility) && Number.isFinite(x.score)).map((x) => ({ x: x.volatility, y: x.score, label: x.ticker, group: KIND_LABELS[x.kind] || "Altro" })),
        xLabel: "Volatilità annua", yLabel: "Punteggio", xFormat: "pct0", yFormat: (v) => fmt.num(v, 0), height: 300, label: "Punteggio di ogni strumento rispetto alla sua volatilità" }, disposers);
    }
  }

  ui.render(form,
    sources,
    ui.field("Strumenti da confrontare", list, "ticker separati da virgola, un universo con @ oppure una tua lista con #"),
    ui.grid(2, ui.field("Criterio", preset), ui.h("div", { class: "stack" }, ui.h("span", { class: "small muted" }, "Che cosa premia"), presetText)),
    ui.grid(4, ui.field("Tipo di strumento", kind), ui.field(ui.term("salute", "Salute minima (0-100)"), minHealth, "esclude chi non ha bilanci"),
      ui.field(ui.term("volatilita", "Volatilità massima (%)"), maxVol), ui.field("Dividendo minimo (%)", minYield)),
    ui.h("details", null, ui.h("summary", null, "Personalizza i pesi dei fattori"), weightsBox),
    ui.h("div", { class: "btn-row" }, ui.button("Classifica", { primary: true, onClick: run })));
  drawPreset();
  if (q.get("auto") === "1" && list.getValue().length) run();
  return () => disposers.forEach((fn) => fn());
}
