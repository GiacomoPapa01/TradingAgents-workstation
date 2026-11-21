// Page "archivio": every research already saved (free to read), with filters and a link to each report.
import { RATING_IT, STATUS_IT, isLive, profileLabel, statusPill, usdOrNA } from "./ricerca_common.js";

export const meta = { key: "archivio", title: "Archivio" };

export async function mount(root, ctx) {
  const { ui, api, fmt } = ctx;
  let config = null;
  try { config = await api.get("/api/research/config", undefined, { signal: ctx.signal }); } catch (err) {
    if (err.code === "aborted") return () => {};
  }
  let rows = [];
  let timer = null;
  let stopped = false;
  const tableBox = ui.h("div", null, ui.spinner("Leggo l'archivio…"));
  const count = ui.h("span", { class: "small muted" });
  const filter = ui.h("input", { type: "text", placeholder: "Filtra per titolo", "aria-label": "Filtra per titolo", spellcheck: "false" });
  const status = ui.select([["", "Tutti gli stati"], ...Object.entries(STATUS_IT)], "", { ariaLabel: "Filtra per stato" });

  function draw() {
    const q = filter.value.trim().toUpperCase();
    const list = rows.filter((a) => (!q || a.ticker.includes(q)) && (!status.value || a.status === status.value));
    ui.render(count, `${list.length} di ${rows.length}`);
    ui.render(tableBox, ui.table({
      label: "Ricerche salvate", empty: rows.length ? "Nessuna ricerca corrisponde ai filtri." : "Nessuna ricerca in archivio.",
      sort: { key: "started_at", dir: "desc" },
      onRowClick: (a) => ctx.navigate(`#/ricerca/${encodeURIComponent(a.id)}`),
      columns: [
        { key: "started_at", label: "Data", render: (a) => fmt.dateTime(a.started_at || a.date), format: (v) => v },
        { key: "ticker", label: "Titolo", render: (a) => ui.h("b", null, a.ticker) },
        { key: "profile", label: "Flusso", render: (a) => profileLabel(config, a.profile) },
        { key: "status", label: "Stato", render: (a) => statusPill(ui, a.status) },
        { key: "rating", label: "Esito", render: (a) => RATING_IT[a.rating] || a.rating || "" },
        { key: "cost_usd", label: "Costo", num: true, render: (a) => (a.status === "done" || a.status === "error" ? usdOrNA(fmt, a.cost_usd) : "") },
        { key: "seconds", label: "Durata", num: true, render: (a) => (a.seconds ? fmt.seconds(a.seconds) : "") },
        { key: "id", label: "Rapporto", sortable: false, render: (a) => ui.h("a", { href: `#/ricerca/${encodeURIComponent(a.id)}` }, "Apri") },
      ],
      rows: list,
    }));
  }

  async function load() {
    try {
      const data = await api.get("/api/agents/recent", { limit: 100 }, { signal: ctx.signal });
      if (stopped) return;
      rows = data.analyses || [];
      draw();
      if (rows.some(isLive)) timer = setTimeout(load, 5000);
    } catch (err) {
      if (err.code === "aborted") return;
      ui.render(tableBox, ui.errorCard(err, { onRetry: load, compact: true }));
    }
  }

  filter.addEventListener("input", draw);
  status.addEventListener("change", draw);
  ui.render(root, ui.h("div", { class: "page" },
    ui.pageHead({ title: "Archivio delle ricerche", subtitle: "Le ricerche già fatte restano sul disco: riaprirle è gratuito e sopravvive al riavvio della pagina.",
      actions: ui.h("a", { href: "#/ricerca" }, "Nuova ricerca") }),
    ui.card({ title: "Ricerche", subtitle: "Le 100 più recenti, in tutti i titoli.",
      actions: ui.h("div", { class: "row" }, filter, status, count), body: tableBox })));
  await load();
  return () => { stopped = true; clearTimeout(timer); };
}
