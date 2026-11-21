// Page "agenti": the entrance to the paid LLM analyses. The analysis itself still runs on the ticker's page (Mercato > Scheda).
export const meta = { key: "agenti", title: "Agenti" };

const RATING_IT = { Buy: "Compra", Overweight: "Sovrappesa", Hold: "Mantieni", Underweight: "Sottopesa", Sell: "Vendi" };

export async function mount(root, ctx) {
  const { ui, api, fmt, navigate, state } = ctx;
  const agents = (state.features && state.features.agents) || {};
  const search = ui.tickerInput({
    placeholder: "Titolo da analizzare, es. NVDA, ENI.MI, VWCE.DE",
    buttonLabel: "Apri e analizza",
    label: "Titolo da analizzare",
    onSubmit: (t) => navigate("#/titolo/" + encodeURIComponent(t)),
  });
  const recent = ui.h("div", { class: "chips" }, ui.spinner("Leggo l'archivio…"));
  ui.render(root, ui.h("div", { class: "page" },
    ui.pageHead({ title: "Agenti", subtitle: "Un gruppo di analisti artificiali discute un titolo e dà un giudizio argomentato. È a pagamento: il costo è indicato prima di partire." }),
    agents.available ? null : ui.notice("info", agents.reason || "Le analisi con gli agenti non sono disponibili."),
    ui.card({ title: "Nuova analisi", body: ui.h("div", { class: "stack" }, search,
      ui.h("p", { class: "small muted" }, "Si apre la scheda del titolo: in fondo trovi il modulo con profilo, costo stimato e nota per gli agenti.")) }),
    ui.card({ title: "Analisi recenti", subtitle: "Archivio gratuito: rileggere un'analisi già fatta non costa nulla.", body: recent })));
  setTimeout(() => search.input.focus(), 0);
  try {
    const { analyses } = await api.get("/api/agents/recent", { limit: 20 }, { signal: ctx.signal });
    ui.render(recent, analyses && analyses.length
      ? analyses.map((a) => ui.h("a", { class: "chip", href: `#/titolo/${encodeURIComponent(a.ticker)}?analisi=${encodeURIComponent(a.id)}` },
        ui.h("b", null, a.ticker), " · ", RATING_IT[a.rating] || a.rating || a.status, " · ", fmt.date(a.date)))
      : ui.h("p", { class: "small muted" }, "Nessuna analisi in archivio."));
  } catch (err) {
    if (err.code === "aborted") return () => {};
    ui.render(recent, ui.h("p", { class: "small muted" }, "Archivio non disponibile: " + err.message));
  }
  return () => {};
}
