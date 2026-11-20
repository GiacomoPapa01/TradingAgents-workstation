// Page "dati": download market data, manage personal lists, see what is on disk.
import { jobError, runJob } from "../pagekit.js";

export const meta = { key: "dati", title: "Dati" };

const PARTS = [
  ["prices", "Prezzi", "Storico giornaliero completo: serve a tutto."],
  ["info", "Anagrafica", "Nome, settore, valuta, capitalizzazione."],
  ["statements", "Bilanci", "Conto economico, stato patrimoniale e flussi di cassa: servono per salute e valutazione."],
  ["calendar", "Calendario", "Prossima trimestrale e date dei dividendi."],
  ["earnings", "Utili", "Risultati trimestrali passati con la sorpresa rispetto alle attese."],
  ["fund", "Composizione dei fondi", "Per gli ETF: settori, principali titoli e costo annuo."],
];

export async function mount(root, ctx) {
  const { ui, api, fmt } = ctx;
  const q = ctx.query;

  function scarica(panel) {
    const list = ui.tickerList({ value: (q.get("spec") || "").split(",").filter(Boolean), placeholder: "NVDA, ENI.MI, @ftse_mib, #mia lista" });
    const checks = PARTS.map(([key, label, hint]) => {
      const box = ui.h("input", { type: "checkbox", checked: true, disabled: key === "prices", value: key });
      return { key, box, node: ui.h("label", { class: "row small", title: hint }, box, ui.h("span", null, ui.h("strong", null, label), " · ", hint)) };
    });
    const out = ui.h("div");
    const estimate = ui.h("div", { class: "small muted" });
    const start = async () => {
      const tickers = list.getValue();
      if (!tickers.length) { ui.render(out, ui.notice("warn", "Scrivi almeno un ticker, un universo (@ftse_mib) o una lista (#nome).")); return; }
      ctx.setQuery({ tab: "scarica", spec: tickers.join(",") });
      try {
        const result = await runJob(out, ctx, "/api/data/download", { tickers, what: checks.filter((c) => c.box.checked).map((c) => c.key) }, "Scarico i dati");
        const s = result.summary;
        ui.render(out,
          ui.notice(s.failed ? "warn" : "ok", `Fatto: ${s.total} ticker, ${s.fetched} scaricati, ${s.fresh} già aggiornati, ${s.failed} non riusciti.`),
          ui.table({
            columns: [
              { key: "ticker", label: "Ticker", render: (r) => (r.ok ? ui.h("a", { href: `#/titolo/${encodeURIComponent(r.ticker)}` }, r.ticker) : r.ticker) },
              { key: "ok", label: "Esito", format: (v) => (v ? "ok" : "non riuscito") },
              { key: "rows", label: "Giorni", num: true, format: (v) => fmt.int(v) },
              { key: "first_date", label: "Dal", format: (v) => (v ? fmt.date(v) : fmt.NA) },
              { key: "last_date", label: "Al", format: (v) => (v ? fmt.date(v) : fmt.NA) },
              { key: "error", label: "Nota" },
            ],
            rows: result.results, maxHeight: 420,
          }));
      } catch (err) { jobError(out, ctx, err); }
    };
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.h("p", null, "Scrivi i ticker che ti interessano, oppure un universo predefinito con la chiocciola (@ftse_mib, @sp500, @etf_core) o una tua lista con il cancelletto (#nome). I dati arrivano da Yahoo Finance e restano sul tuo disco."),
      ui.field("Che cosa scaricare per", list),
      ui.h("div", { class: "stack" }, checks.map((c) => c.node)),
      estimate,
      ui.h("div", { class: "btn-row" }, ui.button("Scarica", { primary: true, onClick: start })),
      out));
    estimate.textContent = "Tempo indicativo: circa un quarto di secondo per ticker per i soli prezzi, circa un secondo con tutto il resto (è una stima).";
    if (q.get("auto") === "1" && list.getValue().length) start();
  }

  async function liste(panel) {
    ui.render(panel, ui.skeleton({ lines: 4 }));
    const [uni, wl] = await Promise.all([
      api.get("/api/data/universes", undefined, { signal: ctx.signal }),
      api.get("/api/data/watchlists", undefined, { signal: ctx.signal }),
    ]);
    const detail = ui.h("div");
    const showUniverse = async (key) => {
      ui.render(detail, ui.spinner());
      const data = await api.get(`/api/data/universes/${encodeURIComponent(key)}`, undefined, { signal: ctx.signal });
      ui.render(detail, ui.card({ title: `Componenti di @${key}`, body: ui.table({
        columns: [
          { key: "ticker", label: "Ticker", render: (r) => ui.h("a", { href: `#/titolo/${encodeURIComponent(r.ticker)}` }, r.ticker) },
          { key: "name", label: "Nome" }, { key: "sector", label: "Settore" },
          { key: "on_disk", label: "Sul disco", format: (v) => (v ? "sì" : "no") },
        ], rows: data.members, sort: true, maxHeight: 420 }) }));
    };
    const cards = uni.universes.map((u) => ui.card({
      title: u.label || u.key, subtitle: `@${u.key} · ${u.count} titoli · ${u.on_disk} sul disco · aggiornato al ${fmt.date(u.as_of)}`,
      body: ui.h("div", { class: "stack" }, ui.h("p", { class: "small" }, u.description || ""),
        ui.h("div", { class: "btn-row" },
          ui.button("Vedi", { small: true, onClick: () => showUniverse(u.key) }),
          ui.h("a", { class: "btn small", href: `#/dati?tab=scarica&spec=@${u.key}` }, "Scarica"),
          ui.h("a", { class: "btn small", href: `#/screener?u=@${u.key}` }, "Usa nello screener"))),
    }));
    const name = ui.h("input", { type: "text", placeholder: "Nome della lista", "aria-label": "Nome della lista" });
    const members = ui.tickerList({ placeholder: "Ticker della lista" });
    const mine = ui.h("div", { class: "stack" });
    const drawMine = (lists) => ui.render(mine, lists.length ? lists.map((w) => ui.h("div", { class: "row spread" },
      ui.h("div", null, ui.h("strong", null, "#" + w.name), ui.h("span", { class: "small muted" }, ` · ${w.tickers.length} titoli · ${w.on_disk} sul disco · ${w.tickers.slice(0, 12).join(", ")}${w.tickers.length > 12 ? "…" : ""}`)),
      ui.h("div", { class: "btn-row" },
        ui.button("Modifica", { small: true, onClick: () => { name.value = w.name; members.setValue(w.tickers); } }),
        ui.h("a", { class: "btn small", href: `#/dati?tab=scarica&spec=${encodeURIComponent("#" + w.name)}` }, "Scarica"),
        ui.h("a", { class: "btn small", href: `#/screener?u=${encodeURIComponent("#" + w.name)}` }, "Screener"),
        ui.button("Elimina", { small: true, danger: true, onClick: async () => {
          if (!(await ui.modal({ title: "Eliminare la lista?", body: `La lista «${w.name}» verrà eliminata. I dati dei titoli restano sul disco.`, confirmLabel: "Elimina", danger: true }))) return;
          await api.del(`/api/data/watchlists/${encodeURIComponent(w.name)}`);
          refresh();
        } })))) : ui.h("p", { class: "small muted" }, "Non hai ancora liste personali."));
    const refresh = async () => drawMine((await api.get("/api/data/watchlists")).watchlists);
    const saveList = async () => {
      const n = name.value.trim();
      if (!n) { ui.toast("Dai un nome alla lista.", { tone: "warn" }); return; }
      try {
        await api.put(`/api/data/watchlists/${encodeURIComponent(n)}`, { tickers: members.getValue() });
        ui.toast(`Lista «${n}» salvata.`);
        refresh();
      } catch (err) { ui.toast(err.message, { tone: "bad" }); }
    };
    drawMine(wl.watchlists);
    ui.render(panel, ui.h("div", { class: "stack" },
      ui.card({ title: "Le tue liste", body: ui.h("div", { class: "stack" }, mine,
        ui.h("div", { class: "row" }, name, ui.button("Salva lista", { primary: true, onClick: saveList })), members) }),
      ui.h("h2", null, "Universi predefiniti"),
      ui.h("p", { class: "small muted" }, "Sono i componenti di oggi degli indici: comodi per scaricare e confrontare, non una fotografia del passato."),
      ui.grid(3, ...cards), detail));
  }

  async function archivio(panel) {
    ui.render(panel, ui.skeleton({ lines: 6 }));
    const draw = async () => {
      const data = await api.get("/api/data/status", undefined, { signal: ctx.signal });
      const tone = { aggiornato: "ok", "da aggiornare": "warn", errore: "bad", "mai scaricato": "" };
      ui.render(panel, ui.h("div", { class: "stack" },
        ui.h("p", { class: "small muted" }, `${fmt.int(data.total)} strumenti sul disco, ${fmt.big(data.bytes)} byte, nella cartella ${data.folder}.`),
        ui.table({
          columns: [
            { key: "ticker", label: "Ticker", render: (r) => ui.h("a", { href: `#/titolo/${encodeURIComponent(r.ticker)}` }, r.ticker) },
            { key: "name", label: "Nome" }, { key: "kind", label: "Tipo" }, { key: "currency", label: "Valuta" },
            { key: "rows", label: "Giorni", num: true, format: (v) => fmt.int(v) },
            { key: "first_date", label: "Dal", format: (v) => (v ? fmt.date(v) : fmt.NA) },
            { key: "last_date", label: "Al", format: (v) => (v ? fmt.date(v) : fmt.NA) },
            { key: "freshness", label: "Stato", render: (r) => ui.pill(r.freshness, tone[r.freshness] || "") },
            { key: "has_statements", label: "Bilanci", format: (v) => (v ? "sì" : "no") },
            { key: "_a", label: "", sortable: false, render: (r) => ui.h("div", { class: "btn-row" },
              ui.h("a", { class: "btn small", href: `#/dati?tab=scarica&spec=${encodeURIComponent(r.ticker)}&auto=1` }, "Aggiorna"),
              ui.button("Elimina", { small: true, onClick: async () => {
                if (!(await ui.modal({ title: `Eliminare i dati di ${r.ticker}?`, body: "Prezzi, bilanci e anagrafica di questo titolo verranno tolti dal disco. Potrai riscaricarli.", confirmLabel: "Elimina", danger: true }))) return;
                await api.del(`/api/data/tickers/${encodeURIComponent(r.ticker)}`);
                draw();
              } })) },
          ],
          rows: data.rows, sort: { key: "ticker", dir: "asc" }, maxHeight: 640, empty: "Il disco è vuoto: scarica i primi titoli dalla scheda Scarica.",
        })));
    };
    await draw();
  }

  const guard = (fn) => (panel) => { Promise.resolve(fn(panel)).catch((err) => { if (!ctx.signal.aborted) ui.render(panel, ui.errorCard(err)); }); };
  ui.render(root, ui.h("div", { class: "page" },
    ui.pageHead({ title: "Dati", subtitle: "Scarica i dati di mercato dei titoli che vuoi, organizza le tue liste, controlla che cosa c'è sul disco." }),
    ui.card({ body: ui.tabs([
      { key: "scarica", label: "Scarica", render: guard(scarica) },
      { key: "liste", label: "Liste e universi", render: guard(liste) },
      { key: "archivio", label: "Archivio", render: guard(archivio) },
    ], { active: q.get("tab") || "scarica", onChange: (key) => ctx.setQuery({ tab: key }) }) })));
  return () => {};
}
