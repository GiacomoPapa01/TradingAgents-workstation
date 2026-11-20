// Page "portafoglio": simulate a mix, optimise it, search combinations, project it forward.
import { chart, frameSeries, jobError, metricsTable, notes, parseWeights, runJob, weightsToText } from "../pagekit.js";

export const meta = { key: "portafoglio", title: "Portafoglio" };

const EXAMPLES = [
  ["60/40 azioni e obbligazioni USA", "SPY:60,TLT:40"],
  ["Solo azioni mondo", "SWDA.MI:100"],
  ["I tuoi dieci titoli in parti uguali", "SPY:10,MSFT:10,NVDA:10,JNJ:10,JPM:10,XOM:10,PG:10,ASML:10,GLD:10,TLT:10"],
];
const REBALANCE = [["yearly", "Ogni anno"], ["quarterly", "Ogni trimestre"], ["monthly", "Ogni mese"], ["threshold", "Quando i pesi si scostano"], ["none", "Mai"]];
const METRICS = [["sharpe", "Indice di Sharpe"], ["sortino", "Indice di Sortino"], ["cagr", "Rendimento annuo"], ["calmar", "Rendimento su ribasso"], ["max_drawdown", "Ribasso massimo"], ["volatility", "Volatilità"]];

export async function mount(root, ctx) {
  const { ui, api, fmt } = ctx;
  const q = ctx.query;
  const disposers = [];
  let mix = parseWeights(q.get("pesi") || "SPY:60,TLT:40");
  const asWeights = () => Object.fromEntries(mix.filter((r) => r.weight > 0).map((r) => [r.ticker, r.weight]));
  const pct = (x) => fmt.pct(x, { signed: true });

  // ---------------------------------------------------------------- simulate
  function simula(panel) {
    const editor = ui.h("div");
    const drawEditor = () => ui.render(editor, ui.weights({ rows: mix, onChange: (rows) => { mix = rows; } }));
    drawEditor();
    const setMix = (text) => { mix = parseWeights(text); drawEditor(); };
    const rebalance = ui.select(REBALANCE, q.get("rib") || "yearly");
    const initial = ui.number({ value: q.get("iniziale") || "", min: 1, placeholder: "dal profilo" });
    const monthly = ui.number({ value: q.get("mensile") || "", min: 0, placeholder: "0" });
    const currency = ui.select([["", "Dal profilo"], "EUR", "USD", "GBP", "CHF"], q.get("valuta") || "");
    const benchmark = ui.h("input", { type: "text", value: q.get("bench") || "", placeholder: "dal profilo, es. SWDA.MI" });
    const start = ui.h("input", { type: "date", value: q.get("dal") || "" });
    const fees = ui.h("input", { type: "checkbox", checked: q.get("costi") !== "0" });
    const tax = ui.number({ value: q.get("tasse") || "", min: 0, max: 60, placeholder: "0" });
    const out = ui.h("div", { class: "stack" });
    const mixesBox = ui.h("div", { class: "btn-row" });
    const loadMixes = async () => {
      try {
        const { mixes } = await api.get("/api/portfolio/mixes", undefined, { signal: ctx.signal });
        ui.render(mixesBox, Object.entries(mixes).map(([name, w]) => ui.button(name, { small: true, onClick: () => setMix(Object.entries(w).map(([t, x]) => `${t}:${x * 100}`).join(",")) })));
      } catch { /* saved mixes are a nicety */ }
    };
    const saveMix = async () => {
      const name = window.prompt("Nome del portafoglio da salvare:");
      if (!name) return;
      try { await api.put(`/api/portfolio/mixes/${encodeURIComponent(name.trim())}`, { weights: asWeights() }); ui.toast("Portafoglio salvato."); loadMixes(); } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    };
    const mine = async () => {
      try {
        const data = await api.get("/api/portfolio/holdings", undefined, { signal: ctx.signal });
        const entries = Object.entries(data.weights || {});
        if (!entries.length) { ui.toast("Non hai ancora posizioni registrate nel consulente.", { tone: "warn" }); return; }
        setMix(entries.map(([t, w]) => `${t}:${w * 100}`).join(","));
      } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    };
    const run = async () => {
      disposers.splice(0).forEach((fn) => fn());
      ctx.setQuery({ tab: "simula", pesi: weightsToText(mix), rib: rebalance.value, iniziale: initial.value || null, mensile: monthly.value || null, valuta: currency.value || null, bench: benchmark.value || null, dal: start.value || null, costi: fees.checked ? null : "0", tasse: tax.value || null });
      ui.render(out, ui.skeleton({ lines: 6, block: true }));
      try {
        const body = { weights: asWeights(), rebalance: rebalance.value, fees: fees.checked };
        if (Number.isFinite(initial.numberValue)) body.initial = initial.numberValue;
        if (Number.isFinite(monthly.numberValue)) body.monthly_contribution = monthly.numberValue;
        if (Number.isFinite(tax.numberValue)) body.tax_rate = tax.numberValue / 100;
        if (currency.value) body.currency = currency.value;
        if (benchmark.value.trim()) body.benchmark = benchmark.value.trim();
        if (start.value) body.start = start.value;
        drawResult(await api.post("/api/portfolio/analyse", body, { signal: ctx.signal, timeout: 180000 }));
      } catch (err) { if (!ctx.signal.aborted) ui.render(out, ui.errorCard(err, { compact: true, onRetry: run })); }
    };
    function drawResult(r) {
      const m = r.metrics, b = r.benchmark_metrics, cur = r.currency;
      const money = (x) => fmt.money(x, cur, 0);
      const boxes = Object.fromEntries(["eq", "dd", "yr", "contrib", "w", "corr", "kind", "ccy", "sector", "country", "risk"].map((k) => [k, ui.h("div")]));
      const bars = (list) => (list || []).filter((x) => x.weight > 0.001).map((x) => ({ label: x.label, value: x.weight }));
      const exp = r.exposures || {};
      ui.render(out,
        ui.notice("info", `Periodo simulato: dal ${fmt.date(r.window.start)} al ${fmt.date(r.window.end)} (${fmt.num(r.window.years, 1)} anni). Il titolo con lo storico più corto è ${r.window.limiting_asset}: è lui a decidere da quando parte la simulazione.`),
        ui.stats([
          { label: "Valore finale", value: money(m.final_value), sub: `versati ${money(m.invested)}` },
          { label: "Rendimento annuo", term: "cagr", value: pct(m.cagr), sub: b ? `${r.benchmark}: ${pct(b.cagr)}` : "" },
          { label: "Volatilità", term: "volatilita", value: fmt.pct(m.volatility), sub: b ? `${r.benchmark}: ${fmt.pct(b.volatility)}` : "" },
          { label: "Ribasso massimo", term: "max_drawdown", value: fmt.pct(m.max_drawdown), sub: b ? `${r.benchmark}: ${fmt.pct(b.max_drawdown)}` : "" },
          { label: "Indice di Sharpe", term: "sharpe", value: fmt.num(m.sharpe, 2), sub: b ? `${r.benchmark}: ${fmt.num(b.sharpe, 2)}` : "" },
          { label: "Costi pagati", term: "commissione", value: money((m.fees || 0) + (m.taxes || 0)), sub: `${fmt.int(m.trades)} ordini` },
        ]),
        ui.card({ title: "Valore nel tempo", subtitle: b ? `Portafoglio e ${r.benchmark} con lo stesso capitale, gli stessi versamenti e gli stessi costi` : "", body: boxes.eq }),
        ui.grid(2, ui.card({ title: "Distanza dal massimo", body: boxes.dd }), ui.card({ title: "Rendimento per anno", body: boxes.yr })),
        ui.card({ title: "Confronto", body: metricsTable(ctx, [{ label: "Portafoglio", metrics: m }, b ? { label: r.benchmark, metrics: b } : null]) }),
        ui.grid(2,
          ui.card({ title: "Contributo di ogni titolo", body: ui.h("div", { class: "stack" }, boxes.contrib, ui.table({ columns: [
            { key: "ticker", label: "Titolo", render: (x) => ui.h("a", { href: `#/titolo/${encodeURIComponent(x.ticker)}` }, x.ticker) },
            { key: "weight_target", label: "Peso", num: true, format: (x) => fmt.pct(x, { digits: 0 }) }, { key: "weight_final", label: "Peso finale", num: true, format: (x) => fmt.pct(x, { digits: 0 }) },
            { key: "return", label: "Rendimento", num: true, format: pct }, { key: "volatility", label: "Volatilità", num: true, format: (x) => fmt.pct(x) }, { key: "max_drawdown", label: "Ribasso max", num: true, format: (x) => fmt.pct(x) }], rows: r.by_asset })) }),
          ui.card({ title: "Pesi nel tempo", body: boxes.w })),
        (r.stress || []).length ? ui.card({ title: "Nelle crisi del passato", body: ui.table({ columns: [
          { key: "label", label: "Periodo" }, { key: "start", label: "Dal", format: (x) => fmt.date(x) }, { key: "end", label: "Al", format: (x) => fmt.date(x) },
          { key: "return", label: "Portafoglio", num: true, format: pct, tone: (x) => fmt.tone(x) }, { key: "max_drawdown", label: "Ribasso max", num: true, format: (x) => fmt.pct(x) },
          { key: "benchmark_return", label: r.benchmark || "Indice", num: true, format: pct }], rows: r.stress }) }) : null,
        ui.card({ title: "Dove sei esposto", subtitle: "Gli ETF sono scomposti nei loro settori quando Yahoo fornisce la composizione", body: ui.grid(2,
          ui.h("div", null, ui.h("h3", null, "Per tipo"), boxes.kind, ui.h("h3", null, "Per valuta"), boxes.ccy),
          ui.h("div", null, ui.h("h3", null, "Per settore"), boxes.sector)) }),
        ui.grid(2, ui.card({ title: "Correlazioni", subtitle: "Vicino a 1 i titoli si muovono insieme: non diversificano", body: boxes.corr }),
          ui.card({ title: "Chi porta il rischio", subtitle: "Quota della variabilità del portafoglio dovuta a ogni titolo", body: boxes.risk })),
        notes(ctx, r.notes));
      const eqSeries = frameSeries({ dates: r.value.dates, columns: ["equity", "invested"], data: r.value.data }, { equity: "Portafoglio", invested: "Totale versato" });
      if (r.benchmark_value) eqSeries.splice(1, 0, { name: r.benchmark, dates: r.benchmark_value.dates, values: r.benchmark_value.values });
      chart(ctx, boxes.eq, "line", { series: eqSeries, yFormat: money, height: 320, label: "Valore del portafoglio nel tempo" }, disposers);
      const ddSeries = [{ name: "Portafoglio", dates: r.drawdown.dates, values: r.drawdown.values }];
      if (r.benchmark_drawdown) ddSeries.push({ name: r.benchmark, dates: r.benchmark_drawdown.dates, values: r.benchmark_drawdown.values });
      chart(ctx, boxes.dd, "line", { series: ddSeries, yFormat: "pct", baseline: 0, height: 240, label: "Distanza dal massimo precedente" }, disposers);
      const annual = r.annual || [];
      chart(ctx, boxes.yr, "bars", { categories: annual.map((a) => String(a.year)), series: [{ name: "Portafoglio", values: annual.map((a) => a.portfolio) }, ...(b ? [{ name: r.benchmark, values: annual.map((a) => a.benchmark) }] : [])], yFormat: "pct", height: 240, label: "Rendimento per anno solare" }, disposers);
      chart(ctx, boxes.contrib, "barList", r.by_asset.map((x) => ({ label: x.ticker, value: x.contribution, tone: x.contribution >= 0 ? "up" : "down" })), { format: "signedPct", label: "Contributo di ogni titolo al rendimento totale" }, disposers);
      chart(ctx, boxes.w, "line", { series: frameSeries(r.weights_history), yFormat: "pct0", height: 260, label: "Peso di ogni titolo nel tempo" }, disposers);
      chart(ctx, boxes.kind, "barList", bars(exp.by_kind), { format: "pct" }, disposers);
      chart(ctx, boxes.ccy, "barList", bars(exp.by_currency), { format: "pct" }, disposers);
      chart(ctx, boxes.sector, "barList", bars(exp.by_sector), { format: "pct" }, disposers);
      if (r.correlation && r.correlation.assets.length > 1) chart(ctx, boxes.corr, "heatmap", { rows: r.correlation.assets, columns: r.correlation.assets, values: r.correlation.matrix, min: -1, max: 1, scale: "diverging", format: (x) => fmt.num(x, 2), label: "Correlazioni tra i titoli" }, disposers);
      else ui.render(boxes.corr, ui.h("p", { class: "small muted" }, "Serve più di un titolo."));
      chart(ctx, boxes.risk, "barList", Object.entries((r.risk || {}).contributions || {}).map(([t, x]) => ({ label: t, value: x })), { format: "pct" }, disposers);
    }
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.h("div", { class: "btn-row" }, ui.h("span", { class: "small muted" }, "Esempi:"), EXAMPLES.map(([label, text]) => ui.button(label, { small: true, onClick: () => setMix(text) })),
        ui.button("Le mie posizioni", { small: true, onClick: mine }), mixesBox),
      editor,
      ui.grid(4, ui.field(ui.term("ribilanciamento", "Ribilanciamento"), rebalance), ui.field("Capitale iniziale", initial), ui.field(ui.term("pac", "Versamento mensile"), monthly), ui.field("Valuta", currency),
        ui.field(ui.term("benchmark", "Indice di confronto"), benchmark), ui.field("Dal", start), ui.field("Tasse sui guadagni (%)", tax, "stima: in Italia 26"), ui.field("Commissioni", ui.h("label", { class: "row small" }, fees, "applica i costi del broker"))),
      ui.h("div", { class: "btn-row" }, ui.button("Simula", { primary: true, onClick: run }), ui.button("Salva questo portafoglio", { small: true, onClick: saveMix })),
      out));
    loadMixes();
    if (q.get("auto") === "1" && (q.get("tab") || "simula") === "simula") run();
  }

  // ---------------------------------------------------------------- optimise
  function ottimizza(panel) {
    const list = ui.tickerList({ value: (q.get("titoli") || mix.map((r) => r.ticker).join(",")).split(",").filter(Boolean) });
    const cap = ui.number({ value: q.get("max") || 40, min: 5, max: 100 });
    const out = ui.h("div", { class: "stack" });
    const run = async () => {
      ctx.setQuery({ tab: "ottimizza", titoli: list.getValue().join(","), max: cap.value });
      ui.render(out, ui.skeleton({ lines: 6, block: true }));
      try {
        const r = await api.post("/api/portfolio/optimise", { tickers: list.getValue(), max_weight: (cap.numberValue || 100) / 100, weights: asWeights() }, { signal: ctx.signal, timeout: 180000 });
        const methods = Object.entries(r.results);
        const scatterBox = ui.h("div"), wfBox = ui.h("div");
        const wfMethod = ui.select(methods.map(([k, v]) => [k, v.label]), "min_variance");
        const walk = async () => {
          try {
            const w = await runJob(wfBox, ctx, "/api/portfolio/walkforward", { tickers: r.tickers, method: wfMethod.value, max_weight: r.max_weight }, "Prova fuori campione");
            const box = ui.h("div");
            ui.render(wfBox, ui.notice(w.beats_baseline ? "ok" : "warn", w.verdict), box,
              metricsTable(ctx, [{ label: w.label, metrics: w.metrics }, { label: w.baseline.label, metrics: w.baseline.metrics }]), notes(ctx, w.notes));
            chart(ctx, box, "line", { series: [{ name: w.label, dates: w.equity.dates, values: w.equity.values }, { name: w.baseline.label, dates: w.baseline.equity.dates, values: w.baseline.equity.values }], height: 260, yFormat: (x) => fmt.num(x, 2), label: "Valore di 1 investito: metodo contro pesi uguali, fuori campione" }, disposers);
          } catch (err) { jobError(wfBox, ctx, err); }
        };
        ui.render(out,
          ui.table({ caption: `Pesi suggeriti da ogni metodo (rischio stimato dal ${fmt.date(r.window.start)} al ${fmt.date(r.window.end)}, in ${r.currency})`, columns: [
            { key: "t", label: "Titolo" }, ...methods.map(([k, v]) => ({ key: k, label: v.label, num: true }))],
            rows: [...r.tickers.map((t) => ({ t, ...Object.fromEntries(methods.map(([k, v]) => [k, fmt.pct(v.weights[t] || 0, { digits: 0 })])) })),
              { t: "Volatilità stimata", ...Object.fromEntries(methods.map(([k, v]) => [k, fmt.pct(v.volatility)])) },
              { t: "Diversificazione", ...Object.fromEntries(methods.map(([k, v]) => [k, fmt.num(v.diversification_ratio, 2)])) }] }),
          ui.h("details", null, ui.h("summary", null, "Che cosa fa ogni metodo"), methods.map(([, v]) => ui.h("p", { class: "small" }, ui.h("strong", null, v.label + ". "), v.description, " ", (v.notes || []).slice(-1)[0] || ""))),
          ui.card({ title: "Rischio e rendimento storico", subtitle: "Ogni punto grigio è un mix possibile; la linea è la frontiera efficiente. I rendimenti passati sono l'ingrediente più debole: è una fotografia, non una promessa.", body: scatterBox }),
          ui.card({ title: "La prova onesta: fuori campione", subtitle: "A ogni ribilanciamento il metodo vede solo il passato; poi si misura com'è andata davvero", body: ui.h("div", { class: "stack" }, ui.h("div", { class: "row" }, wfMethod, ui.button("Prova", { primary: true, onClick: walk })), wfBox) }));
        chart(ctx, scatterBox, "scatter", {
          points: [...r.cloud.map((p) => ({ x: p.volatility, y: p.expected_return, group: "Portafogli casuali" })), ...r.assets.map((a) => ({ x: a.volatility, y: a.expected_return, label: a.ticker, group: "Singoli titoli" }))],
          lines: [{ name: "Frontiera efficiente", points: r.frontier.map((p) => ({ x: p.volatility, y: p.expected_return })) }],
          highlight: [...methods.filter(([k]) => ["min_variance", "risk_parity", "max_sharpe"].includes(k)).map(([, v]) => ({ x: v.volatility, y: v.expected_return, label: v.label })), ...(r.current ? [{ x: r.current.volatility, y: r.current.expected_return, label: "Il tuo mix" }] : [])],
          xLabel: "Volatilità annua", yLabel: "Rendimento annuo storico", xFormat: "pct", yFormat: "pct", height: 380, label: "Rischio e rendimento dei portafogli possibili",
        }, disposers);
      } catch (err) { if (!ctx.signal.aborted) ui.render(out, ui.errorCard(err, { compact: true, onRetry: run })); }
    };
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.h("p", null, "Scegli i titoli e un tetto al peso di ciascuno: vedrai fianco a fianco come li distribuirebbero metodi diversi. Nessun metodo conosce il futuro: quelli che usano solo il rischio (varianza minima, parità di rischio) sono i più stabili."),
      ui.field("Titoli", list), ui.grid(4, ui.field("Peso massimo per titolo (%)", cap)),
      ui.h("div", { class: "btn-row" }, ui.button("Ottimizza", { primary: true, onClick: run })), out));
    if (q.get("auto") === "1" && q.get("tab") === "ottimizza") run();
  }

  // ---------------------------------------------------------------- combinations
  function combinazioni(panel) {
    const list = ui.tickerList({ value: (q.get("titoli") || "SPY,QQQ,TLT,GLD,NVDA,MSFT,JNJ,KO,XOM,PG").split(",").filter(Boolean) });
    const k = ui.number({ value: q.get("k") || 3, min: 2, max: 10, step: 1 });
    const metric = ui.select(METRICS, q.get("metrica") || "sharpe");
    const out = ui.h("div", { class: "stack" });
    const run = async () => {
      ctx.setQuery({ tab: "combinazioni", titoli: list.getValue().join(","), k: k.value, metrica: metric.value });
      try {
        const r = await runJob(out, ctx, "/api/portfolio/combinations", { tickers: list.getValue(), k: k.numberValue, metric: metric.value }, "Valuto le combinazioni");
        const key = r.metric;
        const isPct = key !== "sharpe" && key !== "sortino" && key !== "calmar";
        const show = (x) => (isPct ? fmt.pct(x, { signed: true }) : fmt.num(x, 2));
        const box = ui.h("div");
        ui.render(out,
          ui.notice(r.rank_correlation > 0.3 ? "info" : "warn", r.verdict),
          ui.h("p", { class: "small muted" }, `${fmt.int(r.evaluated)} combinazioni valutate su ${fmt.int(r.total_combinations)}. Addestramento dal ${fmt.date(r.split.train_start)} al ${fmt.date(r.split.train_end)}, verifica dal ${fmt.date(r.split.test_start)} al ${fmt.date(r.split.test_end)}.`),
          ui.card({ title: "Quanto della classifica è sopravvissuto", subtitle: `${r.metric_label}: periodo di addestramento (orizzontale) contro periodo di verifica (verticale)`, body: box }),
          ui.table({ columns: [
            { key: "rank_train", label: "Posto in addestramento", num: true }, { key: "rank_test", label: "Posto in verifica", num: true },
            { key: "assets", label: "Titoli", render: (x) => ui.h("a", { href: `#/portafoglio?tab=simula&auto=1&pesi=${encodeURIComponent(Object.entries(x.weights).map(([t, w]) => `${t}:${Math.round(w * 1000) / 10}`).join(","))}` }, x.assets.join(", ")) },
            { key: "train", label: "Addestramento", num: true, value: (x) => x.train[key], format: (v, x) => show(x.train[key]) },
            { key: "test", label: "Verifica", num: true, value: (x) => x.test[key], format: (v, x) => show(x.test[key]) },
            { key: "dd", label: "Ribasso max in verifica", num: true, value: (x) => x.test.max_drawdown, format: (v, x) => fmt.pct(x.test.max_drawdown) }],
            rows: r.rows, sort: { key: "rank_train", dir: "asc" }, maxHeight: 460 }),
          notes(ctx, r.notes));
        chart(ctx, box, "scatter", { points: r.rows.map((x) => ({ x: x.train[key], y: x.test[key], label: x.assets.join(", "), group: "Combinazioni" })),
          highlight: [{ x: r.baseline.train[key], y: r.baseline.test[key], label: "Tutti in parti uguali" }],
          xLabel: "Addestramento", yLabel: "Verifica", xFormat: isPct ? "pct" : (x) => fmt.num(x, 2), yFormat: isPct ? "pct" : (x) => fmt.num(x, 2), height: 340, label: "Risultato in addestramento contro risultato in verifica" }, disposers);
      } catch (err) { jobError(out, ctx, err); }
    };
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.h("p", null, "Prova tutte le combinazioni di k titoli presi dall'elenco. I pesi si scelgono su una prima parte della storia e si misurano sulla parte successiva, mai vista: così vedi se le combinazioni migliori del passato lo restano."),
      ui.field("Titoli tra cui scegliere", list),
      ui.grid(4, ui.field("Quanti titoli per combinazione (k)", k), ui.field("Misura", metric)),
      ui.h("div", { class: "btn-row" }, ui.button("Cerca", { primary: true, onClick: run })), out));
    if (q.get("auto") === "1" && q.get("tab") === "combinazioni") run();
  }

  // ---------------------------------------------------------------- projection
  function proiezione(panel) {
    const years = ui.number({ value: q.get("anni") || 10, min: 1, max: 50, step: 1 });
    const initial = ui.number({ value: q.get("iniziale") || "", min: 0, placeholder: "dal profilo" });
    const monthly = ui.number({ value: q.get("mensile") || "", min: 0, placeholder: "dal profilo" });
    const mode = ui.select([["prudente", "Rendimento atteso prudente"], ["storico", "Media storica (ottimistica)"]], q.get("modo") || "prudente");
    const mean = ui.number({ value: q.get("rend") || 5, min: -10, max: 30, step: 0.5 });
    const target = ui.number({ value: q.get("obiettivo") || "", min: 0, placeholder: "facoltativo" });
    const out = ui.h("div", { class: "stack" });
    const run = async () => {
      ctx.setQuery({ tab: "proiezione", pesi: weightsToText(mix), anni: years.value, iniziale: initial.value || null, mensile: monthly.value || null, modo: mode.value, rend: mean.value, obiettivo: target.value || null });
      ui.render(out, ui.skeleton({ lines: 5, block: true }));
      try {
        const body = { weights: asWeights(), years: years.numberValue, annual_mean: mode.value === "prudente" ? (mean.numberValue || 0) / 100 : null };
        if (Number.isFinite(initial.numberValue)) body.initial = initial.numberValue;
        if (Number.isFinite(monthly.numberValue)) body.monthly_contribution = monthly.numberValue;
        if (Number.isFinite(target.numberValue)) body.target = target.numberValue;
        const r = await api.post("/api/portfolio/project", body, { signal: ctx.signal, timeout: 180000 });
        const money = (x) => fmt.money(x, r.currency, 0);
        const p = r.terminal.percentiles;
        const box = ui.h("div");
        ui.render(out,
          ui.notice("info", r.label),
          (r.warnings || []).map((w) => ui.notice("warn", w)),
          ui.stats([
            { label: "Caso tipico (mediana)", term: "mediana", value: money(p.p50), sub: `versati ${money(r.invested_total)}` },
            { label: "Caso sfavorevole", term: "percentile", value: money(p.p5), sub: "1 volta su 20 va peggio" },
            { label: "Caso favorevole", value: money(p.p95), sub: "1 volta su 20 va meglio" },
            { label: "Probabilità di finire sotto il versato", value: fmt.pct(r.prob_loss, { digits: 0 }) },
            r.prob_target !== undefined && r.prob_target !== null ? { label: "Probabilità di raggiungere l'obiettivo", value: fmt.pct(r.prob_target, { digits: 0 }) } : null,
            { label: "Ribasso da mettere in conto", term: "max_drawdown", value: fmt.pct(r.max_drawdown.median), sub: `nei casi peggiori ${fmt.pct(r.max_drawdown.p95)}` },
          ]),
          ui.card({ title: "Ventaglio dei risultati possibili", body: box }),
          ui.h("h3", null, "Ipotesi usate"), notes(ctx, r.assumptions, "small"));
        chart(ctx, box, "fan", { dates: r.fan.dates, bands: [{ lower: r.fan.p5, upper: r.fan.p95, name: "5°–95° percentile" }, { lower: r.fan.p25, upper: r.fan.p75, name: "25°–75° percentile" }], median: r.fan.p50, lines: [{ name: "Totale versato", values: r.invested, dash: true, color: "s2" }], yFormat: money, height: 340, label: "Proiezione del valore del portafoglio con fasce di percentili" }, disposers);
      } catch (err) { if (!ctx.signal.aborted) ui.render(out, ui.errorCard(err, { compact: true, onRetry: run })); }
    };
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.h("p", null, "Una simulazione Monte Carlo estrae migliaia di futuri possibili dal comportamento passato del mix scelto nella scheda Simula. Non è una previsione: mostra quanto può essere largo il ventaglio."),
      ui.h("p", { class: "small muted" }, `Mix: ${mix.map((r) => `${r.ticker} ${fmt.pct(r.weight, { digits: 0 })}`).join(", ")}`),
      ui.grid(4, ui.field("Anni", years), ui.field("Capitale iniziale", initial), ui.field(ui.term("pac", "Versamento mensile"), monthly), ui.field("Obiettivo", target),
        ui.field("Rendimento medio", mode), ui.field("Rendimento atteso prudente (% l'anno)", mean, "usato solo con la scelta prudente")),
      ui.h("div", { class: "btn-row" }, ui.button("Proietta", { primary: true, onClick: run })), out));
    if (q.get("auto") === "1" && q.get("tab") === "proiezione") run();
  }

  ui.render(root, ui.h("div", { class: "page" },
    ui.pageHead({ title: "Portafoglio", subtitle: "Simula un mix di titoli sul passato, confrontalo con un indice, prova combinazioni e guarda il ventaglio dei futuri possibili." }),
    ui.card({ body: ui.tabs([
      { key: "simula", label: "Simula", render: (p) => void simula(p) },
      { key: "ottimizza", label: "Ottimizza", render: (p) => void ottimizza(p) },
      { key: "combinazioni", label: "Combinazioni", render: (p) => void combinazioni(p) },
      { key: "proiezione", label: "Proiezione", render: (p) => void proiezione(p) },
    ], { active: q.get("tab") || "simula", onChange: (key) => ctx.setQuery({ tab: key }) }) })));
  return () => disposers.forEach((fn) => fn());
}
