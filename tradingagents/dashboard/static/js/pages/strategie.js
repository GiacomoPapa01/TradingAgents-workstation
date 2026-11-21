// Page "strategie": the strategies you saved, and the orders they turn into for your eToro account.
// Trying a rule on past prices happens in the "backtest" page.
import { showProposal } from "./strategy_orders.js";

export const meta = { key: "strategie", title: "Strategie" };

/** The backtest page, opened on a saved strategy (or empty). */
function backtestHref(row, extra = {}) {
  const query = new URLSearchParams();
  if (row) query.set("id", row.id);
  Object.entries(extra).forEach(([k, v]) => query.set(k, v));
  const text = query.toString();
  return `#/backtest${text ? "?" + text : ""}`;
}

export async function mount(root, ctx) {
  const { ui, api, fmt } = ctx;
  const mineBox = ui.h("div", { class: "stack" });
  const proposalBox = ui.h("div", { class: "stack" });
  ui.render(root, ui.h("div", { class: "page" },
    ui.pageHead({ title: "Strategie", subtitle: "Le tue regole salvate con il loro budget, trasformate negli ordini per il tuo conto eToro. Per provare una regola sul passato e salvarla usa il Backtest.",
      actions: ui.h("a", { class: "btn primary", href: backtestHref(null) }, "Nuovo backtest") }),
    mineBox, proposalBox));
  ui.render(mineBox, ui.skeleton({ lines: 4 }));

  async function drawMine() {
    let rows, loadErrors;
    try {
      const [saved, reg] = await Promise.all([
        api.get("/api/strategies/saved", undefined, { signal: ctx.signal }),
        api.get("/api/strategies", undefined, { signal: ctx.signal }),
      ]);
      rows = saved.strategies; loadErrors = reg.errors || [];
    } catch (err) { if (!ctx.signal.aborted) ui.render(mineBox, ui.errorCard(err, { compact: true, onRetry: ctx.retry })); return; }
    const remove = async (row) => {
      const ok = await ui.modal({ title: `Eliminare «${row.name}»?`, danger: true, confirmLabel: "Elimina", body: "La strategia salvata sparisce; le posizioni già aperte su eToro non vengono toccate." }).result;
      if (!ok) return;
      try { await api.del(`/api/strategies/saved/${encodeURIComponent(row.id)}`, { signal: ctx.signal }); ui.render(proposalBox); drawMine(); } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    };
    ui.render(mineBox, ui.card({
      title: "Le mie strategie", subtitle: "Una regola con i suoi parametri, i titoli e il budget che le assegni.",
      body: ui.h("div", { class: "stack" },
        rows.length ? ui.h("div", { class: "saved-list" }, rows.map((x) => ui.h("div", { class: "saved-row" },
          ui.h("div", { class: "saved-info" },
            ui.h("b", null, x.name), " ", x.available ? ui.h("span", { class: "small muted" }, x.label) : ui.pill("regola mancante", "bad"),
            ui.h("div", { class: "small muted" }, `${x.tickers.join(", ")} · budget ${fmt.money(x.budget_usd, "USD", 0)}`)),
          ui.h("div", { class: "btn-row" },
            ui.button("Ordini di oggi", { small: true, primary: true, disabled: !x.available, onClick: () => { ui.render(proposalBox, ui.card({ body: ui.skeleton({ lines: 3 }) })); showProposal(ctx, proposalBox, x, drawMine); proposalBox.scrollIntoView({ behavior: "smooth", block: "nearest" }); } }),
            x.available ? ui.h("a", { class: "btn small", href: backtestHref(x, { auto: 1 }) }, "Prova sul passato") : null,
            x.available ? ui.h("a", { class: "btn small", href: backtestHref(x) }, "Modifica") : null,
            ui.button("Elimina", { small: true, danger: true, onClick: () => remove(x) }))))) : ui.h("p", { class: "small muted" }, "Nessuna strategia salvata. Provane una nel Backtest e premi «Salva la strategia»."),
        loadErrors.map((e) => ui.notice("bad", `Il file ${e.file} non si carica: ${e.error}`))),
    }));
  }

  drawMine();
  return () => {};
}
