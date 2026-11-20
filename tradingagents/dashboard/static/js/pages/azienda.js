// Page "azienda": the detailed report of one instrument: health, statements, valuation, dividends, price.
import { askTicker, chart, loadInto, notes, tableRows, tickerFrom, tickerLinks } from "../pagekit.js";

export const meta = { key: "azienda", title: "Azienda" };

const VERDICT_TONE = { solido: "ok", fragile: "bad", "da approfondire": "warn" };
const SCENARIO_IT = { prudente: "Prudente", base: "Base", ottimista: "Ottimista" };
const MONTHS = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"];

export async function mount(root, ctx) {
  const { ui, api, fmt } = ctx;
  const ticker = tickerFrom(ctx);
  if (!ticker) {
    askTicker(root, ctx, "azienda", "Azienda", "Scrivi un ticker per leggere il rapporto: salute dei conti, bilanci, valutazione, dividendi e comportamento del prezzo.");
    return () => {};
  }
  ctx.state.ticker = ticker;
  const disposers = [];
  const body = ui.h("div", { class: "page" });
  ui.render(root, ui.h("div", { class: "page" },
    ui.pageHead({ title: `Azienda · ${ticker}`, actions: ui.h("div", { class: "btn-row" }, tickerLinks(ctx, ticker, "azienda"),
      ui.h("a", { class: "btn small", href: `/api/company/${encodeURIComponent(ticker)}/report.md` }, "Scarica il rapporto"),
      ui.button("Stampa", { small: true, onClick: () => window.print() })) }),
    body));

  const year = (iso) => String(iso).slice(0, 4);
  const frameRows = (frame) => (frame && frame.dates ? frame.dates.map((d, i) => {
    const row = { date: d };
    for (const c of frame.columns) row[c] = frame.data[c][i];
    return row;
  }) : []);

  function summaryCard(r) {
    const d = r.dossier || {};
    const verdict = d.verdict || {};
    const pillars = (d.pillar_order || Object.keys(d.pillars || {})).map((key) => {
      const p = d.pillars[key];
      return ui.h("div", { class: "stack" },
        ui.h("div", { class: "row spread" }, ui.h("strong", null, p.label), ui.h("span", { class: "small muted" }, p.score === null || p.score === undefined ? "non valutabile" : `${fmt.int(Math.round(p.score))} su 100`)),
        p.score === null || p.score === undefined ? null : ui.scoreBar(p.score),
        ui.h("div", { class: "small" }, p.summary || ""),
        notes(ctx, p.points));
    });
    return ui.card({ title: "Sintesi", body: ui.h("div", { class: "stack" },
      verdict.class ? ui.h("div", { class: "row" }, ui.pill(verdict.class, VERDICT_TONE[verdict.class] || ""), ui.h("span", { class: "small muted" }, "classe assegnata da regole fisse, non una previsione")) : null,
      (r.summary || []).slice(0, 1).map((t) => ui.h("p", null, t)),
      pillars.length ? ui.grid(Math.min(3, pillars.length), ...pillars) : null,
      d.alternative && d.alternative.text ? ui.notice("info", d.alternative.text) : null) });
  }

  function healthCard(h) {
    if (!h) return null;
    if (!h.applicable) return ui.card({ title: "Salute finanziaria", body: ui.notice("info", h.note || "Non applicabile a questo strumento.") });
    const pillars = Object.values(h.pillars || {}).filter((p) => !p.skipped).map((p) => ui.h("div", { class: "stack" },
      ui.h("div", { class: "row spread" }, ui.h("strong", null, p.label), ui.h("span", { class: "small muted" }, p.score === null || p.score === undefined ? fmt.NA : `${fmt.int(Math.round(p.score))} su 100`)),
      p.score === null || p.score === undefined ? null : ui.scoreBar(p.score),
      ui.checks(p.checks)));
    const pio = h.piotroski || {};
    const alt = h.altman || {};
    const ben = h.beneish || {};
    return ui.card({ title: "Salute finanziaria", subtitle: `Bilanci al ${h.as_of ? fmt.date(h.as_of) : fmt.NA} · dati disponibili ${fmt.pct(h.coverage, { digits: 0 })}`, body: ui.h("div", { class: "stack" },
      ui.stats([
        { label: "Voto", value: h.grade || fmt.NA, sub: "da A (solido) a E (fragile)" },
        { label: "Punteggio", value: h.score === null || h.score === undefined ? fmt.NA : `${fmt.int(Math.round(h.score))} / 100` },
        { label: "Piotroski", term: "piotroski", value: pio.score === null || pio.score === undefined ? fmt.NA : `${pio.score} su ${pio.available}` },
        { label: "Altman Z", term: "altman", value: alt.z === null || alt.z === undefined ? fmt.NA : fmt.num(alt.z, 2), sub: alt.zone ? { safe: "zona sicura", grey: "zona grigia", distress: "zona di stress" }[alt.zone] : "" },
        { label: "Beneish M", term: "beneish", value: ben.m === null || ben.m === undefined ? fmt.NA : fmt.num(ben.m, 2), sub: ben.flag === true ? "possibile abbellimento dei conti" : ben.flag === false ? "nessun segnale" : "" },
      ]),
      h.note ? ui.h("p", { class: "small muted" }, h.note) : null,
      (h.red_flags || []).length ? ui.notice("warn", ui.h("div", null, ui.h("strong", null, "Segnali di allarme"), notes(ctx, h.red_flags, "small"))) : null,
      (h.strengths || []).length ? ui.notice("ok", ui.h("div", null, ui.h("strong", null, "Punti di forza"), notes(ctx, h.strengths, "small"))) : null,
      ui.grid(2, ...pillars),
      ui.h("details", null, ui.h("summary", null, "I nove segnali di Piotroski"), ui.checks(pio.components), ui.h("p", { class: "small muted" }, pio.text || "")),
      ui.h("p", { class: "small muted" }, [alt.text, ben.text].filter(Boolean).join(" "))) });
  }

  function accountsCard(f) {
    if (!f) return null;
    const a = f.annual;
    const cats = a.dates.map(year);
    const col = (key) => (a.data[key] || []).map((v) => (v === null ? null : v));
    const big = (v) => fmt.big(v, f.currency);
    const boxes = [ui.h("div"), ui.h("div"), ui.h("div"), ui.h("div")];
    const ratios = f.ratios || { dates: [], data: {} };
    queueMicrotask(() => {
      chart(ctx, boxes[0], "bars", { categories: cats, series: [{ name: "Ricavi", values: col("revenue") }, { name: "Risultato operativo", values: col("operating_income") }, { name: "Utile netto", values: col("net_income") }], yFormat: big, height: 260, label: `Ricavi, risultato operativo e utile netto di ${ticker} per anno fiscale` }, disposers);
      chart(ctx, boxes[1], "bars", { categories: cats, series: [{ name: "Cassa operativa", values: col("operating_cash_flow") }, { name: "Investimenti", values: col("capex") }, { name: "Cassa libera", values: col("free_cash_flow") }], yFormat: big, height: 260, label: `Flussi di cassa di ${ticker} per anno fiscale` }, disposers);
      chart(ctx, boxes[2], "bars", { categories: ratios.dates.map(year), series: [{ name: "Margine lordo", values: ratios.data.gross_margin || [] }, { name: "Margine operativo", values: ratios.data.operating_margin || [] }, { name: "Margine netto", values: ratios.data.net_margin || [] }], yFormat: "pct", height: 260, label: `Margini di ${ticker} per anno fiscale` }, disposers);
      chart(ctx, boxes[3], "bars", { categories: cats, series: [{ name: "Debito totale", values: col("total_debt") }, { name: "Cassa e investimenti", values: col("cash_and_investments") }], yFormat: big, height: 260, label: `Debito e cassa di ${ticker} per anno fiscale` }, disposers);
    });
    const table = (frame) => {
      const keys = frame.columns.filter((k) => frame.data[k].some((v) => v !== null));
      return ui.table({
        columns: [{ key: "label", label: `Voce (${f.currency})` }, ...frame.dates.map((d, i) => ({ key: "p" + i, label: fmt.date(d), num: true }))],
        rows: keys.map((k) => {
          const row = { label: (f.labels || {})[k] || k };
          frame.dates.forEach((d, i) => { const v = frame.data[k][i]; row["p" + i] = v === null ? fmt.NA : Math.abs(v) < 1000 ? fmt.num(v, 2) : fmt.big(v); });
          return row;
        }), maxHeight: 460,
      });
    };
    const g = f.growth || {};
    return ui.card({ title: "Conti", subtitle: `Bilanci in ${f.currency}, fonte Yahoo Finance`, body: ui.h("div", { class: "stack" },
      ui.stats(["revenue", "net_income", "eps_diluted", "free_cash_flow"].filter((k) => g[k]).map((k) => ({
        label: `Crescita ${{ revenue: "ricavi", net_income: "utile", eps_diluted: "utile per azione", free_cash_flow: "cassa libera" }[k]}`,
        value: fmt.pct(g[k].cagr, { signed: true }), sub: `l'anno, su ${fmt.num(g[k].years, 0)} anni` }))),
      ui.grid(2, ...boxes),
      ui.tabs([
        { key: "annuali", label: "Tabella annuale", render: (p) => void ui.render(p, table(f.annual)) },
        { key: "trimestrali", label: "Tabella trimestrale", render: (p) => void ui.render(p, table(f.quarterly)) },
        { key: "indici", label: "Indici per anno", render: (p) => void ui.render(p, ui.table({
          columns: [{ key: "label", label: "Indice" }, ...ratios.dates.map((d, i) => ({ key: "p" + i, label: year(d), num: true }))],
          rows: (ratios.columns || []).map((k) => { const row = { label: k.replaceAll("_", " ") }; ratios.dates.forEach((d, i) => { const v = ratios.data[k][i]; row["p" + i] = v === null ? fmt.NA : Math.abs(v) < 5 ? fmt.pct(v) : fmt.num(v, 1); }); return row; }),
          maxHeight: 460 })) },
      ])) });
  }

  function valuationCard(v) {
    if (!v) return null;
    const cur = v.currency;
    const hist = v.history || {};
    const labels = v.multiple_labels || {};
    const multiples = Object.entries(v.multiples || {}).filter(([k, x]) => x !== null && labels[k]).map(([k, x]) => [labels[k].label, k.includes("yield") ? fmt.pct(x) : fmt.num(x, 1)]);
    const histRows = ["pe", "ps", "pb", "p_fcf"].filter((k) => hist.current && hist.current[k] !== null && hist.current[k] !== undefined).map((k) => ({
      label: { pe: "Prezzo / utili", ps: "Prezzo / ricavi", pb: "Prezzo / patrimonio", p_fcf: "Prezzo / cassa libera" }[k],
      current: fmt.num(hist.current[k], 1), median: fmt.num((hist.median || {})[k], 1), low: fmt.num((hist.low || {})[k], 1), high: fmt.num((hist.high || {})[k], 1),
      pct: (hist.percentile || {})[k] }));
    const dcfBox = ui.h("div");
    const drawDcf = (d) => {
      const dcf = d.dcf || {};
      if (!dcf.applicable) { ui.render(dcfBox, ui.notice("info", dcf.note || (d.notes || [])[0] || "La stima a flussi di cassa non si applica a questo titolo.")); return; }
      const inp = dcf.inputs;
      const res = dcf.result || {};
      const fields = [["growth_1", "Crescita anni 1-5 (%)", 100], ["growth_2", "Crescita anni 6-10 (%)", 100], ["terminal_growth", "Crescita finale (%)", 100], ["discount_rate", "Tasso di sconto (%)", 100]];
      const inputs = {};
      let timer = null;
      const recompute = () => {
        clearTimeout(timer);
        timer = setTimeout(async () => {
          const bodyIn = {};
          for (const [k, , scale] of fields) { const n = inputs[k].numberValue; if (Number.isFinite(n)) bodyIn[k] = n / scale; }
          try { drawDcf(await api.post(`/api/company/${encodeURIComponent(ticker)}/dcf`, bodyIn, { signal: ctx.signal })); } catch (err) { ui.toast(err.message, { tone: "bad" }); }
        }, 500);
      };
      for (const [k, , scale] of fields) inputs[k] = ui.number({ value: Math.round(inp[k] * scale * 100) / 100, step: 0.5, onChange: recompute });
      const sens = dcf.sensitivity;
      const heat = ui.h("div");
      const scen = Object.entries(d.scenarios || {}).map(([k, s]) => ({ label: SCENARIO_IT[k] || k, value: fmt.money(s.value_per_share, cur), sub: `${fmt.pct(s.margin_of_safety, { signed: true })} rispetto al prezzo`, tone: fmt.tone(s.margin_of_safety) }));
      ui.render(dcfBox, ui.h("div", { class: "stack" },
        ui.h("p", { class: "small muted" }, "Stima, non previsione: cambia le ipotesi e guarda quanto cambia il risultato. Piccole variazioni del tasso di sconto spostano molto il valore."),
        ui.grid(4, ...fields.map(([k, label]) => ui.field(label, inputs[k]))),
        ui.stats([
          { label: "Valore stimato per azione", term: "dcf", value: fmt.money(res.value_per_share, cur) },
          { label: "Prezzo di oggi", value: fmt.money(d.price, cur) },
          { label: "Quota del valore finale", term: "valore_terminale", value: fmt.pct(res.terminal_share, { digits: 0 }), sub: "parte della stima che dipende dal lontano futuro" },
          { label: "Crescita implicita nel prezzo", term: "crescita_implicita", value: d.implied_growth && d.implied_growth.applicable ? fmt.pct(d.implied_growth.growth_1) : fmt.NA, sub: d.implied_growth && d.implied_growth.historical_growth_1 !== undefined ? `storica: ${fmt.pct(d.implied_growth.historical_growth_1)}` : "" },
        ]),
        d.implied_growth && d.implied_growth.text ? ui.h("p", null, d.implied_growth.text) : null,
        scen.length ? ui.stats(scen) : null,
        sens ? ui.h("div", null, ui.h("div", { class: "small muted" }, "Valore per azione al variare di crescita iniziale (righe) e tasso di sconto (colonne):"), heat) : null));
      if (sens) queueMicrotask(() => chart(ctx, heat, "heatmap", { rows: sens.index.map((g) => fmt.pct(Number(g))), columns: sens.columns.map((c) => fmt.pct(Number(c))), values: sens.rows, scale: "sequential", format: (x) => fmt.num(x, 0), label: "Sensibilità del valore per azione alle ipotesi" }, disposers));
    };
    queueMicrotask(() => drawDcf(v));
    return ui.card({ title: "Valutazione", subtitle: `Prezzo ${fmt.money(v.price, cur)} al ${fmt.date(v.price_date)} · ${v.disclaimer || "stima, non previsione"}`, body: ui.h("div", { class: "stack" },
      ui.dl(multiples),
      histRows.length ? ui.table({ caption: "I multipli di oggi rispetto alla storia della stessa azienda (ultimi anni fiscali)", columns: [
        { key: "label", label: "Multiplo" }, { key: "current", label: "Oggi", num: true }, { key: "median", label: "Mediana", num: true }, { key: "low", label: "Minimo", num: true }, { key: "high", label: "Massimo", num: true },
        { key: "pct", label: "Posizione", num: true, format: (x) => (x === null || x === undefined ? fmt.NA : `${fmt.int(Math.round(x))}° percentile`) }], rows: histRows }) : null,
      ui.h("h3", null, "Stima a flussi di cassa"), dcfBox,
      notes(ctx, v.notes)) });
  }

  function dividendsCard(d, cur) {
    if (!d || !d.history) return null;
    const rows = tableRows(d.history).filter((r) => r.dps > 0);
    if (!rows.length) return ui.card({ title: "Dividendi", body: ui.h("p", { class: "muted" }, "Questo strumento non ha pagato dividendi nel periodo disponibile.") });
    const box = ui.h("div");
    const last = rows.slice(-25);
    queueMicrotask(() => chart(ctx, box, "bars", { categories: last.map((r) => String(r._index)), series: [{ name: "Dividendo per azione", values: last.map((r) => r.dps) }], yFormat: (x) => fmt.money(x, cur), height: 240, label: "Dividendo per azione per anno" }, disposers));
    const s = d.streak || {};
    return ui.card({ title: "Dividendi", body: ui.h("div", { class: "stack" },
      ui.stats([
        { label: "Ultimo dividendo annuo", value: fmt.money(s.last_dps, cur) },
        { label: "Anni di pagamento", value: fmt.int(s.years_paid) },
        { label: "Anni senza tagli", value: fmt.int(s.years_without_cut) },
        { label: "Crescita a 5 anni", value: fmt.pct(s.cagr_5y, { signed: true }), sub: "l'anno" },
      ]), box) });
  }

  function fundCard(f) {
    if (!f) return null;
    const sectors = Object.entries(f.sector_weightings || {}).filter(([, w]) => w > 0).sort((a, b) => b[1] - a[1]);
    const box = ui.h("div");
    queueMicrotask(() => chart(ctx, box, "barList", sectors.map(([k, w]) => ({ label: k.replaceAll("_", " "), value: w })), { format: "pct", label: "Peso dei settori nel fondo" }, disposers));
    return ui.card({ title: "Composizione del fondo", body: ui.h("div", { class: "stack" },
      ui.stats([{ label: "Costo annuo", term: "ter", value: f.expense_ratio === null || f.expense_ratio === undefined ? fmt.NA : fmt.pct(f.expense_ratio > 0.05 ? f.expense_ratio / 100 : f.expense_ratio, { digits: 2 }) },
        ...Object.entries(f.asset_classes || {}).filter(([, w]) => w > 0.005).map(([k, w]) => ({ label: { stockPosition: "Azioni", bondPosition: "Obbligazioni", cashPosition: "Liquidità", otherPosition: "Altro", preferredPosition: "Privilegiate", convertiblePosition: "Convertibili" }[k] || k, value: fmt.pct(w, { digits: 0 }) }))]),
      ui.grid(2, ui.h("div", null, ui.h("h3", null, "Settori"), box),
        ui.h("div", null, ui.h("h3", null, "Principali titoli"), ui.table({ columns: [{ key: "symbol", label: "Ticker" }, { key: "name", label: "Nome" }, { key: "weight", label: "Peso", num: true, format: (x) => fmt.pct(x) }], rows: f.top_holdings || [] })))) });
  }

  function priceCard(p, cur) {
    if (!p) return null;
    const s = p.summary || {};
    const eqBox = ui.h("div"), ddBox = ui.h("div"), histBox = ui.h("div"), seasBox = ui.h("div");
    const dist = (p.distribution || {}).histogram;
    const seas = tableRows((p.seasonality || {}).table);
    queueMicrotask(() => {
      if (p.series && p.series.equity) chart(ctx, eqBox, "line", { series: [{ name: "Valore di 1 investito (dividendi reinvestiti)", dates: p.series.equity.dates, values: p.series.equity.values }], scale: "log", height: 260, yFormat: (x) => fmt.num(x, x < 10 ? 2 : 0), label: `Crescita di un investimento in ${ticker}, scala logaritmica` }, disposers);
      if (p.series && p.series.drawdown) chart(ctx, ddBox, "line", { series: [{ name: "Distanza dal massimo", dates: p.series.drawdown.dates, values: p.series.drawdown.values, color: "s8" }], area: true, baseline: 0, yFormat: "pct", height: 200, label: `Distanza di ${ticker} dal massimo precedente` }, disposers);
      if (dist) chart(ctx, histBox, "histogram", { edges: dist.edges, counts: dist.counts, overlay: dist.normal_counts ? { name: "Curva normale", values: dist.normal_counts } : undefined, xFormat: "pct", height: 220, label: "Distribuzione dei rendimenti giornalieri" }, disposers);
      if (seas.length) chart(ctx, seasBox, "bars", { categories: seas.map((r) => MONTHS[Number(r._index) - 1] || r._index), series: [{ name: "Rendimento medio del mese", values: seas.map((r) => r.mean) }], yFormat: "pct", height: 220, label: "Rendimento medio per mese dell'anno" }, disposers);
    });
    const hold = tableRows((p.holding_periods || {}).table);
    const epis = tableRows((p.drawdowns || {}).episodes).slice(0, 6);
    return ui.card({ title: "Prezzo e rischio", subtitle: `Dal ${fmt.date(s.start)} al ${fmt.date(s.end)}${p.benchmark ? ` · confronto con ${p.benchmark}` : ""}`, body: ui.h("div", { class: "stack" },
      ui.stats([
        { label: "Rendimento annuo", term: "cagr", value: fmt.pct(s.cagr, { signed: true }) },
        { label: "Volatilità annua", term: "volatilita", value: fmt.pct(s.volatility) },
        { label: "Ribasso massimo", term: "max_drawdown", value: fmt.pct(s.max_drawdown) },
        { label: "Anno peggiore", value: fmt.pct(s.worst_year, { signed: true }) },
        { label: "Beta", term: "beta", value: p.market_model ? fmt.num(p.market_model.beta, 2) : fmt.NA },
      ]),
      [p.trend, p.volatility, p.market_model].filter((x) => x && x.text).map((x) => ui.h("p", { class: "small" }, x.text)),
      eqBox, ddBox,
      ui.grid(2,
        ui.h("div", null, ui.h("h3", null, "Chi ha tenuto per anni, com'è andata"), ui.table({ columns: [
          { key: "_index", label: "Anni di possesso" }, { key: "worst", label: "Caso peggiore", num: true, format: (x) => fmt.pct(x, { signed: true }) }, { key: "median", label: "Caso tipico", num: true, format: (x) => fmt.pct(x, { signed: true }) }, { key: "best", label: "Caso migliore", num: true, format: (x) => fmt.pct(x, { signed: true }) }, { key: "share_positive", label: "Finiti in guadagno", num: true, format: (x) => fmt.pct(x, { digits: 0 }) }], rows: hold }),
          ui.h("p", { class: "small muted" }, (p.holding_periods || {}).note || "")),
        ui.h("div", null, ui.h("h3", null, "I ribassi più profondi"), ui.table({ columns: [
          { key: "peak", label: "Dal massimo del", format: (x) => (x ? fmt.date(x) : fmt.NA) }, { key: "trough", label: "Minimo il", format: (x) => (x ? fmt.date(x) : fmt.NA) }, { key: "depth", label: "Profondità", num: true, format: (x) => fmt.pct(x) }, { key: "recovery", label: "Recuperato il", format: (x) => (x ? fmt.date(x) : "non ancora") }], rows: epis }))),
      ui.grid(2, ui.h("div", null, ui.h("h3", null, "Rendimenti giornalieri"), histBox), ui.h("div", null, ui.h("h3", null, "Stagionalità"), seasBox, ui.h("p", { class: "small muted" }, (p.seasonality || {}).note || ""))),
      notes(ctx, p.notes)) });
  }

  function eventsCard(e) {
    if (!e) return null;
    const cal = e.calendar || {};
    return ui.card({ title: "Eventi", body: ui.h("div", { class: "stack" },
      ui.dl([["Prossima trimestrale", (cal.earnings_dates || []).length ? fmt.date(cal.earnings_dates[0]) : null, "trimestrale"], ["Stacco del dividendo", cal.ex_dividend_date ? fmt.date(cal.ex_dividend_date) : null, "stacco_cedola"], ["Pagamento del dividendo", cal.dividend_date ? fmt.date(cal.dividend_date) : null]]),
      ui.table({ caption: "Risultati trimestrali", columns: [
        { key: "date", label: "Data", format: (x) => fmt.date(x) }, { key: "eps_estimate", label: "Utile atteso", num: true, format: (x) => fmt.num(x, 2) }, { key: "eps_reported", label: "Utile dichiarato", num: true, format: (x) => fmt.num(x, 2) }, { key: "surprise_pct", label: "Sorpresa", num: true, format: (x) => fmt.pct(x, { signed: true }), tone: (x) => fmt.tone(x) }],
        rows: e.earnings || [], maxHeight: 320, empty: "Nessun risultato trimestrale disponibile." })) });
  }

  await loadInto(body, ctx, () => api.get(`/api/company/${encodeURIComponent(ticker)}`, undefined, { signal: ctx.signal, timeout: 120000 }), (r) => {
    const h1 = root.querySelector(".page-head h1");
    if (h1) h1.textContent = `${r.name} · ${ticker}`;
    const header = (r.dossier || {}).header || {};
    const missing = (r.unavailable || []).map((u) => ui.notice("info", `${u.label}: non disponibile (${u.reason}).`));
    const kindNote = r.kind === "crypto" ? ui.notice("info", "Una criptovaluta non ha bilanci né flussi di cassa: qui trovi solo il comportamento del prezzo.") : null;
    ui.render(body,
      ui.h("div", { class: "small muted" }, [header.sector, header.industry, header.country, header.market_cap ? `capitalizzazione ${fmt.big(header.market_cap, header.currency)}` : null].filter(Boolean).join(" · ")),
      kindNote, summaryCard(r), healthCard(r.health), accountsCard(r.fundamentals), valuationCard(r.valuation),
      fundCard(r.fund), dividendsCard(r.dividends, r.currency), priceCard(r.price, r.currency), eventsCard(r.events),
      missing, notes(ctx, (r.dossier || {}).caveats));
  }, { ticker });
  return () => disposers.forEach((fn) => fn());
}
