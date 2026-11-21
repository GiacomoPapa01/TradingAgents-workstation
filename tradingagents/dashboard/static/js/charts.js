// Canvas charts for the workstation: crisp on high-density screens, themed from the
// CSS tokens of app.css (with built-in fallbacks for light and dark), redrawn on
// resize and on theme change. Every chart has an accessible name, a hover read-out
// and a "Tabella" toggle that shows the same data as an HTML table.
//
//   new TimeChart(container, { height, panes })      stacked panes on one trading-day axis
//   line / bars / scatter / heatmap / fan / histogram / barList / sparkline
//
// Text drawn by this module always uses the text tokens, never a series colour;
// gains and losses always carry a sign or an arrow next to their colour.

/* ------------------------------------------------------------------ */
/* Formatting (Italian: decimal comma, thousands dot)                  */
/* ------------------------------------------------------------------ */

const NA = "n/d";
const MONTHS = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"];
const DAYS = ["dom", "lun", "mar", "mer", "gio", "ven", "sab"];
const ISO_RE = /^\d{4}-\d{2}-\d{2}/;

function isFiniteNum(x) {
  return typeof x === "number" && Number.isFinite(x);
}

/** A number with a fixed number of decimals, Italian style: 1234.5 -> "1.234,50". */
export function formatNumber(x, digits = 2) {
  if (!isFiniteNum(x)) return NA;
  const d = Math.max(0, Math.min(10, digits | 0));
  const s = Math.abs(x).toFixed(d);
  const dot = s.indexOf(".");
  const intPart = (dot < 0 ? s : s.slice(0, dot)).replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  const out = dot < 0 ? intPart : intPart + "," + s.slice(dot + 1);
  return x < 0 && /[1-9]/.test(s) ? "-" + out : out;
}

/** A fraction as a percentage: 0.0512 -> "5,1%"; signed adds "+" to gains. */
export function formatPercent(x, digits = 1, signed = false) {
  if (!isFiniteNum(x)) return NA;
  const body = formatNumber(x * 100, digits);
  return (signed && x > 0 && /[1-9]/.test(body) ? "+" : "") + body + "%";
}

/** A large number in short Italian form, same units as fmt.big: 12500000 -> "12,5 mln". */
export function formatCompact(x, digits) {
  if (!isFiniteNum(x)) return NA;
  const a = Math.abs(x);
  const units = [[1e12, " mila mld"], [1e9, " mld"], [1e6, " mln"], [1e3, " mila"]];
  for (const [size, suffix] of units) {
    if (a >= size) {
      const v = x / size;
      const d = digits ?? (Math.abs(v) < 10 ? 2 : Math.abs(v) < 100 ? 1 : 0);
      return formatNumber(v, d).replace(/,0+$/, "").replace(/(,\d*?)0+$/, "$1") + suffix;
    }
  }
  return formatNumber(x, digits ?? (a < 10 ? 2 : a < 100 ? 1 : 0));
}

/** `text` (the formatted `v`) with a "+" in front of a gain, unless the formatter already signed it. */
function withSign(text, v) {
  return v > 0 && !/^[+\-−]/.test(text) && text !== NA ? "+" + text : text;
}

/** Decimals that keep a price readable: 71.644,42 / 164,79 / 0,4321. */
function autoDigits(v) {
  const a = Math.abs(v);
  if (!(a > 0)) return 2;
  if (a < 1) return 4;
  return 2;
}

function decimalsFor(step) {
  const s0 = Math.abs(step);
  if (!(s0 > 0) || !Number.isFinite(s0)) return 0;
  for (let d = 0; d <= 8; d++) {
    const s = s0 * 10 ** d;
    if (Math.abs(s - Math.round(s)) < 1e-6 * Math.max(1, s)) return d;
  }
  return 8;
}

const FORMATS = {
  num: (v) => formatNumber(v, autoDigits(v)),
  int: (v) => formatNumber(v, 0),
  pct: (v) => formatPercent(v, 1),
  pct0: (v) => formatPercent(v, 0),
  pct2: (v) => formatPercent(v, 2),
  signedPct: (v) => formatPercent(v, 1, true),
  compact: (v) => formatCompact(v),
  money: (v) => formatNumber(v, 2),
  ratio: (v) => formatNumber(v, 2),
};

function toFormatter(f, fallback) {
  if (typeof f === "function") {
    return (v) => {
      if (!isFiniteNum(v)) return NA;
      try {
        return String(f(v));
      } catch {
        return NA;
      }
    };
  }
  if (typeof f === "string" && FORMATS[f]) return FORMATS[f];
  return fallback;
}

/** Tick labels for a value axis: decimals follow the step; big axes go compact. */
function tickFormatter(step, maxAbs) {
  if (maxAbs >= 1e6) return (v) => formatCompact(v);
  const d = decimalsFor(step);
  return (v) => formatNumber(v, d);
}

function isoParts(s) {
  return [+s.slice(0, 4), +s.slice(5, 7), +s.slice(8, 10)];
}

/** "12 mar 2024" from an ISO date; other strings are returned as they are. */
function dateShort(s) {
  if (!ISO_RE.test(s)) return String(s);
  const [y, m, d] = isoParts(s);
  return `${d} ${MONTHS[m - 1]} ${y}`;
}

/** "mar 12 mar 2024" (with the weekday) for the crosshair label. */
function dateLong(s) {
  if (!ISO_RE.test(s)) return String(s);
  const [y, m, d] = isoParts(s);
  const wd = new Date(Date.UTC(y, m - 1, d)).getUTCDay();
  return `${DAYS[wd]} ${d} ${MONTHS[m - 1]} ${y}`;
}

/* ------------------------------------------------------------------ */
/* Ticks                                                               */
/* ------------------------------------------------------------------ */

function niceStep(raw) {
  if (!(raw > 0) || !Number.isFinite(raw)) return 1;
  const p = 10 ** Math.floor(Math.log10(raw));
  const f = raw / p;
  const n = f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10;
  return n * p;
}

/** Round ticks inside [lo, hi]: about `count` of them, on a 1-2-2,5-5 step. */
export function niceTicks(lo, hi, count = 5) {
  if (!Number.isFinite(lo) || !Number.isFinite(hi)) return { ticks: [], step: 1 };
  if (hi < lo) [lo, hi] = [hi, lo];
  if (hi === lo) {
    const d = Math.abs(lo) * 0.1 || 1;
    lo -= d;
    hi += d;
  }
  const step = niceStep((hi - lo) / Math.max(1, count));
  const first = Math.ceil(lo / step - 1e-9);
  const last = Math.floor(hi / step + 1e-9);
  const ticks = [];
  for (let k = first; k <= last && ticks.length < 400; k++) ticks.push(+(k * step).toPrecision(12));
  return { ticks, step };
}

/** Ticks for a logarithmic axis on (a, b], both > 0. */
function logTicks(a, b, count) {
  if (!(a > 0) || !(b > a)) return niceTicks(a, b, count).ticks;
  if (b / a < 3) return niceTicks(a, b, count).ticks;
  const e0 = Math.floor(Math.log10(a));
  const e1 = Math.ceil(Math.log10(b));
  const sets = [[1, 2, 3, 5, 7], [1, 2, 5], [1, 3], [1]];
  for (const set of sets) {
    const t = [];
    for (let e = e0; e <= e1; e++) {
      for (const k of set) {
        const v = +(k * 10 ** e).toPrecision(12);
        if (v >= a && v <= b) t.push(v);
      }
    }
    if (t.length <= count && t.length >= 2) return t;
    if (t.length < 2) return niceTicks(a, b, count).ticks;
  }
  let every = 1;
  while ((e1 - e0) / every > count) every++;
  const t = [];
  for (let e = e0; e <= e1; e++) {
    const v = 10 ** e;
    if (e % every === 0 && v >= a && v <= b) t.push(+v.toPrecision(12));
  }
  return t;
}

/* ------------------------------------------------------------------ */
/* Theme                                                               */
/* ------------------------------------------------------------------ */

const FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';
const MONO = 'ui-monospace, "Cascadia Mono", Consolas, "Courier New", monospace';

const FALLBACK = {
  light: {
    bg: "#f4f5f7", surface: "#ffffff", "surface-2": "#f0f2f5", border: "#e1e4e9",
    text: "#1b1f27", "text-2": "#4a5160", muted: "#646c7b", accent: "#2a66cf", "accent-soft": "#e6eefc",
    s1: "#2a78d6", s2: "#eb6834", s3: "#1baf7a", s4: "#eda100",
    s5: "#e87ba4", s6: "#008300", s7: "#6250d6", s8: "#e34948",
    up: "#1a7f37", down: "#c4302b",
    ok: "#1a7f37", warn: "#8f5f00", bad: "#c4302b", na: "#646c7b",
    "ok-bg": "#e3f3e8", "warn-bg": "#fbefd2", "bad-bg": "#fde4e2", "na-bg": "#eceef2",
    grid: "#e8eaee", axis: "#c3c7cf", crosshair: "#4a5160",
    "seq-1": "#cde2fb", "seq-2": "#86b6ef", "seq-3": "#3987e5", "seq-4": "#1c5cab", "seq-5": "#0d366b",
    "div-neg": "#d03b3b", "div-mid": "#f0efec", "div-pos": "#2a78d6",
    radius: "10px", font: FONT, mono: MONO,
  },
  dark: {
    bg: "#111318", surface: "#1a1d24", "surface-2": "#22262f", border: "#2c313b",
    text: "#e8eaef", "text-2": "#b4bac6", muted: "#8f97a7", accent: "#6c9cf0", "accent-soft": "#1f2a40",
    s1: "#3987e5", s2: "#d95926", s3: "#199e70", s4: "#c98500",
    s5: "#d55181", s6: "#008300", s7: "#9085e9", s8: "#e66767",
    up: "#4cc47f", down: "#ef6b6b",
    ok: "#4cc47f", warn: "#e0a93c", bad: "#ef6b6b", na: "#9aa2b1",
    "ok-bg": "#16301f", "warn-bg": "#3a2d12", "bad-bg": "#3d1a1a", "na-bg": "#262a33",
    grid: "#262a32", axis: "#3a404b", crosshair: "#b4bac6",
    "seq-1": "#1a3150", "seq-2": "#1c5cab", "seq-3": "#3987e5", "seq-4": "#86b6ef", "seq-5": "#cde2fb",
    "div-neg": "#e66767", "div-mid": "#383835", "div-pos": "#3987e5",
    radius: "10px", font: FONT, mono: MONO,
  },
};
const TOKENS = Object.keys(FALLBACK.light);

function prefersDark() {
  const attr = document.documentElement.getAttribute("data-theme");
  if (attr === "dark") return true;
  if (attr === "light") return false;
  return !!(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
}

/** The chart tokens as seen from `el`, with the built-in fallback for each missing one. */
export function readTheme(el = document.documentElement) {
  const cs = getComputedStyle(el);
  const dark = prefersDark();
  const fb = dark ? FALLBACK.dark : FALLBACK.light;
  const t = { dark };
  for (const k of TOKENS) {
    const v = cs.getPropertyValue("--" + k).trim();
    t[k] = v || fb[k];
  }
  return t;
}

/* ------------------------------------------------------------------ */
/* Colour helpers                                                      */
/* ------------------------------------------------------------------ */

let probe = null;
const rgbaCache = new Map();

/** [r, g, b, a] (0-255, alpha 0-1) of any CSS colour the canvas understands. */
function rgbaOf(color) {
  const key = String(color);
  let v = rgbaCache.get(key);
  if (v) return v;
  if (!probe) {
    const c = document.createElement("canvas");
    c.width = 1;
    c.height = 1;
    probe = c.getContext("2d", { willReadFrequently: true });
  }
  probe.clearRect(0, 0, 1, 1);
  probe.fillStyle = "#000";
  probe.fillStyle = key;
  probe.fillRect(0, 0, 1, 1);
  const d = probe.getImageData(0, 0, 1, 1).data;
  const a = d[3] / 255;
  v = a > 0 ? [Math.round(d[0] / a), Math.round(d[1] / a), Math.round(d[2] / a), a] : [0, 0, 0, 0];
  if (rgbaCache.size > 500) rgbaCache.clear();
  rgbaCache.set(key, v);
  return v;
}

function withAlpha(color, alpha) {
  const [r, g, b, a] = rgbaOf(color);
  return `rgba(${r},${g},${b},${+(a * alpha).toFixed(3)})`;
}

function lin(c) {
  c /= 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}
function unlin(c) {
  const v = c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055;
  return Math.round(Math.min(1, Math.max(0, v)) * 255);
}
function toOklab(color) {
  const [r0, g0, b0] = rgbaOf(color);
  const r = lin(r0), g = lin(g0), b = lin(b0);
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  return [
    0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  ];
}
function fromOklab([L, A, B]) {
  const l = (L + 0.3963377774 * A + 0.2158037573 * B) ** 3;
  const m = (L - 0.1055613458 * A - 0.0638541728 * B) ** 3;
  const s = (L - 0.0894841775 * A - 1.291485548 * B) ** 3;
  const r = unlin(4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s);
  const g = unlin(-1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s);
  const b = unlin(-0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s);
  return `rgb(${r},${g},${b})`;
}
/** Perceptual mix of two colours (t = 0 gives a, 1 gives b). */
function mix(a, b, t) {
  const p = toOklab(a), q = toOklab(b);
  return fromOklab([p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t, p[2] + (q[2] - p[2]) * t]);
}
function luminance(color) {
  const [r, g, b] = rgbaOf(color);
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}
/** White or near-black, whichever reads on `fill` (labels inside coloured cells). */
function inkOn(fill) {
  return luminance(fill) > 0.36 ? "#111318" : "#ffffff";
}

/* ------------------------------------------------------------------ */
/* DOM helpers and shared styles                                       */
/* ------------------------------------------------------------------ */

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

const CSS = `
.tac{margin:0;position:relative;min-width:0;font-family:var(--tac-font);color:var(--tac-text)}
.tac [hidden]{display:none!important}
.tac-bar{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;margin:0 0 6px}
.tac-bar:empty{display:none}
.tac-presets{display:flex;flex-wrap:wrap;gap:2px}
.tac-spacer{flex:1 1 auto}
.tac-btn{font:inherit;font-size:12px;line-height:1;padding:6px 8px;min-height:28px;border-radius:6px;border:1px solid transparent;background:transparent;color:var(--tac-text-2);cursor:pointer}
.tac-btn:hover{background:var(--tac-surface-2);color:var(--tac-text)}
.tac-btn[aria-pressed="true"]{background:var(--tac-accent-soft);color:var(--tac-text);border-color:var(--tac-border);font-weight:600}
.tac-btn:focus-visible{outline:2px solid var(--tac-accent);outline-offset:1px}
.tac-btn.tac-tbl{border-color:var(--tac-border);margin-left:auto}
.tac-legend{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:12px;line-height:16px;color:var(--tac-text-2);margin:0;min-width:0}
.tac-legend[hidden]{display:none}
.tac-li{display:inline-flex;align-items:center;gap:6px;white-space:nowrap}
.tac-key{display:inline-block;flex:none;width:14px;height:2px;border-radius:1px}
.tac-key.rect{width:10px;height:10px;border-radius:2px}
.tac-key.dot{width:8px;height:8px;border-radius:50%}
.tac-key.dash{background:none!important;border-top:2px dashed currentColor;height:0}
.tac-stage{position:relative;outline:none;touch-action:pan-y;-webkit-user-select:none;user-select:none;cursor:crosshair;border-radius:4px}
.tac-stage:focus-visible{box-shadow:0 0 0 2px var(--tac-accent)}
.tac-stage.grab{cursor:grabbing}
.tac-stage canvas{position:absolute;left:0;top:0;display:block}
.tac-tip{position:absolute;z-index:3;pointer-events:none;background:var(--tac-surface);color:var(--tac-text);border:1px solid var(--tac-border);border-radius:8px;box-shadow:0 6px 18px rgba(0,0,0,.16);padding:6px 9px;font-size:12px;line-height:1.4;max-width:280px}
.tac-tip[hidden]{display:none}
.tac-tip .tt{color:var(--tac-text-2);font-weight:600;margin-bottom:2px}
.tac-tip .tr{display:flex;align-items:center;gap:7px;white-space:nowrap}
.tac-tip .tv{font-weight:650;font-variant-numeric:tabular-nums}
.tac-tip .tn{color:var(--tac-text-2)}
.tac-tip .tx{white-space:normal;color:var(--tac-text)}
.tac-table{max-height:380px;overflow:auto;border:1px solid var(--tac-border);border-radius:8px;background:var(--tac-surface)}
.tac-table[hidden]{display:none}
.tac-table table{border-collapse:collapse;width:100%;font-size:12px;font-variant-numeric:tabular-nums}
.tac-table th,.tac-table td{padding:5px 9px;border-bottom:1px solid var(--tac-border);text-align:right;white-space:nowrap}
.tac-table th:first-child,.tac-table td:first-child{text-align:left}
.tac-table thead th{position:sticky;top:0;background:var(--tac-surface-2);color:var(--tac-text-2);font-weight:600}
.tac-note{font-size:12px;color:var(--tac-muted);padding:6px 9px}
.tac-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);clip-path:inset(50%);white-space:nowrap}
.tac-bl{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:minmax(64px,max-content) minmax(60px,1fr) auto;gap:6px 10px;align-items:center;font-size:13px}
.tac-bl li{display:contents}
.tac-bl .bl-lab{color:var(--tac-text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:40vw}
.tac-bl .bl-track{position:relative;height:12px;border-radius:3px;background:var(--tac-surface-2)}
.tac-bl .bl-fill{position:absolute;top:0;bottom:0;border-radius:3px}
.tac-bl .bl-zero{position:absolute;top:-3px;bottom:-3px;width:1px;background:var(--tac-text-2)}
.tac-bl .bl-val{text-align:right;font-variant-numeric:tabular-nums;color:var(--tac-text);font-weight:600}
.tac-bl li.hot .bl-track{outline:2px solid var(--tac-border)}
.tac-spark{display:block}
.tac-time{container-type:inline-size}
@container (max-width: 520px){.tac-presets .tac-btn{padding:5px 5px;font-size:11.5px;min-height:30px}.tac-presets{gap:1px}}
.tac-spark .tac-stage{cursor:default}
`;

function injectStyle() {
  if (document.getElementById("tac-style")) return;
  const s = document.createElement("style");
  s.id = "tac-style";
  s.textContent = CSS;
  document.head.appendChild(s);
}

function crisp(v) {
  return Math.round(v) + 0.5;
}

function clamp(v, lo, hi) {
  return v < lo ? lo : v > hi ? hi : v;
}

function toNumArray(a, n) {
  const out = new Float64Array(n);
  for (let i = 0; i < n; i++) {
    const v = a ? a[i] : null;
    out[i] = v === null || v === undefined || v === "" ? NaN : +v;
  }
  return out;
}

function numOrNaN(v) {
  return v === null || v === undefined || v === "" ? NaN : +v;
}

/** Draw `text` shortened with an ellipsis so it fits in `max` pixels. */
function fitText(ctx, text, max) {
  text = String(text);
  if (ctx.measureText(text).width <= max) return text;
  let lo = 0, hi = text.length;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (ctx.measureText(text.slice(0, mid) + "…").width <= max) lo = mid;
    else hi = mid - 1;
  }
  return lo > 0 ? text.slice(0, lo) + "…" : "";
}

function roundedRect(ctx, x, y, w, h, radii) {
  if (w <= 0 || h <= 0) return;
  if (ctx.roundRect) ctx.roundRect(x, y, w, h, radii);
  else ctx.rect(x, y, w, h);
}

/* ------------------------------------------------------------------ */
/* ChartBase: DOM, canvas, theme, resize, tooltip, table, events       */
/* ------------------------------------------------------------------ */

class ChartBase {
  constructor(container, opts, kind, defaultLabel, { canvas = true } = {}) {
    if (typeof container === "string") container = document.querySelector(container);
    if (!container) throw new Error("charts: contenitore mancante");
    injectStyle();
    this.opts = { ...(opts || {}) };
    this.kind = kind;
    this.handlers = {};
    this.cleanups = [];
    this.destroyed = false;
    this.w = 0;
    this.h = 0;
    this.dpr = 1;
    this.raf = 0;
    this.dirtyBase = true;
    this.hit = null;
    this.hitKey = null;
    this.showingTable = false;

    const root = (this.root = el("figure", `tac tac-${kind}`));
    root.setAttribute("role", "group");
    this.bar = el("div", "tac-bar");
    this.presetsEl = el("div", "tac-presets");
    this.legendEl = el("div", "tac-legend");
    this.legendEl.hidden = true;
    this.stage = el("div", "tac-stage");
    this.stage.tabIndex = 0;
    this.stage.setAttribute("role", "img");
    this.tip = el("div", "tac-tip");
    this.tip.hidden = true;
    this.tableEl = el("div", "tac-table");
    this.tableEl.hidden = true;
    this.sr = el("div", "tac-sr");
    this.sr.setAttribute("aria-live", "polite");
    this.setLabel(this.opts.label || this.opts.title || defaultLabel);

    if (canvas) {
      this.base = el("canvas", "tac-base");
      this.over = el("canvas", "tac-over");
      this.base.setAttribute("aria-hidden", "true");
      this.over.setAttribute("aria-hidden", "true");
      this.stage.append(this.base, this.over);
    }
    this.stage.append(this.tip);
    // presets (time charts) or the legend sit on the same row as the "Tabella" toggle
    this.bar.append(this.presetsEl, this.legendEl);
    if (this.opts.table !== false) {
      this.bar.append(el("span", "tac-spacer"));
      this.tableBtn = el("button", "tac-btn tac-tbl", "Tabella");
      this.tableBtn.type = "button";
      this.tableBtn.setAttribute("aria-pressed", "false");
      this.tableBtn.title = "Mostra gli stessi dati in una tabella";
      this.listen(this.tableBtn, "click", () => this.toggleTable());
      this.bar.append(this.tableBtn);
    }
    root.append(this.bar, this.stage, this.tableEl, this.sr);
    container.appendChild(root);

    this.theme = readTheme(root);
    this.applyThemeVars();
    this.hasCanvas = canvas;
    if (canvas) {
      this.ro = new ResizeObserver(() => this.resize());
      this.ro.observe(this.stage);
    }
    this.mo = new MutationObserver(() => this.retheme());
    this.mo.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "class", "style"] });
    if (window.matchMedia) {
      this.mql = window.matchMedia("(prefers-color-scheme: dark)");
      this.onMql = () => this.retheme();
      if (this.mql.addEventListener) this.mql.addEventListener("change", this.onMql);
    }
  }

  setLabel(text) {
    this.label = String(text || "");
    this.stage.setAttribute("aria-label", this.label);
    this.root.setAttribute("aria-label", this.label);
  }

  listen(target, type, fn, opt) {
    target.addEventListener(type, fn, opt);
    this.cleanups.push(() => target.removeEventListener(type, fn, opt));
  }

  on(type, cb) {
    (this.handlers[type] ||= []).push(cb);
    return this;
  }

  off(type, cb) {
    const list = this.handlers[type];
    if (list) this.handlers[type] = cb ? list.filter((f) => f !== cb) : [];
    return this;
  }

  emit(type, payload) {
    for (const cb of this.handlers[type] || []) {
      try {
        cb(payload);
      } catch (err) {
        console.warn("charts: errore in un gestore di evento", err);
      }
    }
  }

  applyThemeVars() {
    const t = this.theme;
    for (const k of ["text", "text-2", "muted", "surface", "surface-2", "border", "accent", "accent-soft", "font"]) {
      this.root.style.setProperty("--tac-" + k, t[k]);
    }
  }

  retheme() {
    if (this.destroyed) return;
    this.theme = readTheme(this.root);
    this.applyThemeVars();
    this.onTheme();
    this.schedule();
  }

  onTheme() {}

  /** A token name ("--s2", "s2", "up") or any CSS colour, resolved against the theme. */
  color(c, fallback) {
    if (c == null || c === "") return fallback;
    const s = String(c);
    const key = s.startsWith("--") ? s.slice(2) : s;
    if (key in this.theme) return this.theme[key];
    if (s.startsWith("--")) {
      const v = getComputedStyle(this.root).getPropertyValue(s).trim();
      return v || fallback;
    }
    return s;
  }

  slot(i) {
    return i < 8 ? this.theme["s" + (i + 1)] : this.theme.muted;
  }

  font(size = 11, weight = 400) {
    return `${weight} ${size}px ${this.theme.font}`;
  }

  computeHeight() {
    return this.opts.height || 260;
  }

  resize() {
    if (this.destroyed || !this.hasCanvas) return;
    const w = Math.floor(this.stage.clientWidth);
    const h = Math.max(40, Math.floor(this.computeHeight(w)));
    const dpr = Math.max(1, Math.min(3, window.devicePixelRatio || 1));
    if (this.stage.style.height !== h + "px") this.stage.style.height = h + "px";
    if (w === this.w && h === this.h && dpr === this.dpr) return;
    this.w = w;
    this.h = h;
    this.dpr = dpr;
    for (const c of [this.base, this.over]) {
      c.width = Math.max(1, Math.round(w * dpr));
      c.height = Math.max(1, Math.round(h * dpr));
      c.style.width = w + "px";
      c.style.height = h + "px";
    }
    this.schedule();
  }

  schedule(full = true) {
    if (full) this.dirtyBase = true;
    if (this.raf || this.destroyed) return;
    this.raf = requestAnimationFrame(() => {
      this.raf = 0;
      this.frame();
    });
  }

  scheduleOver() {
    this.schedule(false);
  }

  frame() {
    if (this.destroyed || !this.hasCanvas || !this.w || this.showingTable) return;
    if (this.dirtyBase) {
      const t0 = performance.now();
      const ctx = this.base.getContext("2d");
      ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
      ctx.clearRect(0, 0, this.w, this.h);
      this.drawBase(ctx);
      this.dirtyBase = false;
      this.lastDrawMs = performance.now() - t0;
      this.afterBase();
    }
    const o = this.over.getContext("2d");
    o.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    o.clearRect(0, 0, this.w, this.h);
    this.drawOver(o);
  }

  /** Draw everything now (synchronously) and return the time it took in milliseconds. */
  drawNow() {
    if (!this.hasCanvas) return 0;
    this.resize();
    const t0 = performance.now();
    this.dirtyBase = true;
    this.frame();
    return performance.now() - t0;
  }

  afterBase() {}
  drawBase() {}
  drawOver() {}

  local(e) {
    const r = this.stage.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  }

  /** Tooltip: a title, then rows of {value, name, color, key: "line"|"rect"|"dot"|"dash"} or {text}. */
  showTip(title, rows, x, y) {
    const tip = this.tip;
    tip.replaceChildren();
    if (title) tip.append(el("div", "tt", title));
    for (const r of rows || []) {
      if (r.text != null) {
        tip.append(el("div", "tx", r.text));
        continue;
      }
      const row = el("div", "tr");
      if (r.color) {
        const k = el("span", "tac-key " + (r.key || "line"));
        k.style.background = r.color;
        k.style.color = r.color;
        row.append(k);
      }
      row.append(el("span", "tv", r.value == null ? NA : String(r.value)));
      if (r.name) row.append(el("span", "tn", r.name));
      tip.append(row);
    }
    tip.hidden = false;
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    let left = x + 14;
    if (left + tw > this.w - 2) left = x - 14 - tw;
    left = clamp(left, 0, Math.max(0, this.w - tw));
    let top = y - th - 10;
    if (top < 0) top = y + 14;
    top = clamp(top, 0, Math.max(0, this.h - th));
    tip.style.left = left + "px";
    tip.style.top = top + "px";
  }

  hideTip() {
    this.tip.hidden = true;
  }

  /** Legend above the plot (HTML): shown for two or more entries. */
  setLegend(items) {
    const L = this.legendEl;
    L.replaceChildren();
    if (!items || items.length < 2) {
      L.hidden = true;
      return;
    }
    for (const it of items) {
      const li = el("span", "tac-li");
      const k = el("span", "tac-key " + (it.key || "line"));
      k.style.background = it.color;
      k.style.color = it.color;
      li.append(k, document.createTextNode(it.name));
      L.append(li);
    }
    L.hidden = false;
  }

  toggleTable(force) {
    const on = force == null ? !this.showingTable : !!force;
    this.showingTable = on;
    if (this.tableBtn) {
      this.tableBtn.setAttribute("aria-pressed", String(on));
      this.tableBtn.textContent = on ? "Grafico" : "Tabella";
      this.tableBtn.title = on ? "Torna al grafico" : "Mostra gli stessi dati in una tabella";
    }
    this.stage.hidden = on;
    this.tableEl.hidden = !on;
    if (on) this.renderTable();
    else this.resize(), this.schedule();
  }

  renderTable() {
    const data = this.tableData() || { columns: [], rows: [] };
    const box = this.tableEl;
    box.replaceChildren();
    if (data.note) box.append(el("div", "tac-note", data.note));
    const table = el("table");
    if (this.label) {
      const cap = el("caption", "tac-sr", this.label);
      table.append(cap);
    }
    const thead = el("thead");
    const hr = el("tr");
    for (const c of data.columns) {
      const th = el("th", null, c);
      th.scope = "col";
      hr.append(th);
    }
    thead.append(hr);
    const tbody = el("tbody");
    for (const r of data.rows) {
      const tr = el("tr");
      r.forEach((cell, i) => {
        const td = el(i === 0 ? "th" : "td", null, cell == null ? NA : String(cell));
        if (i === 0) td.scope = "row";
        tr.append(td);
      });
      tbody.append(tr);
    }
    table.append(thead, tbody);
    box.append(table);
    if (!data.rows.length) box.append(el("div", "tac-note", "Nessun dato da mostrare."));
  }

  tableData() {
    return { columns: [], rows: [] };
  }

  /** Generic hover for the non-time charts: hitTest(x, y) -> {key, title, rows, x, y} | null. */
  bindHover() {
    const st = this.stage;
    this.listen(st, "pointermove", (e) => {
      const p = this.local(e);
      this.setHit(this.hitTest(p.x, p.y), p);
    });
    this.listen(st, "pointerdown", (e) => {
      const p = this.local(e);
      this.setHit(this.hitTest(p.x, p.y), p);
    });
    this.listen(st, "pointerleave", () => this.setHit(null));
    this.listen(st, "blur", () => this.setHit(null));
    this.listen(st, "keydown", (e) => {
      const map = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
      if (e.key === "Escape") {
        this.setHit(null);
        return;
      }
      const d = map[e.key];
      if (!d || !this.keyHit) return;
      const hit = this.keyHit(this.hit, d[0], d[1]);
      if (hit) {
        e.preventDefault();
        this.setHit(hit, null, true);
      }
    });
  }

  setHit(hit, p, fromKeyboard = false) {
    const key = hit ? hit.key : null;
    if (key !== this.hitKey) {
      this.hitKey = key;
      this.hit = hit;
      this.scheduleOver();
    }
    if (hit) {
      this.showTip(hit.title, hit.rows, p ? p.x : hit.x, p ? p.y : hit.y);
      if (fromKeyboard) {
        this.sr.textContent = [hit.title, ...(hit.rows || []).map((r) => (r.text != null ? r.text : `${r.name || ""} ${r.value}`))].join(", ");
      }
    } else {
      this.hideTip();
    }
  }

  update(data) {
    Object.assign(this.opts, data || {});
    this.prepare();
    this.resize();
    this.schedule();
    if (this.showingTable) this.renderTable();
    return this;
  }

  prepare() {}

  /** The chart as a PNG data URL, with its title and legend drawn above it. */
  toPNG(title) {
    if (!this.hasCanvas) return "";
    this.drawNow();
    const T = this.theme;
    const t = title ?? this.opts.title ?? "";
    const legend = this.legendEl.hidden ? [] : [...this.legendEl.children].map((li) => ({
      name: li.textContent, color: li.firstChild.style.background, key: li.firstChild.className,
    }));
    const head = (t ? 28 : 6) + (legend.length ? 20 : 0);
    const c = document.createElement("canvas");
    const d = this.dpr;
    c.width = Math.round(this.w * d);
    c.height = Math.round((this.h + head + 8) * d);
    const x = c.getContext("2d");
    x.scale(d, d);
    x.fillStyle = T.surface;
    x.fillRect(0, 0, this.w, this.h + head + 8);
    x.textBaseline = "middle";
    if (t) {
      x.font = this.font(14, 600);
      x.fillStyle = T.text;
      x.fillText(t, 8, 15);
    }
    if (legend.length) {
      let lx = 8;
      const ly = (t ? 28 : 6) + 9;
      x.font = this.font(12);
      for (const it of legend) {
        x.fillStyle = it.color;
        if (it.key.includes("rect")) x.fillRect(lx, ly - 5, 10, 10);
        else x.fillRect(lx, ly - 1, 14, 2);
        lx += it.key.includes("rect") ? 15 : 19;
        x.fillStyle = T["text-2"];
        x.fillText(it.name, lx, ly);
        lx += x.measureText(it.name).width + 14;
      }
    }
    x.drawImage(this.base, 0, head, this.w, this.h);
    x.drawImage(this.over, 0, head, this.w, this.h);
    return c.toDataURL("image/png");
  }

  destroy() {
    if (this.destroyed) return;
    this.destroyed = true;
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = 0;
    if (this.ro) this.ro.disconnect();
    if (this.mo) this.mo.disconnect();
    if (this.mql && this.mql.removeEventListener) this.mql.removeEventListener("change", this.onMql);
    for (const f of this.cleanups.splice(0)) f();
    this.handlers = {};
    this.root.remove();
  }
}

/* ------------------------------------------------------------------ */
/* TimeChart                                                           */
/* ------------------------------------------------------------------ */

const PRESETS = ["1M", "3M", "6M", "YTD", "1A", "3A", "5A", "10A", "MAX"];
const PRESET_TITLES = {
  "1M": "Ultimo mese", "3M": "Ultimi 3 mesi", "6M": "Ultimi 6 mesi", YTD: "Da inizio anno",
  "1A": "Ultimo anno", "3A": "Ultimi 3 anni", "5A": "Ultimi 5 anni", "10A": "Ultimi 10 anni", MAX: "Tutto lo storico",
};
const PRESET_BARS = { "1M": 21, "3M": 63, "6M": 126, YTD: 0, "1A": 252, "3A": 756, "5A": 1260, "10A": 2520 };
const MARKER_KINDS = {
  dividend: { letter: "D", name: "Dividendo", shape: "circle" },
  split: { letter: "F", name: "Frazionamento", shape: "diamond" },
  earnings: { letter: "U", name: "Risultati (utili)", shape: "square" },
  buy: { letter: "A", name: "Acquisto", shape: "up" },
  sell: { letter: "V", name: "Vendita", shape: "down" },
  note: { letter: "N", name: "Nota", shape: "ring" },
};
const LEGEND_LINE = 17;

export class TimeChart extends ChartBase {
  constructor(container, opts = {}) {
    super(container, opts, "time", opts.label || opts.title || "Grafico storico dei prezzi");
    const panes = Array.isArray(opts.panes) && opts.panes.length ? opts.panes : [{ id: "price", weight: 3 }];
    this.paneDefs = panes.map((p, i) => ({ id: String(p.id ?? `pane${i}`), weight: +p.weight > 0 ? +p.weight : 1 }));
    this.n = 0;
    this.dates = [];
    this.paneData = {};
    this.markers = [];
    this.view = { start: 0, end: 0 };
    this.scaleMode = opts.scale === "log" ? "log" : "linear";
    this.mode = opts.mode === "percent" ? "percent" : "price";
    this.defaultPreset = PRESETS.includes(opts.preset) ? opts.preset : "MAX";
    this.activePreset = this.defaultPreset;
    this.hover = null;
    this.pointers = new Map();
    this.drag = null;
    this.pinch = null;
    this.lastRangeKey = "";
    this.presetBtns = {};
    this.showPresets = opts.presets !== false;
    if (this.showPresets) {
      for (const p of PRESETS) {
        const b = el("button", "tac-btn", p);
        b.type = "button";
        b.title = PRESET_TITLES[p];
        b.setAttribute("aria-pressed", "false");
        this.listen(b, "click", () => this.setPreset(p));
        this.presetBtns[p] = b;
        this.presetsEl.append(b);
      }
    }
    this.bindInteraction();
  }

  computeHeight() {
    return this.opts.height || 300 + 110 * (this.paneDefs.length - 1);
  }

  /* ---------- data ---------- */

  setData(data = {}) {
    const dates = (data.dates || []).map((d) => String(d).slice(0, 10));
    const n = dates.length;
    const changed = n !== this.n || !this.hasData || dates[0] !== this.dates[0];
    this.n = n;
    this.dates = dates;
    this.iso = n > 0 && ISO_RE.test(dates[0]) && ISO_RE.test(dates[n - 1]);
    this.parseCalendar();

    this.paneData = {};
    for (const def of this.paneDefs) {
      let slot = 0;
      const pd = (data.panes || {})[def.id] || {};
      const series = [];
      for (const raw of pd.series || []) {
        const s = { ...raw, type: raw.type || "line" };
        if (s.type === "candles") {
          s.o = toNumArray(raw.open, n);
          s.h = toNumArray(raw.high, n);
          s.l = toNumArray(raw.low, n);
          s.c = toNumArray(raw.close, n);
          s.main = s.c;
          s.name = raw.name || "Prezzo";
          s.colorSpec = raw.color || "s" + (++slot);
        } else if (s.type === "band") {
          s.upper = toNumArray(raw.upper, n);
          s.lower = toNumArray(raw.lower, n);
          s.main = s.upper;
          s.name = raw.name || "Banda";
          s.colorSpec = raw.color || "s" + (++slot);
        } else if (s.type === "bars") {
          s.vals = toNumArray(raw.values, n);
          s.main = s.vals;
          s.name = raw.name || "Barre";
          s.colorSpec = raw.color || (raw.colors ? null : "--muted");
          s.colorsSpec = raw.colors || null;
          s.opacity = raw.opacity ?? (raw.colors || raw.color ? 0.85 : 0.55);
        } else {
          s.vals = toNumArray(raw.values, n);
          s.main = s.vals;
          s.name = raw.name || "Serie";
          s.colorSpec = raw.color || "s" + (++slot);
        }
        series.push(s);
      }
      const guides = (pd.guides || []).map((g) => (typeof g === "object" && g ? { value: +g.value, label: g.label || "" } : { value: +g, label: "" }))
        .filter((g) => Number.isFinite(g.value));
      this.paneData[def.id] = {
        series,
        guides,
        range: Array.isArray(pd.range) ? pd.range : null,
        scale: pd.scale || null,
        format: pd.format || null,
        title: pd.title || "",
      };
    }
    this.markers = [];
    const firstPane = this.paneDefs[0].id;
    for (const m of data.markers || []) {
      const idx = this.indexOf(m.date, "ge");
      if (idx < 0 || idx >= n) continue;
      const kind = MARKER_KINDS[m.kind] ? m.kind : "note";
      const pane = this.paneData[m.pane] ? m.pane : firstPane;
      const label = m.label != null ? String(m.label) : "";
      this.markers.push({
        idx, pane, kind, date: this.dates[idx],
        letter: label && label.length <= 2 ? label : MARKER_KINDS[kind].letter,
        title: label && label.length > 2 ? label : MARKER_KINDS[kind].name,
        text: m.text != null ? String(m.text) : "",
      });
    }
    this.markers.sort((a, b) => a.idx - b.idx);
    this.hasData = true;
    if (this.showPresets) {
      const show = this.opts.presets === "auto" ? n > 40 && this.iso : true;
      this.presetsEl.hidden = !show;
    }
    if (changed) this.applyPreset(this.activePreset || this.defaultPreset, false);
    else this.setView(this.view.start, this.view.end);
    this.resolveColors();
    this.schedule();
    if (this.showingTable) this.renderTable();
    return this;
  }

  update(data) {
    return this.setData(data);
  }

  resolveColors() {
    for (const id in this.paneData) {
      for (const s of this.paneData[id].series) {
        s.col = this.color(s.colorSpec, this.theme.muted);
        if (s.colorsSpec) {
          const cache = new Map();
          if (typeof s.colorsSpec === "string") s.colAt = () => this.color(s.colorsSpec, s.col);
          else {
            s.colAt = (i) => {
              const c = s.colorsSpec[i];
              let v = cache.get(c);
              if (v === undefined) {
                v = this.color(c, this.theme.muted);
                cache.set(c, v);
              }
              return v;
            };
          }
        } else {
          s.colAt = null;
        }
      }
    }
  }

  onTheme() {
    this.resolveColors();
  }

  parseCalendar() {
    const n = this.n;
    this.monthStarts = [];
    this.yearStarts = [];
    if (!this.iso) return;
    let pm = -1, py = -1;
    this.ym = new Int32Array(n);
    for (let i = 0; i < n; i++) {
      const s = this.dates[i];
      const y = +s.slice(0, 4), m = +s.slice(5, 7);
      this.ym[i] = y * 12 + (m - 1);
      if (i > 0 && m !== pm) this.monthStarts.push(i);
      if (i > 0 && y !== py) this.yearStarts.push(i);
      pm = m;
      py = y;
    }
  }

  /** Index of a date (ISO string, Date or bar index); "ge" = first bar on or after, "le" = last on or before. */
  indexOf(d, side = "ge") {
    const n = this.n;
    if (typeof d === "number" && Number.isFinite(d)) return clamp(Math.round(d), 0, n - 1);
    if (d instanceof Date) d = d.toISOString().slice(0, 10);
    const s = String(d).slice(0, 10);
    let lo = 0, hi = n;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (this.dates[mid] < s) lo = mid + 1;
      else hi = mid;
    }
    if (side === "ge") return lo;
    if (lo < n && this.dates[lo] === s) return lo;
    return lo - 1;
  }

  /* ---------- view ---------- */

  setView(start, end, user = false) {
    const n = this.n;
    if (!n) return;
    const minLen = Math.min(n, 8);
    let len = clamp(end - start, minLen, n);
    if (!Number.isFinite(len)) len = n;
    let s = Number.isFinite(start) ? start : 0;
    if (s < 0) s = 0;
    if (s + len > n) s = n - len;
    this.view = { start: s, end: s + len };
    if (user && this.activePreset) {
      this.activePreset = null;
      this.syncPresetButtons();
    }
    this.schedule();
  }

  presetStart(p) {
    const n = this.n;
    if (p === "MAX" || !n) return 0;
    if (!this.iso) return Math.max(0, n - (PRESET_BARS[p] || n));
    let [y, m, d] = isoParts(this.dates[n - 1]);
    if (p === "YTD") return this.indexOf(`${y}-01-01`, "ge");
    const months = { "1M": 1, "3M": 3, "6M": 6, "1A": 12, "3A": 36, "5A": 60, "10A": 120 }[p] || 0;
    m -= months;
    while (m < 1) {
      m += 12;
      y -= 1;
    }
    const target = `${String(y).padStart(4, "0")}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
    return Math.min(this.indexOf(target, "ge"), Math.max(0, n - 2));
  }

  applyPreset(p, user = true) {
    if (!PRESETS.includes(p)) p = "MAX";
    this.activePreset = p;
    this.setView(this.presetStart(p), this.n);
    this.syncPresetButtons();
    if (user) this.hover = null;
  }

  syncPresetButtons() {
    for (const [p, b] of Object.entries(this.presetBtns)) b.setAttribute("aria-pressed", String(p === this.activePreset));
  }

  setPreset(p) {
    this.applyPreset(p, true);
    return this;
  }

  setRange(from, to) {
    if (!this.n) return this;
    const i = from == null ? 0 : this.indexOf(from, "ge");
    const j = to == null ? this.n - 1 : this.indexOf(to, "le");
    this.activePreset = null;
    this.syncPresetButtons();
    this.setView(i, Math.max(i + 1, j + 1));
    return this;
  }

  setScale(s) {
    this.scaleMode = s === "log" ? "log" : "linear";
    this.schedule();
    return this;
  }

  setMode(m) {
    this.mode = m === "percent" ? "percent" : "price";
    this.schedule();
    return this;
  }

  visible() {
    const n = this.n;
    const i0 = clamp(Math.floor(this.view.start), 0, n - 1);
    const i1 = clamp(Math.ceil(this.view.end) - 1, 0, n - 1);
    return [i0, i1];
  }

  /* ---------- pane preparation ---------- */

  preparePane(def, pi, i0, i1) {
    const pd = this.paneData[def.id] || { series: [], guides: [] };
    const isMain = pi === 0;
    const percent = isMain && this.mode === "percent";
    let log = (pd.scale || (isMain ? this.scaleMode : "linear")) === "log";
    const off = percent ? 1 : 0;
    const firstFinite = (arr) => {
      if (!arr) return NaN;
      for (let i = i0; i <= i1; i++) if (arr[i] === arr[i] && arr[i] !== 0) return arr[i];
      return NaN;
    };
    let primaryBase = NaN;
    for (const s of pd.series) {
      s.k = 1;
      s.sub = 0;
      if (!percent || s.type === "bars") continue;
      const own = firstFinite(s.main);
      if (!(primaryBase === primaryBase)) primaryBase = own;
      const base = s.type === "band" || s.rebase === "first" ? primaryBase : own;
      if (base === base && base !== 0) {
        s.k = 1 / base;
        s.sub = 1;
      }
    }
    let lo = Infinity, hi = -Infinity, hasBars = false, onlyBars = pd.series.length > 0;
    const scan = (arr, k, sub) => {
      for (let i = i0; i <= i1; i++) {
        const r = arr[i];
        if (r !== r) continue;
        const v = r * k - sub;
        if (log && v + off <= 0) continue;
        if (v < lo) lo = v;
        if (v > hi) hi = v;
      }
    };
    for (const s of pd.series) {
      if (s.type !== "bars") onlyBars = false;
      if (s.type === "candles") {
        scan(s.h, s.k, s.sub);
        scan(s.l, s.k, s.sub);
      } else if (s.type === "band") {
        scan(s.upper, s.k, s.sub);
        scan(s.lower, s.k, s.sub);
      } else {
        scan(s.vals, s.k, s.sub);
        if (s.type === "bars") hasBars = true;
      }
    }
    if (hasBars) log = false;
    if (log && hasBars) log = false;
    const fixed = pd.range || [null, null];
    if (hasBars) {
      if (lo > 0) lo = 0;
      if (hi < 0) hi = 0;
    }
    if (!(lo <= hi)) {
      lo = 0;
      hi = 1;
    }
    if (log && lo + off <= 0) log = false;
    const t = log ? (v) => Math.log(v + off) : (v) => v;
    let tl = t(lo), th = t(hi);
    if (th === tl) {
      const d = Math.abs(th) * 0.05 || 1;
      tl -= d;
      th += d;
    }
    const span = th - tl;
    if (!(hasBars && lo === 0)) tl -= span * 0.06;
    th += span * (hasBars ? 0.04 : 0.08);
    if (fixed[0] != null && Number.isFinite(+fixed[0])) tl = t(+fixed[0]);
    if (fixed[1] != null && Number.isFinite(+fixed[1])) th = t(+fixed[1]);
    const inv = log ? (u) => Math.exp(u) - off : (u) => u;
    const vlo = inv(tl), vhi = inv(th);

    const userFmt = toFormatter(pd.format, null);
    let valFmt, tickFmtFor;
    // Percent mode shows rebased changes: a pane's own format (money, points) would
    // print "0,05 $" for +5%, so the percent formatter always wins there.
    if (percent) {
      valFmt = (v) => formatPercent(v, 2, true);
      tickFmtFor = (step) => (v) => formatPercent(v, Math.max(0, decimalsFor(step * 100)), true);
    } else if (userFmt) {
      valFmt = userFmt;
      tickFmtFor = () => userFmt;
    } else if (onlyBars) {
      valFmt = (v) => formatCompact(v);
      tickFmtFor = () => (v) => formatCompact(v);
    } else {
      valFmt = (v) => formatNumber(v, autoDigits(v));
      tickFmtFor = (step) => tickFormatter(step, Math.max(Math.abs(vlo), Math.abs(vhi)));
    }
    return { def, pd, isMain, percent, log, off, t, tl, th, vlo, vhi, valFmt, tickFmtFor, series: pd.series, guides: pd.guides };
  }

  paneTicks(P, count) {
    if (P.log) {
      const raw = logTicks(P.vlo + P.off, P.vhi + P.off, count).map((v) => v - P.off);
      return raw.map((v) => ({ v, label: P.percent ? formatPercent(v, decimalsFor(+(v * 100).toPrecision(10)) > 1 ? 1 : decimalsFor(+(v * 100).toPrecision(10)), true) : (P.pd.format ? P.valFmt(v) : formatNumber(v, Math.min(4, decimalsFor(+v.toPrecision(10))))) }));
    }
    const { ticks, step } = niceTicks(P.vlo, P.vhi, count);
    const f = P.tickFmtFor(step);
    return ticks.map((v) => ({ v, label: f(v) }));
  }

  /* ---------- legend ---------- */

  legendItems(P, idx) {
    const items = [];
    if (P.isMain) items.push({ kind: "date", text: this.iso ? dateShort(this.dates[idx]) : String(this.dates[idx]) });
    const f = P.valFmt;
    for (const s of P.series) {
      if (s.legend === false) continue;
      if (s.type === "candles") {
        const o = s.o[idx] * s.k - s.sub, h = s.h[idx] * s.k - s.sub, l = s.l[idx] * s.k - s.sub, c = s.c[idx] * s.k - s.sub;
        // On a narrow plot only the close and the change fit; open, high and low stay in the table.
        const compact = this.layout ? this.layout.plotR - this.layout.plotL < 420 : this.w < 480;
        items.push({ swatch: "candle", color: s.col, name: s.name, value: "" });
        if (!compact && o === o) items.push({ name: "Ap", value: f(o) });
        if (!compact && h === h) items.push({ name: "Max", value: f(h) });
        if (!compact && l === l) items.push({ name: "Min", value: f(l) });
        items.push({ name: compact ? "" : "Ch", value: f(c) });
        const prev = idx > 0 ? s.c[idx - 1] : NaN;
        const cur = s.c[idx];
        if (prev === prev && cur === cur && prev !== 0) {
          const ch = cur / prev - 1;
          const arrow = ch > 0 ? "▲" : ch < 0 ? "▼" : "■";
          items.push({ name: "", value: `${arrow} ${formatPercent(ch, 2, true)}`, tone: ch > 0 ? "up" : ch < 0 ? "down" : "" });
        }
      } else if (s.type === "band") {
        const u = s.upper[idx] * s.k - s.sub, lw = s.lower[idx] * s.k - s.sub;
        items.push({ swatch: "rect", color: s.col, alpha: Math.min(1, (s.opacity ?? 0.09) * 3), name: s.name, value: `${f(lw)} – ${f(u)}` });
      } else if (s.type === "bars") {
        items.push({ swatch: "rect", color: s.colAt ? s.colAt(idx) : s.col, alpha: s.opacity, name: s.name, value: f(s.vals[idx] * s.k - s.sub) });
      } else {
        items.push({ swatch: s.dash ? "dash" : "line", color: s.col, name: s.name, value: f(s.vals[idx] * s.k - s.sub) });
      }
    }
    return items;
  }

  layoutLegend(ctx, items, maxW) {
    const lines = [[]];
    let x = 0;
    for (const it of items) {
      ctx.font = this.font(12, it.kind === "date" ? 600 : 400);
      const sw = it.swatch ? 18 : 0;
      const nw = it.kind === "date" ? ctx.measureText(it.text).width : it.name ? ctx.measureText(it.name).width + 4 : 0;
      ctx.font = this.font(12, 600);
      const vw = it.kind === "date" ? 0 : it.value ? ctx.measureText(it.value).width : 0;
      const w = sw + nw + vw + 10;
      if (x > 0 && x + w > maxW) {
        lines.push([]);
        x = 0;
      }
      lines[lines.length - 1].push({ it, x, w, sw, nw });
      x += w;
    }
    return lines;
  }

  drawLegend(ctx, P, idx, L) {
    const T = this.theme;
    const items = this.legendItems(P, idx);
    if (!items.length) return;
    const maxW = L.plotR - L.plotL - 8;
    const lines = this.layoutLegend(ctx, items, maxW);
    const x0 = L.plotL + 5;
    let y = P.top + 3;
    ctx.textBaseline = "middle";
    for (const line of lines) {
      if (!line.length) continue;
      const last = line[line.length - 1];
      const lw = last.x + last.w - 6;
      ctx.fillStyle = withAlpha(T.surface, 0.86);
      ctx.beginPath();
      roundedRect(ctx, x0 - 4, y - 1, lw + 8, LEGEND_LINE, 4);
      ctx.fill();
      const cy = y + LEGEND_LINE / 2 - 0.5;
      for (const { it, x, sw, nw } of line) {
        let cx = x0 + x;
        if (it.swatch) {
          this.drawSwatch(ctx, it, cx, cy);
          cx += sw;
        }
        if (it.kind === "date") {
          ctx.font = this.font(12, 600);
          ctx.fillStyle = T.text;
          ctx.fillText(it.text, cx, cy);
          continue;
        }
        if (it.name) {
          ctx.font = this.font(12);
          ctx.fillStyle = T["text-2"];
          ctx.fillText(it.name, cx, cy);
          cx += nw;
        }
        if (it.value) {
          ctx.font = this.font(12, 600);
          ctx.fillStyle = T.text;
          ctx.fillText(it.value, cx, cy);
        }
      }
      y += LEGEND_LINE;
    }
  }

  drawSwatch(ctx, it, x, cy) {
    const T = this.theme;
    ctx.save();
    if (it.swatch === "candle") {
      ctx.strokeStyle = T.up;
      ctx.fillStyle = T.surface;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(crisp(x + 3), cy - 6);
      ctx.lineTo(crisp(x + 3), cy + 6);
      ctx.stroke();
      ctx.fillRect(x + 1, cy - 3, 5, 6);
      ctx.strokeRect(x + 1.5, cy - 3.5, 4, 6);
      ctx.strokeStyle = T.down;
      ctx.fillStyle = T.down;
      ctx.beginPath();
      ctx.moveTo(crisp(x + 10), cy - 6);
      ctx.lineTo(crisp(x + 10), cy + 6);
      ctx.stroke();
      ctx.fillRect(x + 8, cy - 2, 5, 6);
    } else if (it.swatch === "rect") {
      ctx.globalAlpha = it.alpha ?? 1;
      ctx.fillStyle = it.color;
      ctx.fillRect(x, cy - 5, 10, 10);
    } else {
      ctx.strokeStyle = it.color;
      ctx.lineWidth = 2;
      if (it.swatch === "dash") ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(x, cy);
      ctx.lineTo(x + 14, cy);
      ctx.stroke();
    }
    ctx.restore();
  }

  /* ---------- time axis ---------- */

  timeTicks(i0, i1, bw, plotW) {
    const out = [];
    const minPx = 66;
    const n = this.n;
    if (!this.iso) {
      let step = Math.max(1, Math.ceil(minPx / bw));
      step = niceStep(step);
      step = Math.max(1, Math.round(step));
      for (let i = Math.ceil(i0 / step) * step; i <= i1; i += step) out.push({ i, label: String(this.dates[i]), major: false });
      return out;
    }
    const maxCount = Math.max(2, Math.floor(plotW / minPx));
    const count = (arr, filter) => {
      let c = 0;
      const a = lowerBound(arr, i0), b = upperBound(arr, i1);
      for (let k = a; k < b; k++) if (filter(arr[k])) c++;
      return c;
    };
    const levels = [];
    const visibleBars = i1 - i0 + 1;
    for (const st of [1, 2, 5, 10]) levels.push({ kind: "day", step: st, est: visibleBars / st });
    for (const st of [1, 2, 3, 6]) levels.push({ kind: "month", step: st });
    for (const st of [1, 2, 5, 10, 20, 50]) levels.push({ kind: "year", step: st });
    let chosen = levels[levels.length - 1];
    for (const lv of levels) {
      let c;
      if (lv.kind === "day") c = lv.est;
      else if (lv.kind === "month") c = count(this.monthStarts, (i) => (this.ym[i] % 12) % lv.step === 0);
      else c = count(this.yearStarts, (i) => Math.floor(this.ym[i] / 12) % lv.step === 0);
      if (c <= maxCount) {
        chosen = lv;
        break;
      }
    }
    if (chosen.kind === "day") {
      const st = chosen.step;
      for (let i = Math.ceil(i0 / st) * st; i <= i1; i += st) {
        const [y, m, d] = isoParts(this.dates[i]);
        const newYear = i > 0 && this.ym[i - 1] !== undefined && Math.floor(this.ym[i - 1] / 12) !== y;
        out.push({ i, label: newYear ? String(y) : `${d} ${MONTHS[m - 1]}`, major: newYear });
      }
      return out;
    }
    const arr = chosen.kind === "month" ? this.monthStarts : this.yearStarts;
    const a = lowerBound(arr, i0), b = upperBound(arr, i1);
    for (let k = a; k < b; k++) {
      const i = arr[k];
      const y = Math.floor(this.ym[i] / 12), m = this.ym[i] % 12;
      if (chosen.kind === "month") {
        if (m % chosen.step !== 0) continue;
        out.push({ i, label: m === 0 ? String(y) : MONTHS[m], major: m === 0 });
      } else {
        if (y % chosen.step !== 0) continue;
        out.push({ i, label: String(y), major: true });
      }
    }
    if (!out.length && n) out.push({ i: i0, label: dateShort(this.dates[i0]), major: false });
    return out;
  }

  /* ---------- drawing ---------- */

  drawBase(ctx) {
    const T = this.theme;
    const W = this.w, H = this.h;
    ctx.fillStyle = T.surface;
    ctx.fillRect(0, 0, W, H);
    if (!this.n) {
      ctx.font = this.font(13);
      ctx.fillStyle = T.muted;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText("Nessun dato da mostrare", W / 2, H / 2);
      ctx.textAlign = "left";
      this.layout = null;
      return;
    }
    const [i0, i1] = this.visible();
    const panes = this.paneDefs.map((def, pi) => this.preparePane(def, pi, i0, i1));

    // Axis width from the widest label any pane could need.
    ctx.font = this.font(11);
    let axisW = 0;
    for (const P of panes) {
      for (const tk of this.paneTicks(P, 6)) axisW = Math.max(axisW, ctx.measureText(tk.label).width);
      for (const g of P.guides) axisW = Math.max(axisW, ctx.measureText(P.valFmt(g.value)).width);
    }
    axisW = clamp(Math.ceil(axisW) + 14, 40, 120);
    const plotL = 2;
    const plotR = W - axisW;
    const axisH = 22;
    const top = 2;
    const gap = 8;
    const len = this.view.end - this.view.start;
    const bw = (plotR - plotL) / len;
    const L = { plotL, plotR, axisW, axisH, bw, i0, i1, start: this.view.start, panes };
    this.layout = L;
    if (this.hover && this.hover.x != null) this.hover.idx = this.idxAt(this.hover.x);

    const avail = H - top - axisH - gap * (panes.length - 1);
    const wsum = panes.reduce((a, P) => a + P.def.weight, 0);
    let y = top;
    for (const P of panes) {
      const ph = Math.max(30, (avail * P.def.weight) / wsum);
      P.top = y;
      P.bottom = y + ph;
      const lines = this.layoutLegend(ctx, this.legendItems(P, i1), plotR - plotL - 8).length;
      P.legendH = lines * LEGEND_LINE + 6;
      P.plotTop = Math.min(P.top + P.legendH, P.bottom - 12);
      P.plotBottom = P.bottom - 3;
      const span = P.th - P.tl || 1;
      const ph2 = P.plotBottom - P.plotTop;
      const pb = P.plotBottom, tl = P.tl, tf = P.t;
      P.y = (v) => pb - ((tf(v) - tl) / span) * ph2;
      P.inv = (py) => {
        const u = tl + ((pb - py) / ph2) * span;
        return P.log ? Math.exp(u) - P.off : u;
      };
      y = P.bottom + gap;
    }

    const X = (i) => plotL + (i + 0.5 - L.start) * bw;
    L.X = X;
    const tticks = this.timeTicks(i0, i1, bw, plotR - plotL);

    for (const P of panes) {
      const tickCount = Math.max(2, Math.floor((P.plotBottom - P.plotTop) / 34));
      const yt = this.paneTicks(P, tickCount);
      // grid
      ctx.lineWidth = 1;
      ctx.strokeStyle = T.grid;
      ctx.beginPath();
      for (const tk of yt) {
        const yy = crisp(P.y(tk.v));
        if (yy < P.plotTop - 1 || yy > P.plotBottom + 1) continue;
        ctx.moveTo(plotL, yy);
        ctx.lineTo(plotR, yy);
      }
      for (const tt of tticks) {
        const xx = crisp(X(tt.i) - bw / 2);
        if (xx < plotL || xx > plotR) continue;
        ctx.moveTo(xx, P.top);
        ctx.lineTo(xx, P.bottom);
      }
      ctx.stroke();
      // guides
      if (P.guides.length) {
        ctx.save();
        ctx.setLineDash([4, 4]);
        ctx.strokeStyle = T.axis;
        ctx.beginPath();
        for (const g of P.guides) {
          const yy = crisp(P.y(g.value));
          if (yy < P.plotTop || yy > P.plotBottom) continue;
          ctx.moveTo(plotL, yy);
          ctx.lineTo(plotR, yy);
        }
        ctx.stroke();
        ctx.restore();
      }
      // series
      ctx.save();
      ctx.beginPath();
      ctx.rect(plotL, P.top, plotR - plotL, P.bottom - P.top);
      ctx.clip();
      const lo = Math.max(0, i0 - 1), hi = Math.min(this.n - 1, i1 + 1);
      for (const s of P.series) {
        if (s.type === "band") this.drawBand(ctx, s, P, L, lo, hi);
      }
      for (const s of P.series) {
        if (s.type === "bars") this.drawBars(ctx, s, P, L, lo, hi);
      }
      for (const s of P.series) {
        if (s.type === "area") this.drawArea(ctx, s, P, L, lo, hi);
      }
      for (const s of P.series) {
        if (s.type === "candles") this.drawCandles(ctx, s, P, L, lo, hi);
        else if (s.type === "line" || s.type === "step" || s.type === "area") this.drawLine(ctx, s, P, L, lo, hi);
      }
      this.drawMarkers(ctx, P, L);
      ctx.restore();
      // axis line and labels on the right
      ctx.strokeStyle = T.axis;
      ctx.beginPath();
      ctx.moveTo(crisp(plotR), P.top);
      ctx.lineTo(crisp(plotR), P.bottom);
      ctx.stroke();
      ctx.font = this.font(11);
      ctx.fillStyle = T.muted;
      ctx.textBaseline = "middle";
      ctx.textAlign = "left";
      let lastY = -Infinity;
      for (const tk of [...yt].sort((a, b) => P.y(b.v) - P.y(a.v))) {
        const yy = P.y(tk.v);
        if (yy < P.top + 6 || yy > P.bottom - 4) continue;
        if (Math.abs(yy - lastY) < 13) continue;
        ctx.fillText(tk.label, plotR + 6, yy);
        lastY = yy;
      }
      for (const g of P.guides) {
        const yy = P.y(g.value);
        if (yy < P.top + 6 || yy > P.bottom - 4) continue;
        if (yt.some((tk) => Math.abs(P.y(tk.v) - yy) < 12)) continue;
        ctx.fillText(g.label || P.valFmt(g.value), plotR + 6, yy);
      }
      if (P.pd.title && !P.isMain) {
        // A pane title only appears in the legend; nothing to draw here.
      }
    }
    // pane separators
    ctx.strokeStyle = T.border;
    ctx.beginPath();
    for (let k = 0; k < panes.length - 1; k++) {
      const yy = crisp(panes[k].bottom + gap / 2);
      ctx.moveTo(0, yy);
      ctx.lineTo(W, yy);
    }
    ctx.stroke();
    // time axis
    const last = panes[panes.length - 1];
    const axisY = crisp(last.bottom);
    ctx.strokeStyle = T.axis;
    ctx.beginPath();
    ctx.moveTo(plotL, axisY);
    ctx.lineTo(plotR, axisY);
    ctx.stroke();
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    let lastRight = -Infinity;
    for (const tt of tticks) {
      const xx = X(tt.i) - bw / 2;
      ctx.font = this.font(11, tt.major ? 600 : 400);
      const tw = ctx.measureText(tt.label).width;
      const cx = clamp(xx, plotL + tw / 2 + 1, plotR - tw / 2 - 1);
      if (cx - tw / 2 < lastRight + 8) continue;
      ctx.fillStyle = tt.major ? T["text-2"] : T.muted;
      ctx.fillText(tt.label, cx, last.bottom + axisH / 2 + 1);
      lastRight = cx + tw / 2;
    }
    ctx.textAlign = "left";
  }

  afterBase() {
    if (!this.layout) return;
    const { i0, i1 } = this.layout;
    const key = `${i0}:${i1}`;
    if (key !== this.lastRangeKey) {
      this.lastRangeKey = key;
      this.emit("range", { start: i0, end: i1, from: this.dates[i0], to: this.dates[i1], preset: this.activePreset });
    }
  }

  /** Points of one series in the visible window: one per bar, or min/max per pixel column when zoomed out. */
  tracePath(ctx, arr, s, P, L, lo, hi, step = false, moveFirst = true) {
    const { plotL, bw, start } = L;
    const k = s.k, sub = s.sub, Y = P.y;
    let pen = !moveFirst;
    let prevY = 0;
    if (bw >= 1.5) {
      for (let i = lo; i <= hi; i++) {
        const r = arr[i];
        if (r !== r) {
          if (moveFirst) pen = false;
          continue;
        }
        const x = plotL + (i + 0.5 - start) * bw;
        const yv = Y(r * k - sub);
        if (!pen) {
          ctx.moveTo(x, yv);
          pen = true;
        } else {
          if (step) ctx.lineTo(x, prevY);
          ctx.lineTo(x, yv);
        }
        prevY = yv;
      }
      return;
    }
    let col = NaN, f = 0, l = 0, mn = 0, mx = 0;
    const flush = () => {
      if (col !== col) return;
      if (!pen) {
        ctx.moveTo(col, f);
        pen = true;
      } else ctx.lineTo(col, f);
      if (mn !== mx) {
        ctx.lineTo(col, mn);
        ctx.lineTo(col, mx);
      }
      ctx.lineTo(col, l);
      col = NaN;
    };
    for (let i = lo; i <= hi; i++) {
      const r = arr[i];
      if (r !== r) {
        if (moveFirst) {
          flush();
          pen = false;
        }
        continue;
      }
      const x = Math.round(plotL + (i + 0.5 - start) * bw);
      const yv = Y(r * k - sub);
      if (x !== col) {
        flush();
        col = x;
        f = l = mn = mx = yv;
      } else {
        l = yv;
        if (yv < mn) mn = yv;
        if (yv > mx) mx = yv;
      }
    }
    flush();
  }

  /**
   * Zoomed far out (several bars per pixel): one filled rectangle per pixel column spanning the
   * column's min and max, joined to the previous column's last value. Same picture as stroking a
   * min/max path, a fraction of the cost.
   */
  columnRects(ctx, arr, s, P, L, lo, hi, half) {
    const { plotL, bw, start } = L;
    const k = s.k, sub = s.sub, Y = P.y;
    const cw = Math.max(1, Math.ceil(bw));
    // min and max are tracked on the raw values: only three points per column are transformed
    let col = NaN, mn = 0, mx = 0, last = NaN, prev = NaN;
    const flush = () => {
      if (col !== col) return;
      const y1 = Y(mx * k - sub), y2 = Y(mn * k - sub);
      let a = y1 < y2 ? y1 : y2, b = y1 < y2 ? y2 : y1;
      if (prev === prev) {
        if (prev < a) a = prev;
        if (prev > b) b = prev;
      }
      ctx.fillRect(col, a - half, cw, b - a + 2 * half);
      prev = mn === mx ? y1 : Y(last * k - sub);
      col = NaN;
    };
    for (let i = lo; i <= hi; i++) {
      const r = arr[i];
      if (r !== r) {
        flush();
        prev = NaN;
        continue;
      }
      const x = Math.floor(plotL + (i + 0.5 - start) * bw);
      if (x !== col) {
        flush();
        col = x;
        mn = mx = last = r;
      } else {
        if (r < mn) mn = r;
        if (r > mx) mx = r;
        last = r;
      }
    }
    flush();
  }

  /** One point per pixel column (the extreme on the given side) for filled shapes. */
  edgePoints(arr, s, P, L, lo, hi, pickTop) {
    const { plotL, bw, start } = L;
    const xs = [], ys = [];
    let col = NaN, best = 0;
    for (let i = lo; i <= hi; i++) {
      const r = arr[i];
      if (r !== r) continue;
      const xr = plotL + (i + 0.5 - start) * bw;
      const x = bw >= 1.5 ? xr : Math.round(xr);
      const yv = P.y(r * s.k - s.sub);
      if (x !== col) {
        if (col === col) {
          xs.push(col);
          ys.push(best);
        }
        col = x;
        best = yv;
      } else if (pickTop ? yv < best : yv > best) best = yv;
    }
    if (col === col) {
      xs.push(col);
      ys.push(best);
    }
    return [xs, ys];
  }

  drawLine(ctx, s, P, L, lo, hi) {
    if (L.bw < 1.5 && !s.dash) {
      ctx.fillStyle = s.col;
      this.columnRects(ctx, s.vals, s, P, L, lo, hi, (s.width || 1.5) / 2);
      return;
    }
    ctx.save();
    ctx.strokeStyle = s.col;
    ctx.lineWidth = s.width || 1.5;
    // Round joins cost a lot on paths with thousands of min/max segments; bevel looks the same there.
    ctx.lineJoin = L.bw >= 1.5 ? "round" : "bevel";
    ctx.lineCap = L.bw >= 1.5 ? "round" : "butt";
    if (s.dash) ctx.setLineDash(Array.isArray(s.dash) ? s.dash : [5, 4]);
    ctx.beginPath();
    this.tracePath(ctx, s.vals, s, P, L, lo, hi, s.type === "step");
    ctx.stroke();
    ctx.restore();
  }

  drawArea(ctx, s, P, L, lo, hi) {
    const [xs, ys] = this.edgePoints(s.vals, s, P, L, lo, hi, true);
    if (xs.length < 2) return;
    let baseY = P.plotBottom;
    const bv = s.base ?? (P.vlo <= 0 && P.vhi >= 0 ? 0 : null);
    if (bv != null) baseY = clamp(P.y(bv * s.k - s.sub), P.plotTop, P.plotBottom);
    ctx.save();
    ctx.fillStyle = withAlpha(s.col, s.fillOpacity ?? 0.12);
    ctx.beginPath();
    ctx.moveTo(xs[0], baseY);
    for (let i = 0; i < xs.length; i++) ctx.lineTo(xs[i], ys[i]);
    ctx.lineTo(xs[xs.length - 1], baseY);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  drawBand(ctx, s, P, L, lo, hi) {
    if (L.bw < 1.5) {
      // one rectangle per pixel column from the highest upper to the lowest lower value
      const { plotL, bw, start } = L;
      const Y = P.y, k = s.k, sub = s.sub;
      const cw = Math.max(1, Math.ceil(bw));
      ctx.fillStyle = withAlpha(s.col, s.opacity ?? 0.09);
      let col = NaN, hiV = 0, loV = 0;
      // A column is drawn up to where the next one starts, so the translucent fill never doubles up.
      const flush = (nextX) => {
        if (col === col) {
          const y1 = Y(hiV * k - sub), y2 = Y(loV * k - sub);
          const top = Math.min(y1, y2), bot = Math.max(y1, y2);
          ctx.fillRect(col, top, clamp(nextX - col, 1, cw), Math.max(0.5, bot - top));
        }
        col = NaN;
      };
      for (let i = lo; i <= hi; i++) {
        const u = s.upper[i], w = s.lower[i];
        if (u !== u || w !== w) {
          flush(col + cw);
          continue;
        }
        const x = Math.floor(plotL + (i + 0.5 - start) * bw);
        if (x !== col) {
          flush(x);
          col = x;
          hiV = u;
          loV = w;
        } else {
          if (u > hiV) hiV = u;
          if (w < loV) loV = w;
        }
      }
      flush(col + cw);
      return;
    }
    const [ux, uy] = this.edgePoints(s.upper, s, P, L, lo, hi, true);
    const [lx, ly] = this.edgePoints(s.lower, s, P, L, lo, hi, false);
    if (ux.length < 2 || lx.length < 2) return;
    ctx.save();
    ctx.fillStyle = withAlpha(s.col, s.opacity ?? 0.09);
    ctx.beginPath();
    ctx.moveTo(ux[0], uy[0]);
    for (let i = 1; i < ux.length; i++) ctx.lineTo(ux[i], uy[i]);
    for (let i = lx.length - 1; i >= 0; i--) ctx.lineTo(lx[i], ly[i]);
    ctx.closePath();
    ctx.fill();
    // Edge lines only when bars are wide enough to see them; zoomed out the fill alone reads better (and is cheaper).
    if (s.edges !== false && L.bw >= 1.5) {
      ctx.strokeStyle = withAlpha(s.col, 0.55);
      ctx.lineWidth = 1;
      ctx.beginPath();
      this.tracePath(ctx, s.upper, s, P, L, lo, hi);
      this.tracePath(ctx, s.lower, s, P, L, lo, hi);
      ctx.stroke();
    }
    ctx.restore();
  }

  /**
   * Candlesticks. When bars are narrower than MIN_CANDLE_PX, neighbouring sessions are merged into one
   * candle (open of the first, close of the last, highest high, lowest low) so that a five-year or
   * all-time view still shows real candles instead of collapsing into a line.
   */
  drawCandles(ctx, s, P, L, lo, hi) {
    const T = this.theme;
    const { plotL, bw, start } = L;
    const MIN_CANDLE_PX = 6;
    const g = bw >= MIN_CANDLE_PX ? 1 : Math.ceil(MIN_CANDLE_PX / bw);
    const slotW = g * bw;
    let bodyW = slotW >= 7 ? Math.round(slotW * (g === 1 ? 0.7 : 0.62)) : 3;
    if (bodyW % 2 === 0) bodyW -= 1;
    bodyW = Math.max(3, Math.min(bodyW, 25));
    const half = (bodyW - 1) / 2;
    const k = s.k, sub = s.sub, Y = P.y;
    const upW = new Path2D(), dnW = new Path2D(), upB = new Path2D(), dnB = new Path2D(), flat = new Path2D();
    const first = Math.floor(lo / g) * g;
    for (let b0 = first; b0 <= hi; b0 += g) {
      const b1 = Math.min(b0 + g - 1, this.n - 1);
      let oo = NaN, cc = NaN, hh = -Infinity, ll = Infinity;
      for (let i = Math.max(b0, 0); i <= b1; i++) {
        const c = s.c[i];
        if (c !== c) continue;
        const o = s.o[i] === s.o[i] ? s.o[i] : c;
        const h = s.h[i] === s.h[i] ? s.h[i] : Math.max(o, c);
        const l = s.l[i] === s.l[i] ? s.l[i] : Math.min(o, c);
        if (oo !== oo) oo = o;
        cc = c;
        if (h > hh) hh = h;
        if (l < ll) ll = l;
      }
      if (cc !== cc) continue;
      const xc = Math.round(plotL + ((b0 + b1) / 2 + 0.5 - start) * bw) + 0.5;
      const yo = Y(oo * k - sub), yc = Y(cc * k - sub), yh = Y(hh * k - sub), yl = Y(ll * k - sub);
      const top = Math.round(Math.min(yo, yc)), bot = Math.round(Math.max(yo, yc));
      const up = cc >= oo;
      const wick = up ? upW : dnW;
      wick.moveTo(xc, yh);
      wick.lineTo(xc, yl);
      const bx = xc - 0.5 - half;
      if (bot - top < 2) {
        flat.moveTo(bx, top + 0.5);
        flat.lineTo(bx + bodyW, top + 0.5);
      } else if (up) {
        upB.rect(bx, top, bodyW, bot - top);
      } else {
        dnB.rect(bx, top, bodyW, bot - top);
      }
    }
    ctx.save();
    ctx.lineWidth = 1;
    ctx.strokeStyle = T.up;
    ctx.fillStyle = T.up;
    ctx.stroke(upW);
    ctx.fill(upB);
    ctx.strokeStyle = T.down;
    ctx.fillStyle = T.down;
    ctx.stroke(dnW);
    ctx.fill(dnB);
    ctx.strokeStyle = T["text-2"];
    ctx.stroke(flat);
    ctx.restore();
  }

  drawBars(ctx, s, P, L, lo, hi) {
    const { plotL, bw, start } = L;
    const zero = clamp(P.y(0), P.plotTop, P.plotBottom);
    // Rectangles grouped by colour and drawn with fillRect: far cheaper than one path per colour.
    const groups = new Map();
    const pathFor = (c) => {
      let p = groups.get(c);
      if (!p) {
        p = [];
        groups.set(c, p);
      }
      return p;
    };
    if (bw >= 2) {
      const w = Math.max(1, Math.round(bw * 0.72));
      for (let i = lo; i <= hi; i++) {
        const r = s.vals[i];
        if (r !== r) continue;
        const x = Math.round(plotL + (i + 0.5 - start) * bw - w / 2);
        const yv = P.y(r);
        const y0 = Math.min(yv, zero), hgt = Math.max(1, Math.abs(yv - zero));
        pathFor(s.colAt ? s.colAt(i) : s.col).push(x, y0, w, hgt);
      }
    } else {
      const cw = 1;
      let col = NaN, best = 0, bi = -1;
      const flush = () => {
        if (col !== col || bi < 0) return;
        const yv = P.y(best);
        pathFor(s.colAt ? s.colAt(bi) : s.col).push(col, Math.min(yv, zero), cw, Math.max(1, Math.abs(yv - zero)));
      };
      for (let i = lo; i <= hi; i++) {
        const r = s.vals[i];
        if (r !== r) continue;
        const x = Math.floor(plotL + (i + 0.5 - start) * bw);
        if (x !== col) {
          flush();
          col = x;
          best = r;
          bi = i;
        } else if (Math.abs(r) > Math.abs(best)) {
          best = r;
          bi = i;
        }
      }
      flush();
    }
    ctx.save();
    ctx.globalAlpha = s.opacity ?? 0.85;
    for (const [c, p] of groups) {
      ctx.fillStyle = c;
      for (let q = 0; q < p.length; q += 4) ctx.fillRect(p[q], p[q + 1], p[q + 2], p[q + 3]);
    }
    ctx.restore();
  }

  markerY(m, P) {
    const s = P.series.find((x) => x.type === "candles") || P.series.find((x) => x.type !== "bars" && x.type !== "band");
    if ((m.kind === "buy" || m.kind === "sell") && s) {
      const arrHi = s.type === "candles" ? s.h : s.vals;
      const arrLo = s.type === "candles" ? s.l : s.vals;
      const v = m.kind === "buy" ? arrLo[m.idx] : arrHi[m.idx];
      if (v === v) {
        const yy = P.y(v * s.k - s.sub);
        return clamp(m.kind === "buy" ? yy + 13 : yy - 13, P.plotTop + 8, P.plotBottom - 8);
      }
    }
    return P.plotBottom - 9;
  }

  drawMarkers(ctx, P, L) {
    const hits = (this.markerHits ||= []);
    if (P.isMain || P === L.panes[0]) hits.length = 0;
    const list = this.markers.filter((m) => m.pane === P.def.id && m.idx >= L.i0 && m.idx <= L.i1);
    if (!list.length) return;
    // Recurring events (dividends, results) are hidden while they would sit closer than 14px
    // apart: zoom in to see them. The rarer kinds win the space when two would overlap.
    const recurring = new Set();
    for (const kind of ["dividend", "earnings"]) {
      const xs = list.filter((m) => m.kind === kind).map((m) => m.idx);
      if (xs.length < 3) continue;
      const gaps = xs.slice(1).map((v, i) => v - xs[i]).sort((a, b) => a - b);
      if (gaps[gaps.length >> 1] * L.bw < 14) recurring.add(kind);
    }
    const priority = { sell: 0, buy: 0, split: 1, note: 2, earnings: 3, dividend: 4 };
    const ordered = list.filter((m) => !recurring.has(m.kind)).sort((a, b) => priority[a.kind] - priority[b.kind] || a.idx - b.idx);
    const drawn = { trade: [], event: [] };
    const T = this.theme;
    ctx.font = this.font(9, 700);
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    const toDraw = [];
    for (const m of ordered) {
      const x = L.X(m.idx);
      const y = this.markerY(m, P);
      const row = m.kind === "buy" || m.kind === "sell" ? "trade" : "event";
      if (drawn[row].some((q) => Math.abs(q.x - x) < 14 && Math.abs(q.y - y) < 14)) continue;
      drawn[row].push({ x, y });
      toDraw.push({ m, x, y });
    }
    for (const d of toDraw.sort((a, b) => b.m.idx - a.m.idx)) {
      this.drawMarkerShape(ctx, d.m, d.x, d.y, T);
      hits.push(d);
    }
    ctx.textAlign = "left";
  }

  drawMarkerShape(ctx, m, x, y, T) {
    const shape = MARKER_KINDS[m.kind].shape;
    const fill = m.kind === "buy" ? T.up : m.kind === "sell" ? T.down : T["text-2"];
    const r = 7;
    ctx.save();
    ctx.lineWidth = 2;
    ctx.strokeStyle = T.surface;
    ctx.fillStyle = fill;
    ctx.beginPath();
    if (shape === "circle" || shape === "ring") ctx.arc(x, y, r, 0, Math.PI * 2);
    else if (shape === "square") ctx.rect(x - r + 1, y - r + 1, 2 * r - 2, 2 * r - 2);
    else if (shape === "diamond") {
      ctx.moveTo(x, y - r - 1);
      ctx.lineTo(x + r + 1, y);
      ctx.lineTo(x, y + r + 1);
      ctx.lineTo(x - r - 1, y);
      ctx.closePath();
    } else if (shape === "up") {
      ctx.moveTo(x, y - r - 2);
      ctx.lineTo(x + r + 1, y + r - 1);
      ctx.lineTo(x - r - 1, y + r - 1);
      ctx.closePath();
    } else {
      ctx.moveTo(x, y + r + 2);
      ctx.lineTo(x + r + 1, y - r + 1);
      ctx.lineTo(x - r - 1, y - r + 1);
      ctx.closePath();
    }
    ctx.stroke();
    if (shape === "ring") {
      ctx.fillStyle = T.surface;
      ctx.fill();
      ctx.strokeStyle = T["text-2"];
      ctx.lineWidth = 1.5;
      ctx.stroke();
    } else {
      ctx.fill();
    }
    ctx.fillStyle = shape === "ring" ? T.text : inkOn(fill);
    const dy = shape === "up" ? 2 : shape === "down" ? -2 : 0.5;
    ctx.fillText(m.letter, x, y + dy);
    ctx.restore();
  }

  drawOver(ctx) {
    const L = this.layout;
    if (!L || !this.n) return;
    const T = this.theme;
    const h = this.hover;
    const idx = h ? clamp(h.idx, L.i0, L.i1) : L.i1;
    if (h) {
      const x = crisp(L.X(idx));
      ctx.strokeStyle = withAlpha(T.crosshair, 0.75);
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (const P of L.panes) {
        ctx.moveTo(x, P.top);
        ctx.lineTo(x, P.bottom);
      }
      const P = h.pane != null ? L.panes[h.pane] : null;
      if (P && h.y >= P.plotTop && h.y <= P.plotBottom) {
        ctx.moveTo(L.plotL, crisp(h.y));
        ctx.lineTo(L.plotR, crisp(h.y));
      }
      ctx.stroke();
      // dots on the lines at this bar
      for (const Q of L.panes) {
        for (const s of Q.series) {
          if (!(s.type === "line" || s.type === "area" || s.type === "step")) continue;
          const r = s.vals[idx];
          if (r !== r) continue;
          const yy = Q.y(r * s.k - s.sub);
          if (yy < Q.plotTop || yy > Q.plotBottom) continue;
          ctx.beginPath();
          ctx.arc(L.X(idx), yy, 3.5, 0, Math.PI * 2);
          ctx.fillStyle = s.col;
          ctx.strokeStyle = T.surface;
          ctx.lineWidth = 2;
          ctx.stroke();
          ctx.fill();
        }
      }
      // value label on the y axis
      ctx.font = this.font(11, 600);
      ctx.textBaseline = "middle";
      if (P && h.y >= P.plotTop && h.y <= P.plotBottom) {
        const label = P.valFmt(P.inv(h.y));
        const tw = ctx.measureText(label).width;
        ctx.fillStyle = T.text;
        ctx.beginPath();
        roundedRect(ctx, L.plotR + 1, h.y - 9, Math.max(L.axisW - 2, tw + 10), 18, 3);
        ctx.fill();
        ctx.fillStyle = T.surface;
        ctx.fillText(label, L.plotR + 6, h.y);
      }
      // date label on the time axis
      const last = L.panes[L.panes.length - 1];
      const dl = this.iso ? dateLong(this.dates[idx]) : String(this.dates[idx]);
      const dw = ctx.measureText(dl).width + 12;
      const dx = clamp(L.X(idx) - dw / 2, 0, this.w - dw);
      ctx.fillStyle = T.text;
      ctx.beginPath();
      roundedRect(ctx, dx, last.bottom + 2, dw, 18, 3);
      ctx.fill();
      ctx.fillStyle = T.surface;
      ctx.textAlign = "center";
      ctx.fillText(dl, dx + dw / 2, last.bottom + 11);
      ctx.textAlign = "left";
    }
    for (const P of L.panes) this.drawLegend(ctx, P, idx, L);
  }

  /* ---------- interaction ---------- */

  paneAt(y) {
    const L = this.layout;
    if (!L) return -1;
    return L.panes.findIndex((P) => y >= P.top && y <= P.bottom);
  }

  idxAt(x) {
    const L = this.layout;
    return clamp(Math.floor(L.start + (x - L.plotL) / L.bw), L.i0, L.i1);
  }

  setHover(x, y, fromKeyboard = false) {
    const L = this.layout;
    if (!L || !this.n) return;
    if (x == null) {
      if (this.hover) {
        this.hover = null;
        this.hideTip();
        this.emit("hover", null);
        this.scheduleOver();
      }
      return;
    }
    const idx = fromKeyboard ? x : this.idxAt(x);
    const pane = fromKeyboard ? 0 : this.paneAt(y);
    const changed = !this.hover || this.hover.idx !== idx;
    this.hover = { idx, pane: pane < 0 ? null : pane, y: fromKeyboard ? -1 : y, x: fromKeyboard ? null : x, kb: fromKeyboard };
    this.scheduleOver();
    // markers near the pointer
    let near = null;
    if (!fromKeyboard) {
      for (const hgt of this.markerHits || []) {
        const d = Math.hypot(hgt.x - x, hgt.y - y);
        if (d <= 10 && (!near || d < near.d)) near = { ...hgt, d };
      }
    } else {
      const m = this.markers.find((mk) => mk.idx === idx);
      if (m) near = { m, x: L.X(idx), y: 40 };
    }
    if (near) {
      const m = near.m;
      const rows = [];
      if (m.text) rows.push({ text: m.text });
      this.showTip(`${m.title} · ${this.iso ? dateShort(m.date) : m.date}`, rows, near.x, near.y);
    } else {
      this.hideTip();
    }
    if (changed) {
      const values = {};
      for (const P of L.panes) {
        values[P.def.id] = P.series.map((s) => {
          if (s.type === "candles") return { name: s.name, open: s.o[idx], high: s.h[idx], low: s.l[idx], close: s.c[idx] };
          if (s.type === "band") return { name: s.name, upper: s.upper[idx], lower: s.lower[idx] };
          return { name: s.name, value: s.vals[idx] };
        });
      }
      this.emit("hover", { index: idx, date: this.dates[idx], values });
      if (fromKeyboard) {
        const parts = [];
        for (const P of L.panes) {
          for (const it of this.legendItems(P, idx)) parts.push(it.kind === "date" ? it.text : `${it.name} ${it.value}`.trim());
        }
        this.sr.textContent = parts.join(", ");
      }
    }
  }

  zoomAt(factor, px) {
    const L = this.layout;
    if (!L) return;
    const { start, end } = this.view;
    const len = end - start;
    const nl = clamp(len * factor, Math.min(this.n, 8), this.n);
    const anchor = px == null ? start + len / 2 : start + (px - L.plotL) / L.bw;
    const ratio = clamp((anchor - start) / len, 0, 1);
    const ns = anchor - ratio * nl;
    this.setView(ns, ns + nl, true);
  }

  pan(bars) {
    this.setView(this.view.start + bars, this.view.end + bars, true);
  }

  bindInteraction() {
    const st = this.stage;
    const opts = { passive: false };
    this.listen(st, "wheel", (e) => {
      if (!this.layout || !this.n) return;
      e.preventDefault();
      const p = this.local(e);
      const unit = e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1;
      if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
        this.pan((e.deltaX * unit) / this.layout.bw);
      } else {
        this.zoomAt(Math.exp(clamp(e.deltaY * unit, -400, 400) * 0.0015), p.x);
      }
      this.setHover(p.x, p.y);
    }, opts);
    this.listen(st, "pointerdown", (e) => {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      const p = this.local(e);
      this.pointers.set(e.pointerId, p);
      try {
        st.setPointerCapture(e.pointerId);
      } catch {
        /* synthetic pointers cannot be captured */
      }
      if (this.pointers.size === 1) {
        this.drag = { x: p.x, start: this.view.start, end: this.view.end, moved: false };
        this.setHover(p.x, p.y);
      } else if (this.pointers.size === 2) {
        const [a, b] = [...this.pointers.values()];
        this.pinch = { dist: Math.max(10, Math.abs(a.x - b.x)), mid: (a.x + b.x) / 2, start: this.view.start, end: this.view.end };
        this.drag = null;
      }
    });
    this.listen(st, "pointermove", (e) => {
      const p = this.local(e);
      if (this.pointers.has(e.pointerId)) this.pointers.set(e.pointerId, p);
      const L = this.layout;
      if (!L) return;
      if (this.pinch && this.pointers.size >= 2) {
        const [a, b] = [...this.pointers.values()];
        const dist = Math.max(10, Math.abs(a.x - b.x));
        const len0 = this.pinch.end - this.pinch.start;
        const nl = clamp(len0 * (this.pinch.dist / dist), Math.min(this.n, 8), this.n);
        const anchor = this.pinch.start + (this.pinch.mid - L.plotL) * (len0 / (L.plotR - L.plotL));
        const ratio = clamp((this.pinch.mid - L.plotL) / (L.plotR - L.plotL), 0, 1);
        const mid = (a.x + b.x) / 2;
        const shift = ((mid - this.pinch.mid) / (L.plotR - L.plotL)) * nl;
        const ns = anchor - ratio * nl - shift;
        this.setView(ns, ns + nl, true);
        return;
      }
      if (this.drag && this.pointers.has(e.pointerId)) {
        const dx = p.x - this.drag.x;
        if (!this.drag.moved && Math.abs(dx) < 3) {
          this.setHover(p.x, p.y);
          return;
        }
        this.drag.moved = true;
        st.classList.add("grab");
        const len = this.drag.end - this.drag.start;
        const shift = (-dx / (L.plotR - L.plotL)) * len;
        this.setView(this.drag.start + shift, this.drag.end + shift, true);
        this.setHover(p.x, p.y);
        return;
      }
      this.setHover(p.x, p.y);
    });
    const end = (e) => {
      this.pointers.delete(e.pointerId);
      if (this.pointers.size < 2) this.pinch = null;
      if (this.pointers.size === 1) {
        const [q] = [...this.pointers.values()];
        this.drag = { x: q.x, start: this.view.start, end: this.view.end, moved: true };
      } else if (this.pointers.size === 0) {
        this.drag = null;
        st.classList.remove("grab");
      }
    };
    this.listen(st, "pointerup", end);
    this.listen(st, "pointercancel", end);
    this.listen(st, "pointerleave", (e) => {
      if (e.pointerType === "mouse" && !this.drag) this.setHover(null);
    });
    this.listen(st, "dblclick", () => {
      this.applyPreset(this.defaultPreset, true);
    });
    this.listen(st, "focus", () => {
      if (!this.hover && this.layout) this.setHover(this.layout.i1, 0, true);
    });
    this.listen(st, "blur", () => {
      if (this.hover && this.hover.kb) this.setHover(null);
    });
    this.listen(st, "keydown", (e) => {
      const L = this.layout;
      if (!L) return;
      const len = this.view.end - this.view.start;
      let handled = true;
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        const dir = e.key === "ArrowLeft" ? -1 : 1;
        if (e.shiftKey) {
          const cur = this.hover ? this.hover.idx : L.i1;
          let next = clamp(cur + dir, 0, this.n - 1);
          if (next < L.i0) this.pan(next - L.i0);
          if (next > L.i1) this.pan(next - L.i1);
          this.setHover(next, 0, true);
        } else {
          this.pan(dir * Math.max(1, len * 0.1));
          if (this.hover && this.hover.kb) {
            requestAnimationFrame(() => this.layout && this.setHover(clamp(this.hover ? this.hover.idx : this.layout.i1, this.layout.i0, this.layout.i1), 0, true));
          }
        }
      } else if (e.key === "+" || e.key === "=" || e.key === "ArrowUp") {
        this.zoomAt(0.8, null);
      } else if (e.key === "-" || e.key === "_" || e.key === "ArrowDown") {
        this.zoomAt(1.25, null);
      } else if (e.key === "Home") {
        this.setView(0, len, true);
      } else if (e.key === "End") {
        this.setView(this.n - len, this.n, true);
      } else if (e.key === "Escape") {
        this.setHover(null);
      } else if (e.key === "0") {
        this.applyPreset(this.defaultPreset, true);
      } else handled = false;
      if (handled) e.preventDefault();
    });
  }

  /* ---------- table ---------- */

  tableData() {
    if (!this.n) return { columns: ["Data"], rows: [] };
    const [i0, i1] = this.layout ? [this.layout.i0, this.layout.i1] : this.visible();
    const cols = ["Data"];
    const getters = [];
    for (const def of this.paneDefs) {
      const pd = this.paneData[def.id];
      if (!pd) continue;
      const f = toFormatter(pd.format, null) || ((v) => formatNumber(v, autoDigits(v)));
      for (const s of pd.series) {
        if (s.type === "candles") {
          cols.push("Apertura", "Massimo", "Minimo", "Chiusura");
          getters.push((i) => f(s.o[i]), (i) => f(s.h[i]), (i) => f(s.l[i]), (i) => f(s.c[i]));
        } else if (s.type === "band") {
          cols.push(`${s.name} (inf.)`, `${s.name} (sup.)`);
          getters.push((i) => f(s.lower[i]), (i) => f(s.upper[i]));
        } else {
          cols.push(s.name);
          const ff = s.type === "bars" && !pd.format ? (v) => formatNumber(v, 0) : f;
          getters.push((i) => ff(s.vals[i]));
        }
      }
    }
    const MAXROWS = 400;
    const rows = [];
    for (let i = i1; i >= i0 && rows.length < MAXROWS; i--) {
      rows.push([this.iso ? dateShort(this.dates[i]) : this.dates[i], ...getters.map((g) => g(i))]);
    }
    const total = i1 - i0 + 1;
    const note = total > MAXROWS
      ? `Periodo visibile: ${formatNumber(total, 0)} sedute. La tabella mostra le ${MAXROWS} più recenti; restringi il periodo per vedere le altre.`
      : `Periodo visibile: ${formatNumber(total, 0)} sedute, dalla più recente.`;
    return { columns: cols, rows, note };
  }

  toPNG(title) {
    return super.toPNG(title);
  }
}

function lowerBound(arr, v) {
  let lo = 0, hi = arr.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (arr[mid] < v) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}
function upperBound(arr, v) {
  let lo = 0, hi = arr.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (arr[mid] <= v) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

/* ------------------------------------------------------------------ */
/* line(): several series over dates (a thin wrapper around TimeChart) */
/* ------------------------------------------------------------------ */

function alignSeries(series) {
  const all = new Set();
  for (const s of series) for (const d of s.dates || []) all.add(String(d).slice(0, 10));
  const dates = [...all].sort();
  const pos = new Map(dates.map((d, i) => [d, i]));
  const aligned = series.map((s) => {
    const vals = new Array(dates.length).fill(null);
    (s.dates || []).forEach((d, i) => {
      const v = s.values ? s.values[i] : null;
      vals[pos.get(String(d).slice(0, 10))] = v;
    });
    return vals;
  });
  return { dates, aligned };
}

function wrapTime(chart, toData) {
  return {
    root: chart.root,
    chart,
    update(d) {
      chart.setData(toData(d));
      return this;
    },
    destroy() {
      chart.destroy();
    },
    on(type, cb) {
      chart.on(type, cb);
      return this;
    },
    setRange: (a, b) => chart.setRange(a, b),
    setPreset: (p) => chart.setPreset(p),
    setScale: (s) => chart.setScale(s),
    setMode: (m) => chart.setMode(m),
    toPNG: (t) => chart.toPNG(t),
    drawNow: () => chart.drawNow(),
  };
}

export function line(container, opts = {}) {
  let cur = { ...opts };
  const chart = new TimeChart(container, {
    height: opts.height || 280,
    panes: [{ id: "main", weight: 1 }],
    presets: opts.presets ?? "auto",
    preset: opts.preset,
    scale: opts.scale,
    label: opts.label || opts.title || "Grafico a linee",
    title: opts.title,
  });
  const toData = (d) => {
    cur = { ...cur, ...(d || {}) };
    const series = cur.series || [];
    const { dates, aligned } = alignSeries(series);
    const many = series.length > 1;
    return {
      dates,
      panes: {
        main: {
          series: series.map((s, i) => ({
            type: cur.area && !many ? "area" : s.type || "line",
            values: aligned[i],
            name: s.name || `Serie ${i + 1}`,
            color: s.color,
            width: s.width || 2,
            dash: s.dash,
            base: cur.baseline,
          })),
          guides: cur.baseline != null ? [{ value: cur.baseline, label: "" }] : [],
          format: cur.yFormat,
          range: cur.range || null,
        },
      },
      markers: (cur.markers || []).map((m) => ({ ...m, pane: "main" })),
    };
  };
  chart.setData(toData());
  if (cur.scale) chart.setScale(cur.scale);
  return wrapTime(chart, toData);
}

/* ------------------------------------------------------------------ */
/* fan(): percentile bands with a median line                          */
/* ------------------------------------------------------------------ */

export function fan(container, opts = {}) {
  let cur = { ...opts };
  const chart = new TimeChart(container, {
    height: opts.height || 300,
    panes: [{ id: "main", weight: 1 }],
    presets: opts.presets ?? false,
    label: opts.label || opts.title || "Ventaglio di scenari: fasce di percentili con la mediana",
    title: opts.title,
  });
  const toData = (d) => {
    cur = { ...cur, ...(d || {}) };
    const bands = cur.bands || [];
    const series = bands.map((b, i) => ({
      type: "band",
      upper: b.upper,
      lower: b.lower,
      name: b.name || (bands.length === 2 ? (i === 0 ? "Fascia ampia" : "Fascia centrale") : `Fascia ${i + 1}`),
      color: b.color || cur.color || "s1",
      opacity: 0.1 + 0.1 * i,
      edges: false,
    }));
    if (cur.median) series.push({ type: "line", values: cur.median, name: cur.medianName || "Mediana", color: cur.color || "s1", width: 2 });
    (cur.lines || []).forEach((l, i) => series.push({
      type: "line", values: l.values, name: l.name || `Linea ${i + 1}`, color: l.color || "s" + (i + 2), width: l.width || 1.5, dash: l.dash,
    }));
    return {
      dates: cur.dates || [],
      panes: { main: { series, format: cur.yFormat, guides: cur.baseline != null ? [cur.baseline] : [] } },
    };
  };
  chart.setData(toData());
  return wrapTime(chart, toData);
}

/* ------------------------------------------------------------------ */
/* Shared helpers for the category and numeric charts                  */
/* ------------------------------------------------------------------ */

function linScale(d0, d1, r0, r1) {
  const k = d1 === d0 ? 0 : (r1 - r0) / (d1 - d0);
  const f = (v) => r0 + (v - d0) * k;
  f.inv = (p) => (k === 0 ? d0 : d0 + (p - r0) / k);
  return f;
}

function drawHGrid(ctx, T, ticks, Y, x0, x1) {
  ctx.strokeStyle = T.grid;
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (const v of ticks) {
    const y = crisp(Y(v));
    ctx.moveTo(x0, y);
    ctx.lineTo(x1, y);
  }
  ctx.stroke();
}

function drawVGrid(ctx, T, ticks, X, y0, y1) {
  ctx.strokeStyle = T.grid;
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (const v of ticks) {
    const x = crisp(X(v));
    ctx.moveTo(x, y0);
    ctx.lineTo(x, y1);
  }
  ctx.stroke();
}

/* ------------------------------------------------------------------ */
/* bars()                                                              */
/* ------------------------------------------------------------------ */

class BarsChart extends ChartBase {
  constructor(container, opts) {
    super(container, opts, "bars", opts.label || opts.title || "Grafico a barre");
    this.prepare();
    this.bindHover();
  }

  prepare() {
    const o = this.opts;
    this.cats = (o.categories || []).map(String);
    this.series = (o.series || []).map((s, i) => ({
      name: s.name || `Serie ${i + 1}`,
      values: this.cats.map((_, j) => numOrNaN(s.values ? s.values[j] : null)),
      colorSpec: s.color || "s" + (i + 1),
    }));
    this.fmt = toFormatter(o.yFormat, null);
    this.onTheme();
  }

  onTheme() {
    for (const s of this.series || []) s.col = this.color(s.colorSpec, this.theme.s1);
    this.setLegend((this.series || []).map((s) => ({ name: s.name, color: s.col, key: "rect" })));
  }

  computeHeight() {
    const o = this.opts;
    if (o.height) return o.height;
    if (o.horizontal) {
      const ns = o.stacked ? 1 : Math.max(1, (o.series || []).length);
      return (o.categories || []).length * (ns > 1 ? ns * 12 + 14 : 26) + 40;
    }
    return 260;
  }

  extent() {
    let lo = 0, hi = 0;
    const o = this.opts;
    this.cats.forEach((_, j) => {
      if (o.stacked) {
        let p = 0, n = 0;
        for (const s of this.series) {
          const v = s.values[j];
          if (v === v) v >= 0 ? (p += v) : (n += v);
        }
        hi = Math.max(hi, p);
        lo = Math.min(lo, n);
      } else {
        for (const s of this.series) {
          const v = s.values[j];
          if (v === v) {
            hi = Math.max(hi, v);
            lo = Math.min(lo, v);
          }
        }
      }
    });
    if (lo === hi) hi = lo + 1;
    return [lo, hi];
  }

  drawBase(ctx) {
    const T = this.theme, W = this.w, H = this.h, o = this.opts;
    ctx.fillStyle = T.surface;
    ctx.fillRect(0, 0, W, H);
    this.geo = [];
    if (!this.cats.length || !this.series.length) {
      ctx.font = this.font(13);
      ctx.fillStyle = T.muted;
      ctx.fillText("Nessun dato da mostrare", 8, 20);
      return;
    }
    const horizontal = !!o.horizontal;
    const [lo0, hi0] = this.extent();
    const valueLen = horizontal ? W * 0.6 : H - 40;
    const count = Math.max(2, Math.floor(valueLen / (horizontal ? 80 : 40)));
    // the value axis always ends on a round tick beyond the longest bar
    const step = niceTicks(lo0, hi0, count).step;
    const lo = Math.floor(lo0 / step - 1e-9) * step, hi = Math.ceil(hi0 / step - 1e-9) * step;
    const ticks = niceTicks(lo, hi, count).ticks;
    const tf = this.fmt || tickFormatter(step, Math.max(Math.abs(lo), Math.abs(hi)));
    const vf = this.fmt || ((v) => formatNumber(v, Math.max(decimalsFor(step), autoDigits(v) > 2 ? 2 : decimalsFor(step))));
    this.vf = vf;
    const signed = lo < 0;
    const label = (v) => (signed ? withSign(vf(v), v) : vf(v));
    ctx.font = this.font(11);
    const ns = this.series.length;
    const nc = this.cats.length;
    const showValues = !o.stacked && ns === 1 && nc <= 16 && o.values !== false;

    if (!horizontal) {
      const axisW = Math.ceil(Math.max(...ticks.map((t) => ctx.measureText(tf(t)).width))) + 10;
      const plot = { l: axisW + 4, r: W - 6, t: showValues ? 18 : 8, b: H - 24 };
      const Y = linScale(lo, hi, plot.b, plot.t);
      drawHGrid(ctx, T, ticks, Y, plot.l, plot.r);
      ctx.fillStyle = T.muted;
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      for (const t of ticks) ctx.fillText(tf(t), plot.l - 8, Y(t));
      const band = (plot.r - plot.l) / nc;
      const zero = Y(0);
      for (let j = 0; j < nc; j++) {
        const bx = plot.l + j * band;
        this.geo.push({ j, x0: bx, x1: bx + band, y0: plot.t, y1: plot.b, cx: bx + band / 2 });
        if (o.stacked) {
          const bwid = Math.min(24, band * 0.7);
          const x = bx + (band - bwid) / 2;
          this.drawStack(ctx, j, x, bwid, Y, false);
        } else {
          const gapW = 2;
          const bwid = Math.max(1, Math.min(24, (band * 0.8 - (ns - 1) * gapW) / ns));
          const gw = ns * bwid + (ns - 1) * gapW;
          let x = bx + (band - gw) / 2;
          for (const s of this.series) {
            const v = s.values[j];
            if (v === v && v !== 0) {
              const y = Y(v);
              const r = Math.min(4, bwid / 2, Math.abs(y - zero));
              ctx.fillStyle = s.col;
              ctx.beginPath();
              if (v > 0) roundedRect(ctx, x, y, bwid, zero - y, [r, r, 0, 0]);
              else roundedRect(ctx, x, zero, bwid, y - zero, [0, 0, r, r]);
              ctx.fill();
              if (showValues) {
                ctx.font = this.font(11, 600);
                const txt = label(v);
                if (ctx.measureText(txt).width <= band - 2) {
                  ctx.fillStyle = T["text-2"];
                  ctx.textAlign = "center";
                  ctx.textBaseline = v > 0 ? "bottom" : "top";
                  ctx.fillText(txt, x + bwid / 2, v > 0 ? y - 3 : y + 3);
                }
                ctx.font = this.font(11);
              }
            }
            x += bwid + gapW;
          }
        }
      }
      ctx.strokeStyle = T.axis;
      ctx.beginPath();
      ctx.moveTo(plot.l, crisp(zero));
      ctx.lineTo(plot.r, crisp(zero));
      ctx.stroke();
      // category labels, thinned when they would overlap
      ctx.font = this.font(11);
      ctx.fillStyle = T["text-2"];
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      const widest = Math.max(...this.cats.map((c) => ctx.measureText(c).width));
      let every = 1;
      while (every < nc && (widest + 8) > band * every && every < 12) every++;
      const maxW = band * every - 6;
      for (let j = 0; j < nc; j += every) {
        const txt = fitText(ctx, this.cats[j], Math.min(maxW, W - 4));
        const tw = ctx.measureText(txt).width;
        ctx.fillText(txt, clamp(plot.l + j * band + band / 2, tw / 2 + 1, W - tw / 2 - 1), plot.b + 6);
      }
      ctx.textAlign = "left";
      this.plot = plot;
      return;
    }

    // horizontal
    ctx.font = this.font(12);
    const labW = Math.min(W * 0.38, Math.ceil(Math.max(...this.cats.map((c) => ctx.measureText(c).width))) + 10);
    ctx.font = this.font(11, 600);
    const valW = showValues ? Math.ceil(Math.max(...this.series[0].values.map((v) => ctx.measureText(label(v)).width))) + 8 : 8;
    const plot = { l: labW + 6, r: W - valW - 4, t: 4, b: H - 22 };
    const X = linScale(lo, hi, plot.l, plot.r);
    const xt = niceTicks(lo, hi, Math.max(2, Math.floor((plot.r - plot.l) / 80))).ticks;
    drawVGrid(ctx, T, xt, X, plot.t, plot.b);
    ctx.font = this.font(11);
    ctx.fillStyle = T.muted;
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    let lastR = -Infinity;
    for (const t of xt) {
      const s = tf(t);
      const w = ctx.measureText(s).width;
      const cx = clamp(X(t), w / 2 + 1, W - w / 2 - 1);
      if (cx - w / 2 < lastR + 6) continue;
      ctx.fillText(s, cx, plot.b + 6);
      lastR = cx + w / 2;
    }
    const band = (plot.b - plot.t) / nc;
    const zero = X(0);
    for (let j = 0; j < nc; j++) {
      const by = plot.t + j * band;
      this.geo.push({ j, x0: 0, x1: W, y0: by, y1: by + band, cy: by + band / 2 });
      ctx.font = this.font(12);
      ctx.fillStyle = T.text;
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      ctx.fillText(fitText(ctx, this.cats[j], labW - 6), labW, by + band / 2);
      if (o.stacked) {
        const bh = Math.min(24, band * 0.7);
        this.drawStack(ctx, j, by + (band - bh) / 2, bh, X, true);
      } else {
        const gapW = 2;
        const bh = Math.max(1, Math.min(24, (band * 0.8 - (ns - 1) * gapW) / ns));
        const gh = ns * bh + (ns - 1) * gapW;
        let y = by + (band - gh) / 2;
        for (const s of this.series) {
          const v = s.values[j];
          if (v === v && v !== 0) {
            const x = X(v);
            const r = Math.min(4, bh / 2, Math.abs(x - zero));
            ctx.fillStyle = s.col;
            ctx.beginPath();
            if (v > 0) roundedRect(ctx, zero, y, x - zero, bh, [0, r, r, 0]);
            else roundedRect(ctx, x, y, zero - x, bh, [r, 0, 0, r]);
            ctx.fill();
          }
          if (showValues && v === v) {
            ctx.font = this.font(11, 600);
            ctx.fillStyle = T["text-2"];
            ctx.textBaseline = "middle";
            const txt = label(v);
            if (v >= 0) {
              ctx.textAlign = "left";
              ctx.fillText(txt, Math.max(X(v), zero) + 4, y + bh / 2);
            } else {
              const tw = ctx.measureText(txt).width;
              const inside = X(v) - 4 - tw >= plot.l;
              ctx.textAlign = inside ? "right" : "left";
              ctx.fillText(txt, inside ? X(v) - 4 : zero + 4, y + bh / 2);
            }
          }
          y += bh + gapW;
        }
      }
    }
    ctx.strokeStyle = T.axis;
    ctx.beginPath();
    ctx.moveTo(crisp(zero), plot.t);
    ctx.lineTo(crisp(zero), plot.b);
    ctx.stroke();
    ctx.textAlign = "left";
    this.plot = plot;
  }

  /** One stacked bar: positive segments up from zero, negative ones down, 2px surface gaps between them. */
  drawStack(ctx, j, pos, thick, S, horizontal) {
    const segs = this.series.map((s) => ({ s, v: s.values[j] })).filter((x) => x.v === x.v && x.v !== 0);
    const lastPos = segs.filter((x) => x.v > 0).pop();
    const lastNeg = segs.filter((x) => x.v < 0).pop();
    let p = 0, n = 0;
    for (const seg of segs) {
      const from = seg.v > 0 ? p : n;
      const to = from + seg.v;
      if (seg.v > 0) p = to;
      else n = to;
      let a = S(from), b = S(to);
      const outer = seg === lastPos || seg === lastNeg;
      const r = outer ? Math.min(4, thick / 2, Math.abs(b - a) / 2) : 0;
      // the gap: shrink by 1px at each joint that is not the baseline
      if (from !== 0) a += (b > a ? 1 : -1);
      if (!outer) b += (b > a ? -1 : 1);
      ctx.fillStyle = seg.s.col;
      ctx.beginPath();
      if (!horizontal) {
        const y = Math.min(a, b), hgt = Math.abs(b - a);
        const up = seg.v > 0;
        roundedRect(ctx, pos, y, thick, hgt, up ? [r, r, 0, 0] : [0, 0, r, r]);
      } else {
        const x = Math.min(a, b), wid = Math.abs(b - a);
        const right = seg.v > 0;
        roundedRect(ctx, x, pos, wid, thick, right ? [0, r, r, 0] : [r, 0, 0, r]);
      }
      ctx.fill();
    }
  }

  hitTest(x, y) {
    const g = (this.geo || []).find((q) => x >= q.x0 && x < q.x1 && y >= q.y0 - 4 && y < q.y1 + 4);
    return g ? this.hitFor(g) : null;
  }

  hitFor(g) {
    const j = g.j;
    const signed = this.series.some((s) => s.values.some((v) => v < 0));
    const rows = this.series.map((s) => {
      const v = s.values[j];
      const arrow = signed && v === v ? (v > 0 ? "▲ " : v < 0 ? "▼ " : "") : "";
      return { value: v === v ? arrow + (signed ? withSign(this.vf(v), v) : this.vf(v)) : NA, name: this.series.length > 1 ? s.name : "", color: s.col, key: "rect" };
    });
    if (this.opts.stacked && this.series.length > 1) {
      const tot = this.series.reduce((a, s) => a + (s.values[j] === s.values[j] ? s.values[j] : 0), 0);
      rows.push({ value: this.vf(tot), name: "Totale" });
    }
    return { key: j, title: this.cats[j], rows, x: g.cx ?? this.w / 2, y: g.cy ?? (g.y0 + 20), g };
  }

  keyHit(cur, dx, dy) {
    const nc = this.cats.length;
    if (!nc || !this.geo) return null;
    const step = this.opts.horizontal ? dy : dx;
    const j = cur ? clamp(cur.key + step, 0, nc - 1) : 0;
    return this.hitFor(this.geo[j]);
  }

  drawOver(ctx) {
    const h = this.hit;
    if (!h || !h.g) return;
    const g = h.g;
    ctx.fillStyle = withAlpha(this.theme.text, 0.06);
    ctx.fillRect(g.x0, g.y0, g.x1 - g.x0, g.y1 - g.y0);
  }

  tableData() {
    return {
      columns: ["Categoria", ...this.series.map((s) => s.name)],
      rows: this.cats.map((c, j) => [c, ...this.series.map((s) => (this.vf || FORMATS.num)(s.values[j]))]),
    };
  }
}

export function bars(container, opts = {}) {
  return new BarsChart(container, opts);
}

/* ------------------------------------------------------------------ */
/* scatter()                                                           */
/* ------------------------------------------------------------------ */

class ScatterChart extends ChartBase {
  constructor(container, opts) {
    super(container, opts, "scatter", opts.label || opts.title || "Grafico a dispersione");
    this.prepare();
    this.bindHover();
  }

  prepare() {
    const o = this.opts;
    this.points = (o.points || []).map((p, i) => ({ ...p, x: +p.x, y: +p.y, i })).filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y));
    this.groups = [];
    for (const p of this.points) {
      const g = p.group == null ? "" : String(p.group);
      if (!this.groups.includes(g)) this.groups.push(g);
    }
    this.lines = (o.lines || []).map((l, i) => {
      const pts = l.points || (l.x || []).map((x, k) => ({ x, y: l.y[k] }));
      return { name: l.name || `Linea ${i + 1}`, pts: pts.map((p) => ({ x: +p.x, y: +p.y })).filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y)), colorSpec: l.color, dash: l.dash };
    });
    const hl = o.highlight || [];
    this.highlights = hl.map((h) => {
      if (typeof h === "number") return this.points[h];
      if (typeof h === "string") return this.points.find((p) => p.label === h);
      if (h && Number.isFinite(+h.x) && Number.isFinite(+h.y)) return { ...h, x: +h.x, y: +h.y, hl: true };
      return null;
    }).filter(Boolean);
    this.xf = toFormatter(o.xFormat, FORMATS.num);
    this.yf = toFormatter(o.yFormat, FORMATS.num);
    this.onTheme();
  }

  onTheme() {
    const T = this.theme;
    this.groupCol = new Map(this.groups.map((g, i) => [g, this.slot(i)]));
    let k = this.groups.length;
    for (const l of this.lines || []) l.col = this.color(l.colorSpec, this.slot(k++));
    const items = [];
    for (const g of this.groups) items.push({ name: g || "Punti", color: this.groupCol.get(g), key: "dot" });
    for (const l of this.lines || []) items.push({ name: l.name, color: l.col, key: l.dash ? "dash" : "line" });
    if ((this.highlights || []).some((h) => h.hl)) items.push({ name: "Punti evidenziati", color: T.text, key: "dot" });
    this.setLegend(items);
  }

  computeHeight(w) {
    return this.opts.height || clamp(Math.round(w * 0.62), 260, 420);
  }

  drawBase(ctx) {
    const T = this.theme, W = this.w, H = this.h, o = this.opts;
    ctx.fillStyle = T.surface;
    ctx.fillRect(0, 0, W, H);
    const all = [...this.points, ...this.highlights, ...this.lines.flatMap((l) => l.pts)];
    if (!all.length) {
      ctx.font = this.font(13);
      ctx.fillStyle = T.muted;
      ctx.fillText("Nessun dato da mostrare", 8, 20);
      return;
    }
    let x0 = Math.min(...all.map((p) => p.x)), x1 = Math.max(...all.map((p) => p.x));
    let y0 = Math.min(...all.map((p) => p.y)), y1 = Math.max(...all.map((p) => p.y));
    const px = (x1 - x0) * 0.06 || Math.abs(x0) * 0.1 || 1, py = (y1 - y0) * 0.08 || Math.abs(y0) * 0.1 || 1;
    x0 -= px; x1 += px; y0 -= py; y1 += py;
    const yt = niceTicks(y0, y1, Math.max(3, Math.floor(H / 60))).ticks;
    ctx.font = this.font(11);
    const axisW = Math.ceil(Math.max(...yt.map((t) => ctx.measureText(this.yf(t)).width))) + 10;
    const plot = { l: axisW + 4, r: W - 10, t: o.yLabel ? 22 : 8, b: H - (o.xLabel ? 40 : 24) };
    const xt = niceTicks(x0, x1, Math.max(2, Math.floor((plot.r - plot.l) / 80))).ticks;
    const X = linScale(x0, x1, plot.l, plot.r), Y = linScale(y0, y1, plot.b, plot.t);
    this.X = X;
    this.Y = Y;
    this.plot = plot;
    drawHGrid(ctx, T, yt.filter((t) => Y(t) >= plot.t && Y(t) <= plot.b), Y, plot.l, plot.r);
    drawVGrid(ctx, T, xt.filter((t) => X(t) >= plot.l && X(t) <= plot.r), X, plot.t, plot.b);
    ctx.strokeStyle = T.axis;
    ctx.beginPath();
    ctx.moveTo(plot.l, crisp(plot.b));
    ctx.lineTo(plot.r, crisp(plot.b));
    ctx.moveTo(crisp(plot.l), plot.t);
    ctx.lineTo(crisp(plot.l), plot.b);
    ctx.stroke();
    ctx.fillStyle = T.muted;
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (const t of yt) if (Y(t) >= plot.t - 1 && Y(t) <= plot.b + 1) ctx.fillText(this.yf(t), plot.l - 7, Y(t));
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    let lastR = -Infinity;
    for (const t of xt) {
      if (X(t) < plot.l - 1 || X(t) > plot.r + 1) continue;
      const s = this.xf(t);
      const w = ctx.measureText(s).width;
      const cx = clamp(X(t), w / 2 + 1, W - w / 2 - 1);
      if (cx - w / 2 < lastR + 6) continue;
      ctx.fillText(s, cx, plot.b + 6);
      lastR = cx + w / 2;
    }
    ctx.fillStyle = T["text-2"];
    if (o.xLabel) {
      ctx.textAlign = "right";
      ctx.fillText(o.xLabel, plot.r, plot.b + 23);
    }
    if (o.yLabel) {
      ctx.textAlign = "left";
      ctx.textBaseline = "top";
      ctx.fillText(o.yLabel, 2, 2);
    }
    ctx.textAlign = "left";
    // lines under the points
    for (const l of this.lines) {
      if (l.pts.length < 2) continue;
      ctx.save();
      ctx.strokeStyle = l.col;
      ctx.lineWidth = 2;
      ctx.lineJoin = "round";
      if (l.dash) ctx.setLineDash(Array.isArray(l.dash) ? l.dash : [5, 4]);
      ctx.beginPath();
      l.pts.forEach((p, i) => (i ? ctx.lineTo(X(p.x), Y(p.y)) : ctx.moveTo(X(p.x), Y(p.y))));
      ctx.stroke();
      ctx.restore();
    }
    // points
    const groupSize = new Map();
    for (const p of this.points) {
      const g = p.group == null ? "" : String(p.group);
      groupSize.set(g, (groupSize.get(g) || 0) + 1);
    }
    const maxSize = Math.max(0, ...this.points.map((p) => +p.size || 0));
    let dense = false;
    const radius = (p) => (maxSize > 0 && +p.size > 0 ? 3 + 7 * Math.sqrt(+p.size / maxSize) : dense ? 2.5 : 4);
    // big clouds first (small translucent dots), then the small groups on top with full marks
    const order = [...this.groups].sort((a, b) => groupSize.get(b) - groupSize.get(a));
    for (const g of order) {
      dense = groupSize.get(g) > 300;
      const col = this.groupCol.get(g);
      ctx.fillStyle = dense ? withAlpha(col, 0.55) : col;
      ctx.strokeStyle = T.surface;
      ctx.lineWidth = 2;
      for (const p of this.points) {
        if ((p.group == null ? "" : String(p.group)) !== g) continue;
        ctx.beginPath();
        ctx.arc(X(p.x), Y(p.y), radius(p), 0, Math.PI * 2);
        if (!dense) ctx.stroke();
        ctx.fill();
      }
    }
    // highlighted points with their labels
    const boxes = [];
    ctx.font = this.font(12, 600);
    for (const h of this.highlights) {
      const x = X(h.x), y = Y(h.y);
      const col = h.hl ? T.text : this.groupCol.get(h.group == null ? "" : String(h.group)) || T.text;
      ctx.beginPath();
      ctx.arc(x, y, 6, 0, Math.PI * 2);
      ctx.fillStyle = col;
      ctx.strokeStyle = T.surface;
      ctx.lineWidth = 2.5;
      ctx.stroke();
      ctx.fill();
      ctx.beginPath();
      ctx.arc(x, y, 8.5, 0, Math.PI * 2);
      ctx.strokeStyle = T.text;
      ctx.lineWidth = 1.25;
      ctx.stroke();
      boxes.push({ x0: x - 9, x1: x + 9, y0: y - 9, y1: y + 9 });
    }
    ctx.textBaseline = "middle";
    for (const h of this.highlights) {
      if (!h.label) continue;
      const x = X(h.x), y = Y(h.y);
      const w = ctx.measureText(h.label).width;
      const cands = [[x + 12, y, "left"], [x - 12, y, "right"], [x, y - 16, "center"], [x, y + 16, "center"]];
      for (const [cx, cy, al] of cands) {
        const bx0 = al === "left" ? cx : al === "right" ? cx - w : cx - w / 2;
        const box = { x0: bx0 - 2, x1: bx0 + w + 2, y0: cy - 8, y1: cy + 8 };
        if (box.x0 < plot.l || box.x1 > plot.r || box.y0 < plot.t || box.y1 > plot.b) continue;
        if (boxes.some((b) => !(box.x1 < b.x0 || box.x0 > b.x1 || box.y1 < b.y0 || box.y0 > b.y1))) continue;
        ctx.fillStyle = withAlpha(T.surface, 0.85);
        ctx.fillRect(box.x0, box.y0 + 1, box.x1 - box.x0, 14);
        ctx.fillStyle = T.text;
        ctx.textAlign = al;
        ctx.fillText(h.label, cx, cy);
        boxes.push(box);
        break;
      }
    }
    ctx.textAlign = "left";
  }

  hitFor(p) {
    const o = this.opts;
    return {
      key: p.i ?? `h${p.x},${p.y}`,
      title: p.label || p.group || "Punto",
      rows: [
        ...(p.label && p.group ? [{ text: String(p.group) }] : []),
        { value: this.xf(p.x), name: o.xLabel || "x" },
        { value: this.yf(p.y), name: o.yLabel || "y" },
      ],
      x: this.X(p.x),
      y: this.Y(p.y),
      p,
    };
  }

  hitTest(x, y) {
    if (!this.X) return null;
    let best = null, bd = 24 * 24;
    for (const p of [...this.highlights, ...this.points]) {
      const dx = this.X(p.x) - x, dy = this.Y(p.y) - y;
      const d = dx * dx + dy * dy;
      if (d < bd) {
        bd = d;
        best = p;
      }
    }
    return best ? this.hitFor(best) : null;
  }

  keyHit(cur, dx, dy) {
    const list = [...this.highlights, ...this.points];
    if (!list.length || !this.X) return null;
    let k = cur ? list.indexOf(cur.p) : -1;
    k = clamp(k + (dx || dy), 0, list.length - 1);
    return this.hitFor(list[k]);
  }

  drawOver(ctx) {
    const h = this.hit;
    if (!h || !h.p) return;
    ctx.beginPath();
    ctx.arc(h.x, h.y, 9, 0, Math.PI * 2);
    ctx.strokeStyle = this.theme.text;
    ctx.lineWidth = 2;
    ctx.stroke();
  }

  tableData() {
    const o = this.opts;
    const rows = [...this.highlights.filter((h) => h.hl), ...this.points].slice(0, 1000)
      .map((p) => [p.label || "", p.group || "", this.xf(p.x), this.yf(p.y)]);
    const note = this.points.length > 1000 ? `Mostrati 1.000 punti su ${formatNumber(this.points.length, 0)}.` : "";
    return { columns: ["Etichetta", "Gruppo", o.xLabel || "x", o.yLabel || "y"], rows, note };
  }
}

export function scatter(container, opts = {}) {
  return new ScatterChart(container, opts);
}

/* ------------------------------------------------------------------ */
/* heatmap()                                                           */
/* ------------------------------------------------------------------ */

class HeatmapChart extends ChartBase {
  constructor(container, opts) {
    super(container, opts, "heatmap", opts.label || opts.title || "Mappa di calore");
    this.prepare();
    this.bindHover();
  }

  prepare() {
    const o = this.opts;
    this.rows = (o.rows || []).map(String);
    this.cols = (o.columns || []).map(String);
    this.vals = this.rows.map((_, r) => this.cols.map((__, c) => numOrNaN(o.values && o.values[r] ? o.values[r][c] : null)));
    const flat = this.vals.flat().filter((v) => v === v);
    const diverging = o.scale !== "sequential";
    let mn = o.min ?? (flat.length ? Math.min(...flat) : 0);
    let mx = o.max ?? (flat.length ? Math.max(...flat) : 1);
    if (diverging && o.min == null && o.max == null) {
      const m = Math.max(Math.abs(mn), Math.abs(mx)) || 1;
      mn = -m;
      mx = m;
    }
    if (mx === mn) mx = mn + 1;
    this.min = mn;
    this.max = mx;
    this.diverging = diverging;
    this.fmt = toFormatter(o.format, (v) => formatNumber(v, 2));
  }

  computeHeight(w) {
    if (this.opts.height) return this.opts.height;
    const head = this.headH(w);
    return head + this.rows.length * this.cellH() + 42;
  }

  cellH() {
    return this.opts.cellHeight || 26;
  }

  measure(w) {
    const c = (this._mctx ||= document.createElement("canvas").getContext("2d"));
    c.font = this.font(12);
    const rowW = Math.min(w * 0.3, Math.ceil(Math.max(0, ...this.rows.map((r) => c.measureText(r).width))) + 10);
    c.font = this.font(11);
    const colW = Math.max(0, ...this.cols.map((s) => c.measureText(s).width));
    const nc = Math.max(1, this.cols.length);
    let cw = (w - rowW - 4) / nc;
    const rotate = colW + 6 > cw;
    if (rotate) {
      // rotated labels lean to the right: leave room for the last one
      const lastW = Math.min(110, c.measureText(this.cols[this.cols.length - 1] || "").width);
      const extra = Math.max(0, lastW * 0.72 + 4 - cw / 2);
      cw = (w - rowW - 4 - extra) / nc;
    }
    return { rowW, colW, cw, rotate };
  }

  headH(w) {
    const m = this.measure(w || this.w || 600);
    return m.rotate ? Math.min(90, Math.ceil(m.colW * 0.72) + 14) : 20;
  }

  colorFor(v) {
    const T = this.theme;
    if (v !== v) return T["surface-2"];
    const t = clamp((v - this.min) / (this.max - this.min), 0, 1);
    if (this.diverging) {
      return t < 0.5 ? mix(T["div-neg"], T["div-mid"], t * 2) : mix(T["div-mid"], T["div-pos"], (t - 0.5) * 2);
    }
    const stops = [T["seq-1"], T["seq-2"], T["seq-3"], T["seq-4"], T["seq-5"]];
    const u = t * (stops.length - 1);
    const k = Math.min(stops.length - 2, Math.floor(u));
    return mix(stops[k], stops[k + 1], u - k);
  }

  drawBase(ctx) {
    const T = this.theme, W = this.w, H = this.h;
    ctx.fillStyle = T.surface;
    ctx.fillRect(0, 0, W, H);
    if (!this.rows.length || !this.cols.length) {
      ctx.font = this.font(13);
      ctx.fillStyle = T.muted;
      ctx.fillText("Nessun dato da mostrare", 8, 20);
      return;
    }
    const m = this.measure(W);
    const head = this.headH(W);
    const ch = this.opts.height ? Math.max(12, (H - head - 42) / this.rows.length) : this.cellH();
    const cw = m.cw;
    const gx = m.rowW + 4, gy = head;
    this.grid = { gx, gy, cw, ch };
    // column labels
    ctx.font = this.font(11);
    ctx.fillStyle = T["text-2"];
    if (!m.rotate) {
      ctx.textAlign = "center";
      ctx.textBaseline = "bottom";
      this.cols.forEach((c, j) => ctx.fillText(c, gx + j * cw + cw / 2, gy - 5));
    } else {
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      this.cols.forEach((c, j) => {
        ctx.save();
        ctx.translate(gx + j * cw + cw / 2, gy - 6);
        ctx.rotate(-Math.PI / 4);
        ctx.fillText(fitText(ctx, c, 110), 0, 0);
        ctx.restore();
      });
    }
    // row labels
    ctx.font = this.font(12);
    ctx.fillStyle = T.text;
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    this.rows.forEach((r, i) => ctx.fillText(fitText(ctx, r, m.rowW - 8), m.rowW, gy + i * ch + ch / 2));
    // cells
    ctx.font = this.font(11, 600);
    ctx.textAlign = "center";
    for (let i = 0; i < this.rows.length; i++) {
      for (let j = 0; j < this.cols.length; j++) {
        const v = this.vals[i][j];
        const fill = this.colorFor(v);
        const x = gx + j * cw, y = gy + i * ch;
        ctx.fillStyle = fill;
        ctx.beginPath();
        roundedRect(ctx, x + 1, y + 1, Math.max(0, cw - 2), Math.max(0, ch - 2), 2);
        ctx.fill();
        const txt = v === v ? this.fmt(v) : "–";
        if (ch >= 15 && ctx.measureText(txt).width + 6 <= cw - 2) {
          ctx.fillStyle = v === v ? inkOn(fill) : T.muted;
          ctx.fillText(txt, x + cw / 2, y + ch / 2 + 0.5);
        }
      }
    }
    // scale legend
    const ly = gy + this.rows.length * ch + 12;
    const lw = Math.min(220, W - gx - 4);
    const grad = ctx.createLinearGradient(gx, 0, gx + lw, 0);
    for (let k = 0; k <= 10; k++) grad.addColorStop(k / 10, this.colorFor(this.min + ((this.max - this.min) * k) / 10));
    ctx.fillStyle = grad;
    ctx.beginPath();
    roundedRect(ctx, gx, ly, lw, 8, 2);
    ctx.fill();
    ctx.font = this.font(11);
    ctx.fillStyle = T.muted;
    ctx.textBaseline = "top";
    ctx.textAlign = "left";
    ctx.fillText(this.fmt(this.min), gx, ly + 11);
    ctx.textAlign = "right";
    ctx.fillText(this.fmt(this.max), gx + lw, ly + 11);
    if (this.diverging) {
      ctx.textAlign = "center";
      ctx.fillText(this.fmt((this.min + this.max) / 2), gx + lw / 2, ly + 11);
    }
    ctx.textAlign = "left";
  }

  hitFor(i, j) {
    const { gx, gy, cw, ch } = this.grid;
    const v = this.vals[i][j];
    return {
      key: `${i}:${j}`, i, j,
      title: `${this.rows[i]} · ${this.cols[j]}`,
      rows: [{ value: v === v ? this.fmt(v) : NA, color: this.colorFor(v), key: "rect" }],
      x: gx + j * cw + cw / 2, y: gy + i * ch + ch / 2,
    };
  }

  hitTest(x, y) {
    if (!this.grid) return null;
    const { gx, gy, cw, ch } = this.grid;
    const j = Math.floor((x - gx) / cw), i = Math.floor((y - gy) / ch);
    if (i < 0 || j < 0 || i >= this.rows.length || j >= this.cols.length) return null;
    return this.hitFor(i, j);
  }

  keyHit(cur, dx, dy) {
    if (!this.grid) return null;
    const i = cur ? clamp(cur.i + dy, 0, this.rows.length - 1) : 0;
    const j = cur ? clamp(cur.j + dx, 0, this.cols.length - 1) : 0;
    return this.hitFor(i, j);
  }

  drawOver(ctx) {
    const h = this.hit;
    if (!h || !this.grid) return;
    const { gx, gy, cw, ch } = this.grid;
    ctx.strokeStyle = this.theme.text;
    ctx.lineWidth = 2;
    ctx.beginPath();
    roundedRect(ctx, gx + h.j * cw + 1, gy + h.i * ch + 1, cw - 2, ch - 2, 2);
    ctx.stroke();
  }

  tableData() {
    return {
      columns: ["", ...this.cols],
      rows: this.rows.map((r, i) => [r, ...this.vals[i].map((v) => (v === v ? this.fmt(v) : NA))]),
    };
  }
}

export function heatmap(container, opts = {}) {
  return new HeatmapChart(container, opts);
}

/* ------------------------------------------------------------------ */
/* histogram()                                                         */
/* ------------------------------------------------------------------ */

class HistogramChart extends ChartBase {
  constructor(container, opts) {
    super(container, opts, "histogram", opts.label || opts.title || "Istogramma della distribuzione");
    this.prepare();
    this.bindHover();
  }

  prepare() {
    const o = this.opts;
    this.edges = (o.edges || []).map(Number);
    this.counts = (o.counts || []).map((c) => +c || 0);
    const nb = Math.max(0, Math.min(this.counts.length, this.edges.length - 1));
    this.counts.length = nb;
    this.total = this.counts.reduce((a, b) => a + b, 0);
    const ov = o.overlay ? (Array.isArray(o.overlay) ? o.overlay : [o.overlay]) : [];
    this.overlays = ov.map((v, i) => {
      let pts;
      if (v.x && v.y) pts = v.x.map((x, k) => ({ x: +x, y: +v.y[k] }));
      else if (v.values) pts = v.values.slice(0, nb).map((y, k) => ({ x: (this.edges[k] + this.edges[k + 1]) / 2, y: +y }));
      else pts = [];
      return { name: v.name || "Curva di confronto", pts: pts.filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y)), colorSpec: v.color || "s" + (i + 2), dash: v.dash };
    });
    this.guides = (o.guides || []).map((g) => ({ x: +g.x, label: g.label || "" })).filter((g) => Number.isFinite(g.x));
    this.xf = toFormatter(o.xFormat, FORMATS.num);
    this.onTheme();
  }

  onTheme() {
    this.barCol = this.color(this.opts.color, this.theme.s1);
    for (const v of this.overlays || []) v.col = this.color(v.colorSpec, this.theme.s2);
    if ((this.overlays || []).length) {
      this.setLegend([{ name: this.opts.name || "Frequenza osservata", color: this.barCol, key: "rect" },
        ...this.overlays.map((v) => ({ name: v.name, color: v.col, key: v.dash ? "dash" : "line" }))]);
    } else this.setLegend([]);
  }

  computeHeight() {
    return this.opts.height || 240;
  }

  drawBase(ctx) {
    const T = this.theme, W = this.w, H = this.h;
    ctx.fillStyle = T.surface;
    ctx.fillRect(0, 0, W, H);
    const nb = this.counts.length;
    if (!nb) {
      ctx.font = this.font(13);
      ctx.fillStyle = T.muted;
      ctx.fillText("Nessun dato da mostrare", 8, 20);
      return;
    }
    const e0 = this.edges[0], e1 = this.edges[nb];
    const ymax = Math.max(1, ...this.counts, ...this.overlays.flatMap((v) => v.pts.map((p) => p.y)));
    const { ticks } = niceTicks(0, ymax * 1.05, Math.max(2, Math.floor(H / 55)));
    const top = Math.max(ymax * 1.05, ticks[ticks.length - 1] || 1);
    ctx.font = this.font(11);
    const yLabel = this.opts.yLabel ?? "Frequenza";
    const axisW = Math.ceil(Math.max(...ticks.map((t) => ctx.measureText(formatNumber(t, decimalsFor(t))).width))) + 10;
    const plot = { l: axisW + 4, r: W - 8, t: yLabel || this.guides.length ? 20 : 8, b: H - 24 };
    const X = linScale(e0, e1, plot.l, plot.r), Y = linScale(0, top, plot.b, plot.t);
    this.X = X;
    this.Y = Y;
    this.plot = plot;
    drawHGrid(ctx, T, ticks, Y, plot.l, plot.r);
    ctx.fillStyle = T.muted;
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (const t of ticks) ctx.fillText(formatNumber(t, decimalsFor(t)), plot.l - 7, Y(t));
    if (yLabel) {
      ctx.textAlign = "left";
      ctx.textBaseline = "top";
      ctx.fillStyle = T["text-2"];
      ctx.fillText(yLabel, 2, 2);
    }
    // bins
    const binPx = (plot.r - plot.l) / nb;
    const gap = binPx > 8 ? 2 : binPx > 3 ? 1 : 0;
    ctx.fillStyle = this.barCol;
    ctx.beginPath();
    for (let k = 0; k < nb; k++) {
      const c = this.counts[k];
      if (!(c > 0)) continue;
      const x0 = X(this.edges[k]) + gap / 2, x1 = X(this.edges[k + 1]) - gap / 2;
      const y = Y(c);
      const r = Math.min(2, (x1 - x0) / 2, plot.b - y);
      roundedRect(ctx, x0, y, Math.max(0.5, x1 - x0), plot.b - y, [r, r, 0, 0]);
    }
    ctx.fill();
    ctx.strokeStyle = T.axis;
    ctx.beginPath();
    ctx.moveTo(plot.l, crisp(plot.b));
    ctx.lineTo(plot.r, crisp(plot.b));
    ctx.stroke();
    // overlays
    for (const v of this.overlays) {
      if (v.pts.length < 2) continue;
      ctx.save();
      ctx.strokeStyle = v.col;
      ctx.lineWidth = 2;
      ctx.lineJoin = "round";
      if (v.dash) ctx.setLineDash([5, 4]);
      ctx.beginPath();
      v.pts.forEach((p, i) => (i ? ctx.lineTo(X(p.x), Y(p.y)) : ctx.moveTo(X(p.x), Y(p.y))));
      ctx.stroke();
      ctx.restore();
    }
    // guides
    for (const g of this.guides) {
      const x = crisp(X(g.x));
      if (x < plot.l || x > plot.r) continue;
      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = T["text-2"];
      ctx.beginPath();
      ctx.moveTo(x, plot.t - 4);
      ctx.lineTo(x, plot.b);
      ctx.stroke();
      ctx.restore();
      if (g.label) {
        ctx.font = this.font(11, 600);
        ctx.fillStyle = T.text;
        ctx.textBaseline = "top";
        const tw = ctx.measureText(g.label).width;
        const right = x + 4 + tw <= plot.r;
        ctx.textAlign = right ? "left" : "right";
        ctx.fillText(g.label, right ? x + 4 : x - 4, plot.t - 4);
      }
    }
    // x ticks
    const xt = niceTicks(e0, e1, Math.max(2, Math.floor((plot.r - plot.l) / 80))).ticks;
    ctx.font = this.font(11);
    ctx.fillStyle = T.muted;
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    let lastR = -Infinity;
    for (const t of xt) {
      const s = this.xf(t);
      const w = ctx.measureText(s).width;
      const cx = clamp(X(t), w / 2 + 1, W - w / 2 - 1);
      if (cx - w / 2 < lastR + 6) continue;
      ctx.fillText(s, cx, plot.b + 6);
      lastR = cx + w / 2;
    }
    ctx.textAlign = "left";
  }

  hitFor(k) {
    const c = this.counts[k];
    const rows = [{ value: formatNumber(c, 0), name: "osservazioni", color: this.barCol, key: "rect" }];
    if (this.total > 0) rows.push({ value: formatPercent(c / this.total, 1), name: "del totale" });
    for (const v of this.overlays) {
      const mid = (this.edges[k] + this.edges[k + 1]) / 2;
      let best = null;
      for (const p of v.pts) if (!best || Math.abs(p.x - mid) < Math.abs(best.x - mid)) best = p;
      if (best) rows.push({ value: formatNumber(best.y, best.y < 10 ? 1 : 0), name: v.name, color: v.col, key: "line" });
    }
    return {
      key: k, k,
      title: `Da ${this.xf(this.edges[k])} a ${this.xf(this.edges[k + 1])}`,
      rows,
      x: this.X((this.edges[k] + this.edges[k + 1]) / 2),
      y: this.Y(c),
    };
  }

  hitTest(x, y) {
    if (!this.X || !this.plot || y < this.plot.t - 10 || y > this.plot.b + 4) return null;
    const v = this.X.inv(x);
    for (let k = 0; k < this.counts.length; k++) if (v >= this.edges[k] && v < this.edges[k + 1]) return this.hitFor(k);
    return null;
  }

  keyHit(cur, dx) {
    if (!this.X || !this.counts.length) return null;
    return this.hitFor(cur ? clamp(cur.k + dx, 0, this.counts.length - 1) : 0);
  }

  drawOver(ctx) {
    const h = this.hit;
    if (!h || !this.plot) return;
    const x0 = this.X(this.edges[h.k]), x1 = this.X(this.edges[h.k + 1]);
    ctx.fillStyle = withAlpha(this.theme.text, 0.08);
    ctx.fillRect(x0, this.plot.t, x1 - x0, this.plot.b - this.plot.t);
  }

  tableData() {
    return {
      columns: ["Da", "A", "Osservazioni", "Quota"],
      rows: this.counts.map((c, k) => [this.xf(this.edges[k]), this.xf(this.edges[k + 1]), formatNumber(c, 0), this.total ? formatPercent(c / this.total, 1) : NA]),
    };
  }
}

export function histogram(container, opts = {}) {
  return new HistogramChart(container, opts);
}

/* ------------------------------------------------------------------ */
/* barList(): ranked horizontal bars in HTML                           */
/* ------------------------------------------------------------------ */

const TONE_TOKEN = { up: "up", down: "down", ok: "ok", warn: "warn", bad: "bad", na: "na", good: "ok" };

class BarListChart extends ChartBase {
  constructor(container, items, opts) {
    super(container, { ...(opts || {}), items }, "barlist", (opts && (opts.label || opts.title)) || "Classifica a barre", { canvas: false });
    this.stage.style.cursor = "default";
    this.list = el("ol", "tac-bl");
    this.stage.insertBefore(this.list, this.tip);
    this.render();
    this.listen(this.list, "pointermove", (e) => {
      const li = e.target.closest ? e.target.closest("li") : null;
      this.hot(li, e);
    });
    this.listen(this.list, "pointerleave", () => this.hot(null));
    this.listen(this.stage, "keydown", (e) => {
      const lis = [...this.list.children];
      if (!lis.length || !["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(e.key)) return;
      e.preventDefault();
      const cur = lis.indexOf(this.hotLi);
      const d = e.key === "ArrowUp" || e.key === "ArrowLeft" ? -1 : 1;
      const li = lis[clamp(cur < 0 ? 0 : cur + d, 0, lis.length - 1)];
      this.hot(li, null, true);
    });
    this.listen(this.stage, "blur", () => this.hot(null));
  }

  onTheme() {
    if (this.list) this.render();
  }

  update(items, opts) {
    if (Array.isArray(items)) this.opts.items = items;
    else if (items && typeof items === "object") Object.assign(this.opts, items);
    if (opts) Object.assign(this.opts, opts);
    this.render();
    if (this.showingTable) this.renderTable();
    return this;
  }

  hot(li, e, fromKeyboard = false) {
    if (this.hotLi && this.hotLi !== li) this.hotLi.classList.remove("hot");
    this.hotLi = li;
    if (!li) {
      this.hideTip();
      return;
    }
    li.classList.add("hot");
    const it = this.rows[+li.dataset.i];
    const r = this.stage.getBoundingClientRect();
    const lr = li.querySelector(".bl-track").getBoundingClientRect();
    const x = e ? e.clientX - r.left : lr.right - r.left;
    const y = e ? e.clientY - r.top : lr.top - r.top;
    this.w = this.stage.clientWidth;
    this.h = this.stage.clientHeight;
    const rows = [{ value: this.fmt(it.value), color: it.col, key: "rect" }];
    if (this.total > 0 && this.rows.every((q) => q.value >= 0)) rows.push({ value: formatPercent(it.value / this.total, 1), name: "del totale" });
    if (it.note) rows.push({ text: it.note });
    this.showTip(it.label, rows, x, y);
    if (fromKeyboard) this.sr.textContent = `${it.label}: ${this.fmt(it.value)}`;
  }

  render() {
    const o = this.opts;
    const T = this.theme;
    this.fmt = toFormatter(o.format, FORMATS.num);
    let rows = (o.items || []).map((it) => ({ ...it, label: String(it.label ?? ""), value: numOrNaN(it.value) }));
    if (o.sort !== false) rows = rows.sort((a, b) => (b.value === b.value ? b.value : -Infinity) - (a.value === a.value ? a.value : -Infinity));
    this.rows = rows;
    const finite = rows.map((r) => r.value).filter((v) => v === v);
    this.total = finite.reduce((a, b) => a + b, 0);
    const maxPos = Math.max(0, ...finite);
    const minNeg = Math.min(0, ...finite);
    const max = o.max != null ? +o.max : maxPos;
    const span = (max - minNeg) || 1;
    const zeroPct = (-minNeg / span) * 100;
    this.list.replaceChildren();
    rows.forEach((it, i) => {
      it.col = it.color ? this.color(it.color, T.s1) : it.tone && TONE_TOKEN[it.tone] ? T[TONE_TOKEN[it.tone]] : T.s1;
      const li = el("li");
      li.dataset.i = String(i);
      const lab = el("span", "bl-lab", it.label);
      lab.title = it.label;
      const track = el("span", "bl-track");
      const fill = el("span", "bl-fill");
      const v = it.value === it.value ? it.value : 0;
      const w = (Math.abs(v) / span) * 100;
      fill.style.background = it.col;
      fill.style.left = (v >= 0 ? zeroPct : zeroPct - w) + "%";
      fill.style.width = Math.min(100, w) + "%";
      if (v > 0 && v / span < 0.004) fill.style.width = "2px";
      track.append(fill);
      if (minNeg < 0) {
        const z = el("span", "bl-zero");
        z.style.left = zeroPct + "%";
        track.append(z);
      }
      const txt = this.fmt(it.value);
      const signed = minNeg < 0 && v > 0 && !/^[+\-−]/.test(txt) ? "+" : "";
      const arrow = it.tone === "up" ? "▲ " : it.tone === "down" ? "▼ " : "";
      const val = el("span", "bl-val", arrow + signed + txt);
      li.append(lab, track, val);
      this.list.append(li);
    });
    if (!rows.length) {
      const li = el("li");
      li.append(el("span", "bl-lab", "Nessun dato da mostrare"));
      this.list.append(li);
    }
  }

  tableData() {
    const allPos = this.rows.every((r) => !(r.value < 0));
    return {
      columns: allPos ? ["Voce", "Valore", "Quota"] : ["Voce", "Valore"],
      rows: this.rows.map((r) => (allPos ? [r.label, this.fmt(r.value), this.total ? formatPercent(r.value / this.total, 1) : NA] : [r.label, this.fmt(r.value)])),
    };
  }
}

export function barList(container, items = [], opts = {}) {
  return new BarListChart(container, items, opts);
}

/* ------------------------------------------------------------------ */
/* sparkline()                                                         */
/* ------------------------------------------------------------------ */

class SparkChart extends ChartBase {
  constructor(element, values, opts) {
    const o = { table: false, ...(opts || {}), values };
    super(element, o, "spark", o.label || "Andamento");
    this.root.classList.add("tac-spark");
    this.bar.hidden = true;
    this.prepare();
    this.bindHover();
  }

  prepare() {
    this.vals = (this.opts.values || []).map(numOrNaN);
    this.fmt = toFormatter(this.opts.format, FORMATS.num);
    const f = this.vals.filter((v) => v === v);
    if (f.length >= 2) {
      const first = f[0], last = f[f.length - 1];
      const ch = first !== 0 ? last / first - 1 : NaN;
      const dir = ch > 0 ? "in salita" : ch < 0 ? "in discesa" : "piatto";
      this.setLabel(`${this.opts.label || "Andamento"}: da ${this.fmt(first)} a ${this.fmt(last)} (${formatPercent(ch, 1, true)}, ${dir}); minimo ${this.fmt(Math.min(...f))}, massimo ${this.fmt(Math.max(...f))}.`);
    }
  }

  update(values, opts) {
    if (Array.isArray(values)) this.opts.values = values;
    else if (values && typeof values === "object") Object.assign(this.opts, values);
    if (opts) Object.assign(this.opts, opts);
    this.prepare();
    this.schedule();
    return this;
  }

  computeHeight() {
    return this.opts.height || 32;
  }

  drawBase(ctx) {
    const T = this.theme, W = this.w, H = this.h;
    const v = this.vals;
    const f = v.filter((x) => x === x);
    if (f.length < 2) return;
    let lo = Math.min(...f), hi = Math.max(...f);
    if (lo === hi) {
      lo -= 1;
      hi += 1;
    }
    const pad = 3.5;
    const X = (i) => pad + (i / (v.length - 1)) * (W - 2 * pad);
    const Y = (y) => H - pad - ((y - lo) / (hi - lo)) * (H - 2 * pad);
    this.X = X;
    this.Y = Y;
    const col = this.color(this.opts.color, T.s1);
    if (this.opts.area !== false) {
      ctx.fillStyle = withAlpha(col, 0.1);
      ctx.beginPath();
      let first = -1, last = -1;
      v.forEach((y, i) => {
        if (y !== y) return;
        if (first < 0) {
          first = i;
          ctx.moveTo(X(i), H);
        }
        ctx.lineTo(X(i), Y(y));
        last = i;
      });
      ctx.lineTo(X(last), H);
      ctx.closePath();
      ctx.fill();
    }
    ctx.strokeStyle = col;
    ctx.lineWidth = 1.5;
    ctx.lineJoin = "round";
    ctx.beginPath();
    let pen = false;
    v.forEach((y, i) => {
      if (y !== y) {
        pen = false;
        return;
      }
      if (!pen) ctx.moveTo(X(i), Y(y));
      else ctx.lineTo(X(i), Y(y));
      pen = true;
    });
    ctx.stroke();
    let li = v.length - 1;
    while (li >= 0 && v[li] !== v[li]) li--;
    if (li >= 0) {
      ctx.beginPath();
      ctx.arc(X(li), Y(v[li]), 2.5, 0, Math.PI * 2);
      ctx.fillStyle = col;
      ctx.fill();
    }
    this.col = col;
  }

  hitTest(x) {
    if (!this.X || this.vals.length < 2) return null;
    const n = this.vals.length;
    const i = clamp(Math.round(((x - 3.5) / (this.w - 7)) * (n - 1)), 0, n - 1);
    return this.hitFor(i);
  }

  hitFor(i) {
    const lbl = this.opts.labels ? this.opts.labels[i] : `Punto ${formatNumber(i + 1, 0)} di ${formatNumber(this.vals.length, 0)}`;
    return { key: i, i, title: String(lbl), rows: [{ value: this.fmt(this.vals[i]), color: this.col, key: "line" }], x: this.X(i), y: 0 };
  }

  keyHit(cur, dx) {
    if (!this.X) return null;
    return this.hitFor(cur ? clamp(cur.i + dx, 0, this.vals.length - 1) : this.vals.length - 1);
  }

  showTip(title, rows, x, y) {
    // The tooltip of a sparkline lives above the line and may overflow its tiny box.
    super.showTip(title, rows, x, y);
    this.tip.style.top = -(this.tip.offsetHeight + 4) + "px";
  }

  drawOver(ctx) {
    const h = this.hit;
    if (!h || !this.X) return;
    const v = this.vals[h.i];
    if (v !== v) return;
    ctx.strokeStyle = withAlpha(this.theme.crosshair, 0.6);
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(crisp(h.x), 0);
    ctx.lineTo(crisp(h.x), this.h);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(h.x, this.Y(v), 3, 0, Math.PI * 2);
    ctx.fillStyle = this.col;
    ctx.strokeStyle = this.theme.surface;
    ctx.lineWidth = 2;
    ctx.stroke();
    ctx.fill();
  }

  tableData() {
    return { columns: ["Punto", "Valore"], rows: this.vals.map((v, i) => [this.opts.labels ? this.opts.labels[i] : String(i + 1), this.fmt(v)]) };
  }
}

export function sparkline(element, values = [], opts = {}) {
  return new SparkChart(element, values, opts);
}

/* ------------------------------------------------------------------ */

const charts = { TimeChart, line, bars, scatter, heatmap, fan, histogram, barList, sparkline };
export default charts;
