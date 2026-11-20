// Page "consulente": the rule-based advisor. Profile, positions, review, pre-trade check, rebalancing, journal.
import { chart, notes, parseWeights } from "../pagekit.js";

export const meta = { key: "consulente", title: "Consulente" };

const METHODS = [["equal_weight", "Pesi uguali"], ["inverse_volatility", "Inverso della volatilità"], ["min_variance", "Varianza minima"],
  ["risk_parity", "Parità di rischio"], ["max_diversification", "Massima diversificazione"], ["max_sharpe", "Massimo Sharpe (stima)"], ["custom", "Pesi scelti da me"]];
const VERDICT_TONE = { procedi: "ok", riduci: "warn", aspetta: "warn", evita: "bad", solido: "ok", "da approfondire": "warn", fragile: "bad", "non valutabile": "" };
const SEVERITY_TONE = { alta: "bad", media: "warn", bassa: "" };
const ACTIONS = ["compra", "vendi", "mantieni", "non comprare", "ribilancia"];

export async function mount(root, ctx) {
  const { ui, api, fmt } = ctx;
  const q = ctx.query;
  const disposers = [];
  const pctIn = (x) => (x === null || x === undefined ? "" : Math.round(x * 1000) / 10);
  const signed = (x) => fmt.pct(x, { signed: true });
  const guard = (fn) => (panel) => {
    ui.render(panel, ui.skeleton({ lines: 5 }));
    Promise.resolve(fn(panel)).catch((err) => { if (!ctx.signal.aborted) ui.render(panel, ui.errorCard(err, { onRetry: () => guard(fn)(panel) })); });
  };
  const get = (path) => api.get(path, undefined, { signal: ctx.signal, timeout: 120000 });

  // ---------------------------------------------------------------- profile
  async function profilo(panel) {
    const { profile: p, risk_levels: levels } = await get("/api/advisor/profile");
    const f = {
      name: ui.h("input", { type: "text", value: p.name || "", placeholder: "facoltativo" }),
      base_currency: ui.select(["EUR", "USD", "GBP", "CHF"], p.base_currency),
      capital: ui.number({ value: p.capital, min: 0 }),
      monthly_contribution: ui.number({ value: p.monthly_contribution, min: 0 }),
      horizon_years: ui.number({ value: p.horizon_years, min: 1, max: 50, step: 1 }),
      risk_level: ui.select(Object.entries(levels).map(([k, v]) => [k, v.label]), p.risk_level, { onChange: () => drawLevel() }),
      max_drawdown_tolerance: ui.number({ value: pctIn(p.max_drawdown_tolerance), min: 1, max: 90 }),
      max_position_weight: ui.number({ value: pctIn(p.max_position_weight), min: 1, max: 100 }),
      max_fund_weight: ui.number({ value: pctIn(p.max_fund_weight), min: 1, max: 100 }),
      min_positions: ui.number({ value: p.min_positions, min: 1, max: 100, step: 1 }),
      benchmark: ui.h("input", { type: "text", value: p.benchmark || "", placeholder: "es. SWDA.MI" }),
      tax_rate: ui.number({ value: pctIn(p.tax_rate), min: 0, max: 60 }),
      risk_free: ui.number({ value: pctIn(p.risk_free), min: 0, max: 20, step: 0.1 }),
      notes: ui.h("textarea", { rows: 3, placeholder: "Obiettivi, vincoli, cose da ricordare" }, p.notes || ""),
    };
    const levelText = ui.h("div");
    const drawLevel = () => {
      const l = levels[f.risk_level.value];
      ui.render(levelText, ui.notice("info", `${l.label}: ${l.description} Quota azionaria indicativa ${fmt.pct(l.equity_share[0], { digits: 0 })}–${fmt.pct(l.equity_share[1], { digits: 0 })}, ribasso sopportabile circa ${fmt.pct(l.max_drawdown_tolerance, { digits: 0 })}.`));
    };
    const save = async () => {
      const pct = (el) => (Number.isFinite(el.numberValue) ? el.numberValue / 100 : undefined);
      const body = {
        name: f.name.value.trim(), base_currency: f.base_currency.value, capital: f.capital.numberValue, monthly_contribution: f.monthly_contribution.numberValue,
        horizon_years: f.horizon_years.numberValue, risk_level: f.risk_level.value, max_drawdown_tolerance: pct(f.max_drawdown_tolerance),
        max_position_weight: pct(f.max_position_weight), max_fund_weight: pct(f.max_fund_weight), min_positions: f.min_positions.numberValue,
        benchmark: f.benchmark.value.trim().toUpperCase(), tax_rate: pct(f.tax_rate), risk_free: pct(f.risk_free), notes: f.notes.value,
      };
      try { await api.put("/api/advisor/profile", body); ui.toast("Profilo salvato."); } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    };
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.h("p", null, "Il consulente applica regole fisse a partire da questo profilo: il peso massimo di un titolo, il ribasso che sei disposto a sopportare, l'indice con cui confrontarti. Non usa intelligenza artificiale e non conosce il futuro."),
      ui.grid(4, ui.field("Nome", f.name), ui.field("Valuta di riferimento", f.base_currency), ui.field("Capitale investito", f.capital), ui.field(ui.term("pac", "Versamento mensile"), f.monthly_contribution)),
      ui.grid(4, ui.field("Orizzonte (anni)", f.horizon_years), ui.field("Profilo di rischio", f.risk_level), ui.field(ui.term("max_drawdown", "Ribasso massimo sopportabile (%)"), f.max_drawdown_tolerance), ui.field(ui.term("benchmark", "Indice di confronto"), f.benchmark)),
      levelText,
      ui.grid(4, ui.field("Peso massimo di un singolo titolo (%)", f.max_position_weight), ui.field("Peso massimo di un fondo o ETF (%)", f.max_fund_weight), ui.field("Numero minimo di posizioni", f.min_positions), ui.field("Tasse sui guadagni (%)", f.tax_rate, "in Italia 26; 12,5 sui titoli di Stato")),
      ui.grid(2, ui.field("Rendimento senza rischio (%)", f.risk_free, "serve per l'indice di Sharpe"), ui.field("Note", f.notes)),
      ui.h("div", { class: "btn-row" }, ui.button("Salva il profilo", { primary: true, onClick: save }))));
    drawLevel();
  }

  // ---------------------------------------------------------------- positions
  async function posizioni(panel) {
    const data = await get("/api/advisor/holdings");
    const v = data.value;
    const cur = v.currency;
    const money = (x) => fmt.money(x, cur, 2);
    const ticker = ui.h("input", { type: "text", placeholder: "es. SWDA.MI", spellcheck: "false" });
    const units = ui.number({ min: 0, step: "any" });
    const price = ui.number({ min: 0, step: "any" });
    const opened = ui.h("input", { type: "date" });
    const note = ui.h("input", { type: "text", placeholder: "facoltativa" });
    const cash = ui.number({ value: data.holdings.cash, min: 0 });
    const redraw = () => guard(posizioni)(panel);
    const add = async () => {
      const t = ticker.value.trim().toUpperCase();
      if (!t || !(units.numberValue > 0) || !(price.numberValue > 0)) { ui.toast("Servono ticker, quantità e prezzo medio di carico.", { tone: "warn" }); return; }
      try {
        await api.post("/api/advisor/holdings", { ticker: t, units: units.numberValue, avg_price: price.numberValue, opened: opened.value || null, note: note.value });
        ui.toast(`${t} salvato.`); redraw();
      } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    };
    const saveCash = async () => {
      try { await api.put("/api/advisor/holdings", { ...data.holdings, cash: cash.numberValue || 0 }); ui.toast("Liquidità aggiornata."); redraw(); } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    };
    const remove = async (t) => {
      if (!(await ui.modal({ title: `Togliere ${t}?`, body: "La posizione verrà tolta dall'elenco del consulente. Non tocca il tuo conto presso il broker.", confirmLabel: "Togli", danger: true }))) return;
      try { await api.del(`/api/advisor/holdings/${encodeURIComponent(t)}`); redraw(); } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    };
    const pie = ui.h("div");
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.stats([
        { label: "Valore totale", value: money(v.total), sub: `al ${fmt.date(v.as_of)}` },
        { label: "Investito", value: money(v.invested) },
        { label: "Liquidità", value: money(v.cash), sub: fmt.pct(v.cash_weight, { digits: 0 }) },
        { label: "Posizioni", value: fmt.int(v.positions.length) },
      ]),
      (v.missing || []).length ? ui.notice("warn", `Senza prezzo sul disco: ${v.missing.join(", ")}. Scaricali dalla pagina Dati.`) : null,
      ui.grid(2,
        ui.table({ columns: [
          { key: "ticker", label: "Titolo", render: (x) => ui.h("a", { href: `#/titolo/${encodeURIComponent(x.ticker)}`, title: x.name || "" }, x.ticker) },
          { key: "units", label: "Quantità", num: true, format: (n) => fmt.num(n, 4) },
          { key: "avg_price", label: "Prezzo medio", num: true, format: (n, x) => fmt.money(n, x.price_currency, 2) },
          { key: "price", label: "Prezzo", num: true, format: (n, x) => fmt.money(n, x.price_currency, 2) },
          { key: "value", label: `Valore (${cur})`, num: true, format: (n) => money(n) },
          { key: "profit_pct", label: "Risultato", num: true, format: signed, tone: (n) => fmt.tone(n) },
          { key: "weight", label: "Peso", num: true, format: (n) => fmt.pct(n, { digits: 1 }) },
          { key: "_x", label: "", sortable: false, render: (x) => ui.h("div", { class: "btn-row" },
            ui.h("a", { class: "btn small", href: `#/consulente?tab=controlla&t=${encodeURIComponent(x.ticker)}` }, "Controlla"),
            ui.button("Togli", { small: true, onClick: () => remove(x.ticker) })) },
        ], rows: v.positions, sort: { key: "weight", dir: "desc" }, empty: "Nessuna posizione: aggiungi la prima qui sotto." }),
        pie),
      ui.card({ title: "Aggiungi o correggi una posizione", subtitle: "Se il ticker c'è già, la riga viene sostituita. Il prezzo medio è nella valuta di quotazione del titolo.", body: ui.h("div", { class: "stack" },
        ui.grid(4, ui.field("Ticker", ticker), ui.field("Quantità", units), ui.field("Prezzo medio di carico", price), ui.field("Data di acquisto", opened)),
        ui.grid(2, ui.field("Nota", note), ui.h("div", { class: "btn-row", style: "align-self:end" }, ui.button("Salva la posizione", { primary: true, onClick: add })))) }),
      ui.card({ title: "Liquidità", body: ui.h("div", { class: "row" }, ui.field(`Liquidità disponibile (${cur})`, cash), ui.button("Aggiorna", { onClick: saveCash })) }),
      ui.h("p", { class: "small muted" }, "Se hai collegato eToro puoi importare le posizioni dalla pagina eToro."),
      notes(ctx, v.notes)));
    if (v.positions.length) chart(ctx, pie, "barList", [...v.positions.map((x) => ({ label: x.ticker, value: x.weight })), { label: "Liquidità", value: v.cash_weight }], { format: "pct" }, disposers);
  }

  // ---------------------------------------------------------------- review
  async function revisione(panel) {
    const r = await get("/api/advisor/review");
    const d = r.diagnosis || {};
    const exp = d.exposures || {};
    const boxes = Object.fromEntries(["sector", "ccy", "country", "corr", "top"].map((k) => [k, ui.h("div")]));
    const risk = d.risk || {};
    const eq = d.equity_share || {};
    const conc = d.concentration || {};
    if (!(r.positions || []).length) {
      ui.render(panel, ui.h("div", { class: "stack" },
        ui.notice("info", "Non hai ancora registrato posizioni: la revisione per ora guarda solo il capitale del profilo."),
        (r.actions || []).map((a) => ui.notice(SEVERITY_TONE[a.severity] === "bad" ? "warn" : "info", `${a.title}. ${a.reason}`)),
        ui.h("div", { class: "btn-row" },
          ui.h("a", { class: "btn primary", href: "#/consulente?tab=posizioni" }, "Inserisci le posizioni"),
          ui.h("a", { class: "btn", href: "#/consulente?tab=profilo" }, "Completa il profilo"),
          ui.h("a", { class: "btn", href: "#/portafoglio" }, "Simula un portafoglio")),
        notes(ctx, r.notes)));
      return;
    }
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.notice((r.actions || []).length ? "warn" : "ok", r.summary),
      ui.stats([
        { label: "Valore", value: fmt.money(r.value.total, r.currency, 0) },
        { label: "Volatilità storica", term: "volatilita", value: fmt.pct(risk.volatility) },
        { label: "Ribasso massimo storico", term: "max_drawdown", value: fmt.pct(risk.max_drawdown), sub: risk.tolerance ? `tollerato ${fmt.pct(-Math.abs(risk.tolerance), { digits: 0 })}` : "", tone: risk.max_drawdown < -(risk.tolerance || 1) ? "down" : "" },
        { label: "Quota azionaria", value: fmt.pct(eq.value, { digits: 0 }), sub: eq.range ? `indicata ${fmt.pct(eq.range[0], { digits: 0 })}–${fmt.pct(eq.range[1], { digits: 0 })}` : "" },
        { label: "Posizioni effettive", value: fmt.num(conc.effective_positions, 1), sub: `su ${fmt.int(conc.positions)}; la più grande ${fmt.pct(conc.largest, { digits: 0 })}` },
      ]),
      ui.card({ title: "Che cosa fare, in ordine di importanza", body: (r.actions || []).length ? ui.h("ol", { class: "stack" }, r.actions.map((a) => ui.h("li", null,
        ui.h("div", { class: "row" }, ui.pill(a.severity, SEVERITY_TONE[a.severity] || ""), ui.h("strong", null, a.title)),
        ui.h("p", { class: "small" }, a.reason),
        (a.tickers || []).length ? ui.h("div", { class: "btn-row" }, a.tickers.map((t) => ui.h("a", { class: "btn small", href: `#/consulente?tab=controlla&t=${encodeURIComponent(t)}` }, `Controlla ${t}`))) : null)))
        : ui.h("p", null, "Nessuna azione necessaria secondo le tue regole.") }),
      (r.fine || []).length ? ui.card({ title: "Che cosa va bene", body: ui.h("ul", { class: "notes small" }, r.fine.map((t) => ui.h("li", null, t))) }) : null,
      ui.card({ title: "Le posizioni una per una", body: ui.table({ columns: [
        { key: "ticker", label: "Titolo", render: (x) => ui.h("a", { href: `#/consulente?tab=controlla&t=${encodeURIComponent(x.ticker)}`, title: x.name || "" }, x.ticker) },
        { key: "weight", label: "Peso", num: true, format: (n, x) => fmt.pct(n, { digits: 1 }), tone: (n, x) => (x && x.over_cap ? "down" : "") },
        { key: "cap", label: "Limite", num: true, format: (n) => fmt.pct(n, { digits: 0 }) },
        { key: "health_score", label: "Salute", num: true, format: (n, x) => (n === null || n === undefined ? fmt.NA : `${fmt.num(n, 0)} (${x.health_grade || "–"})`) },
        { key: "valuation", label: "Prezzo", render: (x) => (x.valuation ? ui.pill(x.valuation, x.valuation === "caro" ? "warn" : x.valuation === "conveniente" ? "ok" : "") : fmt.NA) },
        { key: "trend", label: "Tendenza", num: true, format: (n) => (n === null || n === undefined ? fmt.NA : fmt.num(n, 0)) },
        { key: "profit_pct", label: "Risultato", num: true, format: signed, tone: (n) => fmt.tone(n) },
        { key: "verdict", label: "Classe", render: (x) => ui.pill(x.verdict || "–", VERDICT_TONE[x.verdict] || "") },
      ], rows: r.positions, sort: { key: "weight", dir: "desc" } }) }),
      d.benchmark_comparison ? ui.notice("info", d.benchmark_comparison.text) : null,
      ui.grid(2, ui.card({ title: "Settori", subtitle: "Gli ETF sono scomposti quando Yahoo fornisce la composizione", body: boxes.sector }),
        ui.card({ title: "Valute e paesi", body: ui.h("div", null, boxes.ccy, ui.h("h3", null, "Paesi"), boxes.country) })),
      ui.grid(2, ui.card({ title: "Che cosa possiedi davvero", subtitle: "I titoli più pesanti, sommando quelli dentro gli ETF", body: boxes.top }),
        ui.card({ title: "Correlazioni", body: boxes.corr })),
      (d.stress || []).length ? ui.card({ title: "Nelle crisi del passato", body: ui.table({ columns: [
        { key: "label", label: "Periodo" }, { key: "start", label: "Dal", format: (x) => fmt.date(x) }, { key: "end", label: "Al", format: (x) => fmt.date(x) },
        { key: "return", label: "Risultato", num: true, format: signed, tone: (x) => fmt.tone(x) }, { key: "max_drawdown", label: "Ribasso max", num: true, format: (x) => fmt.pct(x) }], rows: d.stress }) }) : null,
      notes(ctx, [...(exp.notes || []), ...(r.notes || []), ...(r.unavailable || []).map((u) => (typeof u === "string" ? u : u.text || JSON.stringify(u)))])));
    const bars = (list) => (list || []).filter((x) => x.weight > 0.001).map((x) => ({ label: x.label || x.key, value: x.weight }));
    chart(ctx, boxes.sector, "barList", bars(exp.by_sector), { format: "pct" }, disposers);
    chart(ctx, boxes.ccy, "barList", bars(exp.by_currency), { format: "pct" }, disposers);
    chart(ctx, boxes.country, "barList", bars(exp.by_country), { format: "pct" }, disposers);
    chart(ctx, boxes.top, "barList", (exp.top_holdings || []).map((x) => ({ label: x.name ? `${x.symbol} · ${x.name.slice(0, 26)}` : x.symbol, value: x.weight })), { format: "pct" }, disposers);
    if (d.correlation && d.correlation.assets.length > 1) chart(ctx, boxes.corr, "heatmap", { rows: d.correlation.assets, columns: d.correlation.assets, values: d.correlation.matrix, min: -1, max: 1, scale: "diverging", format: (x) => fmt.num(x, 2), label: "Correlazioni tra le posizioni" }, disposers);
    else ui.render(boxes.corr, ui.h("p", { class: "small muted" }, "Servono almeno due posizioni."));
  }

  // ---------------------------------------------------------------- before buying
  function controlla(panel) {
    const ticker = ui.h("input", { type: "text", value: q.get("t") || ctx.state.ticker || "", placeholder: "es. NVDA", spellcheck: "false" });
    const amount = ui.number({ value: q.get("importo") || 500, min: 1 });
    const out = ui.h("div", { class: "stack" });
    const run = async () => {
      const t = ticker.value.trim().toUpperCase();
      if (!t) { ui.toast("Scrivi il ticker.", { tone: "warn" }); return; }
      ctx.setQuery({ tab: "controlla", t, importo: amount.value });
      ui.render(out, ui.skeleton({ lines: 8, block: true }));
      try {
        const [d, p] = await Promise.all([get(`/api/advisor/dossier/${encodeURIComponent(t)}`),
          api.post("/api/advisor/pretrade", { ticker: t, amount: amount.numberValue }, { signal: ctx.signal, timeout: 120000 })]);
        draw(d, p);
      } catch (err) { if (!ctx.signal.aborted) ui.render(out, ui.errorCard(err, { ticker: t, compact: true, onRetry: run })); }
    };
    function draw(d, p) {
      const cur = p.currency;
      const s = p.sizing || {};
      const e = p.effect || {};
      const before = e.before || {}, after = e.after || {};
      const pillars = (d.pillar_order || Object.keys(d.pillars || {})).map((k) => [k, d.pillars[k]]).filter(([, v]) => v);
      const journal = async () => {
        try {
          await api.post("/api/advisor/journal", { ticker: p.ticker, action: p.verdict.class === "procedi" ? "compra" : "non comprare", amount: p.amount, thesis: "", risks: (p.verdict.reasons || []).slice(0, 2).join(" "), review_on: null });
          ui.toast("Annotato nel diario: completa la tesi nella scheda Diario.");
        } catch (err) { ui.toast(err.message, { tone: "bad" }); }
      };
      ui.render(out,
        ui.card({ title: `${p.name || p.ticker}: verdetto «${p.verdict.class}»`, actions: ui.pill(p.verdict.class, VERDICT_TONE[p.verdict.class] || ""), body: ui.h("div", { class: "stack" },
          ui.h("p", null, p.verdict.text),
          ui.stats([
            { label: "Importo chiesto", value: fmt.money(p.amount, cur, 0) },
            { label: "Importo suggerito dalle tue regole", value: fmt.money(s.suggested_amount, cur, 0), sub: s.binding ? `vincola: ${s.binding}` : "", tone: s.suggested_amount < p.amount ? "down" : "up" },
            { label: "Limite per peso", value: fmt.money(s.by_cap, cur, 0) }, { label: "Limite per rischio", value: fmt.money(s.by_risk, cur, 0) }, { label: "Liquidità disponibile", value: fmt.money(s.by_cash, cur, 0) },
          ]),
          s.reason ? ui.h("p", { class: "small" }, s.reason) : null,
          ui.h("div", { class: "btn-row" }, ui.button("Annota nel diario", { small: true, onClick: journal }),
            ui.h("a", { class: "btn small", href: `#/azienda/${encodeURIComponent(p.ticker)}` }, "Report dell'azienda"),
            ui.h("a", { class: "btn small", href: `#/grafici/${encodeURIComponent(p.ticker)}` }, "Grafico"),
            ui.h("a", { class: "btn small", href: "#/etoro" }, "Vai all'ordine su eToro"))) }),
        ui.grid(2,
          ui.card({ title: "Controlli", body: ui.checks(p.checks) }),
          ui.card({ title: "Prima di premere il pulsante, rispondi a queste domande", body: ui.h("ol", { class: "small stack" }, (p.questions || []).map((x) => ui.h("li", null, x))) })),
        ui.card({ title: "Effetto sul tuo portafoglio", subtitle: "Stima sul passato dello stesso portafoglio prima e dopo l'acquisto", body: ui.table({ columns: [
          { key: "label", label: "" }, { key: "before", label: "Prima", num: true }, { key: "after", label: "Dopo", num: true }],
          rows: [
            { label: "Valore", before: fmt.money(before.total, cur, 0), after: fmt.money(after.total, cur, 0) },
            { label: "Liquidità", before: fmt.pct(before.cash_weight, { digits: 0 }), after: fmt.pct(after.cash_weight, { digits: 0 }) },
            { label: "Volatilità storica", before: fmt.pct(before.volatility), after: fmt.pct(after.volatility) },
            { label: "Ribasso massimo storico", before: fmt.pct(before.max_drawdown), after: fmt.pct(after.max_drawdown) },
            { label: "Prime posizioni", before: (before.top_positions || []).map((x) => `${x.ticker} ${fmt.pct(x.weight, { digits: 0 })}`).join(", "), after: (after.top_positions || []).map((x) => `${x.ticker} ${fmt.pct(x.weight, { digits: 0 })}`).join(", ") },
            { label: "Correlazione con il resto", before: "–", after: fmt.num(e.candidate_correlation, 2) },
          ] }) }),
        ui.card({ title: "Il titolo in cinque pilastri", subtitle: d.verdict ? d.verdict.text : "", body: ui.grid(pillars.length > 3 ? 3 : 2, ...pillars.map(([, v]) => ui.h("div", { class: "stack" },
          ui.h("div", { class: "row spread" }, ui.h("strong", null, v.label), ui.scoreBar(v.score)),
          ui.h("p", { class: "small" }, v.summary),
          ui.h("ul", { class: "notes small muted" }, (v.points || []).map((t) => ui.h("li", null, t)))))) }),
        d.events && d.events.text ? ui.notice(d.events.earnings_within_14_days ? "warn" : "info", d.events.text) : null,
        d.alternative ? ui.notice("info", d.alternative.text) : null,
        notes(ctx, [...(d.caveats || []), ...(p.notes || [])]));
    }
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.h("p", null, "Prima di comprare: il consulente controlla il titolo (bilanci, prezzo, tendenza, rischio) e l'effetto sul tuo portafoglio con le regole del tuo profilo, poi suggerisce un importo. Le regole sono fisse e spiegate: puoi leggere perché dice di sì o di no."),
      ui.grid(4, ui.field("Ticker", ticker), ui.field("Importo che vorresti investire", amount), ui.h("div", { class: "btn-row", style: "align-self:end" }, ui.button("Controlla", { primary: true, onClick: run }))),
      out));
    if (q.get("t") && (q.get("tab") === "controlla")) run();
  }

  // ---------------------------------------------------------------- rebalance and contributions
  function ribilancia(panel) {
    const method = ui.select(METHODS, q.get("metodo") || "equal_weight", { onChange: () => { custom.hidden = method.value !== "custom"; } });
    const custom = ui.h("input", { type: "text", value: q.get("pesi") || "", placeholder: "SWDA.MI:70, AGGH.MI:30" });
    custom.hidden = method.value !== "custom";
    const amount = ui.number({ value: q.get("importo") || "", min: 1, placeholder: "es. 500" });
    const out = ui.h("div", { class: "stack" });
    const targets = () => {
      if (method.value !== "custom") return { method: method.value };
      const rows = parseWeights(custom.value);
      return { weights: Object.fromEntries(rows.map((r) => [r.ticker, r.weight])) };
    };
    const tradeTable = (r) => ui.table({ columns: [
      { key: "ticker", label: "Titolo" }, { key: "side", label: "Operazione", render: (x) => ui.pill(x.side === "buy" ? "Compra" : "Vendi", x.side === "buy" ? "ok" : "warn") },
      { key: "amount", label: "Importo", num: true, format: (n) => fmt.money(n, r.currency, 0) }, { key: "units", label: "Quantità", num: true, format: (n) => fmt.num(n, 4) },
      { key: "fee", label: "Commissione", num: true, format: (n) => fmt.money(n, r.currency, 2) }, { key: "tax", label: "Tasse stimate", num: true, format: (n) => (n ? fmt.money(n, r.currency, 2) : fmt.NA) }],
      rows: r.trades, empty: "Nessuna operazione necessaria." });
    const weightsTable = (r) => {
      const keys = [...new Set([...Object.keys(r.current || {}), ...Object.keys(r.targets || {}), ...Object.keys(r.weights_after || {})])];
      return ui.table({ columns: [{ key: "t", label: "Titolo" }, { key: "c", label: "Oggi", num: true }, { key: "g", label: "Obiettivo", num: true }, { key: "a", label: "Dopo", num: true }],
        rows: keys.map((t) => ({ t, c: r.current ? fmt.pct(r.current[t] || 0, { digits: 1 }) : "", g: fmt.pct((r.targets || {})[t] || 0, { digits: 1 }), a: fmt.pct((r.weights_after || {})[t] || 0, { digits: 1 }) })) });
    };
    const skipped = (r) => ((r.skipped || []).length ? ui.notice("info", `Operazioni saltate perché troppo piccole rispetto alla commissione: ${r.skipped.map((x) => `${x.ticker} (${x.reason})`).join("; ")}.`) : null);
    const plan = async () => {
      ctx.setQuery({ tab: "ribilancia", metodo: method.value, pesi: method.value === "custom" ? custom.value : null });
      ui.render(out, ui.skeleton({ lines: 5 }));
      try {
        const r = await api.post("/api/advisor/rebalance", targets(), { signal: ctx.signal, timeout: 120000 });
        const t = r.totals || {};
        ui.render(out, ui.notice("info", r.text),
          ui.stats([{ label: "Vendite", value: fmt.money(t.sold, r.currency, 0) }, { label: "Acquisti", value: fmt.money(t.bought, r.currency, 0) },
            { label: "Commissioni", value: fmt.money(t.fees, r.currency, 2) }, { label: "Tasse stimate", value: fmt.money(t.taxes, r.currency, 2), tone: t.taxes > 0 ? "down" : "" }]),
          ui.grid(2, ui.card({ title: "Operazioni", body: tradeTable(r) }), ui.card({ title: "Pesi", body: weightsTable(r) })),
          skipped(r),
          r.with_contributions ? ui.notice("ok", `Alternativa senza vendere: ${r.with_contributions.text}`) : null,
          notes(ctx, r.notes));
      } catch (err) { if (!ctx.signal.aborted) ui.render(out, ui.errorCard(err, { compact: true, onRetry: plan })); }
    };
    const contribute = async () => {
      if (!(amount.numberValue > 0)) { ui.toast("Scrivi l'importo del versamento.", { tone: "warn" }); return; }
      ctx.setQuery({ tab: "ribilancia", metodo: method.value, importo: amount.value });
      ui.render(out, ui.skeleton({ lines: 5 }));
      try {
        const r = await api.post("/api/advisor/contribution", { ...targets(), amount: amount.numberValue }, { signal: ctx.signal, timeout: 120000 });
        ui.render(out, ui.notice("info", r.text),
          ui.stats([{ label: "Versamento", value: fmt.money(r.amount, r.currency, 0) }, { label: "Resta in liquidità", value: fmt.money(r.left_in_cash, r.currency, 0) },
            { label: "Distanza dall'obiettivo", value: `${fmt.pct(r.distance_before, { digits: 1 })} → ${fmt.pct(r.distance_after, { digits: 1 })}`, sub: "somma degli scarti dei pesi, divisa per due" }]),
          ui.grid(2, ui.card({ title: "Dove mettere il versamento", body: tradeTable(r) }), ui.card({ title: "Pesi", body: weightsTable(r) })),
          skipped(r), notes(ctx, r.notes));
      } catch (err) { if (!ctx.signal.aborted) ui.render(out, ui.errorCard(err, { compact: true, onRetry: contribute })); }
    };
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.h("p", null, "Scegli i pesi obiettivo. Il consulente calcola le operazioni per arrivarci, con commissioni e tasse stimate, e salta gli ordini troppo piccoli. Spesso conviene ribilanciare con i nuovi versamenti invece di vendere: niente tasse."),
      ui.grid(2, ui.field("Pesi obiettivo", method), ui.field("Pesi (solo se scelti da te)", custom)),
      ui.h("div", { class: "btn-row" }, ui.button("Piano di ribilanciamento", { primary: true, onClick: plan })),
      ui.grid(4, ui.field("Prossimo versamento", amount), ui.h("div", { class: "btn-row", style: "align-self:end" }, ui.button("Dove metto il versamento?", { onClick: contribute }))),
      out));
    if (q.get("auto") === "1" && q.get("tab") === "ribilancia") plan();
  }

  // ---------------------------------------------------------------- journal
  async function diario(panel) {
    const { entries } = await get("/api/advisor/journal");
    const redraw = () => guard(diario)(panel);
    const ticker = ui.h("input", { type: "text", placeholder: "es. JNJ", spellcheck: "false" });
    const action = ui.select(ACTIONS, "compra");
    const amount = ui.number({ min: 0, placeholder: "facoltativo" });
    const review = ui.h("input", { type: "date" });
    const thesis = ui.h("textarea", { rows: 3, placeholder: "Perché lo fai, in due frasi. Che cosa deve succedere perché sia stata una buona decisione?" });
    const risks = ui.h("textarea", { rows: 2, placeholder: "Che cosa ti farebbe cambiare idea?" });
    const add = async () => {
      const t = ticker.value.trim().toUpperCase();
      if (!t || !thesis.value.trim()) { ui.toast("Servono almeno il ticker e la tesi.", { tone: "warn" }); return; }
      try {
        await api.post("/api/advisor/journal", { ticker: t, action: action.value, amount: Number.isFinite(amount.numberValue) ? amount.numberValue : null, thesis: thesis.value.trim(), risks: risks.value.trim(), review_on: review.value || null });
        ui.toast("Decisione annotata."); redraw();
      } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    };
    const remove = async (e) => {
      if (!(await ui.modal({ title: "Eliminare la voce?", body: `La decisione «${e.action}» su ${e.ticker} del ${fmt.date(e.date)} verrà tolta dal diario.`, confirmLabel: "Elimina", danger: true }))) return;
      try { await api.del(`/api/advisor/journal/${encodeURIComponent(e.id)}`); redraw(); } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    };
    const due = entries.filter((e) => e.due);
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.h("p", null, "Scrivere perché si compra o si vende, e rileggerlo dopo qualche mese, è il modo più semplice per imparare dai propri errori. Ogni decisione viene confrontata con l'indice del tuo profilo."),
      due.length ? ui.notice("warn", `${due.length} decisioni hanno raggiunto la data di revisione: rileggile.`) : null,
      ui.table({ columns: [
        { key: "date", label: "Data", format: (v) => fmt.date(v) }, { key: "ticker", label: "Titolo", render: (e) => ui.h("a", { href: `#/titolo/${encodeURIComponent(e.ticker)}` }, e.ticker) },
        { key: "action", label: "Decisione" }, { key: "amount", label: "Importo", num: true, format: (v, e) => (v ? fmt.money(v, e.currency, 0) : fmt.NA) },
        { key: "return_since", label: "Da allora", num: true, format: signed, tone: (v) => fmt.tone(v) },
        { key: "benchmark_return_since", label: "Indice", num: true, format: signed },
        { key: "excess", label: "Differenza", num: true, format: signed, tone: (v) => fmt.tone(v) },
        { key: "thesis", label: "Tesi", sortable: false, render: (e) => ui.h("span", { class: "small", title: e.risks ? `Rischi: ${e.risks}` : "" }, e.thesis || "–") },
        { key: "review_on", label: "Rivedere il", render: (e) => (e.review_on ? ui.pill(fmt.date(e.review_on), e.due ? "warn" : "") : fmt.NA) },
        { key: "_x", label: "", sortable: false, render: (e) => ui.button("Elimina", { small: true, onClick: () => remove(e) }) },
      ], rows: entries, sort: { key: "date", dir: "desc" }, maxHeight: 520, empty: "Il diario è vuoto." }),
      ui.card({ title: "Nuova decisione", body: ui.h("div", { class: "stack" },
        ui.grid(4, ui.field("Ticker", ticker), ui.field("Decisione", action), ui.field("Importo", amount), ui.field("Da rivedere il", review, "es. tra tre mesi")),
        ui.grid(2, ui.field("Tesi", thesis), ui.field("Rischi", risks)),
        ui.h("div", { class: "btn-row" }, ui.button("Annota", { primary: true, onClick: add }))) })));
  }

  ui.render(root, ui.h("div", { class: "page" },
    ui.pageHead({ title: "Consulente", subtitle: "Regole fisse e spiegate sul tuo profilo: revisione del portafoglio, controllo prima di comprare, ribilanciamento, diario delle decisioni. Decidi sempre tu." }),
    ui.card({ body: ui.tabs([
      { key: "revisione", label: "Revisione", render: guard(revisione) },
      { key: "controlla", label: "Prima di comprare", render: (p) => void controlla(p) },
      { key: "posizioni", label: "Posizioni", render: guard(posizioni) },
      { key: "ribilancia", label: "Ribilancia", render: (p) => void ribilancia(p) },
      { key: "diario", label: "Diario", render: guard(diario) },
      { key: "profilo", label: "Profilo", render: guard(profilo) },
    ], { active: q.get("tab") || "revisione", onChange: (key) => ctx.setQuery({ tab: key }) }) })));
  return () => disposers.forEach((fn) => fn());
}
