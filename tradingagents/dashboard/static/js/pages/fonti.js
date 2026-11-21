// Page "fonti": which data providers the research engine really reaches, tested with real requests.
export const meta = { key: "fonti", title: "Fonti dati" };

const STATUS = {
  ok: ["Operativo", "ok"], failing: ["Test fallito", "bad"], untested: ["Non testato", "warn"],
  missing_key: ["Chiave mancante", "bad"], unused: ["Non in uso", "na"], absent: ["Non implementato", "na"],
};
const QUALITY_LABELS = [
  ["articles", "Articoli"], ["with_url", "con link originale"], ["with_publisher", "con editore"], ["with_date", "con data di pubblicazione"],
  ["duplicate_titles", "titoli duplicati"], ["duplicate_urls", "link duplicati"], ["within_7_days", "usciti negli ultimi 7 giorni"],
  ["mentions_target", "con il titolo o la società nel titolo dell'articolo (stima di pertinenza)"],
];
const safeUrl = (u) => (/^https?:\/\//i.test(String(u || "")) ? u : null);

export async function mount(root, ctx) {
  const { ui, api, fmt } = ctx;
  let providers = [];
  let busy = false;
  const tableBox = ui.h("div", null, ui.spinner("Leggo la configurazione…"));
  const detailBox = ui.h("div", { class: "stack" });
  const status = ui.h("div");
  const ticker = ui.h("input", { type: "text", value: "AAPL", size: "8", spellcheck: "false", "aria-label": "Titolo usato per i test" });
  const runAll = ui.button("Esegui i test reali", { primary: true });

  const when = (iso) => (iso ? fmt.dateTime(iso) : "mai");

  function configText(p) {
    if (!p.implemented) return "—";
    if (!p.needs_key) return "Nessuna chiave richiesta";
    return p.configured ? `Chiave ${p.key_env} presente` : `Chiave ${p.key_env} mancante`;
  }
  function authText(p) {
    if (!p.needs_key) return "non applicabile";
    if (!p.configured) return "no (manca la chiave)";
    if (p.authenticated === true) return "sì (verificata con una richiesta)";
    if (p.authenticated === false) return "no (rifiutata)";
    return "non verificata";
  }

  function draw() {
    ui.render(tableBox, ui.table({
      label: "Fornitori di dati", empty: "Nessun fornitore.",
      columns: [
        { key: "name", label: "Fornitore", render: (p) => ui.h("div", null, ui.h("b", null, p.name), ui.h("div", { class: "small muted" }, p.data),
          p.implemented ? ui.h("div", { class: "small muted" }, p.use_note) : null) },
        { key: "cat", label: "Categoria", render: (p) => p.category_labels.join(", ") },
        { key: "use", label: "Nel motore", render: (p) => ui.h("span", { title: p.use_note },
          p.implemented ? (p.in_use ? "in uso" : "non in uso") : "non implementato") },
        { key: "conf", label: "Configurazione", render: (p) => configText(p) },
        { key: "auth", label: "Autenticazione", render: (p) => authText(p) },
        { key: "test", label: "Ultimo test reale", render: (p) => (p.last_test
          ? ui.h("div", null, ui.pill(p.last_test.ok ? "superato" : p.last_test.skipped ? "saltato" : "fallito", p.last_test.ok ? "ok" : p.last_test.skipped ? "na" : "bad"),
            ui.h("div", { class: "small muted" }, when(p.last_test.at)))
          : "mai eseguito") },
        { key: "succ", label: "Ultima richiesta riuscita", render: (p) => ui.h("div", null, when(p.last_success_at),
          p.last_data_as_of ? ui.h("div", { class: "small muted" }, "dati fino al " + fmt.date(p.last_data_as_of)) : null) },
        { key: "err", label: "Ultimo errore", render: (p) => (p.last_error ? ui.h("div", null, p.last_error, ui.h("div", { class: "small muted" }, when(p.last_error_at))) : "—") },
        { key: "stato", label: "Stato", render: (p) => ui.pill(...(STATUS[p.status] || ["n/d", "na"])) },
        { key: "act", label: "", sortable: false, render: (p) => (p.testable ? ui.button("Testa", { small: true, onClick: () => run([p.key]) }) : "") },
      ],
      rows: providers,
    }));
    drawDetails();
  }

  function newsBlock(check) {
    const q = check.quality;
    const items = check.news || [];
    return ui.h("div", { class: "stack" },
      ui.h("p", { class: "small" }, QUALITY_LABELS.filter(([k]) => q[k] !== undefined).map(([k, label]) => `${q[k]} ${label}`).join(" · "),
        q.newest_age_days !== null && q.newest_age_days !== undefined ? ` · articolo più recente di ${q.newest_age_days} giorni fa` : ""),
      items.length ? ui.table({
        label: check.name, empty: "Nessun articolo.",
        columns: [
          { key: "title", label: "Titolo", render: (a) => { const u = safeUrl(a.url); return u ? ui.h("a", { href: u, target: "_blank", rel: "noopener noreferrer" }, a.title) : a.title; } },
          { key: "publisher", label: "Editore" },
          { key: "published_at", label: "Pubblicato", render: (a) => (a.published_at ? fmt.dateTime(a.published_at) : "non disponibile") },
        ],
        rows: items.slice(0, 10),
      }) : null);
  }

  function drawDetails() {
    const tested = providers.filter((p) => p.last_test && (p.last_test.checks || []).length);
    if (!tested.length) { ui.clear(detailBox); return; }
    ui.render(detailBox, ui.h("h3", null, "Dettaglio dell'ultimo test"),
      tested.map((p) => ui.h("details", { class: "fold", open: !p.last_test.ok || undefined },
        ui.h("summary", null, `${p.name} · ${p.last_test.summary || ""}`),
        ui.h("div", { class: "fold-body stack" },
          ui.h("p", { class: "small muted" }, `Eseguito il ${when(p.last_test.at)} su ${p.last_test.ticker || "n/d"} in ${p.last_test.duration_s ?? "?"} s.`),
          ui.checks(p.last_test.checks.map((c) => ({ status: c.ok ? "ok" : "bad", label: c.name, text: c.detail }))),
          p.last_test.checks.filter((c) => c.quality).map((c) => newsBlock(c))))));
  }

  async function load() {
    try {
      const data = await api.get("/api/research/providers", undefined, { signal: ctx.signal });
      providers = data.providers;
      draw();
    } catch (err) {
      if (err.code === "aborted") return;
      ui.render(tableBox, ui.errorCard(err, { onRetry: load, compact: true }));
    }
  }

  async function run(keys) {
    if (busy) return;
    busy = true;
    runAll.disabled = true;
    const bar = ui.progress({ label: "Test dei fornitori" });
    bar.indeterminate("Invio le richieste…");
    ui.render(status, bar);
    try {
      const result = await api.job("/api/research/providers/test", { providers: keys, ticker: ticker.value.trim() || "AAPL" }, {
        signal: ctx.signal, onProgress: (j) => bar.set(j.done, j.total, j.message),
      });
      providers = result.providers;
      const bad = result.results.filter((r) => !r.ok && !r.skipped).length;
      ui.render(status, ui.notice(bad ? "warn" : "ok", `Test eseguiti su ${result.results.length} fornitori: ${bad ? bad + " con problemi (dettagli sotto)" : "tutti superati"}.`));
      draw();
    } catch (err) {
      if (err.code === "aborted") return;
      ui.render(status, ui.errorCard(err, { title: "Test non completato", compact: true }));
    } finally {
      busy = false;
      runAll.disabled = false;
    }
  }

  runAll.addEventListener("click", () => run(null));
  ui.render(root, ui.h("div", { class: "page" },
    ui.pageHead({
      title: "Fonti dati e diagnostica",
      subtitle: "Quali fornitori il motore di ricerca raggiunge davvero. Avere il codice di un'integrazione non significa che funzioni: qui ogni fornitore è provato con una richiesta reale.",
      actions: ui.h("div", { class: "row" }, ui.h("label", { class: "small" }, "Titolo di prova ", ticker), runAll),
    }),
    ui.notice("info", [
      ui.h("p", null, ui.h("b", null, "Come leggere lo stato. "), "Implementato = esiste nel codice. In uso = la configurazione lo chiama. Configurato = la chiave richiesta è presente. ",
        "Autenticato = una richiesta reale l'ha accettata. Operativo = l'ultimo test reale è riuscito."),
      ui.h("p", null, "I test non avviano ricerche. Per il modello linguistico la prova usa 1 solo token (una frazione di centesimo) perché l'elenco dei modelli non rivela un credito esaurito. Nessuna chiave viene mai mostrata. Nessun dato di ripiego o di finto: se un fornitore non risponde, resta in errore."),
    ]),
    status,
    ui.card({ title: "Fornitori", body: tableBox }),
    detailBox));
  await load();
  return () => {};
}
