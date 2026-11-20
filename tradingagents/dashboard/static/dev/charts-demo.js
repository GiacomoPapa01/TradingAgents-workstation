// Demo of every chart in js/charts.js, used for headless visual checks.
//   ?theme=dark|light   force a theme
//   ?interact=1         after loading, zoom, drag and hover with synthetic events
//   ?css=1              also load ../css/app.css (the application's tokens)

import charts, { TimeChart, formatNumber, formatPercent } from "../js/charts.js";

const q = new URLSearchParams(location.search);
const $ = (id) => document.getElementById(id);

if (q.get("css") === "1") {
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = "../css/app.css";
  document.head.prepend(link);
}

// ?width=390 lays the page out in a column that narrow: headless Chrome on Windows cannot open a
// window under about 500px, so this is how a phone width is checked.
if (q.get("width")) {
  const w = Math.max(280, parseInt(q.get("width"), 10) || 390);
  const m = document.querySelector("main");
  m.style.maxWidth = w + "px";
  m.style.margin = "0";
  document.body.style.overflowX = "hidden";
  document.querySelector(".grid").style.gridTemplateColumns = "minmax(0, 1fr)";
  document.querySelector(".tiles").style.gridTemplateColumns = "repeat(2, minmax(0, 1fr))";
}

// ?only=main,years shows only the cards whose chart container ids (without "c-") are listed.
if (q.get("only")) {
  const keep = new Set(q.get("only").split(",").map((s) => "c-" + s.trim()));
  for (const card of document.querySelectorAll("section.card")) {
    const ids = [...card.querySelectorAll("[id^='c-']")].map((e) => e.id);
    if (card.querySelector("#tiles")) ids.push("c-tiles");
    if (!ids.some((id) => keep.has(id))) card.hidden = true;
  }
}

/* ---------- seeded randomness ---------- */

function mulberry32(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
function gaussian(rand) {
  let u = 0;
  while (u === 0) u = rand();
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * rand());
}

/** `n` trading days ending at `end`: no weekends, no 1 January, no 25-26 December. */
function tradingDates(n, end = "2026-11-11") {
  const out = [];
  const d = new Date(end + "T00:00:00Z");
  while (out.length < n) {
    const wd = d.getUTCDay();
    const m = d.getUTCMonth() + 1, day = d.getUTCDate();
    const holiday = (m === 1 && day === 1) || (m === 12 && (day === 25 || day === 26));
    if (wd !== 0 && wd !== 6 && !holiday) out.push(d.toISOString().slice(0, 10));
    d.setUTCDate(d.getUTCDate() - 1);
  }
  return out.reverse();
}

/** A random walk with changing volatility, crashes and recoveries: OHLC and volume. */
function synthetic(n, seed = 7) {
  const rand = mulberry32(seed);
  const dates = tradingDates(n);
  const o = new Array(n), h = new Array(n), l = new Array(n), c = new Array(n), v = new Array(n);
  let price = 3.2;
  let vol = 0.011;
  for (let i = 0; i < n; i++) {
    vol = Math.max(0.006, Math.min(0.045, vol * Math.exp(0.06 * gaussian(rand)) + 0.0004 * (0.012 - vol) * 50));
    let shock = 0;
    if (rand() < 0.0009) shock = -0.06 - 0.06 * rand();
    const r = 0.00034 + vol * gaussian(rand) + shock;
    const open = price * Math.exp(0.25 * vol * gaussian(rand));
    price = price * Math.exp(r);
    const close = price;
    const top = Math.max(open, close) * Math.exp(Math.abs(gaussian(rand)) * vol * 0.6);
    const bottom = Math.min(open, close) * Math.exp(-Math.abs(gaussian(rand)) * vol * 0.6);
    o[i] = +open.toFixed(4);
    c[i] = +close.toFixed(4);
    h[i] = +top.toFixed(4);
    l[i] = +bottom.toFixed(4);
    v[i] = Math.round(4e5 * (1 + i / 2500) * Math.exp(0.35 * gaussian(rand)) * (1 + (Math.abs(r) / vol) * 0.6));
  }
  return { dates, open: o, high: h, low: l, close: c, volume: v };
}

/* ---------- indicators (only for the demo) ---------- */

function sma(a, w) {
  const out = new Array(a.length).fill(null);
  let s = 0;
  for (let i = 0; i < a.length; i++) {
    s += a[i];
    if (i >= w) s -= a[i - w];
    if (i >= w - 1) out[i] = s / w;
  }
  return out;
}
function bollinger(a, w = 20, k = 2) {
  const mid = sma(a, w);
  const up = new Array(a.length).fill(null), lo = new Array(a.length).fill(null);
  for (let i = w - 1; i < a.length; i++) {
    let s = 0;
    for (let j = i - w + 1; j <= i; j++) s += (a[j] - mid[i]) ** 2;
    const sd = Math.sqrt(s / w);
    up[i] = mid[i] + k * sd;
    lo[i] = mid[i] - k * sd;
  }
  return { up, lo };
}
function rsi(a, w = 14) {
  const out = new Array(a.length).fill(null);
  let g = 0, d = 0;
  for (let i = 1; i < a.length; i++) {
    const ch = a[i] - a[i - 1];
    const gain = Math.max(0, ch), loss = Math.max(0, -ch);
    if (i <= w) {
      g += gain / w;
      d += loss / w;
      if (i === w) out[i] = d === 0 ? 100 : 100 - 100 / (1 + g / d);
    } else {
      g = (g * (w - 1) + gain) / w;
      d = (d * (w - 1) + loss) / w;
      out[i] = d === 0 ? 100 : 100 - 100 / (1 + g / d);
    }
  }
  return out;
}
function returns(a) {
  const r = [];
  for (let i = 1; i < a.length; i++) r.push(a[i] / a[i - 1] - 1);
  return r;
}

// Headless Chrome may not issue animation frames while nothing on screen changes: fall back to a timer.
const frame = () => new Promise((res) => {
  let done = false;
  const go = () => {
    if (!done) {
      done = true;
      res();
    }
  };
  requestAnimationFrame(go);
  setTimeout(go, 50);
});
const euro = (v) => formatNumber(v, 0) + " €";

/* ---------- the main TimeChart ---------- */

const N = 16000;
const S = synthetic(N, 11);
const sma50 = sma(S.close, 50), sma200 = sma(S.close, 200);
const bb = bollinger(S.close, 20, 2);
const rsi14 = rsi(S.close, 14);
const volColors = S.close.map((c, i) => (i > 0 && c < S.close[i - 1] ? "--down" : "--up"));

function demoMarkers(dates, close) {
  const n = dates.length;
  const out = [];
  for (let i = n - 1 - 15; i > n - 252 * 12; i -= 63) {
    out.push({ date: dates[i], kind: "dividend", text: `Dividendo di ${formatNumber(close[i] * 0.004, 2)} per azione (stacco cedola).` });
  }
  for (let i = n - 1 - 40; i > n - 252 * 12; i -= 63) {
    out.push({ date: dates[i], kind: "earnings", text: "Pubblicazione dei risultati trimestrali." });
  }
  out.push({ date: dates[n - 2900], kind: "split", text: "Frazionamento 4 a 1: ogni azione è diventata quattro. I prezzi passati sono già rettificati." });
  out.push({ date: dates[n - 9000], kind: "split", text: "Frazionamento 2 a 1." });
  out.push({ date: dates[n - 600], kind: "buy", text: "Acquisto di 20 azioni dal diario delle decisioni." });
  out.push({ date: dates[n - 380], kind: "buy", text: "Acquisto di 10 azioni: secondo ingresso dopo il calo." });
  out.push({ date: dates[n - 120], kind: "sell", text: "Vendita di 15 azioni per ribilanciare." });
  out.push({ date: dates[n - 210], kind: "note", text: "Nota: controllare la valutazione dopo i risultati." });
  return out;
}

const narrow = $("c-main").clientWidth < 560;
const main = new TimeChart($("c-main"), {
  height: narrow ? 470 : 560,
  panes: [{ id: "price", weight: 5 }, { id: "volume", weight: 1.3 }, { id: "rsi", weight: 1.6 }],
  scale: "log",
  preset: "MAX",
  title: "Titolo sintetico: storico completo",
  label: "Storico del titolo sintetico: candele giornaliere, medie mobili a 50 e 200 giorni, bande di Bollinger, volume e RSI",
});
main.setData({
  dates: S.dates,
  panes: {
    price: {
      series: [
        { type: "candles", open: S.open, high: S.high, low: S.low, close: S.close, name: "Prezzo" },
        { type: "band", upper: bb.up, lower: bb.lo, name: "Bollinger 20, 2", rebase: "first" },
        { type: "line", values: sma50, name: "Media 50 g", rebase: "first" },
        { type: "line", values: sma200, name: "Media 200 g", rebase: "first" },
      ],
    },
    volume: { series: [{ type: "bars", values: S.volume, colors: volColors, name: "Volume", opacity: 0.55 }] },
    rsi: {
      series: [{ type: "line", values: rsi14, name: "RSI 14", color: "s7" }],
      guides: [{ value: 30, label: "30" }, { value: 70, label: "70" }],
      range: [0, 100],
      format: (v) => formatNumber(v, 0),
    },
  },
  markers: demoMarkers(S.dates, S.close),
});
main.on("range", (r) => {
  $("main-range").textContent = `Periodo visibile: dal ${r.from} al ${r.to} (${formatNumber(r.end - r.start + 1, 0)} sedute).`;
});

function wireControls() {
  for (const b of document.querySelectorAll("[data-scale]")) {
    b.addEventListener("click", () => {
      main.setScale(b.dataset.scale);
      for (const x of document.querySelectorAll("[data-scale]")) x.setAttribute("aria-pressed", String(x === b));
    });
  }
  for (const b of document.querySelectorAll("[data-mode]")) {
    b.addEventListener("click", () => {
      main.setMode(b.dataset.mode);
      for (const x of document.querySelectorAll("[data-mode]")) x.setAttribute("aria-pressed", String(x === b));
    });
  }
  const forced = document.documentElement.getAttribute("data-theme") || "";
  for (const b of document.querySelectorAll("[data-theme-btn]")) {
    b.setAttribute("aria-pressed", String(b.dataset.themeBtn === forced));
    b.addEventListener("click", () => {
      const t = b.dataset.themeBtn;
      if (t) document.documentElement.setAttribute("data-theme", t);
      else document.documentElement.removeAttribute("data-theme");
      for (const x of document.querySelectorAll("[data-theme-btn]")) x.setAttribute("aria-pressed", String(x === b));
    });
  }
  $("png").addEventListener("click", () => {
    const a = document.createElement("a");
    a.href = main.toPNG("Titolo sintetico: storico completo");
    a.download = "grafico-storico.png";
    document.body.append(a);
    a.click();
    a.remove();
  });
}
wireControls();

/* ---------- one year: real prices when the server has them ---------- */

async function loadReal() {
  try {
    const res = await fetch("/api/ticker/NVDA/snapshot?offline=1", { headers: { Accept: "application/json" } });
    if (!res.ok) return null;
    const js = await res.json();
    const s = js && js.series;
    if (!s || !Array.isArray(s.dates) || s.dates.length < 20) return null;
    return { name: js.name || js.ticker || "NVDA", ticker: js.ticker || "NVDA", ...s };
  } catch {
    return null;
  }
}

async function realCard() {
  const real = await loadReal();
  let data, source;
  if (real) {
    data = {
      series: [
        { name: `${real.ticker} chiusura`, dates: real.dates, values: real.close },
        { name: "Media 50 g", dates: real.dates, values: real.sma50 },
        { name: "Media 200 g", dates: real.dates, values: real.sma200 },
      ],
    };
    source = `Dati reali di ${real.name} (${real.ticker}) letti dall'archivio locale: ${formatNumber(real.dates.length, 0)} sedute, dal ${real.dates[0]} al ${real.dates[real.dates.length - 1]}.`;
    $("h-real").textContent = `${real.ticker}: un anno di prezzi reali`;
  } else {
    const k = N - 252;
    data = {
      series: [
        { name: "Chiusura", dates: S.dates.slice(k), values: S.close.slice(k) },
        { name: "Media 50 g", dates: S.dates.slice(k), values: sma50.slice(k) },
        { name: "Media 200 g", dates: S.dates.slice(k), values: sma200.slice(k) },
      ],
    };
    source = "Il server non offre dati reali per NVDA: uso l'ultimo anno della serie sintetica.";
    $("h-real").textContent = "Un anno di prezzi (serie sintetica)";
  }
  $("real-sub").textContent = source;
  $("source").innerHTML = "";
  const strong = document.createElement("strong");
  strong.textContent = real ? "Dati reali disponibili. " : "Dati reali non disponibili. ";
  $("source").append(strong, document.createTextNode(source));
  return charts.line($("c-real"), { ...data, height: 300, yFormat: (v) => formatNumber(v, 2), label: "Prezzo di chiusura dell'ultimo anno con le medie mobili" });
}

/* ---------- tiles with sparklines ---------- */

function tiles() {
  const box = $("tiles");
  const last = S.close.slice(-120);
  const r = returns(S.close);
  const vol30 = [];
  for (let i = r.length - 120; i < r.length; i++) {
    const w = r.slice(i - 30, i);
    const m = w.reduce((a, b) => a + b, 0) / w.length;
    vol30.push(Math.sqrt(w.reduce((a, b) => a + (b - m) ** 2, 0) / w.length) * Math.sqrt(252));
  }
  let peak = 0;
  const dd = S.close.map((c) => {
    peak = Math.max(peak, c);
    return c / peak - 1;
  }).slice(-120);
  const ret1y = S.close[N - 1] / S.close[N - 253] - 1;
  const items = [
    { lab: "Ultimo prezzo", val: formatNumber(S.close[N - 1], 2), small: "ultimi 6 mesi", values: last, fmt: (v) => formatNumber(v, 2) },
    { lab: "Rendimento a 1 anno", val: `${ret1y >= 0 ? "▲" : "▼"} ${formatPercent(ret1y, 1, true)}`, small: "", values: S.close.slice(-253).map((c) => c / S.close[N - 253] - 1), fmt: (v) => formatPercent(v, 1, true) },
    { lab: "Volatilità a 30 giorni", val: formatPercent(vol30[vol30.length - 1], 1), small: "annua", values: vol30, fmt: (v) => formatPercent(v, 1) },
    { lab: "Distanza dal massimo", val: formatPercent(dd[dd.length - 1], 1), small: "", values: dd, fmt: (v) => formatPercent(v, 1) },
  ];
  for (const it of items) {
    const t = document.createElement("div");
    t.className = "tile";
    const lab = document.createElement("div");
    lab.className = "lab";
    lab.textContent = it.lab;
    const val = document.createElement("div");
    val.className = "val";
    val.textContent = it.val;
    if (it.small) {
      const sm = document.createElement("small");
      sm.textContent = it.small;
      val.append(sm);
    }
    const sp = document.createElement("div");
    t.append(lab, val, sp);
    box.append(t);
    charts.sparkline(sp, it.values, { format: it.fmt, label: it.lab });
  }
}

/* ---------- portfolio-style charts ---------- */

function portfolioCharts() {
  const rand = mulberry32(99);
  const k = N - 2520;
  const dates = S.dates.slice(k);
  const stock = returns(S.close.slice(k - 1));
  let p = 10000, b = 10000, peak = 10000;
  const port = [], bench = [], dd = [];
  for (let i = 0; i < stock.length; i++) {
    const bond = 0.00012 + 0.004 * gaussian(rand) - 0.15 * stock[i];
    p *= 1 + 0.6 * stock[i] + 0.4 * bond;
    b *= 1 + 0.0003 + 0.011 * gaussian(rand) * 0.9 + 0.3 * stock[i];
    peak = Math.max(peak, p);
    port.push(p);
    bench.push(b);
    dd.push(p / peak - 1);
  }
  charts.line($("c-line"), {
    series: [
      { name: "Portafoglio", dates, values: port },
      { name: "Indice di riferimento", dates, values: bench },
    ],
    yFormat: euro,
    baseline: 10000,
    height: 280,
    label: "Valore del portafoglio e dell'indice di riferimento negli ultimi dieci anni",
  });
  charts.line($("c-dd"), {
    series: [{ name: "Distanza dal massimo", dates, values: dd, color: "s8" }],
    yFormat: "pct",
    area: true,
    baseline: 0,
    height: 280,
    label: "Distanza percentuale del portafoglio dal suo massimo precedente",
  });

  // calendar-year returns
  const years = [], pr = [], br = [];
  let y0 = null, pStart = 0, bStart = 0;
  for (let i = 0; i < dates.length; i++) {
    const y = dates[i].slice(0, 4);
    if (y !== y0) {
      if (y0 !== null) {
        years.push(y0);
        pr.push(port[i - 1] / pStart - 1);
        br.push(bench[i - 1] / bStart - 1);
      }
      y0 = y;
      pStart = i ? port[i - 1] : 10000;
      bStart = i ? bench[i - 1] : 10000;
    }
  }
  years.push(y0 + " (in corso)");
  pr.push(port[port.length - 1] / pStart - 1);
  br.push(bench[bench.length - 1] / bStart - 1);
  const yearsChart = charts.bars($("c-years"), {
    categories: years,
    series: [{ name: "Portafoglio", values: pr }, { name: "Indice di riferimento", values: br }],
    yFormat: "pct",
    height: 280,
    label: "Rendimento per anno solare del portafoglio e dell'indice",
  });

  charts.bars($("c-stack"), {
    categories: ["2020", "2021", "2022", "2023", "2024", "2025"],
    series: [
      { name: "Azioni mondo", values: [0.041, 0.112, -0.098, 0.121, 0.094, 0.052] },
      { name: "Obbligazioni", values: [0.018, -0.006, -0.051, 0.012, 0.004, 0.011] },
      { name: "Oro", values: [0.022, -0.004, 0.003, 0.011, 0.024, 0.031] },
      { name: "Liquidità", values: [0.0, 0.0, 0.001, 0.004, 0.004, 0.003] },
    ],
    stacked: true,
    yFormat: "pct",
    height: 280,
    label: "Contributo di ogni classe di attivi al rendimento annuo",
  });

  charts.bars($("c-hbars"), {
    categories: ["NVDA", "MSFT", "ASML.AS", "VWCE.DE", "SPY", "GLD", "JNJ", "ENI.MI", "TLT", "LLOY.L"],
    series: [{ name: "Rendimento annuo", values: [0.612, 0.183, 0.142, 0.118, 0.131, 0.104, 0.021, 0.064, -0.087, 0.091] }],
    horizontal: true,
    yFormat: "pct",
    label: "Rendimento annuo medio degli ultimi cinque anni per strumento",
  });

  charts.barList($("c-alloc"), [
    { label: "VWCE.DE · Azioni mondo", value: 0.45 },
    { label: "SWDA.MI · Azioni paesi sviluppati", value: 0.15 },
    { label: "TLT · Titoli di Stato USA lunghi", value: 0.15 },
    { label: "GLD · Oro", value: 0.1 },
    { label: "Liquidità", value: 0.1 },
    { label: "NVDA", value: 0.05 },
  ], { format: "pct", label: "Composizione del portafoglio per peso" });

  charts.barList($("c-contrib"), [
    { label: "NVDA", value: 0.021, tone: "up" },
    { label: "VWCE.DE", value: 0.034, tone: "up" },
    { label: "GLD", value: 0.009, tone: "up" },
    { label: "TLT", value: -0.012, tone: "down" },
    { label: "Liquidità", value: 0.002, tone: "up" },
  ], { format: "signedPct", label: "Contributo di ogni strumento al rendimento dell'anno" });

  return { yearsChart };
}

/* ---------- scatter, heatmaps, histogram, fan ---------- */

function frontierChart() {
  const rand = mulberry32(5);
  const front = (v) => 0.015 + 0.42 * Math.sqrt(Math.max(0, v - 0.065));
  const pts = [];
  for (let i = 0; i < 600; i++) {
    const v = 0.075 + 0.2 * rand() ** 1.3;
    const r = front(v) - Math.abs(gaussian(rand)) * 0.018 - 0.004;
    pts.push({ x: v, y: r, group: "Portafogli casuali" });
  }
  const assets = [["VWCE.DE", 0.155, 0.083], ["TLT", 0.142, 0.012], ["GLD", 0.148, 0.071], ["NVDA", 0.52, 0.41], ["SPY", 0.17, 0.11], ["JNJ", 0.18, 0.05]];
  for (const [label, x, y] of assets) if (x < 0.3) pts.push({ x, y, label, group: "Singoli strumenti" });
  const line = [];
  for (let v = 0.068; v <= 0.28; v += 0.004) line.push({ x: v, y: front(v) });
  return charts.scatter($("c-scatter"), {
    points: pts,
    lines: [{ name: "Frontiera efficiente", points: line }],
    highlight: [
      { x: 0.07, y: front(0.07), label: "Minima volatilità" },
      { x: 0.128, y: front(0.128), label: "Massimo Sharpe" },
      { x: 0.16, y: 0.072, label: "Il tuo mix" },
      "VWCE.DE",
    ],
    xLabel: "Volatilità annua",
    yLabel: "Rendimento annuo",
    xFormat: "pct0",
    yFormat: "pct0",
    label: "Rischio e rendimento di 600 portafogli casuali con la frontiera efficiente",
  });
}

function corrChart() {
  const names = ["SPY", "QQQ", "TLT", "GLD", "VWCE.DE", "NVDA", "BTC-USD"];
  const m = [
    [1, 0.93, -0.28, 0.06, 0.95, 0.71, 0.34],
    [0.93, 1, -0.24, 0.04, 0.88, 0.8, 0.37],
    [-0.28, -0.24, 1, 0.32, -0.22, -0.18, -0.05],
    [0.06, 0.04, 0.32, 1, 0.12, 0.02, 0.14],
    [0.95, 0.88, -0.22, 0.12, 1, 0.66, 0.31],
    [0.71, 0.8, -0.18, 0.02, 0.66, 1, 0.33],
    [0.34, 0.37, -0.05, 0.14, 0.31, 0.33, 1],
  ];
  return charts.heatmap($("c-corr"), {
    rows: names, columns: names, values: m, min: -1, max: 1, scale: "diverging",
    format: (v) => formatNumber(v, 2),
    label: "Matrice delle correlazioni dei rendimenti giornalieri tra sette strumenti",
  });
}

function monthsChart() {
  const rand = mulberry32(21);
  const rows = [], values = [];
  for (let y = 2012; y <= 2026; y++) {
    rows.push(String(y));
    const row = [];
    for (let mth = 0; mth < 12; mth++) row.push(y === 2026 && mth >= 10 ? null : +(0.008 + 0.038 * gaussian(rand)).toFixed(4));
    values.push(row);
  }
  return charts.heatmap($("c-months"), {
    rows, columns: ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"], values,
    scale: "diverging",
    format: (v) => formatPercent(v, 1, true),
    label: "Rendimento di ogni mese per anno, dal 2012 a oggi",
  });
}

function histChart() {
  const r = returns(S.close.slice(N - 2521));
  const lo = -0.06, hi = 0.06, step = 0.0025;
  const edges = [];
  for (let x = lo; x <= hi + 1e-9; x += step) edges.push(+x.toFixed(5));
  const counts = new Array(edges.length - 1).fill(0);
  for (const v of r) {
    const k = Math.floor((Math.min(hi - 1e-9, Math.max(lo, v)) - lo) / step);
    counts[k] += 1;
  }
  const mean = r.reduce((a, b) => a + b, 0) / r.length;
  const sd = Math.sqrt(r.reduce((a, b) => a + (b - mean) ** 2, 0) / r.length);
  const normal = counts.map((_, k) => {
    const x = (edges[k] + edges[k + 1]) / 2;
    return (r.length * step * Math.exp(-0.5 * ((x - mean) / sd) ** 2)) / (sd * Math.sqrt(2 * Math.PI));
  });
  const sorted = [...r].sort((a, b) => a - b);
  const var95 = sorted[Math.floor(0.05 * sorted.length)];
  return charts.histogram($("c-hist"), {
    edges, counts,
    overlay: { name: "Curva normale", values: normal },
    guides: [{ x: var95, label: `VaR 95%: ${formatPercent(var95, 1)}` }],
    xFormat: "pct",
    height: 260,
    label: "Distribuzione dei rendimenti giornalieri degli ultimi dieci anni",
  });
}

function fanChart() {
  const months = 240;
  const dates = [], p5 = [], p25 = [], p50 = [], p75 = [], p95 = [], paid = [];
  const mu = 0.05, sigma = 0.14;
  let det = 20000;
  for (let t = 0; t <= months; t++) {
    const y = 2026 + Math.floor((11 + t) / 12), m = ((11 + t) % 12) + 1;
    dates.push(`${y}-${String(m).padStart(2, "0")}-01`);
    if (t > 0) det = det * (1 + mu / 12) + 300;
    const s = sigma * Math.sqrt(t / 12) * 0.85;
    const f = (z) => det * Math.exp(z * s - 0.5 * s * s);
    p5.push(f(-1.645));
    p25.push(f(-0.674));
    p50.push(f(0));
    p75.push(f(0.674));
    p95.push(f(1.645));
    paid.push(20000 + 300 * t);
  }
  return charts.fan($("c-fan"), {
    dates,
    bands: [{ lower: p5, upper: p95, name: "5°–95° percentile" }, { lower: p25, upper: p75, name: "25°–75° percentile" }],
    median: p50,
    lines: [{ name: "Totale versato", values: paid, dash: true, color: "s2" }],
    yFormat: euro,
    height: 320,
    label: "Proiezione del valore del portafoglio a venti anni con fasce di percentili",
  });
}

/* ---------- performance ---------- */

function median(a) {
  const s = [...a].sort((x, y) => x - y);
  return s[Math.floor(s.length / 2)];
}

function measure() {
  const runs = 15;
  const keep = main.activePreset;
  main.setPreset("MAX");
  const full = [];
  for (let i = 0; i < runs; i++) full.push(main.drawNow());
  main.setPreset("3A");
  const three = [];
  for (let i = 0; i < runs; i++) three.push(main.drawNow());
  main.setPreset("1A");
  const year = [];
  for (let i = 0; i < runs; i++) year.push(main.drawNow());
  main.setPreset(keep || "MAX");
  main.drawNow();
  const text = `Tempo di ridisegno del grafico storico (16.000 sedute, mediana di ${runs} prove): `
    + `${formatNumber(median(full), 1)} ms con tutto lo storico visibile, ${formatNumber(median(three), 1)} ms con 3 anni, `
    + `${formatNumber(median(year), 1)} ms con un anno.`;
  $("perf").textContent = text;
  window.__chartsPerf = { full: median(full), three: median(three), year: median(year) };
}

/* ---------- synthetic interaction for headless screenshots ---------- */

function fire(target, type, x, y, extra = {}) {
  const init = { bubbles: true, cancelable: true, clientX: x, clientY: y, view: window, ...extra };
  let ev;
  if (type === "wheel") ev = new WheelEvent(type, init);
  else if (type.startsWith("pointer")) ev = new PointerEvent(type, { pointerId: 1, pointerType: "mouse", isPrimary: true, ...init });
  else ev = new MouseEvent(type, init);
  target.dispatchEvent(ev);
}

async function interact(extra) {
  const st = main.stage;
  st.scrollIntoView({ block: "nearest" });
  await frame();
  let r = st.getBoundingClientRect();
  const cx = r.left + r.width * 0.62, cy = r.top + r.height * 0.3;
  for (let i = 0; i < 30; i++) {
    fire(st, "wheel", cx, cy, { deltaY: -100 });
    await frame();
  }
  r = st.getBoundingClientRect();
  const x0 = r.left + r.width * 0.5, y0 = r.top + r.height * 0.35;
  fire(st, "pointerdown", x0, y0, { button: 0, buttons: 1 });
  for (let k = 1; k <= 8; k++) {
    fire(st, "pointermove", x0 - k * 20, y0, { buttons: 1 });
    await frame();
  }
  fire(st, "pointerup", x0 - 160, y0, { button: 0, buttons: 0 });
  await frame();
  fire(st, "pointermove", r.left + r.width * 0.45, r.top + r.height * 0.28, { buttons: 0 });
  await frame();
  // tooltips on a few other charts
  const hoverAt = (chart, fx, fy) => {
    const s = chart.stage || chart.chart.stage;
    const b = s.getBoundingClientRect();
    fire(s, "pointermove", b.left + b.width * fx, b.top + b.height * fy, { buttons: 0 });
  };
  if (extra.years) hoverAt(extra.years, 0.62, 0.5);
  if (extra.months) hoverAt(extra.months, 0.5, 0.45);
  if (extra.scatter && extra.scatter.X) {
    const sc = extra.scatter;
    const h = sc.highlights[1];
    const b = sc.stage.getBoundingClientRect();
    fire(sc.stage, "pointermove", b.left + sc.X(h.x) + 2, b.top + sc.Y(h.y) + 2, { buttons: 0 });
  }
  if (extra.real) hoverAt(extra.real, 0.7, 0.4);
  await frame();
}

/* ---------- run ---------- */

async function run() {
  tiles();
  const { yearsChart } = portfolioCharts();
  const scatterChart = frontierChart();
  corrChart();
  const monthsHeat = monthsChart();
  histChart();
  fanChart();
  await frame();
  await frame();
  measure();
  const real = await realCard();
  await frame();
  await frame();
  window.__demo = { main, real, charts };
  document.body.dataset.viewport = `${window.innerWidth}x${window.innerHeight}`;
  if (q.get("interact") === "1") await interact({ years: yearsChart, months: monthsHeat, scatter: scatterChart, real });
  // ?keys=1 runs a smoke test of the keyboard, events, toPNG, setRange and destroy; results in body[data-keys]
  if (q.get("keys") === "1") {
    const out = [];
    const key = (el, k, extra = {}) => el.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true, ...extra }));
    let hovers = 0, ranges = 0;
    main.on("hover", () => hovers++).on("range", () => ranges++);
    main.stage.focus();
    await frame();
    for (const k of ["ArrowLeft", "ArrowRight", "+", "+", "-", "Home", "End", "0"]) {
      key(main.stage, k);
      main.drawNow();
    }
    key(main.stage, "ArrowLeft", { shiftKey: true });
    main.drawNow();
    out.push(`hover=${hovers}`, `range=${ranges}`, `sr=${main.sr.textContent.length > 20}`);
    for (const st of document.querySelectorAll(".tac-stage")) {
      st.focus();
      key(st, "ArrowRight");
      key(st, "ArrowDown");
    }
    await frame();
    // the last focused chart keeps its read-out (the others lost it on blur)
    yearsChart.stage.focus();
    key(yearsChart.stage, "ArrowRight");
    key(yearsChart.stage, "ArrowRight");
    await frame();
    out.push(`tips=${[...document.querySelectorAll(".tac-tip")].filter((t) => !t.hidden).length}`, `yearsSr=${JSON.stringify(yearsChart.sr.textContent)}`);
    main.setRange("2008-01-01", "2009-12-31");
    main.drawNow();
    out.push(`setRange=${main.layout.i1 - main.layout.i0 + 1}`);
    out.push(`png=${main.toPNG("Prova").length > 10000}`);
    const extra = charts.sparkline(document.body, [1, 2, 3, 2, 4], {});
    extra.destroy();
    out.push(`destroyed=${!document.body.contains(extra.root)}`);
    document.body.dataset.keys = out.join(" ");
  }
  // ?tables=1 switches every chart to its table view (checks the "Tabella" toggle headlessly)
  if (q.get("tables") === "1") for (const b of document.querySelectorAll(".tac-tbl")) b.click();
  document.body.dataset.ready = "1";
}

run().catch((err) => {
  $("perf").textContent = "Errore nella pagina di prova: " + (err && err.message ? err.message : String(err));
  throw err;
});
