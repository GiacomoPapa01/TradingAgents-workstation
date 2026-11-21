// Page "ricerca": start an AI research on an asset, follow it, read the report.
// #/ricerca            -> new research + recent reports
// #/ricerca/<id>       -> one research (monitor while it runs, report when done)
import { RATING_IT, facts, isLive, profileLabel, statusPill, usdOrNA } from "./ricerca_common.js";
import { mountRun } from "./ricerca_view.js";

export const meta = { key: "ricerca", title: "Ricerca" };

const KIND_IT = { stock: "azione", etf: "ETF", fund: "fondo", crypto: "cripto", index: "indice" };

export async function mount(root, ctx) {
  const { ui, api } = ctx;
  let config;
  try {
    config = await api.get("/api/research/config", undefined, { signal: ctx.signal });
  } catch (err) {
    if (err.code === "aborted") return () => {};
    ui.render(root, ui.h("div", { class: "page" }, ui.errorCard(err, { onRetry: ctx.retry })));
    return () => {};
  }
  const id = ctx.params[0];
  if (id) return mountRun(root, ctx, id, config);
  return mountHome(root, ctx, config);
}

async function mountHome(root, ctx, config) {
  const { ui, api, fmt, navigate } = ctx;
  let target = null;
  let timer = null;
  let stopped = false;

  const targetBox = ui.h("div", { class: "stack" });
  const formBox = ui.h("div");
  const recentBox = ui.h("div", null, ui.spinner("Leggo l'archivio…"));

  const search = ui.tickerInput({
    placeholder: "Titolo o nome: NVDA, ENI.MI, BTC-USD",
    buttonLabel: "Identifica",
    label: "Titolo da ricercare",
    onSubmit: (t) => pick(t),
  });

  async function pick(ticker) {
    ui.render(targetBox, ui.spinner(`Identifico ${ticker}…`));
    ui.clear(formBox);
    target = null;
    try {
      target = await api.get("/api/research/target", { ticker }, { signal: ctx.signal });
    } catch (err) {
      if (err.code === "aborted") return;
      ui.render(targetBox, ui.errorCard(err, { title: `${ticker}: titolo non identificato`, compact: true }));
      return;
    }
    ctx.setQuery({ ticker: target.ticker });
    drawTarget();
    drawForm();
  }

  function drawTarget() {
    const t = target;
    const last = t.last_analysis;
    ui.render(targetBox, ui.h("div", { class: "target" },
      ui.h("div", { class: "target-name" }, ui.h("b", null, t.ticker), " · ", t.name),
      facts(ui, [
        ["Tipo", `${KIND_IT[t.kind] || t.kind || "n/d"} · ${t.asset_type === "crypto" ? "cripto: nessun analista dei fondamentali" : "azione/ETF"}`],
        ["Settore", [t.sector, t.industry].filter(Boolean).join(" · ") || null],
        ["Ultimo prezzo", t.price !== null && t.price !== undefined ? `${fmt.money(t.price, t.currency)} (al ${fmt.date(t.as_of)})` : null],
        ["Ultima ricerca", last ? ui.h("span", null, fmt.date(last.date), " · ", statusPill(ui, last.status), " ",
          last.rating ? RATING_IT[last.rating] || last.rating : "", " ",
          ui.h("a", { href: `#/ricerca/${encodeURIComponent(last.id)}` }, "apri")) : "mai ricercato",
        ],
        ["Ricerche in archivio", t.analyses_count || 0],
      ]),
      t.running ? ui.notice("warn", ["Una ricerca di questo titolo è già ", statusPill(ui, t.running.status), " · ",
        ui.h("a", { href: `#/ricerca/${encodeURIComponent(t.running.id)}` }, "segui l'esecuzione")]) : null));
  }

  function drawForm() {
    const profiles = config.profiles || [];
    const profile = ui.select(profiles.map((p) => ({
      value: p.key,
      label: `${p.label}${p.cost_usd !== null && p.cost_usd !== undefined ? " · circa " + fmt.usd(p.cost_usd) : ""}`,
      title: `${p.description} (${p.models})`,
    })), config.default_profile, { ariaLabel: "Profilo della ricerca" });
    const shares = ui.number({ min: 0, placeholder: "0 = nessuna", ariaLabel: "Quantità posseduta" });
    const avg = ui.number({ min: 0, placeholder: "facoltativo", ariaLabel: "Prezzo medio di carico" });
    const note = ui.h("textarea", { maxlength: "1000", placeholder: "es. orizzonte 5 anni, voglio dividendi" });
    const summary = ui.h("div");
    const status = ui.h("div");
    const run = ui.button("Avvia ricerca", { primary: true, type: "submit" });
    const chosen = () => profiles.find((p) => p.key === profile.value) || profiles[0] || {};

    const update = () => {
      const p = chosen();
      const cost = p.cost_usd !== null && p.cost_usd !== undefined ? fmt.usd(p.cost_usd) : null;
      run.textContent = cost ? `Avvia ricerca (circa ${cost})` : "Avvia ricerca";
      ui.render(summary, ui.h("div", { class: "config-summary" },
        ui.h("h3", null, "Configurazione selezionata"),
        facts(ui, [
          ["Titolo", `${target.ticker} · ${target.name}`],
          ["Flusso", `${p.label || "n/d"} - ${p.description || ""}`],
          ["Modelli", p.models],
          ["Agenti inclusi", ui.h("span", null,
            target.analysts.filter((a) => !(p.lean && (target.lean_skips || []).includes(a))).join(", "),
            " · ", p.agents || "dibattito toro/orso · research manager · trader · tre voci di rischio · portfolio manager")],
          ["Giri di dibattito", p.lean
            ? `ricerca ${config.rounds.debate} · rischio: nessun dibattito, un solo controllo`
            : `ricerca ${config.rounds.debate} · rischio ${config.rounds.risk} (impostati dal motore, non per singola ricerca)`],
          ["Lingua dei rapporti", config.language === "Italian" ? "italiano" : config.language],
          ["Posizione comunicata", shares.value ? `${shares.value} unità${avg.value ? " a " + avg.value : ""}` : "nessuna"],
          ["Costo stimato", cost ? `circa ${cost} sul fornitore ${String(config.provider).toUpperCase()}` : "non stimabile per questo fornitore"],
          ["Durata stimata", p.minutes ? `circa ${p.minutes} minuti` : null],
        ])));
    };
    for (const el of [profile, shares, avg]) { el.addEventListener("input", update); el.addEventListener("change", update); }

    const form = ui.h("form", { class: "stack", action: "#" },
      ui.h("div", { class: "form-grid" },
        ui.field("Profilo (profondità)", profile),
        ui.field("Quantità posseduta", shares),
        ui.field(`Prezzo medio di carico (${target.currency})`, avg),
        ui.h("div", { class: "full" }, ui.field("Nota per gli agenti (orizzonte, obiettivo, vincoli)", note))),
      summary,
      ui.h("div", { class: "btn-row" }, run),
      status);

    if (!config.available) {
      run.disabled = true;
      ui.render(formBox, ui.notice("warn", config.reason || "Le ricerche non sono disponibili."));
      return;
    }
    if (target.running) run.disabled = true;
    update();

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const p = chosen();
      const cost = p.cost_usd !== null && p.cost_usd !== undefined ? fmt.usd(p.cost_usd) : "un importo non stimato";
      const ok = await ui.modal({
        title: `Avviare la ricerca su ${target.ticker}?`,
        body: [
          ui.h("p", null, `Costa circa ${cost}, addebitati dal fornitore ${String(config.provider).toUpperCase()} sulla tua chiave, e dura circa ${p.minutes || "?"} minuti.`),
          ui.h("p", null, "Una ricerca alla volta: se ce n'è già una in corso, questa va in coda. Non si può annullare."),
        ],
        confirmLabel: `Avvia e paga circa ${cost}`,
      });
      if (!ok) return;
      run.disabled = true;
      ui.render(status, ui.spinner("Avvio la ricerca…"));
      try {
        const rec = await api.post("/api/agents/analyses", {
          ticker: target.ticker,
          profile: profile.value,
          shares: shares.value === "" ? null : shares.numberValue,
          avg_price: avg.value === "" ? null : avg.numberValue,
          note: note.value || "",
        });
        navigate(`#/ricerca/${encodeURIComponent(rec.id)}`);
      } catch (err) {
        ui.render(status, ui.errorCard(err, { title: "La ricerca non è partita", compact: true }));
        run.disabled = false;
      }
    });
    ui.render(formBox, form);
  }

  async function loadRecent() {
    try {
      const { analyses } = await api.get("/api/agents/recent", { limit: 10 }, { signal: ctx.signal });
      if (stopped) return;
      ui.render(recentBox, ui.table({
        label: "Ricerche recenti", empty: "Nessuna ricerca in archivio: la prima comparirà qui.",
        columns: [
          { key: "started_at", label: "Avvio", render: (a) => fmt.dateTime(a.started_at || a.date) },
          { key: "ticker", label: "Titolo", render: (a) => ui.h("a", { href: `#/ricerca/${encodeURIComponent(a.id)}` }, a.ticker) },
          { key: "profile", label: "Flusso", render: (a) => profileLabel(config, a.profile) },
          { key: "status", label: "Stato", render: (a) => statusPill(ui, a.status) },
          { key: "rating", label: "Esito", render: (a) => RATING_IT[a.rating] || a.rating || "" },
        ],
        rows: analyses || [],
      }));
      if (!stopped && (analyses || []).some(isLive)) timer = setTimeout(loadRecent, 5000);
    } catch (err) {
      if (err.code === "aborted") return;
      ui.render(recentBox, ui.h("p", { class: "small muted" }, "Archivio non disponibile: " + err.message));
    }
  }

  ui.render(root, ui.h("div", { class: "page" },
    ui.pageHead({
      title: "Ricerca AI",
      subtitle: "Un gruppo di agenti raccoglie dati e notizie, discute pro e contro e scrive un rapporto. A pagamento: il costo è indicato prima di partire.",
      actions: ui.h("a", { href: "#/fonti" }, "Stato delle fonti dati →"),
    }),
    config.available ? null : ui.notice("warn", config.reason),
    ui.grid("3fr 2fr",
      ui.card({ title: "Nuova ricerca", body: ui.h("div", { class: "stack" }, search, targetBox, formBox) }),
      ui.card({ title: "Ricerche recenti", subtitle: "Il rapporto resta in archivio: riaprirlo non costa nulla.", body: recentBox }))));
  setTimeout(() => search.input.focus(), 0);
  loadRecent();
  const wanted = ctx.query.get("ticker");
  if (wanted) pick(wanted.toUpperCase());
  return () => { stopped = true; clearTimeout(timer); };
}
