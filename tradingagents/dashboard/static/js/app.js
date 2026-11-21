// Hash router, page lifecycle, shared state and error boundary of the workstation.
//
// Routes: #/<page>[/<arg>...][?query]. The old form #NVDA (and #NVDA/<analysis id>)
// redirects to #/titolo/NVDA. A page module exports `meta` and `mount(root, ctx)`,
// which may return a cleanup function (or a promise of one).

import * as api from "./api.js";
import * as fmt from "./fmt.js";
import * as glossary from "./glossary.js";
import * as ui from "./ui.js";

export const PAGES = [
  { key: "titolo", title: "Titolo", sub: "Scheda", ticker: true },
  { key: "grafici", title: "Grafici", sub: "Grafici", ticker: true },
  { key: "azienda", title: "Azienda", sub: "Azienda", ticker: true },
  { key: "screener", title: "Screener", sub: "Screener" },
  { key: "strategie", title: "Strategie", sub: "Le mie strategie" },
  { key: "backtest", title: "Backtest", sub: "Backtest" },
  { key: "etoro", title: "eToro", sub: "Conto eToro" },
  { key: "portafoglio", title: "Portafoglio", sub: "Simulazioni" },
  { key: "consulente", title: "Consulente", sub: "Consulente" },
  { key: "ricerca", title: "Ricerca AI", sub: "Ricerca" },
  { key: "archivio", title: "Archivio", sub: "Archivio" },
  { key: "fonti", title: "Fonti dati", sub: "Fonti dati" },
  { key: "agenti", title: "Agenti", sub: "Agenti" },
  { key: "dati", title: "Dati", sub: "Dati" },
];
/** The top menu: five entries, each with the pages it groups (shown as a second row of links). */
export const GROUPS = [
  { key: "mercato", title: "Mercato", pages: ["titolo", "grafici", "azienda", "screener"] },
  { key: "strategie", title: "Strategie", pages: ["backtest", "strategie"] },
  { key: "portafoglio", title: "Portafoglio", pages: ["etoro", "portafoglio", "consulente"] },
  { key: "ricerca", title: "Ricerca AI", pages: ["ricerca", "archivio", "fonti"] },
  { key: "dati", title: "Dati", pages: ["dati"] },
];
const PAGE_KEYS = new Set(PAGES.map((p) => p.key));
const DEFAULT_PAGE = "titolo";
const TICKER_RE = /^[A-Z0-9^][A-Z0-9.\-=^]{0,19}$/;

/** State shared across pages. */
export const state = { ticker: null, features: null, profile: null, meta: null, baseCurrency: "EUR" };

// ------------------------------------------------------------------ storage (per-viewer conveniences only)

function readStore(key) {
  try { return window.localStorage.getItem(key); } catch { return null; }
}
function writeStore(key, value) {
  try {
    if (value === null) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, value);
  } catch { /* storage blocked: nothing to remember */ }
}

// ------------------------------------------------------------------ charts (owned by charts.js, guarded here)

class MissingTimeChart {
  constructor(container) {
    this.container = container;
    if (container) ui.render(container, ui.chartPlaceholder());
  }
  setData() { return this; }
  setRange() { return this; }
  setPreset() { return this; }
  setScale() { return this; }
  setMode() { return this; }
  on() { return this; }
  toPNG() { return null; }
  destroy() { if (this.container) ui.clear(this.container); }
}

function placeholderChart(container) {
  if (container) ui.render(container, ui.chartPlaceholder());
  return { destroy() { if (container) ui.clear(container); }, update() {} };
}

const MISSING_CHARTS = {
  available: false,
  TimeChart: MissingTimeChart,
  line: placeholderChart,
  bars: placeholderChart,
  scatter: placeholderChart,
  heatmap: placeholderChart,
  fan: placeholderChart,
  histogram: placeholderChart,
  barList: placeholderChart,
  sparkline: () => null,
};

let chartsPromise = null;
/** The charts module, or a stand-in whose charts render a neutral placeholder. */
export function loadCharts() {
  if (!chartsPromise) {
    chartsPromise = import("./charts.js")
      .then((mod) => ({ ...MISSING_CHARTS, ...mod, available: true }))
      .catch((err) => {
        console.warn("charts.js non disponibile:", err && err.message);
        return MISSING_CHARTS;
      });
  }
  return chartsPromise;
}

// ------------------------------------------------------------------ hash parsing

/** Parse a hash into {page, params, query, legacy}. */
export function parseHash(hash) {
  let raw = String(hash || "").replace(/^#/, "");
  let queryText = "";
  const q = raw.indexOf("?");
  if (q >= 0) {
    queryText = raw.slice(q + 1);
    raw = raw.slice(0, q);
  }
  const query = new URLSearchParams(queryText);
  if (!raw || raw === "/") return { page: DEFAULT_PAGE, params: [], query, legacy: false };
  if (!raw.startsWith("/")) {
    // Legacy form: #NVDA or #NVDA/<analysis id>
    const [tick, analysis] = safeDecode(raw).split("/");
    const t = (tick || "").trim().toUpperCase();
    if (analysis) query.set("analisi", analysis);
    return { page: "titolo", params: t ? [t] : [], query, legacy: true };
  }
  const parts = raw.split("/").filter(Boolean).map(safeDecode);
  return { page: (parts[0] || DEFAULT_PAGE).toLowerCase(), params: parts.slice(1), query, legacy: false };
}

function safeDecode(s) {
  try { return decodeURIComponent(s); } catch { return s; }
}

/** Build a hash from a page, its arguments and a query object or URLSearchParams. */
export function buildHash(page, params = [], query) {
  let out = "#/" + page + params.filter((p) => p !== undefined && p !== null && p !== "").map((p) => "/" + encodeURIComponent(p)).join("");
  const qs = query instanceof URLSearchParams ? query : new URLSearchParams(Object.entries(query || {}).filter(([, v]) => v !== undefined && v !== null && v !== ""));
  const text = qs.toString();
  if (text) out += "?" + text;
  return out;
}

// ------------------------------------------------------------------ shell

function applyTheme(theme) {
  const root = document.documentElement;
  if (theme === "light" || theme === "dark") root.setAttribute("data-theme", theme);
  else root.removeAttribute("data-theme");
  updateThemeButton();
  window.dispatchEvent(new CustomEvent("ta:themechange", { detail: { theme: effectiveTheme() } }));
}

function effectiveTheme() {
  const set = document.documentElement.getAttribute("data-theme");
  if (set === "light" || set === "dark") return set;
  return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function updateThemeButton() {
  const btn = document.getElementById("theme-toggle");
  if (!btn) return;
  const dark = effectiveTheme() === "dark";
  btn.textContent = dark ? "☀" : "☾";
  btn.setAttribute("aria-label", dark ? "Passa al tema chiaro" : "Passa al tema scuro");
  btn.title = dark ? "Tema chiaro" : "Tema scuro";
}

function setupTheme() {
  const btn = document.getElementById("theme-toggle");
  if (btn) {
    btn.addEventListener("click", () => {
      const next = effectiveTheme() === "dark" ? "light" : "dark";
      writeStore("ta-theme", next);
      applyTheme(next);
    });
  }
  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => { if (!document.documentElement.hasAttribute("data-theme")) applyTheme(null); };
    if (mq.addEventListener) mq.addEventListener("change", onChange);
  }
  updateThemeButton();
}

function setupSkipLink() {
  // "#view" would be read as a legacy ticker hash: move the focus without touching the hash.
  for (const a of document.querySelectorAll(".skip-link")) {
    a.addEventListener("click", (e) => {
      e.preventDefault();
      const main = view();
      if (main) main.focus();
    });
  }
}

function setupSearch() {
  const host = document.getElementById("header-search");
  if (!host) return;
  const box = ui.tickerInput({
    id: "search-input",
    label: "Cerca un ticker",
    placeholder: "Ticker o nome: NVDA, SPY, ENI.MI, BTC-USD",
    onSubmit: (ticker) => {
      box.setValue("");
      box.input.blur();
      navigate(buildHash("titolo", [ticker]));
    },
  });
  ui.render(host, box);
}

function pageHref(key) {
  const page = PAGES.find((p) => p.key === key);
  return buildHash(key, page && page.ticker && state.ticker ? [state.ticker] : []);
}

function updateNav(pageKey) {
  const list = document.getElementById("nav-list");
  const sub = document.getElementById("subnav-list");
  const group = GROUPS.find((g) => g.pages.includes(pageKey));
  if (list) {
    ui.render(list, GROUPS.map((g) => ui.h("li", null, ui.h("a", {
      href: pageHref(g.pages[0]), "data-group": g.key, ...(g === group ? { "aria-current": "page" } : {}),
    }, g.title))));
  }
  if (sub) {
    const links = group && group.pages.length > 1 ? group.pages : [];
    ui.render(sub, links.map((key) => ui.h("li", null, ui.h("a", {
      href: pageHref(key), "data-page": key, ...(key === pageKey ? { "aria-current": "page" } : {}),
    }, PAGES.find((p) => p.key === key).sub))));
    sub.parentElement.classList.toggle("hidden", links.length === 0);
  }
}

function updateBadge() {
  const badge = document.getElementById("env-badge");
  if (!badge) return;
  const etoro = state.features && state.features.etoro;
  if (!etoro || !etoro.configured) {
    badge.classList.add("hidden");
    return;
  }
  const env = String(etoro.environment || "demo").toLowerCase();
  const real = ["real", "reale", "live"].includes(env);
  badge.textContent = real ? "eToro REALE" : "eToro DEMO";
  badge.className = "env-badge " + (real ? "real" : "demo");
  badge.title = real
    ? "Collegato al conto eToro reale: gli ordini muovono denaro vero."
    : "Collegato al conto eToro demo: gli ordini sono simulati.";
}

async function loadMeta() {
  try {
    const meta = await api.get("/api/meta");
    state.meta = meta;
    state.features = meta.features || null;
    state.baseCurrency = meta.base_currency || "EUR";
  } catch (err) {
    state.meta = null;
    state.features = null;
    ui.toast("Non riesco a leggere le funzioni disponibili dal server: " + err.message, { tone: "bad", timeout: 8000 });
  }
  updateBadge();
}

// ------------------------------------------------------------------ router

const view = () => document.getElementById("view");
const moduleCache = new Map();
let current = { cleanup: null, controller: null, seq: 0, key: null, params: [] };
let pendingFocus = false;

/** Go to a hash ("#/grafici/NVDA" or "/grafici/NVDA"). */
export function navigate(hash) {
  const target = hash.startsWith("#") ? hash : "#" + (hash.startsWith("/") ? hash : "/" + hash);
  pendingFocus = true;
  if (location.hash === target) route();
  else location.hash = target;
}

/** Merge obj into the current query (null or "" removes a key) without reloading the page. */
export function setQuery(obj) {
  const parsed = parseHash(location.hash);
  for (const [k, v] of Object.entries(obj || {})) {
    if (v === null || v === undefined || v === "") parsed.query.delete(k);
    else parsed.query.set(k, String(v));
  }
  const next = buildHash(parsed.page, parsed.params, parsed.query);
  if (next !== location.hash) history.replaceState(history.state, "", next);
  return parsed.query;
}

async function runCleanup() {
  const { cleanup, controller } = current;
  current.cleanup = null;
  current.controller = null;
  if (controller) controller.abort();
  if (typeof cleanup === "function") {
    try { await cleanup(); } catch (err) { console.warn("cleanup", err); }
  }
}

function notFound(root, key) {
  ui.render(root, ui.h("div", { class: "page" },
    ui.card({
      body: ui.empty("Pagina non trovata",
        `La pagina "${key}" non esiste. Scegli una delle pagine della barra in alto oppure cerca un ticker.`,
        { label: "Vai alla scheda di un titolo", href: "#/titolo" }, { icon: "?" }),
    })));
  document.title = "Pagina non trovata · TradingAgents";
}

/**
 * Development seam for the checks under static/dev/: replace the module of a known
 * page (for example one whose mount throws). Not used by the application.
 */
export function _setPageModule(key, mod) {
  if (!PAGE_KEYS.has(key)) throw new Error("pagina sconosciuta: " + key);
  if (mod) moduleCache.set(key, Promise.resolve(mod));
  else moduleCache.delete(key);
}

async function loadPage(key) {
  if (!moduleCache.has(key)) {
    const p = import(`./pages/${key}.js`).catch((err) => {
      moduleCache.delete(key);
      throw err;
    });
    moduleCache.set(key, p);
  }
  return moduleCache.get(key);
}

/** Render the page named by the current hash. */
export async function route() {
  const parsed = parseHash(location.hash);
  if (parsed.legacy) {
    history.replaceState(history.state, "", buildHash("titolo", parsed.params, parsed.query));
  }
  const seq = ++current.seq;
  ui.dismissTip();
  await runCleanup();
  if (seq !== current.seq) return;
  const root = view();
  const pageInfo = PAGES.find((p) => p.key === parsed.page);
  const tickerArg = pageInfo && pageInfo.ticker && parsed.params[0] ? parsed.params[0].trim().toUpperCase() : null;
  const validTicker = Boolean(tickerArg && TICKER_RE.test(tickerArg));
  if (validTicker) {
    state.ticker = tickerArg;
    writeStore("ta-last-ticker", tickerArg);
  }
  updateNav(parsed.page);
  if (!PAGE_KEYS.has(parsed.page)) {
    notFound(root, parsed.page);
    return;
  }
  document.title = (validTicker ? tickerArg + " · " : "") + pageInfo.title + " · TradingAgents";
  ui.render(root, ui.skeleton({ lines: 3, block: true }));
  const controller = new AbortController();
  current.controller = controller;
  current.key = parsed.page;
  current.params = parsed.params;

  const retry = () => route();
  try {
    const [mod, charts] = await Promise.all([loadPage(parsed.page), loadCharts()]);
    if (seq !== current.seq) return;
    if (!mod || typeof mod.mount !== "function") throw new Error(`Il modulo della pagina ${parsed.page} non esporta mount().`);
    ui.clear(root);
    const ctx = {
      api, fmt, ui, charts, glossary, state,
      params: parsed.params,
      query: parsed.query,
      navigate,
      setQuery: (obj) => {
        // a page that is no longer shown must not rewrite the hash of the next one
        if (seq !== current.seq) return ctx.query;
        const q = setQuery(obj);
        for (const k of [...ctx.query.keys()]) ctx.query.delete(k);
        for (const [k, v] of q) ctx.query.set(k, v);
        return ctx.query;
      },
      signal: controller.signal,
      retry,
      page: pageInfo,
    };
    const cleanup = await mod.mount(root, ctx);
    if (seq !== current.seq) {
      if (typeof cleanup === "function") { try { cleanup(); } catch { /* ignore */ } }
      return;
    }
    current.cleanup = cleanup;
  } catch (err) {
    if (seq !== current.seq) return;
    if (err && err.code === "aborted") return;
    console.warn("page", parsed.page, err);
    ui.render(root, ui.h("div", { class: "page" },
      ui.errorCard(err, { onRetry: retry, ticker: tickerArg })));
  } finally {
    if (pendingFocus && seq === current.seq) {
      pendingFocus = false;
      root.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
  }
}

// ------------------------------------------------------------------ boot

function onUnexpected(message) {
  ui.toast("Errore imprevisto: " + message, { tone: "bad", timeout: 8000 });
}

async function boot() {
  setupTheme();
  setupSkipLink();
  setupSearch();
  window.addEventListener("hashchange", () => { pendingFocus = true; route(); });
  window.addEventListener("unhandledrejection", (e) => {
    const r = e.reason;
    if (r && (r.code === "aborted" || r.name === "AbortError")) { e.preventDefault(); return; }
    onUnexpected(r && r.message ? r.message : String(r));
  });
  window.addEventListener("error", (e) => {
    // ResizeObserver loop notices are benign browser warnings, not page failures.
    if (e.message && !/ResizeObserver loop/i.test(e.message)) onUnexpected(e.message);
  });
  if (!location.hash || location.hash === "#" || location.hash === "#/") {
    const last = readStore("ta-last-ticker");
    if (last && TICKER_RE.test(last)) state.ticker = last;
  }
  await loadMeta();
  await route();
}

if (typeof document !== "undefined" && document.getElementById("view")) {
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
}

export { api, fmt, ui, glossary };
