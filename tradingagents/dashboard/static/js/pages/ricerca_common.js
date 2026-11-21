// Shared labels and small renderers of the "Ricerca AI" pages (research, archive, sources).

export const STATUS_IT = { queued: "In coda", running: "In esecuzione", done: "Completata", error: "Fallita" };
export const STATUS_TONE = { queued: "na", running: "accent", done: "ok", error: "bad" };
export const RATING_IT = { Buy: "Compra", Overweight: "Sovrappesa", Hold: "Mantieni", Underweight: "Sottopesa", Sell: "Vendi" };
export const RATING_CLASS = { Buy: "buy", Overweight: "buy", Hold: "hold", Underweight: "sell", Sell: "sell" };

/** True while the backend still has work to do on a research. */
export const isLive = (rec) => rec && (rec.status === "queued" || rec.status === "running");

export function statusPill(ui, status) {
  return ui.pill(STATUS_IT[status] || status || "n/d", STATUS_TONE[status] || "na");
}

/** The profile label ("Rapida") for a profile key, from the engine's own settings when known. */
export function profileLabel(config, key) {
  const p = ((config && config.profiles) || []).find((x) => x.key === key);
  return p ? p.label : key || "n/d";
}

export function usdOrNA(fmt, v) {
  return v === null || v === undefined ? fmt.NA : fmt.usd(v);
}

/** A key/value list with short labels. rows: [[label, node|text]]; empty values are skipped. */
export function facts(ui, rows) {
  return ui.h("dl", { class: "facts" }, rows.filter((r) => r && r[1] !== null && r[1] !== undefined && r[1] !== "")
    .map(([k, v]) => ui.h("div", { class: "fact" }, ui.h("dt", null, k), ui.h("dd", null, v))));
}
