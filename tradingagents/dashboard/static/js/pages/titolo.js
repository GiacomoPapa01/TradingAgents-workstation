// Page "titolo": the free snapshot of one ticker and the optional, paid LLM analysis.

export const meta = { key: "titolo", title: "Titolo" };

const RATING_IT = { Buy: "Compra", Overweight: "Sovrappesa", Hold: "Mantieni", Underweight: "Sottopesa", Sell: "Vendi" };
const RATING_CLASS = { Buy: "buy", Overweight: "buy", Hold: "hold", Underweight: "sell", Sell: "sell" };
const HINT_NONE = {
  Buy: "apri una posizione piena", Overweight: "apri una posizione parziale", Hold: "non comprare ora, resta a guardare",
  Underweight: "stai alla larga", Sell: "stai alla larga",
};
const HINT_HELD = {
  Buy: "aumenta in modo deciso", Overweight: "aumenta un poco o tieni con convinzione", Hold: "lascia la posizione com'è",
  Underweight: "riduci una parte", Sell: "esci del tutto",
};
const REPORT_ORDER = ["final", "research_manager", "trader", "market", "fundamentals", "news", "sentiment", "bull", "bear",
  "risk_aggressive", "risk_conservative", "risk_neutral"];
const KIND_IT = { stock: "Azione", etf: "ETF", fund: "Fondo", crypto: "Criptovaluta", index: "Indice", bond: "Obbligazione", fx: "Valuta" };
const CHECK_TERMS = {
  trend: "sma200", momentum: "rsi", drawdown: "max_52s", volatility: "volatilita", valuation: "pe", dividend: "dividendo",
  profitability: "margine_netto", debt: "debito_patrimonio", growth: "crescita", events: "trimestrale",
  analysts: "target_analisti", short: "short_float",
};
const POLL_MS = 3000;
// Yahoo's consensus words, in plain Italian.
const RECOMMENDATION_IT = {
  strong_buy: "acquisto deciso", buy: "acquisto", hold: "mantenere", underperform: "sotto la media",
  sell: "vendita", strong_sell: "vendita decisa", none: "nessuno",
};
// Downloading a ticker that is not on disk may take longer than an ordinary request.
const ONLINE_TIMEOUT_MS = 120000;

/** Instruments that are a company, a fund, or neither (index, exchange rate, future, crypto). */
function kindFlags(snap, kind) {
  const f = snap.fundamentals || {};
  const index = kind === "index";
  const fx = kind === "fx" || kind === "currency";
  const future = kind === "future";
  const crypto = kind === "crypto";
  const fund = !index && (kind === "etf" || kind === "fund" || Boolean(f.is_fund));
  const company = !index && !fx && !future && !crypto && !fund;
  return { index, fx, future, crypto, fund, company, tradable: !index };
}

/** How a price of this instrument is written: points for an index, 4 decimals for a rate. */
function priceFormatter(fmt, kind, cur) {
  if (kind === "index") return (v) => (fmt.isNum(v) ? fmt.num(v, 2) + " punti" : fmt.NA);
  if (kind === "fx" || kind === "currency") return (v) => fmt.num(v, 4);
  return (v) => fmt.money(v, cur);
}

function recommendationIt(text) {
  const key = String(text || "").trim().toLowerCase().replace(/[\s-]+/g, "_");
  return RECOMMENDATION_IT[key] || String(text || "");
}

export async function mount(root, ctx) {
  const { ui, params } = ctx;
  const ticker = (params[0] || "").trim().toUpperCase();
  const disposers = [];
  const cleanup = () => { for (const fn of disposers.splice(0)) { try { fn(); } catch { /* ignore */ } } };
  if (!ticker) {
    await renderWelcome(root, ctx);
    return cleanup;
  }
  const page = ui.h("div", { class: "page" });
  ui.render(root, page);
  await renderTicker(page, ctx, ticker, disposers);
  return cleanup;
}

// ------------------------------------------------------------------ welcome (no ticker)

async function renderWelcome(root, ctx) {
  const { ui, api, fmt, navigate, state } = ctx;
  const search = ui.tickerInput({
    placeholder: "Scrivi un ticker o un nome, es. NVDA, Apple, ENI.MI, VWCE.DE",
    buttonLabel: "Apri la scheda",
    label: "Ticker da aprire",
    onSubmit: (t) => navigate("#/titolo/" + encodeURIComponent(t)),
  });
  const onDisk = ui.h("div", { class: "chips" }, ui.spinner("Cerco i dati sul disco…"));
  const recent = ui.h("div", { class: "chips" });
  const page = ui.h("div", { class: "page" },
    ui.pageHead({ title: "Scheda di un titolo", subtitle: "Gratuita e immediata: prezzo, grafico di un anno, controlli di buon senso, valutazione, rischio ed eventi." }),
    ui.card({
      body: ui.h("div", { class: "stack" },
        search,
        ui.h("ol", { class: "small text-2", style: "margin:0; padding-left:20px" },
          ui.h("li", null, "La scheda è gratuita: usa i dati di Yahoo Finance salvati sul tuo computer e scarica quelli che mancano."),
          ui.h("li", null, "Da lì apri i grafici completi, il rapporto sull'azienda o il consulente per lo stesso titolo."),
          ui.h("li", null, "Se vuoi una seconda opinione ragionata puoi lanciare gli agenti: è a pagamento e il costo è indicato prima."))),
    }),
    ui.grid(2,
      ui.card({ title: "Già sul disco", subtitle: "Strumenti di cui hai già scaricato i prezzi", body: onDisk }),
      ui.card({ title: "Analisi recenti degli agenti", subtitle: "Archivio gratuito delle analisi già pagate", body: recent })));
  ui.render(root, page);
  if (state.ticker) {
    search.after(ui.h("p", { class: "small muted" }, "Ultimo titolo aperto: ",
      ui.h("a", { href: "#/titolo/" + encodeURIComponent(state.ticker) }, state.ticker)));
  }
  setTimeout(() => search.input.focus(), 0);

  try {
    const data = await api.get("/api/ticker/search", { q: "", limit: 50 }, { signal: ctx.signal });
    const rows = (data.results || []).filter((r) => r.on_disk);
    ui.render(onDisk, rows.length
      ? rows.map((r) => ui.h("a", { class: "chip", href: "#/titolo/" + encodeURIComponent(r.ticker), title: r.name || r.ticker },
        ui.h("b", null, r.ticker), r.name ? " · " + shorten(r.name, 24) : ""))
      : ui.h("p", { class: "small muted" }, "Nessun dato ancora scaricato. Scrivi un ticker qui sopra: la scheda scarica da sola i prezzi."));
  } catch (err) {
    if (err.code === "aborted") return;
    ui.render(onDisk, ui.notice("warn", "Elenco non disponibile: " + err.message));
  }
  try {
    const { analyses } = await api.get("/api/agents/recent", { limit: 8 }, { signal: ctx.signal });
    ui.render(recent, analyses && analyses.length
      ? analyses.map((a) => ui.h("a", { class: "chip", href: `#/titolo/${encodeURIComponent(a.ticker)}?analisi=${encodeURIComponent(a.id)}` },
        ui.h("b", null, a.ticker), " · ", RATING_IT[a.rating] || a.rating || a.status, " · ", fmt.date(a.date)))
      : ui.h("p", { class: "small muted" }, "Nessuna analisi in archivio."));
  } catch (err) {
    if (err.code === "aborted") return;
    ui.render(recent, ui.h("p", { class: "small muted" }, "Archivio non disponibile: " + err.message));
  }
}

function shorten(text, n) {
  const s = String(text || "");
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

// ------------------------------------------------------------------ snapshot

async function loadSnapshot(ctx, ticker, onDownload) {
  const { api } = ctx;
  const path = `/api/ticker/${encodeURIComponent(ticker)}/snapshot`;
  // Ask the search first, so a ticker that was never downloaded skips the offline attempt.
  let onDisk = true;
  try {
    const found = await api.get("/api/ticker/search", { q: ticker, limit: 1 }, { signal: ctx.signal });
    const first = (found.results || [])[0];
    onDisk = Boolean(first && first.ticker === ticker && first.on_disk);
  } catch (err) {
    if (err.code === "aborted") throw err;
  }
  if (!onDisk) {
    onDownload();
    return api.get(path, undefined, { signal: ctx.signal, timeout: ONLINE_TIMEOUT_MS });
  }
  try {
    return await api.get(path, { offline: 1 }, { signal: ctx.signal });
  } catch (err) {
    if (err.code !== "not_cached") throw err;
  }
  onDownload();
  return api.get(path, undefined, { signal: ctx.signal, timeout: ONLINE_TIMEOUT_MS });
}

async function renderTicker(page, ctx, ticker, disposers) {
  const { ui } = ctx;
  const loading = ui.h("div", { class: "stack" }, ui.card({ body: ui.skeleton({ lines: 3 }) }), ui.card({ body: ui.skeleton({ lines: 1, block: true }) }));
  ui.render(page, loading);
  let snap;
  try {
    snap = await loadSnapshot(ctx, ticker, () => {
      loading.prepend(ui.notice("info", `I prezzi di ${ticker} non sono ancora sul disco: li scarico ora da Yahoo Finance (gratis, qualche secondo).`));
    });
  } catch (err) {
    if (err.code === "aborted") return;
    ui.render(page, ui.errorCard(err, {
      ticker,
      title: err.code === "no_data" ? `Nessun dato per ${ticker}`
        : err.code === "bad_request" ? "Ticker non valido" : undefined,
      onRetry: () => renderTicker(page, ctx, ticker, disposers),
    }));
    return;
  }
  ctx.state.ticker = snap.ticker || ticker;
  const t = snap.technicals || {};
  const f = snap.fundamentals || {};
  const cur = f.currency || "USD";
  const kind = snap.kind || f.kind || (f.is_fund ? "etf" : "stock");

  const chartBox = ui.h("div", { class: "chart-box" });
  if (!snap.ticker) snap.ticker = ticker;
  snap.kind = kind;
  const parts = [
    hero(ctx, snap, kind),
    staleNotice(ctx, snap, kind),
    ui.grid("minmax(0, 3fr) minmax(0, 2fr)",
      ui.card({
        title: "Prezzo, ultimo anno",
        subtitle: ui.h("span", null, "Chiusura con la ", ctx.ui.term("sma50", "media a 50 giorni"), " e la ", ctx.ui.term("sma200", "media a 200 giorni")),
        body: chartBox,
      }),
      ui.card({
        title: ui.term("controlli", "Controlli di buon senso"),
        subtitle: "Regole semplici che descrivono il presente. Non prevedono nulla.",
        body: ui.checks((snap.checks || []).map((c) => ({ ...c, term: CHECK_TERMS[c.key] }))),
      })),
    ui.grid("auto", factCards(ctx, snap, kind)),
    sizingCard(ctx, snap, kind),
  ];
  const agentsBox = ui.h("div", { class: "stack" });
  const historyBox = ui.h("div", { class: "stack" });
  parts.push(agentsBox, historyBox);
  ui.render(page, parts);
  drawChart(ctx, chartBox, snap, cur, disposers);
  const agents = setupAgents(ctx, ticker, snap, agentsBox, historyBox, disposers);
  await agents;
}

function hero(ctx, snap, kind) {
  const { ui, fmt } = ctx;
  const t = snap.technicals || {};
  const f = snap.fundamentals || {};
  const cur = f.currency || "USD";
  const ticker = snap.ticker;
  const name = snap.name || f.name || ticker;
  const flags = kindFlags(snap, kind);
  const price = priceFormatter(fmt, kind, cur);
  const sub = [f.exchange, f.sector, f.industry, flags.fund ? f.category : "", f.fund_family].filter(Boolean).join(" · ");
  const rets = [["1 sett.", t.ret_1s], ["1 mese", t.ret_1m], ["3 mesi", t.ret_3m], ["6 mesi", t.ret_6m], ["1 anno", t.ret_1a]];
  const pos = t.range_pos_52w;
  const about = f.summary
    ? (f.summary.length > 260
      ? ui.h("details", { class: "hero-about" }, ui.h("summary", null, shorten(f.summary, 200)), ui.h("p", null, f.summary))
      : ui.h("p", { class: "hero-about" }, f.summary))
    : null;
  const enc = encodeURIComponent(ticker);
  return ui.card({
    className: "hero-card",
    label: `${name} (${ticker})`,
    body: ui.h("div", { class: "hero" },
      ui.h("div", { class: "hero-name" },
        ui.h("div", { class: "row", style: "margin-bottom:4px" }, ui.pill(KIND_IT[kind] || kind || "Strumento", "accent"),
          f.quote_currency && f.quote_currency !== cur ? ui.pill(`quotato in ${f.quote_currency}, mostrato in ${cur}`, "outline") : null),
        ui.h("h1", null, name, ui.h("span", { class: "sym" }, ticker)),
        sub ? ui.h("div", { class: "hero-meta" }, sub) : null,
        about,
        ui.h("div", { class: "links-row no-print", style: "margin-top:10px" },
          ui.h("a", { class: "btn small", href: `#/grafici/${enc}` }, "Grafici completi"),
          flags.company || flags.fund
            ? ui.h("a", { class: "btn small", href: `#/azienda/${enc}` }, flags.fund ? "Il fondo" : "Azienda")
            : null,
          ui.h("a", { class: "btn small", href: `#/consulente?ticker=${enc}` }, "Chiedi al consulente"),
          ui.button("Analisi con gli agenti", {
            small: true, ghost: true,
            // an in-page anchor would change the hash and re-route, so scroll instead
            onClick: () => document.getElementById("agents-card")?.scrollIntoView({ behavior: "smooth", block: "start" }),
          }))),
      ui.h("div", { class: "hero-price" },
        ui.h("div", { class: "row" },
          ui.h("span", { class: "price-big", "aria-label": `${flags.index ? "Valore" : "Prezzo"} ${price(t.price)}` }, price(t.price)),
          ui.pill(fmt.delta(t.change_1d) + " oggi", fmt.tone(t.change_1d) || "na")),
        ui.h("div", { class: "small muted" }, "Chiusura del ", fmt.date(t.last_date), ". ", ui.term("prezzo", "Dati con ritardo"), "."),
        ui.stats(rets.map(([label, v]) => ({ label, value: fmt.pct(v, { signed: true }), tone: fmt.tone(v), term: "rendimento" }))),
        pos !== null && pos !== undefined
          ? ui.h("div", { class: "range52", role: "group", "aria-label": "Posizione nell'intervallo di 52 settimane" },
            ui.h("div", { class: "small text-2" }, ui.term("max_52s", "Intervallo di 52 settimane")),
            ui.h("div", { class: "range52-bar" }, ui.h("div", { class: "range52-dot", style: { left: (Math.max(0, Math.min(1, pos)) * 100).toFixed(1) + "%" } })),
            ui.h("div", { class: "range52-lbl" },
              ui.h("span", null, "min ", price(t.low_52w)),
              ui.h("span", null, fmt.pct(t.from_high_52w, { signed: true }), " dal massimo"),
              ui.h("span", null, "max ", price(t.high_52w))))
          : null)),
  });
}

function staleNotice(ctx, snap, kind) {
  const { ui, fmt } = ctx;
  const last = snap.technicals && snap.technicals.last_date;
  if (!last || !snap.as_of) return null;
  const days = Math.round((new Date(snap.as_of) - new Date(last)) / 86400000);
  const limit = kind === "crypto" ? 2 : 5;
  if (!(days > limit)) return null;
  return ui.notice("warn", `L'ultimo prezzo disponibile è del ${fmt.date(last)}, ${days} giorni fa. Se il titolo è ancora quotato, aggiorna i dati dalla pagina Dati.`);
}

function drawChart(ctx, box, snap, cur, disposers) {
  const { ui, charts, fmt } = ctx;
  const s = snap.series || {};
  if (!s.dates || s.dates.length < 2) {
    ui.render(box, ui.empty("Storico insufficiente", "Servono almeno due giorni di prezzi per disegnare il grafico."));
    return;
  }
  try {
    const chart = new charts.TimeChart(box, {
      height: 300,
      panes: [{ id: "price", weight: 1 }],
      label: `${snap.kind === "index" ? "Valore" : "Prezzo"} di ${snap.ticker} nell'ultimo anno, con le medie a 50 e a 200 giorni. Il pulsante Tabella mostra gli stessi dati.`,
    });
    chart.setData({
      dates: s.dates,
      panes: {
        price: {
          series: [
            { type: "line", values: s.close, name: "Chiusura", width: 2 },
            { type: "line", values: s.sma50, name: "Media 50 giorni", width: 1.5 },
            { type: "line", values: s.sma200, name: "Media 200 giorni", width: 1.5 },
          ],
          // an index is in points: no currency, and no decimals on big values to keep the axis short
          format: snap.kind === "index" ? (v) => fmt.num(v, Math.abs(v) >= 1000 ? 0 : 2)
            : priceFormatter(fmt, snap.kind, cur),
        },
      },
    });
    disposers.push(() => chart.destroy());
  } catch (err) {
    console.warn("chart", err);
    ui.render(box, ui.chartPlaceholder("Il grafico non si è potuto disegnare. I numeri principali sono nelle schede qui sotto."));
  }
}

function expenseFraction(x) {
  // Yahoo serves the fund cost as a percentage (0.0945 = 0.0945%); older fields as a fraction.
  if (x === null || x === undefined || !Number.isFinite(x)) return null;
  return x >= 0.026 ? x / 100 : x;
}

function factCards(ctx, snap, kind) {
  const { ui, fmt } = ctx;
  const t = snap.technicals || {};
  const f = snap.fundamentals || {};
  const cur = f.currency || "USD";
  const cards = [];
  const flags = kindFlags(snap, kind);
  const price = priceFormatter(fmt, kind, cur);
  const isCrypto = flags.crypto;
  const isFund = flags.fund;
  if (flags.index || flags.fx || flags.future) {
    const text = flags.index
      ? "Un indice misura l'andamento di un paniere di titoli. Il suo valore è in punti, non in euro o dollari, e non si compra direttamente: per investirci si usa un ETF che lo replica."
      : flags.fx
        ? "Un tasso di cambio dice quanto vale una valuta nell'altra: EUR/USD a 1,10 vuol dire che 1 euro vale 1,10 dollari. Conta per chi compra titoli quotati in un'altra valuta, perché il cambio sposta il loro valore in euro."
        : "Un future è un contratto con scadenza e leva: guadagni e perdite possono superare la somma impegnata. Non è adatto a chi inizia.";
    cards.push(ui.card({
      title: flags.index ? "L'indice" : flags.fx ? "Il cambio" : "Il future",
      body: ui.h("p", { class: "small text-2" }, text),
    }));
  } else if (isFund) {
    const ter = expenseFraction(f.expense_ratio);
    cards.push(ui.card({
      title: "Il fondo",
      body: ui.dl([
        ["Patrimonio gestito", fmt.big(f.total_assets, cur)],
        ["Categoria", f.category],
        ["Gestore", f.fund_family],
        ["Costo annuo (TER)", ter === null ? null : fmt.pct(ter, { digits: 2 }), "ter"],
        ["P/E medio del paniere", fmt.num(f.pe_trailing, 1), "pe"],
        ["Prezzo / patrimonio", fmt.num(f.price_to_book, 2), "pb"],
        ["Rendimento medio a 3 anni", fmt.pct(f.return_3y_avg, { signed: true }), "cagr"],
      ]),
    }));
  } else if (isCrypto) {
    cards.push(ui.card({
      title: "La criptovaluta",
      body: ui.h("div", { class: "stack" },
        ui.dl([["Capitalizzazione", fmt.big(f.market_cap, cur), "capitalizzazione"]]),
        ui.h("p", { class: "small text-2" }, "Una criptovaluta non ha utili, bilanci né dividendi: il prezzo dipende solo da domanda e offerta. Si scambia anche nel fine settimana, quindi le statistiche usano 365 giorni all'anno.")),
    }));
  } else {
    cards.push(ui.card({
      title: "Valutazione",
      body: ui.dl([
        ["Capitalizzazione", fmt.big(f.market_cap, cur), "capitalizzazione"],
        ["P/E storico", fmt.num(f.pe_trailing, 1), "pe"],
        ["P/E atteso", fmt.num(f.pe_forward, 1), "pe_atteso"],
        ["PEG", fmt.num(f.peg, 2), "peg"],
        ["Prezzo / patrimonio", fmt.num(f.price_to_book, 2), "pb"],
        ["Utile per azione (12 mesi)", fmt.money(f.eps_trailing, cur), "eps"],
        ["Utile per azione atteso", fmt.money(f.eps_forward, cur), "eps"],
      ]),
    }));
    cards.push(ui.card({
      title: "Redditività e bilancio",
      body: ui.dl([
        ["Margine netto", fmt.pct(f.profit_margin), "margine_netto"],
        ["Margine operativo", fmt.pct(f.operating_margin), "margine_operativo"],
        ["Ritorno sul capitale (ROE)", fmt.pct(f.roe), "roe"],
        ["Debito / patrimonio", fmt.ratio(f.debt_to_equity), "debito_patrimonio"],
        ["Liquidità corrente", fmt.num(f.current_ratio, 2), "current_ratio"],
        ["Crescita ricavi (anno)", fmt.pct(f.revenue_growth, { signed: true }), "crescita"],
        ["Crescita utili (anno)", fmt.pct(f.earnings_growth, { signed: true }), "crescita"],
        ["Ricavi (12 mesi)", fmt.big(f.revenue, cur), "ricavi"],
        ["Flusso di cassa libero", fmt.big(f.free_cash_flow, cur), "fcf"],
      ]),
    }));
  }
  if (flags.company || flags.fund) {
    const upside = f.target_mean && t.price ? f.target_mean / t.price - 1 : null;
    cards.push(ui.card({
      title: isFund ? "Distribuzione" : "Dividendo e analisti",
      body: ui.dl([
        ["Rendimento da dividendo", f.dividend_yield ? fmt.pct(f.dividend_yield, { digits: 2 }) : "nessuno", "dividendo"],
        ["Quota di utili distribuita", fmt.pct(f.payout_ratio, { digits: 1 }), "payout"],
        ["Stacco cedola", f.ex_dividend_date ? fmt.date(f.ex_dividend_date) : null, "stacco_cedola"],
        ["Pagamento", f.dividend_date ? fmt.date(f.dividend_date) : null],
        ["Target medio analisti (stima)", f.target_mean ? `${fmt.money(f.target_mean, cur)} (${fmt.pct(upside, { signed: true })})` : null, "target_analisti"],
        ["Intervallo dei target", f.target_low && f.target_high ? `${fmt.money(f.target_low, cur)} – ${fmt.money(f.target_high, cur)}` : null],
        ["Analisti che lo seguono", f.analyst_count ? fmt.int(f.analyst_count) + (f.recommendation ? `, consenso: ${recommendationIt(f.recommendation)}` : "") : null],
      ]),
    }));
  }
  cards.push(ui.card({
    title: "Rischio",
    body: ui.dl([
      ["Volatilità a 30 giorni (annua)", fmt.pct(t.vol_30d), "volatilita"],
      ["Beta", fmt.num(f.beta, 2), "beta"],
      ["Ribasso massimo in 1 anno", fmt.pct(t.max_dd_1y), "max_drawdown"],
      ["Oscillazione media giornaliera", t.atr14_pct !== null && t.atr14_pct !== undefined ? `${fmt.pct(t.atr14_pct)} (${price(t.atr14)})` : null, "atr"],
      ["RSI a 14 giorni", fmt.num(t.rsi14, 0), "rsi"],
      ["Rispetto alla media 50", fmt.pct(t.vs_sma50, { signed: true }), "sma50"],
      ["Rispetto alla media 200", fmt.pct(t.vs_sma200, { signed: true }), "sma200"],
      ["MACD", t.macd_hist === null || t.macd_hist === undefined ? null : t.macd_hist > 0 ? "sopra il segnale" : "sotto il segnale", "macd"],
      ["Short sul flottante", fmt.pct(f.short_pct_float), "short_float"],
    ]),
  }));
  cards.push(ui.card({
    title: "Eventi e scambi",
    body: ui.dl([
      flags.company ? ["Prossima trimestrale", f.next_earnings ? fmt.date(f.next_earnings) : "non in calendario", "trimestrale"] : null,
      flags.company ? ["Ultima trimestrale", f.last_earnings ? fmt.date(f.last_earnings) : null, "trimestrale"] : null,
      // exchange rates and some indices report no volume (0): show nothing rather than a false zero
      ["Volume ultimo giorno", t.volume > 0 ? fmt.big(t.volume) : null, "volume"],
      ["Volume medio 30 giorni", t.avg_volume_30d > 0 ? fmt.big(t.avg_volume_30d) : null, "volume"],
      ["Giorni di storico sul disco", fmt.int(t.rows), "dati_offline"],
    ]),
  }));
  return cards;
}

// ------------------------------------------------------------------ position sizing

function sizingCard(ctx, snap, kind) {
  const { ui, fmt, query, setQuery, state } = ctx;
  const t = snap.technicals || {};
  const f = snap.fundamentals || {};
  const cur = f.currency || "USD";
  const flags = kindFlags(snap, kind);
  const isFund = flags.fund;
  if (flags.index || flags.fx || flags.future) {
    const why = flags.index
      ? "Un indice non si compra direttamente: per investirci scegli un ETF che lo replica e apri la sua scheda, dove trovi questo calcolo."
      : flags.fx
        ? "Un tasso di cambio serve a convertire gli importi, non è un investimento da dimensionare qui."
        : "Un future usa la leva: il calcolo semplice di questa scheda non ne descrive il rischio.";
    return ui.card({
      title: ui.term("dimensione_posizione", "Quanto comprare"),
      body: ui.notice("info", why),
    });
  }
  const qNum = (key, dflt) => {
    const v = fmt.parseNumber(query.get(key));
    return Number.isFinite(v) && v >= 0 ? v : dflt;
  };
  const cap = ui.number({ value: qNum("capitale", 1400), min: 0, ariaLabel: "Capitale" });
  const maxPct = ui.number({ value: qNum("quota", 10), min: 0, max: 100, ariaLabel: "Quota massima per posizione" });
  const fee = ui.number({ value: qNum("commissione", isFund ? 0 : 1), min: 0, ariaLabel: "Commissione per ordine" });
  const atrMult = ui.number({ value: qNum("stop", 2), min: 0.5, max: 10, step: 0.5, ariaLabel: "Distanza dello stop in oscillazioni medie" });
  const out = ui.h("div", { class: "sizing small" });

  const update = () => {
    const capital = cap.numberValue || 0;
    const pct = maxPct.numberValue || 0;
    const fees = (fee.numberValue || 0) * 2;
    const k = atrMult.numberValue || 2;
    setQuery({ capitale: capital || null, quota: pct || null, commissione: fee.value === "" ? null : fee.numberValue, stop: k });
    const budget = capital * pct / 100;
    if (!(t.price > 0)) {
      ui.render(out, ui.notice("warn", "Manca un prezzo valido per questo strumento: il calcolo non si può fare."));
      return;
    }
    if (!(budget > 0)) {
      ui.render(out, ui.notice("info", "Inserisci il capitale e la quota massima da dedicare a questa posizione."));
      return;
    }
    const units = Math.floor(budget / t.price);
    const cost = units * t.price;
    const lines = [
      ui.h("p", null, "Budget per questa posizione: ", ui.h("b", null, fmt.money(budget, cur)), ` (${fmt.num(pct, pct % 1 ? 1 : 0)}% di ${fmt.money(capital, cur)}).`),
      ui.h("p", null, units > 0
        ? ["Quantità intera: ", ui.h("b", null, fmt.int(units)), ` per ${fmt.money(cost, cur)}; alcuni intermediari permettono anche le `, ui.term("frazioni", "frazioni"), "."]
        : [`Il prezzo supera il budget: servirebbero frazioni (circa ${fmt.num(budget / t.price, 3)} unità).`]),
    ];
    if (fees > 0) {
      lines.push(ui.h("p", null, ui.term("commissione", "Commissioni"), ` di acquisto e vendita ${fmt.money(fees, cur)}: pesano il ${fmt.pct(fees / budget, { digits: 2 })} del budget.`));
    }
    if (t.atr14) {
      const stop = t.price - k * t.atr14;
      const qty = units > 0 ? units : budget / t.price;
      const loss = Math.max(0, (t.price - stop) * qty) + fees;
      lines.push(ui.h("p", null, "Uno ", ui.term("stop_loss", "stop"), ` a ${fmt.num(k, 1)} `, ui.term("atr", "oscillazioni medie"),
        ` (${fmt.money(stop, cur)}, ${fmt.pct(stop / t.price - 1, { signed: true })}) costerebbe circa `,
        ui.h("b", null, fmt.money(loss, cur)), `, il ${fmt.pct(capital ? loss / capital : null)} del capitale.`));
    }
    lines.push(ui.h("p", { class: "muted" }, `Ipotesi: prezzo di chiusura del ${fmt.date(t.last_date)}, nessuno `, ui.term("spread", "spread"),
      ", stop eseguito esattamente al livello indicato (con i prezzi che saltano può andare peggio)."));
    if (cur !== (state.baseCurrency || "EUR")) {
      lines.push(ui.h("p", { class: "muted" }, `Il titolo è quotato in ${cur}: capitale e commissioni qui sono intesi in ${cur}. Per ragionare in ${state.baseCurrency || "EUR"} converti al cambio del giorno (`, ui.term("cambio", "rischio di cambio"), ")."));
    }
    ui.render(out, lines);
  };
  for (const input of [cap, maxPct, fee, atrMult]) input.addEventListener("input", update);
  update();
  return ui.card({
    title: ui.term("dimensione_posizione", "Quanto comprare"),
    subtitle: "Un conto semplice per decidere la dimensione della posizione e sapere in anticipo quanto puoi perdere.",
    body: ui.grid("minmax(0, 2fr) minmax(0, 3fr)",
      ui.h("div", { class: "form-grid" },
        ui.field(`Capitale (${cur})`, cap),
        ui.field("Quota massima %", maxPct),
        ui.field(`Commissione per ordine (${cur})`, fee),
        ui.field("Stop a N oscillazioni medie", atrMult)),
      out),
  });
}

// ------------------------------------------------------------------ the paid LLM analysis

async function setupAgents(ctx, ticker, snap, box, historyBox, disposers) {
  const { ui, api, fmt } = ctx;
  const result = ui.h("div", { class: "stack" });
  const formBox = ui.h("div");
  const card = ui.card({
    id: "agents-card",
    className: "paid",
    title: ui.h("span", null, ui.term("agenti", "Analisi con gli agenti"), " "),
    subtitle: "Quattro analisti, un dibattito toro contro orso, un trader, tre voci sul rischio e un portfolio manager che dà un giudizio argomentato.",
    actions: ui.h("span", { class: "cost-tag" }, "A PAGAMENTO"),
    body: ui.h("div", { class: "stack" }, formBox, result),
  });
  ui.render(box, card);
  ui.render(formBox, ui.spinner("Leggo le impostazioni degli agenti…"));

  let settings = null;
  try {
    settings = await api.get("/api/agents/settings", undefined, { signal: ctx.signal });
  } catch (err) {
    if (err.code === "aborted") return;
    ui.render(formBox, ui.notice("warn", [
      ui.h("p", null, ui.h("b", null, "Le analisi con gli agenti non sono disponibili in questa installazione.")),
      ui.h("p", null, err.message),
      ui.h("p", null, "La scheda gratuita qui sopra funziona lo stesso."),
    ]));
  }
  const state = { timer: null, id: null };
  disposers.push(() => { if (state.timer) clearTimeout(state.timer); state.id = null; });

  const history = setupHistory(ctx, ticker, snap, historyBox, settings, (id) => openAnalysis(id));

  if (settings) ui.render(formBox, analysisForm(ctx, ticker, snap, settings, (id) => openAnalysis(id)));

  function openAnalysis(id) {
    state.id = id;
    if (state.timer) { clearTimeout(state.timer); state.timer = null; }
    ctx.setQuery({ analisi: id });
    ui.render(result, ui.spinner("Apro l'analisi…"));
    const tick = async () => {
      if (state.id !== id) return;
      try {
        const rec = await api.get(`/api/agents/analyses/${encodeURIComponent(id)}`, undefined, { signal: ctx.signal });
        if (state.id !== id) return;
        ui.render(result, renderAnalysis(ctx, rec, settings));
        if (rec.status === "done" || rec.status === "error") {
          state.timer = null;
          history.reload();
          return;
        }
      } catch (err) {
        if (err.code === "aborted") return;
        ui.render(result, ui.errorCard(err, { title: "Analisi non disponibile", compact: true, onRetry: () => openAnalysis(id) }));
        return;
      }
      state.timer = setTimeout(tick, POLL_MS);
    };
    tick();
    card.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  const wanted = ctx.query.get("analisi");
  if (wanted) openAnalysis(wanted);
  void fmt;
}

function analysisForm(ctx, ticker, snap, settings, onStarted) {
  const { ui, api, fmt } = ctx;
  const profiles = settings.profiles || [];
  const profile = ui.select(profiles.map((p) => ({
    value: p.key,
    label: `${p.label}${p.cost_usd !== null && p.cost_usd !== undefined ? " · circa " + fmt.usd(p.cost_usd) : ""}`,
    title: `${p.description} (${p.models})`,
  })), settings.default_profile, { ariaLabel: "Profilo dell'analisi" });
  const shares = ui.number({ min: 0, placeholder: "0 = nessuna", ariaLabel: "Quantità posseduta" });
  const avg = ui.number({ min: 0, placeholder: "facoltativo", ariaLabel: "Prezzo medio di carico" });
  const note = ui.h("textarea", { maxlength: "1000", placeholder: "es. orizzonte 5 anni, voglio dividendi, non sopporto perdite oltre il 15%" });
  const info = ui.h("p", { class: "small muted" });
  const run = ui.button("Avvia analisi", { primary: true, type: "submit" });
  const status = ui.h("div");
  const chosen = () => profiles.find((p) => p.key === profile.value) || profiles[0] || {};
  const lang = settings.language === "Italian" ? "italiano" : settings.language || "italiano";
  const update = () => {
    const p = chosen();
    const cost = p.cost_usd !== null && p.cost_usd !== undefined ? fmt.usd(p.cost_usd) : null;
    run.textContent = cost ? `Avvia analisi (circa ${cost})` : "Avvia analisi";
    ui.render(info, `${p.description || ""}. Modelli: ${p.models || "n/d"}. Rapporti in ${lang}. `,
      cost ? `Costo stimato circa ${cost} addebitati dal fornitore ${String(settings.provider || "").toUpperCase()} sulla tua chiave; durata circa ${p.minutes || "?"} minuti.` : "Costo non stimabile per questo fornitore.");
  };
  profile.addEventListener("change", update);
  update();

  const form = ui.h("form", { class: "stack", action: "#" },
    ui.h("div", { class: "form-grid" },
      ui.field("Profilo", profile),
      ui.field("Quantità posseduta", shares),
      ui.field(`Prezzo medio di carico (${(snap.fundamentals || {}).currency || "USD"})`, avg),
      ui.h("div", { class: "full" }, ui.field("Nota per gli agenti (orizzonte, obiettivo, vincoli)", note))),
    ui.h("div", { class: "btn-row" }, run, info),
    status);

  if (!settings.available) {
    run.disabled = true;
    for (const el of [profile, shares, avg, note]) el.disabled = true;
    const keyName = settings.api_key_env || (String(settings.provider || "").toUpperCase() + "_API_KEY");
    form.prepend(ui.notice("warn", [
      ui.h("p", null, ui.h("b", null, "Le analisi con gli agenti sono spente.")),
      ui.h("p", null, settings.reason || `Manca la chiave ${keyName} nell'ambiente.`),
      ui.h("p", null, `Per attivarle aggiungi ${keyName} al file .env e riavvia la dashboard. La scheda gratuita e l'archivio funzionano lo stesso.`),
    ]));
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!settings.available) return;
    const p = chosen();
    const cost = p.cost_usd !== null && p.cost_usd !== undefined ? fmt.usd(p.cost_usd) : "un importo non stimato";
    const ok = await ui.modal({
      title: `Avviare l'analisi di ${ticker}?`,
      body: [
        ui.h("p", null, `L'analisi costa circa ${cost}, addebitati dal fornitore ${String(settings.provider || "").toUpperCase()} sulla tua chiave, e dura circa ${p.minutes || "?"} minuti.`),
        ui.h("p", null, "Il giudizio degli agenti è un'opinione argomentata, non un ordine da eseguire: nei backtest del 2026 non ha battuto il comprare e tenere."),
      ],
      confirmLabel: `Avvia e paga circa ${cost}`,
    });
    if (!ok) return;
    run.disabled = true;
    ui.render(status, ui.spinner("Avvio l'analisi…"));
    try {
      const body = {
        ticker,
        profile: profile.value,
        shares: shares.value === "" ? null : shares.numberValue,
        avg_price: avg.value === "" ? null : avg.numberValue,
        note: note.value || "",
      };
      const rec = await api.post("/api/agents/analyses", body);
      ui.clear(status);
      onStarted(rec.id);
    } catch (err) {
      ui.render(status, ui.errorCard(err, { title: "L'analisi non è partita", compact: true }));
    } finally {
      run.disabled = !settings.available;
    }
  });
  return form;
}

function renderAnalysis(ctx, rec, settings) {
  const { ui, fmt } = ctx;
  const stages = rec.stages || ["Analisti", "Ricerca", "Trader", "Rischio", "Decisione"];
  const running = rec.status === "queued" || rec.status === "running";
  const step = Number.isFinite(rec.step) ? rec.step : 0;
  const elapsed = running && rec.started_at ? Math.max(0, (Date.now() - new Date(rec.started_at).getTime()) / 1000) : rec.seconds;
  const bar = ui.progress({ label: "Avanzamento dell'analisi" });
  if (running) bar.set(Math.min(step, stages.length), stages.length, rec.stage || "In corso…");
  const parts = [
    ui.h("h3", null, `Analisi del ${fmt.date(rec.date)}`, ui.h("span", { class: "muted", style: "font-weight:400" }, ` · ${rec.profile || ""}`)),
    ui.steps(stages, rec.status === "done" ? stages.length : step, { error: rec.status === "error" }),
    running ? bar : null,
    ui.h("div", { class: "small muted" },
      running ? ui.h("span", { class: "spin", "aria-hidden": "true" }) : null,
      `${rec.stage || rec.status} · ${fmt.seconds(elapsed)}`,
      rec.cost_usd !== null && rec.cost_usd !== undefined ? ` · costo ${fmt.usd(rec.cost_usd)}` : "",
      rec.models ? ` · ${rec.models}` : ""),
  ];
  if (rec.status === "error") {
    parts.push(ui.notice("bad", `L'analisi si è interrotta: ${rec.error || "errore sconosciuto"}`));
  }
  if (rec.status === "done") {
    const held = rec.position && rec.position.shares > 0;
    const hint = (held ? HINT_HELD : HINT_NONE)[rec.rating] || "";
    const fields = rec.fields || {};
    parts.push(ui.h("div", { class: "decision" },
      ui.h("div", null, ui.h("span", { class: ["rating", RATING_CLASS[rec.rating] || "hold"] },
        RATING_IT[rec.rating] || rec.rating || fmt.NA,
        ui.h("small", null, `${rec.rating || ""}${hint ? " · " + hint : ""}`))),
      fields["Executive Summary"] ? ui.h("p", null, ui.h("b", null, "In sintesi. "), fields["Executive Summary"]) : null,
      fields["Investment Thesis"] ? ui.h("p", null, ui.h("b", null, "Tesi. "), fields["Investment Thesis"]) : null,
      ui.h("div", { class: "meta" },
        fields["Price Target"] ? ui.h("span", null, "Target: ", ui.h("b", null, fields["Price Target"])) : null,
        fields["Time Horizon"] ? ui.h("span", null, "Orizzonte: ", ui.h("b", null, fields["Time Horizon"])) : null,
        ui.h("span", null, "Prezzo al momento dell'analisi: ", ui.h("b", null, fmt.money(rec.price, rec.currency))),
        ui.h("a", { href: `/api/agents/analyses/${encodeURIComponent(rec.id)}/report.md`, download: "" }, "Scarica il rapporto completo (.md)")),
      ui.notice("info", "È un'opinione generata da modelli linguistici, che possono sbagliare. Confrontala con la scheda gratuita e con il tuo piano prima di decidere.")));
  }
  const labels = rec.labels || {};
  const html = rec.html || {};
  const reports = REPORT_ORDER.filter((k) => html[k]).map((k) =>
    ui.h("details", { class: "fold" }, ui.h("summary", null, labels[k] || k), ui.h("div", { class: "fold-body md-body", html: html[k] })));
  if (reports.length) parts.push(ui.h("h3", { style: "margin-top:6px" }, "Rapporti degli agenti"), ui.h("div", null, reports));
  if (rec.position_text) {
    parts.push(ui.h("details", { class: "fold" },
      ui.h("summary", null, "Cosa è stato detto agli agenti sulla tua posizione"),
      ui.h("div", { class: "fold-body pre-text" }, rec.position_text)));
  }
  void settings;
  return ui.h("div", { class: "stack" }, parts);
}

// ------------------------------------------------------------------ archive

function setupHistory(ctx, ticker, snap, box, settings, onOpen) {
  const { ui, api, fmt } = ctx;
  const days = (settings && settings.memory_days) || 10;
  const body = ui.h("div", { class: "stack" }, ui.spinner("Leggo l'archivio…"));
  ui.render(box, ui.card({
    title: `Analisi precedenti su ${ticker}`,
    subtitle: "L'archivio è gratuito: rileggere un'analisi già fatta non costa nulla.",
    body,
  }));
  const now = snap.technicals ? snap.technicals.price : null;

  async function reload() {
    try {
      const { analyses } = await api.get("/api/agents/history", { ticker }, { signal: ctx.signal });
      if (!analyses || !analyses.length) {
        ui.render(body, ui.empty("Nessuna analisi in archivio", `Non hai ancora analizzato ${ticker} con gli agenti.`, null, { icon: "≡" }));
        return;
      }
      const rows = analyses.map((a) => ({
        ...a,
        since: a.price && now ? now / a.price - 1 : null,
        when: a.started_at || a.date,
      }));
      ui.render(body,
        ui.table({
          sort: { key: "when", dir: "desc" },
          maxHeight: 420,
          label: `Analisi precedenti su ${ticker}`,
          columns: [
            { key: "when", label: "Quando", format: (v) => fmt.dateTime(v) },
            { key: "rating", label: "Giudizio", term: "rating", render: (r) => ui.h("span", null, ui.h("b", null, RATING_IT[r.rating] || r.rating || r.status),
              r.position && r.position.shares > 0 ? ui.h("span", { class: "small muted" }, " · in portafoglio") : null) },
            { key: "price", label: "Prezzo allora", num: true, format: (v, r) => fmt.money(v, r.currency) },
            { key: "since", label: "Da allora", num: true, format: (v) => fmt.delta(v), tone: (v) => fmt.tone(v) },
            { key: "outcome", label: `Esito a ${days} giorni`, term: "esito", value: (r) => (r.outcome ? r.outcome.raw : null),
              render: (r) => (r.outcome ? ui.h("span", null, r.outcome.raw, r.outcome.alpha ? ui.h("span", { class: "muted" }, ` (alfa ${r.outcome.alpha})`) : null) : ui.h("span", { class: "muted" }, "in attesa")) },
            { key: "executive_summary", label: "Sintesi", sortable: false, render: (r) => ui.h("span", { class: "small" }, shorten(r.executive_summary || r.error || "", 160)) },
            { key: "id", label: "", sortable: false, render: (r) => ui.button("Apri", { small: true, onClick: () => onOpen(r.id) }) },
          ],
          rows,
          onRowClick: (r) => onOpen(r.id),
        }),
        ui.h("p", { class: "small muted" }, `“Da allora” confronta il prezzo di oggi con quello dell'analisi. “Esito” è il rendimento misurato dopo ${days} giorni di borsa, con l'alfa rispetto all'indice: viene calcolato alla prima analisi successiva dello stesso titolo.`));
    } catch (err) {
      if (err.code === "aborted") return;
      ui.render(body, ui.notice("warn", "Archivio non disponibile: " + err.message));
    }
  }
  reload();
  return { reload };
}
