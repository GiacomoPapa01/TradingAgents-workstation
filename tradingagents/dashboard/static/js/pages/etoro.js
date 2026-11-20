// Page "etoro": the eToro connection. Positions, orders with preview and explicit confirmation, the order log.
// Every safeguard lives on the server (OrderDesk); this page only shows them and never skips the preview.
import { notes } from "../pagekit.js";

export const meta = { key: "etoro", title: "eToro" };

const EVENT_LABELS = { preview: "Anteprima", submit: "Invio", sent: "Inviato", result: "Esito", error: "Errore", refused: "Rifiutato", status: "Stato" };

export async function mount(root, ctx) {
  const { ui, api, fmt } = ctx;
  const q = ctx.query;
  const usd = (x, d = 2) => fmt.money(x, "USD", d);
  const signed = (x) => fmt.pct(x, { signed: true });
  const head = ui.pageHead({ title: "eToro", subtitle: "Il tuo conto eToro: posizioni, ordini con anteprima e conferma esplicita, registro di tutto ciò che è stato inviato." });
  const body = ui.h("div", { class: "stack" });
  ui.render(root, ui.h("div", { class: "page" }, head, body));
  ui.render(body, ui.skeleton({ lines: 5 }));

  let status;
  try {
    status = await api.get("/api/broker/status", undefined, { signal: ctx.signal });
  } catch (err) {
    if (!ctx.signal.aborted) ui.render(body, ui.errorCard(err, { onRetry: ctx.retry }));
    return () => {};
  }

  const safety = ui.card({ title: "Le protezioni sugli ordini", body: ui.h("ul", { class: "notes small" },
    ui.h("li", null, "Nessun ordine parte con un solo clic: prima l'anteprima (costi, liquidità, avvisi), poi la conferma, che vale una sola volta e scade dopo due minuti."),
    ui.h("li", null, "Sul conto reale devi scrivere COMPRA (o CHIUDI) per confermare, e gli ordini veri restano bloccati finché nel file .env non c'è ETORO_ALLOW_REAL_TRADING=1."),
    ui.h("li", null, `Ogni ordine ha un tetto (ETORO_MAX_ORDER_USD, oggi ${usd(status.max_order_usd || 500, 0)}); leva e CFD sono esclusi salvo ETORO_ALLOW_CFD=1.`),
    ui.h("li", null, "Un ordine non viene mai ripetuto in automatico: se la risposta si perde, il registro conserva il riferimento per controllarne lo stato."),
    ui.h("li", null, "Le chiavi restano nel file .env sul tuo computer: non vengono mai mostrate né scritte nel registro.")) });

  if (!status.configured) {
    ui.render(body,
      ui.notice("info", "eToro non è ancora collegato. Il resto della workstation funziona senza: questa pagina serve solo a vedere il conto e inviare ordini."),
      ui.card({ title: "Come collegare il tuo conto", body: ui.h("div", { class: "stack" },
        ui.h("ol", { class: "stack" }, status.how_to.map((t) => ui.h("li", null, t))),
        ui.h("p", { class: "small muted" }, `La spiegazione completa, con le fonti ufficiali eToro, è nel file ${status.doc} del progetto. Consiglio: inizia con l'ambiente demo (denaro virtuale).`),
        ui.h("pre", { class: "small" }, "ETORO_API_KEY=la-chiave-pubblica\nETORO_USER_KEY=la-chiave-utente\nETORO_ENV=demo\n# solo quando sei sicuro:\n# ETORO_ALLOW_REAL_TRADING=1\n# ETORO_MAX_ORDER_USD=500")) }),
      safety);
    return () => {};
  }

  const real = status.environment === "real";
  const canTrade = !real || status.real_trading_allowed;
  const banner = ui.h("div", { class: "stack" },
    ui.stats([
      { label: "Ambiente", value: real ? "Conto reale" : "Demo", tone: real ? "down" : "up", sub: real ? (status.real_trading_allowed ? "ordini abilitati: denaro vero" : "sola lettura") : "denaro virtuale" },
      { label: "Utente", value: status.username || fmt.NA, sub: (status.scopes || []).join(", ") },
      { label: "Tetto per ordine", value: usd(status.max_order_usd, 0) },
      { label: "Leva e CFD", value: status.cfd_allowed ? "consentiti" : "esclusi" },
    ]),
    status.error ? ui.notice("bad", `eToro ha risposto con un errore: ${status.error}`) : null,
    (status.warnings || []).map((w) => ui.notice("warn", w)),
    notes(ctx, status.notes));

  // ---------------------------------------------------------------- positions
  async function posizioni(panel) {
    ui.render(panel, ui.skeleton({ lines: 5 }));
    const data = await api.get("/api/broker/positions", undefined, { signal: ctx.signal, timeout: 60000 });
    const close = async (p) => {
      let preview;
      try { preview = await api.post("/api/broker/close/preview", { position_id: p.position_id }, { signal: ctx.signal }); } catch (err) { ui.toast(err.message, { tone: "bad" }); return; }
      const ok = await ui.modal({
        title: `Chiudere ${preview.instrument.symbol || p.symbol}?`, danger: true, confirmLabel: "Chiudi la posizione",
        requireText: preview.environment === "real" ? preview.confirm_word : undefined,
        body: ui.h("div", { class: "stack" },
          ui.dl([["Unità da chiudere", fmt.num(preview.units_to_close, 4)], ["Valore stimato", usd(preview.estimated_value_usd)], ["Risultato stimato", usd(preview.estimated_profit_usd)],
            ["Prezzo bid", fmt.num(preview.price.bid, 4)], ["Ambiente", preview.environment === "real" ? "CONTO REALE" : "demo"]]),
          (preview.warnings || []).map((w) => ui.notice("warn", w)), notes(ctx, preview.notes)),
      });
      if (!ok) return;
      try {
        const r = await api.post("/api/broker/close", { confirm_token: preview.confirm_token, confirm_text: preview.confirm_word }, { signal: ctx.signal, timeout: 60000 });
        showResult(r);
        posizioni(panel);
      } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    };
    const sync = async () => {
      try {
        const r = await api.post("/api/broker/sync-holdings", {}, { signal: ctx.signal });
        ui.toast(`Importate ${r.imported.length} posizioni nel consulente.`);
        ui.modal({ title: "Posizioni copiate nel consulente", confirmLabel: "Ok", body: ui.h("div", { class: "stack" },
          ui.h("p", null, r.imported.length ? `Importate: ${r.imported.map((h) => h.ticker).join(", ")}.` : "Nessuna posizione importata."),
          r.skipped_manual.length ? ui.h("p", null, `Lasciate come le avevi scritte a mano: ${r.skipped_manual.join(", ")}.`) : null,
          r.unmapped.length ? ui.h("p", null, `Senza ticker Yahoo certo: ${r.unmapped.map((u) => u.symbol).join(", ")}.`) : null,
          ui.h("p", { class: "small muted" }, r.note)) });
      } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    };
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.stats([
        { label: "Valore totale", value: usd(data.total, 0) }, { label: "Investito", value: usd(data.invested, 0) },
        { label: "Risultato", value: usd(data.profit, 0), tone: fmt.tone(data.profit) }, { label: "Liquidità disponibile", value: usd((data.cash || {}).available, 0) },
      ]),
      ui.table({ columns: [
        { key: "symbol", label: "Strumento", render: (p) => (p.yahoo ? ui.h("a", { href: `#/titolo/${encodeURIComponent(p.yahoo)}`, title: p.name || "" }, p.symbol) : ui.h("span", { title: p.name || "" }, p.symbol || p.instrument_id)) },
        { key: "name", label: "Nome", render: (p) => ui.h("span", { class: "small" }, (p.name || "").slice(0, 30)) },
        { key: "units", label: "Unità", num: true, format: (v) => fmt.num(v, 4) }, { key: "open_rate", label: "Prezzo di apertura", num: true, format: (v) => fmt.num(v, 4) },
        { key: "bid", label: "Bid", num: true, format: (v) => fmt.num(v, 4) }, { key: "invested", label: "Investito", num: true, format: (v) => usd(v) },
        { key: "value", label: "Valore", num: true, format: (v) => usd(v) }, { key: "profit_pct", label: "Risultato", num: true, format: signed, tone: (v) => fmt.tone(v) },
        { key: "weight", label: "Peso", num: true, format: (v) => fmt.pct(v, { digits: 1 }) },
        { key: "leverage", label: "Leva", num: true, format: (v) => (v ? `${fmt.num(v, 0)}x` : fmt.NA) },
        { key: "_x", label: "", sortable: false, render: (p) => (canTrade ? ui.button("Chiudi…", { small: true, danger: true, onClick: () => close(p) }) : null) },
      ], rows: data.positions, sort: { key: "value", dir: "desc" }, empty: "Nessuna posizione aperta." }),
      ui.h("div", { class: "btn-row" }, ui.button("Copia le posizioni nel consulente", { onClick: sync }), ui.button("Aggiorna", { onClick: () => posizioni(panel) })),
      (data.warnings || []).map((w) => ui.notice("warn", w)),
      notes(ctx, data.notes)));
  }

  // ---------------------------------------------------------------- new order
  const resultBox = ui.h("div", { class: "stack" });
  function showResult(r) {
    const tone = r.ok ? "ok" : r.uncertain ? "warn" : "bad";
    const lookup = async () => {
      try { showResult(await api.get("/api/broker/orders/lookup", { reference_id: r.request_id }, { signal: ctx.signal })); } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    };
    ui.render(resultBox, ui.card({ title: r.ok ? "Ordine eseguito" : r.uncertain ? "Esito incerto" : "Ordine non eseguito", body: ui.h("div", { class: "stack" },
      ui.notice(tone, r.message || r.status || ""),
      ui.dl([["Stato", r.status], ["Numero ordine", r.order_id], ["Riferimento della richiesta", r.request_id], ["Ambiente", r.environment], ["Errore", r.error_message]]),
      r.uncertain || !r.final ? ui.h("div", { class: "btn-row" }, ui.button("Controlla lo stato", { onClick: lookup }),
        ui.h("span", { class: "small muted" }, "Non ripetere l'ordine prima di aver controllato: potrebbe essere già partito.")) : null) }));
  }

  function ordine(panel) {
    if (!canTrade) {
      ui.render(panel, ui.notice("warn", "Il conto reale è in sola lettura: per inviare ordini aggiungi ETORO_ALLOW_REAL_TRADING=1 al file .env e riavvia. Prima prova sul demo."));
      return;
    }
    const query = ui.h("input", { type: "text", value: q.get("cerca") || "", placeholder: "Nome o simbolo, es. Apple o VWCE", spellcheck: "false" });
    const results = ui.h("div");
    const form = ui.h("div", { class: "stack" });
    let chosen = null;
    const search = async () => {
      const text = query.value.trim();
      if (!text) return;
      ui.render(results, ui.spinner());
      try {
        const r = await api.get("/api/broker/search", { q: text }, { signal: ctx.signal });
        ui.render(results, ui.table({ columns: [
          { key: "symbol", label: "Simbolo" }, { key: "displayName", label: "Nome" }, { key: "type", label: "Tipo" },
          { key: "_x", label: "", sortable: false, render: (x) => ui.button("Scegli", { small: true, onClick: () => { chosen = x; drawForm(); } }) },
        ], rows: r.results, empty: "Nessuno strumento trovato." }));
      } catch (err) { ui.render(results, ui.errorCard(err, { compact: true })); }
    };
    query.addEventListener("keydown", (e) => { if (e.key === "Enter") search(); });
    function drawForm() {
      const amount = ui.number({ value: Math.min(100, status.max_order_usd || 100), min: 1, max: status.max_order_usd || undefined });
      const previewBox = ui.h("div", { class: "stack" });
      const preview = async () => {
        ui.render(previewBox, ui.spinner());
        let p;
        try { p = await api.post("/api/broker/preview", { instrument_id: chosen.instrumentId, symbol: chosen.symbol, amount_usd: amount.numberValue }, { signal: ctx.signal, timeout: 60000 }); } catch (err) { ui.render(previewBox, ui.errorCard(err, { compact: true })); return; }
        const c = p.costs || {};
        const cash = p.cash || {};
        let left = p.expires_in_seconds;
        const timer = ui.h("span", { class: "small muted" });
        const tick = setInterval(() => { left -= 1; timer.textContent = left > 0 ? `La conferma scade tra ${left} secondi.` : "Conferma scaduta: rifai l'anteprima."; if (left <= 0) clearInterval(tick); }, 1000);
        ctx.signal.addEventListener("abort", () => clearInterval(tick), { once: true });
        const send = async () => {
          const ok = await ui.modal({
            title: `${real ? "CONTO REALE: " : ""}comprare ${p.instrument.symbol} per ${usd(p.amount_usd || amount.numberValue)}?`, danger: real, confirmLabel: "Invia l'ordine",
            requireText: real ? p.confirm_word : undefined,
            body: ui.h("p", null, real ? "Questo ordine usa denaro vero e non può essere annullato dopo l'esecuzione." : "Ordine sul conto demo (denaro virtuale)."),
          });
          if (!ok) return;
          clearInterval(tick);
          try { showResult(await api.post("/api/broker/orders", { confirm_token: p.confirm_token, confirm_text: p.confirm_word }, { signal: ctx.signal, timeout: 60000 })); ui.render(previewBox); } catch (err) { ui.toast(err.message, { tone: "bad" }); }
        };
        ui.render(previewBox, ui.card({ title: `Anteprima: ${p.instrument.name || p.instrument.symbol}`, subtitle: "Niente è stato inviato.", body: ui.h("div", { class: "stack" },
          ui.dl([
            ["Strumento", `${p.instrument.symbol} · ${p.instrument.exchange || ""}`], ["Tipo di acquisto", p.settlement_label || p.settlement],
            ["Prezzo (bid / ask)", `${fmt.num(p.price.bid, 4)} / ${fmt.num(p.price.ask, 4)}`], ["Importo", usd(p.amount_usd)], ["Unità stimate", fmt.num(p.estimated_units, 4)],
            ["Costo di ingresso", `${usd(c.entry_cost_usd)} (${fmt.pct(p.entry_cost_pct, { digits: 2 })})`], ["Costo notturno", c.overnight_fee_usd ? usd(c.overnight_fee_usd) : "nessuno"],
            ["Liquidità disponibile", usd(cash.available)], ["Liquidità dopo l'ordine", usd(cash.after)], ["Importo minimo", usd(p.min_amount_usd)],
          ]),
          (p.warnings || []).map((w) => ui.notice("warn", w)),
          notes(ctx, p.notes),
          ui.h("div", { class: "btn-row" }, ui.button(real ? "Conferma con COMPRA…" : "Conferma l'ordine…", { primary: true, danger: real, onClick: send }), timer)) }));
      };
      ui.render(form, ui.card({ title: `${chosen.displayName} (${chosen.symbol})`, body: ui.h("div", { class: "stack" },
        ui.grid(3, ui.field("Importo in dollari", amount, `massimo ${usd(status.max_order_usd, 0)} per ordine`), ui.h("div", { class: "btn-row", style: "align-self:end" }, ui.button("Anteprima", { primary: true, onClick: preview }))),
        ui.h("p", { class: "small muted" }, "Solo acquisti a mercato senza leva. Prima di comprare passa dal consulente: la scheda «Prima di comprare» controlla il titolo e il suo peso nel tuo portafoglio."),
        previewBox) }));
    }
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.h("div", { class: "row" }, query, ui.button("Cerca", { onClick: search })), results, form, resultBox));
    if (q.get("cerca")) search();
  }

  // ---------------------------------------------------------------- audit
  async function registro(panel) {
    const data = await api.get("/api/broker/audit", { limit: 200 }, { signal: ctx.signal });
    const summary = (r) => {
      const t = r.ticket || {};
      const parts = [t.symbol, t.amount_usd ? usd(t.amount_usd) : null, t.units ? `${fmt.num(t.units, 4)} unità` : null, r.status, r.message, r.rule].filter(Boolean);
      return parts.join(" · ") || JSON.stringify(r).slice(0, 160);
    };
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.h("p", { class: "small muted" }, `Ogni anteprima, invio ed esito viene scritto nella cartella ${data.folder} (un file al mese, senza chiavi).`),
      ui.table({ columns: [
        { key: "ts", label: "Quando", format: (v) => (v ? v.replace("T", " ").slice(0, 19) : fmt.NA) },
        { key: "event", label: "Evento", render: (r) => ui.pill(EVENT_LABELS[r.event] || r.event, r.event === "error" ? "bad" : "") },
        { key: "environment", label: "Ambiente" }, { key: "kind", label: "Tipo" },
        { key: "request_id", label: "Riferimento", render: (r) => ui.h("span", { class: "small mono" }, r.request_id || "") },
        { key: "_s", label: "Dettagli", sortable: false, render: (r) => ui.h("span", { class: "small" }, summary(r)) },
      ], rows: data.rows, sort: { key: "ts", dir: "desc" }, maxHeight: 600, empty: "Il registro è vuoto: nessun ordine è stato preparato." })));
  }

  const guard = (fn) => (panel) => { Promise.resolve(fn(panel)).catch((err) => { if (!ctx.signal.aborted) ui.render(panel, ui.errorCard(err, { onRetry: () => guard(fn)(panel) })); }); };
  ui.render(body, banner, ui.card({ body: ui.tabs([
    { key: "posizioni", label: "Posizioni", render: guard(posizioni) },
    { key: "ordine", label: "Nuovo ordine", render: (p) => void ordine(p) },
    { key: "registro", label: "Registro", render: guard(registro) },
  ], { active: q.get("tab") || "posizioni", onChange: (key) => ctx.setQuery({ tab: key }) }) }), safety);
  return () => {};
}
