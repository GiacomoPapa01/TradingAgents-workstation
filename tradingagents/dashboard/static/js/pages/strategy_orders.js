// The orders a saved strategy proposes today, and the preview + confirmation that sends them to eToro.
// Nothing is sent from here without the order desk's own preview and a confirmation by the user: this file only
// asks the server for each preview, shows them all together, and submits them one after the other.
import { jobError, notes, runJob } from "../pagekit.js";

const ACTION = { buy: ["Compra", "ok"], sell: ["Vendi", "warn"], hold: ["Nessun ordine", ""] };

export async function showProposal(ctx, box, row, onChange) {
  const { ui, api, fmt } = ctx;
  const usd = (x, d = 0) => fmt.money(x, "USD", d);
  let r;
  try {
    r = await runJob(box, ctx, `/api/strategies/saved/${encodeURIComponent(row.id)}/proposal`, {}, "Calcolo gli ordini");
  } catch (err) { jobError(box, ctx, err); return; }

  const plan = r.plan;
  const real = r.environment === "real";
  const sells = plan.lines.filter((l) => l.action === "sell" && !l.blocked);
  const buys = plan.lines.filter((l) => l.action === "buy" && !l.blocked);
  const blocked = plan.lines.filter((l) => l.blocked);
  const results = ui.h("div", { class: "stack" });

  async function execute(kind) {
    const lines = kind === "sell" ? sells : buys;
    const jobs = [];
    for (const line of lines) {
      if (kind === "buy") jobs.push({ line, path: "/api/broker/preview", body: { instrument_id: line.instrument_id, symbol: line.symbol || line.ticker, amount_usd: line.amount_usd, note: `strategia: ${row.name}` }, send: "/api/broker/orders" });
      else for (const c of line.close) jobs.push({ line, path: "/api/broker/close/preview", body: { position_id: c.position_id, units: c.units }, send: "/api/broker/close" });
    }
    ui.render(results, ui.spinner("Chiedo a eToro l'anteprima di ogni ordine…"));
    const previews = [], failed = [];
    for (const j of jobs) {
      try { previews.push({ ...j, preview: await api.post(j.path, j.body, { signal: ctx.signal, timeout: 60000 }) }); }
      catch (err) { failed.push(`${j.line.ticker}: ${err.message}`); }
    }
    if (failed.length) {
      ui.render(results, ui.notice("bad", "Non invio niente perché alcune anteprime sono state rifiutate:"), ui.h("ul", { class: "notes small" }, failed.map((f) => ui.h("li", null, f))),
        ui.h("p", { class: "small muted" }, "Correggi il problema (budget, liquidità, tetto per ordine) e ricalcola gli ordini."));
      return;
    }
    ui.render(results);
    const summary = previews.map((p) => {
      const pv = p.preview;
      return kind === "buy"
        ? ui.h("li", null, ui.h("b", null, `Compra ${pv.instrument.symbol}`), ` per ${usd(pv.amount_usd, 2)} · unità stimate ${fmt.num(pv.estimated_units, 4)} · costo di ingresso ${usd((pv.costs || {}).entry_cost_usd, 2)}`, (pv.warnings || []).map((w) => ui.h("div", { class: "small muted" }, "⚠ " + w)))
        : ui.h("li", null, ui.h("b", null, `Vendi ${pv.instrument.symbol}`), ` ${pv.full_close ? "tutta la posizione" : `${fmt.num(pv.units_to_close, 4)} unità`} · valore stimato ${usd(pv.estimated_value_usd, 2)}`, (pv.warnings || []).map((w) => ui.h("div", { class: "small muted" }, "⚠ " + w)));
    });
    const dialog = ui.modal({
      title: `${real ? "CONTO REALE: " : ""}inviare ${previews.length} ${kind === "buy" ? "acquisti" : "vendite"} per «${row.name}»?`,
      danger: real, confirmLabel: `Invia ${previews.length} ordini`, requireText: real ? "CONFERMO" : undefined,
      body: ui.h("div", { class: "stack" }, ui.h("ul", { class: "notes" }, summary),
        ui.h("p", { class: "small muted" }, real ? "Sono ordini con denaro vero. Le anteprime valgono pochi minuti: se scadono, ricalcola." : "Conto demo: denaro virtuale. Le anteprime valgono pochi minuti.")),
    });
    if (!(await dialog.result)) { ui.render(results, ui.notice("info", "Nessun ordine inviato.")); return; }

    const done = [];
    for (const p of previews) {
      try {
        const res = await api.post(p.send, { confirm_token: p.preview.confirm_token, confirm_text: p.preview.confirm_word }, { signal: ctx.signal, timeout: 90000 });
        done.push({ ticker: p.line.ticker, res });
        if (!res.ok) break;                         // never keep going after an order that did not clearly succeed
      } catch (err) { done.push({ ticker: p.line.ticker, error: err.message }); break; }
    }
    const allOk = done.length === previews.length && done.every((d) => d.res && d.res.ok);
    ui.render(results,
      ui.notice(allOk ? "ok" : "warn", allOk ? `${done.length} ordini eseguiti.` : "Qualche ordine non è andato a buon fine: gli altri non sono stati inviati. Controlla nella scheda «Conto eToro» prima di riprovare."),
      ui.table({ columns: [{ key: "ticker", label: "Titolo" }, { key: "esito", label: "Esito" }, { key: "ref", label: "Riferimento" }],
        rows: done.map((d) => ({ ticker: d.ticker, esito: d.error || (d.res.ok ? "eseguito" : d.res.uncertain ? "esito incerto: controlla prima di ripetere" : (d.res.message || d.res.status || "non eseguito")), ref: d.res ? d.res.request_id || d.res.order_id || "" : "" })) }),
      allOk && kind === "sell" && buys.length ? ui.h("div", { class: "btn-row" }, ui.button("Ricalcola per gli acquisti", { primary: true, onClick: () => showProposal(ctx, box, row, onChange) })) : null);
    if (onChange) onChange();
  }

  const actions = [];
  if (r.connected && sells.length) actions.push(ui.button(`Anteprima e invio delle vendite (${sells.length})`, { primary: true, onClick: () => execute("sell") }));
  else if (r.connected && buys.length) actions.push(ui.button(`Anteprima e invio degli acquisti (${buys.length})`, { primary: true, onClick: () => execute("buy") }));
  actions.push(ui.button("Ricalcola", { onClick: () => showProposal(ctx, box, row, onChange) }));

  ui.render(box, ui.card({
    title: `Ordini proposti da «${row.name}»`,
    subtitle: `${r.label} · posizione voluta in vigore dal ${fmt.date(r.as_of)} (ultimo cambio della regola) · prezzi fino al ${fmt.date(r.last_price_date)}`,
    body: ui.h("div", { class: "stack" },
      r.connected ? ui.notice(real ? "warn" : "info", real ? "Conto eToro REALE: ogni ordine usa denaro vero." : "Conto eToro demo: ordini con denaro virtuale.") : null,
      (r.warnings || []).map((w) => ui.notice("warn", w)),
      ui.stats([
        { label: "Budget", value: usd(plan.budget_usd) }, { label: "Acquisti", value: usd(plan.buy_total_usd) },
        { label: "Vendite", value: usd(plan.sell_total_usd) }, { label: "Liquidità sul conto", value: r.cash_usd == null ? fmt.NA : usd(r.cash_usd) },
      ]),
      ui.table({ columns: [
        { key: "ticker", label: "Titolo" },
        { key: "action", label: "Azione", render: (l) => ui.pill(...(ACTION[l.action] || [l.action, ""])) },
        { key: "weight", label: "Peso voluto", num: true, format: (v) => fmt.pct(v, { digits: 0 }) },
        { key: "current_usd", label: "Ora", num: true, format: (v) => usd(v) },
        { key: "target_usd", label: "Obiettivo", num: true, format: (v) => usd(v) },
        { key: "amount_usd", label: "Ordine", num: true, format: (v) => (v ? usd(v) : "–") },
        { key: "reason", label: "Perché", render: (l) => ui.h("span", { class: "small" }, l.blocked || l.reason) },
      ], rows: plan.lines, empty: "Nessun titolo." }),
      !sells.length && !buys.length ? ui.notice("ok", "Nessun ordine da fare: il conto è già in linea con la strategia (sotto la soglia di " + usd(plan.threshold_usd) + " per ordine).") : null,
      blocked.length ? ui.notice("warn", `${blocked.length} ordini non si possono preparare: leggi il motivo nella tabella.`) : null,
      sells.length && buys.length ? ui.notice("info", "Prima si inviano le vendite; poi si ricalcola e si inviano gli acquisti con la liquidità liberata.") : null,
      ui.h("div", { class: "btn-row" }, ...actions),
      results,
      notes(ctx, ["La strategia gestisce solo i titoli del suo elenco: il resto del conto non viene toccato.", "Gli importi sono in dollari, come su eToro; le anteprime mostrano i costi stimati prima di qualsiasi invio."])),
  }));
}
