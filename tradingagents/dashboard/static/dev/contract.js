// Contract check of the front-end libraries (docs/ARCHITECTURE.md section 6.2).
// Every check prints "PASS name" or "FAIL name: reason" into #out, and the body gets
// data-done="1" with data-fail="<count>" at the end, so a headless run can grep the DOM.
// All server answers come from a fake fetch: nothing leaves the browser.

import * as app from "../js/app.js";
import * as api from "../js/api.js";
import * as fmt from "../js/fmt.js";
import * as ui from "../js/ui.js";
import * as glossary from "../js/glossary.js";

const out = document.getElementById("out");
const sandbox = document.getElementById("sandbox");
const chartsBox = document.getElementById("charts-sandbox");
let passed = 0;
let failed = 0;

function line(ok, name, detail) {
  const div = document.createElement("div");
  div.className = ok ? "pass" : "fail";
  div.textContent = (ok ? "PASS " : "FAIL ") + name + (ok || !detail ? "" : ": " + detail);
  out.appendChild(div);
  if (ok) passed += 1;
  else failed += 1;
}

async function t(name, fn) {
  try {
    const r = await fn();
    if (r === true || r === undefined) line(true, name);
    else line(false, name, String(r));
  } catch (err) {
    line(false, name, (err && (err.stack || err.message)) || String(err));
  }
}

// fmt keeps an amount and its unit together with no-break spaces: compare them as spaces
const norm = (v) => (typeof v === "string" ? v.replace(/[  ]/g, " ") : v);
const eq = (got, want) => (Object.is(norm(got), norm(want)) ? true : `atteso ${JSON.stringify(want)}, ottenuto ${JSON.stringify(got)}`);
const ok = (cond, why) => (cond ? true : why || "condizione falsa");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const BAD_WORDS = /\bNaN\b|\bundefined\b|\bnull\b|\[object Object\]|\bInfinity\b/;
function cleanText(node) {
  const text = node.textContent || "";
  const attrs = [...node.querySelectorAll("*")].flatMap((e) => ["aria-label", "title", "placeholder"].map((a) => e.getAttribute(a) || "")).join(" ");
  const m = (text + " " + attrs).match(BAD_WORDS);
  return m ? `parola vietata "${m[0]}" nel testo` : true;
}

// ------------------------------------------------------------------ fake server

const realFetch = window.fetch.bind(window);
let handlers = [];
const calls = [];
function json(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json; charset=utf-8" } });
}
function hang(init) {
  return new Promise((_, reject) => {
    const s = init && init.signal;
    if (s && s.aborted) {
      reject(new DOMException("Interrotta", "AbortError"));
      return;
    }
    if (s) s.addEventListener("abort", () => reject(new DOMException("Interrotta", "AbortError")), { once: true });
  });
}
window.fetch = async (input, init = {}) => {
  const url = new URL(String(input), location.href);
  calls.push({ url, init });
  for (const h of handlers) {
    const r = await h(url, init);
    if (r) return r;
  }
  if (url.pathname.startsWith("/api/")) return json({ error: "Rotta finta mancante: " + url.pathname, code: "not_found" }, 404);
  return realFetch(input, init);
};

// ------------------------------------------------------------------ fmt

async function testFmt() {
  const cases = [
    ["num(1234.5)", fmt.num(1234.5), "1.234,50"],
    ["num(NaN)", fmt.num(NaN), "n/d"],
    ["num(null)", fmt.num(null), "n/d"],
    ["num(undefined)", fmt.num(undefined), "n/d"],
    ["num(Infinity)", fmt.num(Infinity), "n/d"],
    ["num(-0.001)", fmt.num(-0.001), "0,00"],
    ["int(12345.6)", fmt.int(12345.6), "12.346"],
    ["pct(0.0512)", fmt.pct(0.0512), "5,1%"],
    ["pct signed +", fmt.pct(0.0512, { signed: true }), "+5,1%"],
    ["pct signed -", fmt.pct(-0.05, { signed: true }), "-5,0%"],
    ["pct signed ~0", fmt.pct(-0.00001, { signed: true }), "0,0%"],
    ["pct digits 2", fmt.pct(0.000945, { digits: 2 }), "0,09%"],
    ["pct(null)", fmt.pct(null), "n/d"],
    ["money USD", fmt.money(164.79, "USD"), "164,79 $"],
    ["money EUR", fmt.money(1400, "EUR"), "1.400,00 €"],
    ["money < 1", fmt.money(0.4321, "USD"), "0,4321 $"],
    ["money CHF", fmt.money(5, "CHF"), "5,00 CHF"],
    ["money negativo", fmt.money(-5, "EUR"), "-5,00 €"],
    ["money NaN", fmt.money(NaN, "EUR"), "n/d"],
    ["big mila mld", fmt.big(4.0e12, "USD"), "4,0 mila mld $"],
    ["big mld", fmt.big(797e9, "USD"), "797 mld $"],
    ["big mln", fmt.big(605e6), "605 mln"],
    ["big negativo", fmt.big(-2e9), "-2,0 mld"],
    ["big piccolo", fmt.big(950), "950"],
    ["ratio", fmt.ratio(0.17), "0,17×"],
    ["date", fmt.date("2026-11-12"), "12 nov 2026"],
    ["date giorno locale", fmt.date("2026-01-01"), "1 gen 2026"],
    ["date invalida", fmt.date("garbage"), "n/d"],
    ["date null", fmt.date(null), "n/d"],
    ["dateTime", fmt.dateTime("2026-11-12T09:05:00"), "12 nov 2026, 09:05"],
    ["monthYear", fmt.monthYear("2026-11-12"), "nov 2026"],
    ["tone +", fmt.tone(0.1), "up"],
    ["tone -", fmt.tone(-0.1), "down"],
    ["tone 0", fmt.tone(0), ""],
    ["tone NaN", fmt.tone(NaN), ""],
    ["delta", fmt.delta(-0.051), "▼ -5,1%"],
    ["delta +", fmt.delta(0.02), "▲ +2,0%"],
    ["seconds", fmt.seconds(252), "4 min 12 s"],
    ["usd", fmt.usd(0.2), "0,20 $"],
    ["parseNumber it", fmt.parseNumber("1.234,5"), 1234.5],
    ["parseNumber %", fmt.parseNumber("12%"), 12],
    ["parseNumber virgola", fmt.parseNumber("0,5"), 0.5],
    ["NA", fmt.NA, "n/d"],
  ];
  for (const [name, got, want] of cases) await t("fmt." + name, () => eq(got, want));
  await t("fmt.parseNumber vuoto", () => ok(Number.isNaN(fmt.parseNumber("")), "atteso NaN"));
}

// ------------------------------------------------------------------ ui

async function testUi() {
  await t("ui.h inserisce testo, non markup", () => {
    const el = ui.h("div", null, "<img src=x onerror=window.__xss=1>");
    return ok(!el.querySelector("img") && el.textContent.includes("<img"), el.innerHTML);
  });
  await t("ui.h ignora un gestore onXxx scritto come stringa", () => {
    const el = ui.h("div", { onclick: "window.__xss=1", onMouseover: "x()" });
    return ok(!el.hasAttribute("onclick") && !el.hasAttribute("onmouseover"), el.outerHTML);
  });
  await t("ui.h scarta href javascript:", () => {
    const el = ui.h("a", { href: "javascript:alert(1)" }, "x");
    return ok(!el.hasAttribute("href"), el.outerHTML);
  });
  await t("ui.h style oggetto con --var, dataset, evento", () => {
    let clicked = 0;
    const el = ui.h("button", { style: { "--w": "3px", color: "red" }, dataset: { k: "v" }, onClick: () => { clicked += 1; } });
    el.click();
    return ok(el.style.getPropertyValue("--w") === "3px" && el.style.color === "red" && el.dataset.k === "v" && clicked === 1);
  });
  await t("ui.clear e ui.render", () => {
    const el = ui.h("div", null, "a", "b");
    ui.render(el, "c", null, [false, "d"]);
    const r = eq(el.textContent, "cd");
    ui.clear(el);
    return r === true ? eq(el.childNodes.length, 0) : r;
  });
  await t("ui.id unico", () => ok(ui.id("x") !== ui.id("x")));
  await t("ui.card con titolo e nome accessibile", () => {
    const c = ui.card({ title: "Rischio", subtitle: "sotto", actions: ui.button("A"), body: "corpo" });
    return ok(c.tagName === "SECTION" && c.getAttribute("aria-label") === "Rischio" && c.querySelector("h2.card-title") && c.textContent.includes("corpo"));
  });
  await t("ui.grid numero, auto e template", () => {
    const a = ui.grid(3, "x");
    const b = ui.grid("auto", "x");
    const c = ui.grid("1fr 2fr", "x");
    return ok(a.classList.contains("g-3") && b.classList.contains("g-auto") && c.style.gridTemplateColumns === "1fr 2fr");
  });
  await t("ui.pageHead ha un h1", () => ok(ui.pageHead({ title: "T", subtitle: "S" }).querySelector("h1")));
  await t("ui.stats mostra n/d per NaN e null", () => {
    const s = ui.stats([{ label: "a", value: NaN }, { label: "b", value: null }, { label: "c", value: "1,0%", tone: "up", term: "rendimento" }]);
    const vals = [...s.querySelectorAll(".stat-value")].map((e) => e.textContent);
    return eq(vals.join("|"), "n/d|n/d|1,0%");
  });
  await t("ui.dl toglie i vuoti, keepEmpty li mostra", () => {
    const a = ui.dl([["A", null], ["B", "n/d"], ["C", NaN], ["D", "1"]]);
    const b = ui.dl([["A", null]], { keepEmpty: true });
    const c = ui.dl([["A", undefined]]);
    return ok(a.querySelectorAll("dt").length === 1 && b.textContent.includes("n/d") && c.tagName === "P");
  });
  await t("ui.table: numeri in italiano, n/d, ordinamento con mancanti in fondo, setRows", () => {
    let clickedRow = null;
    const tbl = ui.table({
      columns: [{ key: "name", label: "Nome" }, { key: "v", label: "Valore", num: true, term: "volatilita" }, { key: "p", label: "Pct", num: true, format: (v) => fmt.pct(v), tone: true }],
      rows: [{ name: "a", v: 1234.5, p: 0.1 }, { name: "b", v: NaN, p: null }, { name: "c", v: 7, p: -0.2 }],
      sort: true, caption: "Prova", onRowClick: (r) => { clickedRow = r.name; },
    });
    sandbox.appendChild(tbl);
    const cells = () => [...tbl.querySelectorAll("tbody tr")].map((tr) => [...tr.children].map((td) => td.textContent).join("/"));
    const first = cells().join(" ; ");
    if (!first.includes("1.234,50") || !first.includes("b/n/d/n/d") || /NaN/.test(first)) return "celle: " + first;
    const sortBtn = [...tbl.querySelectorAll("button.sort")][1];
    if (sortBtn.querySelector(".term")) return "un termine del glossario sta dentro il pulsante di ordinamento";
    sortBtn.click(); // desc
    const desc = cells().map((c) => c.split("/")[0]).join("");
    if (desc !== "acb") return "ordine decrescente: " + desc;
    tbl.querySelectorAll("button.sort")[1].click(); // asc
    const asc = cells().map((c) => c.split("/")[0]).join("");
    if (asc !== "cab") return "ordine crescente: " + asc;
    if (document.activeElement !== tbl.querySelectorAll("button.sort")[1]) return "il fuoco non resta sul pulsante di ordinamento";
    const tr = tbl.querySelector("tbody tr");
    tr.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    if (!clickedRow) return "Invio su una riga non chiama onRowClick";
    if (!tbl.querySelector("td.up") || !tbl.querySelector("td.down")) return "tone:true non colora";
    tbl.setRows([]);
    const empty = tbl.textContent.includes("Nessun dato da mostrare.");
    tbl.remove();
    return ok(empty, "testo vuoto mancante");
  });
  await t("ui.checks: icone, parole per i lettori di schermo, lista vuota", () => {
    const c = ui.checks([{ status: "ok", label: "A", text: "t" }, { status: "warn", label: "B" }, { status: "bad", label: "C" }, { status: "boh", label: "D" }]);
    const e = ui.checks([]);
    return ok(c.querySelectorAll("li").length === 4 && c.textContent.includes("(attenzione)") && c.querySelector(".check-ic.na") && e.textContent.includes("Nessun controllo"));
  });
  await t("ui.scoreBar valore e n/d", () => {
    const a = ui.scoreBar(72);
    const b = ui.scoreBar(NaN);
    const c = ui.scoreBar({ value: 7, max: 9, label: "Piotroski" });
    return ok(a.getAttribute("aria-valuenow") === "72" && a.classList.contains("ok") && b.textContent.includes("n/d") && c.textContent.includes("7 / 9"));
  });
  await t("ui.pill", () => ok(ui.pill("x", "up").className === "pill up"));
  await t("ui.tabs: pannelli pigri, frecce, select()", () => {
    let rendered = 0;
    let changed = null;
    const tabs = ui.tabs([{ key: "a", label: "A", render: () => { rendered += 1; return ui.h("p", null, "pa"); } },
      { key: "b", label: "B", render: (p) => { rendered += 1; p.append("pb"); } }], { active: "a", onChange: (k) => { changed = k; } });
    sandbox.appendChild(tabs);
    if (rendered !== 1) return "render iniziale " + rendered;
    tabs.querySelector('[role="tablist"]').dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));
    const sel = tabs.querySelector('[aria-selected="true"]').textContent;
    tabs.select("a");
    const vis = [...tabs.querySelectorAll('[role="tabpanel"]')].filter((p) => !p.hidden).map((p) => p.textContent).join();
    tabs.remove();
    return ok(rendered === 2 && sel === "B" && changed === "b" && vis === "pa", `${rendered} ${sel} ${changed} ${vis}`);
  });
  await t("ui.field collega etichetta e suggerimento", () => {
    const input = ui.number({ value: 3 });
    const f = ui.field("Capitale", input, "in euro");
    const label = f.querySelector("label");
    return ok(label && label.htmlFor === input.id && input.getAttribute("aria-describedby"));
  });
  await t("ui.number numberValue e callback", () => {
    let got = null;
    const n = ui.number({ value: 1.5, onChange: (v) => { got = v; } });
    n.value = "2.25";
    n.dispatchEvent(new Event("change"));
    const empty = ui.number({});
    return ok(got === 2.25 && n.numberValue === 2.25 && Number.isNaN(empty.numberValue), `${got} ${n.numberValue}`);
  });
  await t("ui.select con coppie e oggetti", () => {
    let got = null;
    const s = ui.select([["a", "A"], { value: "b", label: "B", disabled: true }, "c"], "c", { onChange: (v) => { got = v; } });
    s.value = "a";
    s.dispatchEvent(new Event("change"));
    return ok(s.options.length === 3 && s.options[1].disabled && got === "a");
  });
  await t("ui.tickerInput: invio in maiuscolo, setValue, combobox", () => {
    let got = null;
    const f = ui.tickerInput({ onSubmit: (x) => { got = x; }, label: "Ticker" });
    sandbox.appendChild(f);
    f.setValue("  eni.mi ");
    f.requestSubmit();
    const r = ok(got === "ENI.MI" && f.input.getAttribute("role") === "combobox" && f.input.getAttribute("aria-label") === "Ticker", String(got));
    f.remove();
    return r;
  });
  await t("ui.tickerInput: suggerimenti dal server come testo", async () => {
    handlers.unshift((url) => (url.pathname === "/api/ticker/search"
      ? json({ results: [{ ticker: "EVL", name: "<b>Evil</b>", kind: "stock", on_disk: true }] }) : null));
    const f = ui.tickerInput({ onSubmit: () => {} });
    sandbox.appendChild(f);
    f.input.focus();
    f.input.value = "ev";
    f.input.dispatchEvent(new Event("input"));
    await sleep(400);
    handlers.shift();
    const list = f.querySelector('[role="listbox"]');
    const r = ok(!list.hidden && list.textContent.includes("<b>Evil</b>") && !list.querySelector("b") && list.textContent.includes("sul disco"), list.innerHTML);
    f.remove();
    return r;
  });
  await t("ui.tickerList: ticker, @universo, #lista", () => {
    const l = ui.tickerList({ value: ["nvda"] });
    l.setValue(["nvda", "@SP500", "#Preferiti", "nvda"]);
    return eq(JSON.stringify(l.getValue()), JSON.stringify(["NVDA", "@sp500", "#preferiti"]));
  });
  await t("ui.weights: frazioni, totale, Normalizza", () => {
    let last = null;
    const w = ui.weights({ rows: [{ ticker: "A", weight: 0.3 }, { ticker: "B", weight: 0.3 }], onChange: (v) => { last = v; } });
    sandbox.appendChild(w);
    const before = w.getValue().map((r) => r.weight).join();
    const bad = w.querySelector(".tot").classList.contains("bad");
    [...w.querySelectorAll("button")].find((b) => b.textContent === "Normalizza").click();
    const after = w.getValue().map((r) => +r.weight.toFixed(6)).join();
    const good = w.querySelector(".tot").classList.contains("ok");
    w.remove();
    return ok(before === "0.3,0.3" && bad && after === "0.5,0.5" && good && last, `${before} ${after}`);
  });
  await t("ui.button opzioni", () => {
    const b = ui.button("X", { primary: true, small: true, disabled: true, ariaLabel: "Etichetta" });
    return ok(b.classList.contains("primary") && b.classList.contains("small") && b.disabled && b.getAttribute("aria-label") === "Etichetta" && b.type === "button");
  });
  await t("ui.spinner role=status", () => eq(ui.spinner().getAttribute("role"), "status"));
  await t("ui.progress set, indeterminate, done", () => {
    const p = ui.progress({ label: "Download" });
    p.set(3, 10, "uno");
    const now = p.querySelector('[role="progressbar"]').getAttribute("aria-valuenow");
    const text = p.textContent;
    p.indeterminate("due");
    const ind = p.classList.contains("indeterminate");
    p.done("fatto");
    return ok(now === "30" && text.includes("3 di 10") && ind && p.textContent.includes("fatto"), `${now} ${text}`);
  });
  await t("ui.steps", () => {
    const s = ui.steps(["a", "b", "c"], 1, { error: true });
    return ok(s.children[0].classList.contains("done") && s.children[1].classList.contains("error") && s.children[1].getAttribute("aria-current") === "step");
  });
  await t("ui.skeleton aria-busy", () => eq(ui.skeleton({ block: true }).getAttribute("aria-busy"), "true"));
  await t("ui.notice tipi e lista", () => {
    const a = ui.notice("bad", ["x", "y"]);
    const b = ui.notice("strano", "x");
    return ok(a.getAttribute("role") === "alert" && a.textContent === "xy" && b.classList.contains("info"));
  });
  await t("ui.modal: annulla -> false", async () => {
    const m = ui.modal({ title: "T", body: "B" });
    const cancel = [...m.querySelectorAll("button")].find((b) => b.textContent === "Annulla");
    cancel.click();
    return eq(await m, false);
  });
  await t("ui.modal: conferma -> true, .result", async () => {
    const m = ui.modal({ title: "T", body: "B", confirmLabel: "Sì" });
    [...m.querySelectorAll("button")].find((b) => b.textContent === "Sì").click();
    return ok((await m) === true && (await m.result) === true && !document.body.contains(m));
  });
  await t("ui.modal: Esc -> false", async () => {
    const m = ui.modal({ title: "T", body: "B" });
    m.dispatchEvent(new Event("cancel", { cancelable: true }));
    return eq(await m, false);
  });
  await t("ui.modal: requireText blocca la conferma", async () => {
    const m = ui.modal({ title: "T", body: "B", confirmLabel: "Ok", requireText: "CHIUDI", danger: true });
    const confirm = [...m.querySelectorAll("button")].find((b) => b.textContent === "Ok");
    const input = m.querySelector("input");
    const before = confirm.disabled;
    input.value = "CHIUDI";
    input.dispatchEvent(new Event("input"));
    const after = confirm.disabled;
    const label = m.querySelector("label");
    confirm.click();
    return ok(before && !after && (await m) === true && label && label.htmlFor === input.id, `${before} ${after}`);
  });
  await t("ui.modal: titolo con markup resta testo", async () => {
    const m = ui.modal({ title: "<i>x</i>", body: "<b>y</b>" });
    const r = ok(!m.querySelector("i") && !m.querySelector(".modal-body b") && m.textContent.includes("<i>x</i>"));
    m.close_(false);
    await m;
    return r;
  });
  await t("ui.toast compare e sparisce", async () => {
    const el = ui.toast("ciao <b>", { timeout: 50, tone: "ok" });
    const inHost = document.getElementById("toast-host").contains(el) && !el.querySelector("b");
    await sleep(120);
    return ok(inHost && !document.body.contains(el));
  });
  await t("ui.empty con azione href", () => {
    const e = ui.empty("Titolo", "Testo", { label: "Vai", href: "#/dati" });
    return ok(e.querySelector("a.btn").getAttribute("href") === "#/dati" && e.querySelector("h2"));
  });
  await t("ui.term: spiegazione su fuoco, chiave sconosciuta = testo semplice", async () => {
    const tm = ui.term("sharpe");
    sandbox.appendChild(tm);
    tm.focus();
    const tip = document.getElementById("ta-tip");
    const shown = tip && !tip.hidden && tip.textContent.includes("Sharpe") && tm.getAttribute("aria-describedby") === "ta-tip";
    tm.blur();
    const hidden = tip.hidden;
    const unknown = ui.term("chiave_inesistente", "Etichetta");
    tm.remove();
    return ok(shown && hidden && !unknown.classList.contains("term") && unknown.textContent === "Etichetta");
  });
  await t("ui.dismissTip nasconde la spiegazione", () => {
    const tm = ui.term("beta");
    sandbox.appendChild(tm);
    tm.dispatchEvent(new MouseEvent("mouseenter"));
    ui.dismissTip();
    const r = ok(document.getElementById("ta-tip").hidden);
    tm.remove();
    return r;
  });
  await t("ui.errorCard(null) e ({}) senza null/[object Object]", () => {
    const a = ui.errorCard(null);
    const b = ui.errorCard({});
    const c = ui.errorCard("solo testo");
    return [cleanText(a), cleanText(b), cleanText(c)].find((x) => x !== true) || ok(c.textContent.includes("solo testo"));
  });
  await t("ui.errorCard: messaggio del server come testo, codice e HTTP", () => {
    const e = new api.ApiError(500, "internal", "Errore <script>x</script>");
    const c = ui.errorCard(e, { onRetry: () => {} });
    return ok(!c.querySelector("script") && c.textContent.includes("<script>") && c.textContent.includes("codice: internal · HTTP 500") && c.textContent.includes("Riprova"));
  });
  await t("ui.errorCard not_cached offre il download", () => {
    const c = ui.errorCard(new api.ApiError(409, "not_cached", "Mancano i prezzi."), { ticker: "NVDA", onRetry: () => {} });
    return ok(c.textContent.includes("Scarica i dati di NVDA") && c.textContent.includes("Mancano i dati di NVDA"));
  });
  await t("ui.errorCard timeout ha un titolo chiaro", () => {
    const c = ui.errorCard(new api.ApiError(0, "timeout", "Il server non ha risposto."));
    return ok(c.textContent.includes("Il server non risponde"), c.textContent);
  });
  await t("ui.chartPlaceholder ha un nome accessibile", () => ok(ui.chartPlaceholder().getAttribute("aria-label")));
  await t("ui.show", () => eq([ui.show(null), ui.show(NaN), ui.show(1234.5), ui.show(3), ui.show("x"), ui.show({})].join("|"), "n/d|n/d|1.234,50|3|x|n/d"));
}

// ------------------------------------------------------------------ glossary

async function testGlossary() {
  await t("glossary: almeno 100 voci con etichetta e testo", () => {
    const list = glossary.terms();
    const bad = list.filter(([, e]) => !e.label || !e.text || e.text.length < 20);
    return ok(list.length >= 100 && !bad.length, `${list.length} voci, incomplete: ${bad.map(([k]) => k).join(",")}`);
  });
  await t("glossary.lookup sconosciuta e prototipo", () => ok(glossary.lookup("nessuna") === null && glossary.lookup("toString") === null && glossary.lookup("pe").label));
}

// ------------------------------------------------------------------ api

async function testApi() {
  await t("api.get: parametri (booleani, liste, vuoti)", async () => {
    handlers.unshift((url) => (url.pathname === "/api/x" ? json({ q: url.search }) : null));
    const r = await api.get("/api/x", { a: true, b: ["N", "M"], c: null, d: "" });
    handlers.shift();
    return eq(r.q, "?a=1&b=N%2CM");
  });
  await t("api.post: token, Content-Type, corpo JSON", async () => {
    let seen = null;
    handlers.unshift((url, init) => { if (url.pathname === "/api/p") { seen = init; return json({ ok: 1 }); } return null; });
    await api.post("/api/p", { a: 1 });
    handlers.shift();
    return ok(seen.headers["X-TA-Token"] === "tok-test" && seen.headers["Content-Type"] === "application/json" && seen.body === '{"a":1}' && seen.method === "POST");
  });
  await t("api.put e api.del portano il token", async () => {
    const seen = [];
    handlers.unshift((url, init) => { if (url.pathname === "/api/q") { seen.push(init); return json({}); } return null; });
    await api.put("/api/q", { b: 2 });
    await api.del("/api/q");
    handlers.shift();
    return ok(seen[0].method === "PUT" && seen[1].method === "DELETE" && seen.every((i) => i.headers["X-TA-Token"] === "tok-test"));
  });
  await t("api: GET non manda il token", async () => {
    let seen = null;
    handlers.unshift((url, init) => { if (url.pathname === "/api/g") { seen = init; return json({}); } return null; });
    await api.get("/api/g");
    handlers.shift();
    return ok(!("X-TA-Token" in seen.headers));
  });
  await t("api: 500 JSON -> ApiError con codice e messaggio del server", async () => {
    handlers.unshift((url) => (url.pathname === "/api/e" ? json({ error: "Rotto.", code: "internal" }, 500) : null));
    try { await api.get("/api/e"); return "nessun errore"; } catch (err) {
      return ok(err instanceof api.ApiError && err.status === 500 && err.code === "internal" && err.message === "Rotto.", JSON.stringify(err));
    } finally { handlers.shift(); }
  });
  await t("api: 500 non JSON -> messaggio italiano", async () => {
    handlers.unshift((url) => (url.pathname === "/api/e2" ? new Response("boom", { status: 500, headers: { "Content-Type": "text/plain" } }) : null));
    try { await api.get("/api/e2"); return "nessun errore"; } catch (err) {
      return ok(err.code === "http_500" && /Errore interno/.test(err.message), err.code + " " + err.message);
    } finally { handlers.shift(); }
  });
  await t("api: 409 con campi extra", async () => {
    handlers.unshift((url) => (url.pathname === "/api/e3" ? json({ error: "Manca.", code: "not_cached", ticker: "NVDA" }, 409) : null));
    try { await api.get("/api/e3"); return "nessun errore"; } catch (err) {
      return ok(err.code === "not_cached" && err.extra.ticker === "NVDA");
    } finally { handlers.shift(); }
  });
  await t("api: rete assente -> codice network", async () => {
    handlers.unshift((url) => { if (url.pathname === "/api/n") throw new TypeError("Failed to fetch"); return null; });
    try { await api.get("/api/n"); return "nessun errore"; } catch (err) {
      return ok(err.code === "network" && err.status === 0 && /non risponde/.test(err.message));
    } finally { handlers.shift(); }
  });
  await t("api: server che non risponde -> codice timeout", async () => {
    handlers.unshift((url, init) => (url.pathname === "/api/slow" ? hang(init) : null));
    const t0 = performance.now();
    try { await api.get("/api/slow", undefined, { timeout: 200 }); return "nessun errore"; } catch (err) {
      const ms = performance.now() - t0;
      return ok(err.code === "timeout" && ms < 2000 && /secondi/.test(err.message), `${err.code} dopo ${Math.round(ms)} ms`);
    } finally { handlers.shift(); }
  });
  await t("api: segnale annullato -> codice aborted", async () => {
    handlers.unshift((url, init) => (url.pathname === "/api/slow2" ? hang(init) : null));
    const c = new AbortController();
    setTimeout(() => c.abort(), 30);
    try { await api.get("/api/slow2", undefined, { signal: c.signal }); return "nessun errore"; } catch (err) {
      return eq(err.code, "aborted");
    } finally { handlers.shift(); }
  });
  await t("api: segnale già annullato", async () => {
    const c = new AbortController();
    c.abort();
    handlers.unshift((url, init) => (url.pathname === "/api/slow3" ? hang(init) : null));
    try { await api.get("/api/slow3", undefined, { signal: c.signal }); return "nessun errore"; } catch (err) {
      return eq(err.code, "aborted");
    } finally { handlers.shift(); }
  });
  await t("api: risposta di testo", async () => {
    handlers.unshift((url) => (url.pathname === "/api/md" ? new Response("# Titolo", { headers: { "Content-Type": "text/markdown" } }) : null));
    const r = await api.get("/api/md");
    handlers.shift();
    return eq(r, "# Titolo");
  });
  await t("api.job: avvio, avanzamento, risultato", async () => {
    let polls = 0;
    const progress = [];
    handlers.unshift((url, init) => {
      if (url.pathname === "/api/run" && init.method === "POST") return json({ job_id: "j1" }, 202);
      if (url.pathname === "/api/jobs/j1") {
        polls += 1;
        return json(polls < 3 ? { id: "j1", status: "running", done: polls, total: 3 } : { id: "j1", status: "done", done: 3, total: 3, result: { v: 42 } });
      }
      return null;
    });
    const r = await api.job("/api/run", { a: 1 }, { onProgress: (j) => progress.push(j.status), interval: 20 });
    handlers.shift();
    return ok(r && r.v === 42 && progress.join() === "running,running,done", JSON.stringify({ r, progress }));
  });
  await t("api.job: risposta senza job_id restituita com'è", async () => {
    handlers.unshift((url) => (url.pathname === "/api/now" ? json({ v: 1 }) : null));
    const r = await api.job("/api/now", {});
    handlers.shift();
    return eq(r.v, 1);
  });
  await t("api.job: errore del calcolo -> job_error", async () => {
    handlers.unshift((url, init) => {
      if (url.pathname === "/api/run2" && init.method === "POST") return json({ job_id: "j2" }, 202);
      if (url.pathname === "/api/jobs/j2") return json({ id: "j2", status: "error", error: "Dati insufficienti." });
      return null;
    });
    try { await api.job("/api/run2", {}, { interval: 20 }); return "nessun errore"; } catch (err) {
      return ok(err.code === "job_error" && err.message === "Dati insufficienti.");
    } finally { handlers.shift(); }
  });
  await t("api.job: annullare cancella il lavoro sul server (DELETE)", async () => {
    let deleted = false;
    handlers.unshift((url, init) => {
      if (url.pathname === "/api/run3" && init.method === "POST") return json({ job_id: "j3" }, 202);
      if (url.pathname === "/api/jobs/j3" && init.method === "DELETE") { deleted = true; return json({ cancelled: true }); }
      if (url.pathname === "/api/jobs/j3") return json({ id: "j3", status: "running", done: 0, total: 1 });
      return null;
    });
    const c = new AbortController();
    setTimeout(() => c.abort(), 120);
    try { await api.job("/api/run3", {}, { signal: c.signal, interval: 20 }); return "nessun errore"; } catch (err) {
      await sleep(30);
      return ok(err.code === "aborted" && deleted, `${err.code} deleted=${deleted}`);
    } finally { handlers.shift(); }
  });
  await t("api.routes, findRoute, hasRoute", async () => {
    handlers.unshift((url) => (url.pathname === "/api/meta/routes"
      ? json({ routes: [{ method: "POST", pattern: "/api/data/download", module: "routes_data" }, { method: "GET", pattern: "/api/meta" }] }) : null));
    const r = await api.findRoute("POST", /download/);
    const yes = await api.hasRoute("GET", "/api/meta");
    const no = await api.hasRoute("GET", "/api/nope");
    handlers.shift();
    return ok(r && r.pattern === "/api/data/download" && yes && !no);
  });
  await t("api.token dal meta", () => eq(api.token(), "tok-test"));
}

// ------------------------------------------------------------------ app (router)

function snapshotFixture(over = {}) {
  const n = 60;
  const dates = [];
  const close = [];
  const d0 = new Date(Date.UTC(2026, 6, 1));
  for (let i = 0; i < n; i++) {
    dates.push(new Date(d0.getTime() + i * 86400000).toISOString().slice(0, 10));
    close.push(i === 10 ? null : 100 + i);
  }
  return {
    ticker: "EVL", name: "<img src=x onerror=window.__xss=1>Evil & Co", kind: "stock", as_of: dates[n - 1],
    technicals: { price: 164.79, change_1d: -0.051, last_date: dates[n - 1], ret_1s: 0.01, ret_1m: null, ret_3m: -0.2, ret_6m: null, ret_1a: null,
      range_pos_52w: 0.4, low_52w: 100, high_52w: 200, from_high_52w: -0.18, vol_30d: 0.3, max_dd_1y: -0.2, atr14: 3.2, atr14_pct: 0.02,
      rsi14: 55, vs_sma50: 0.02, vs_sma200: null, macd_hist: 0.1, volume: 1.2e6, avg_volume_30d: 1e6, rows: 60 },
    fundamentals: { currency: "USD", name: "Evil", exchange: "<b>NMS</b>", sector: "<i>Tech</i>", summary: "<script>window.__xss=2</script>Descrizione",
      pe_trailing: 20.83, pe_forward: null, market_cap: 4.0e12, recommendation: "strong_buy", analyst_count: 12, target_mean: 200, target_low: 150, target_high: 250,
      dividend_yield: 0.0058, payout_ratio: 0.035, profit_margin: 0.637 },
    checks: [{ key: "trend", status: "ok", label: "<u>Trend</u>", text: "<em>testo</em>" }, { key: "valuation", status: "na", label: "Valutazione", text: "n/d" }],
    series: { dates, close, sma50: close.map(() => null), sma200: close.map((v, i) => (i > 30 ? 120 : null)) },
    ...over,
  };
}

function titoloHandlers(snap, { agents = "off", snapStatus = 200 } = {}) {
  return (url) => {
    if (url.pathname === "/api/ticker/search") return json({ results: [{ ticker: url.searchParams.get("q").toUpperCase(), name: "x", on_disk: true }] });
    if (/^\/api\/ticker\/[^/]+\/snapshot$/.test(url.pathname)) {
      if (snapStatus !== 200) return json({ error: "Rotto dal server finto.", code: "internal" }, snapStatus);
      return json(snap);
    }
    if (url.pathname === "/api/agents/settings") {
      return agents === "off" ? json({ error: "Agenti spenti.", code: "agents_unavailable" }, 503) : null;
    }
    if (url.pathname === "/api/agents/history") return json({ analyses: [] });
    if (url.pathname === "/api/agents/recent") return json({ error: "x", code: "internal" }, 500);
    return null;
  };
}

async function go(hash) {
  location.hash = hash;
  await app.route();
}

async function testApp() {
  await t("app.PAGES: nove pagine", () => eq(app.PAGES.map((p) => p.key).join(), "titolo,grafici,azienda,portafoglio,strategie,screener,dati,consulente,etoro"));
  await t("app.parseHash pagina, argomenti, query", () => {
    const p = app.parseHash("#/grafici/NVDA?x=1&y=a%20b");
    return ok(p.page === "grafici" && p.params[0] === "NVDA" && p.query.get("y") === "a b" && !p.legacy);
  });
  await t("app.parseHash forma vecchia #NVDA e #NVDA/id", () => {
    const a = app.parseHash("#nvda");
    const b = app.parseHash("#NVDA/abc123");
    return ok(a.legacy && a.page === "titolo" && a.params[0] === "NVDA" && b.query.get("analisi") === "abc123");
  });
  await t("app.parseHash vuoto -> titolo", () => eq(app.parseHash("").page, "titolo"));
  await t("app.parseHash percent-encoding sbagliato non lancia", () => eq(app.parseHash("#/titolo/%E0%A4%A").params[0], "%E0%A4%A"));
  await t("app.buildHash codifica e scarta i vuoti", () => eq(app.buildHash("titolo", ["^GSPC", null], { a: 1, b: null, c: "" }), "#/titolo/%5EGSPC?a=1"));
  await t("app.buildHash con URLSearchParams", () => eq(app.buildHash("dati", [], new URLSearchParams("x=1")), "#/dati?x=1"));
  await t("app.setQuery unisce e toglie", () => {
    history.replaceState(null, "", "#/screener?a=1&b=2");
    const q = app.setQuery({ b: null, c: 3 });
    const r = eq(location.hash, "#/screener?a=1&c=3");
    return r === true ? eq(q.get("c"), "3") : r;
  });
  await t("app.loadCharts carica charts.js", async () => {
    const c = await app.loadCharts();
    return ok(c.available === true && typeof c.TimeChart === "function" && typeof c.sparkline === "function");
  });
  await t("app.state ha i campi del contratto", () => ok(["ticker", "features", "profile"].every((k) => k in app.state)));

  // A #view for the router, created after app.js loaded (so its own boot did not run).
  const view = document.createElement("div");
  view.id = "view";
  view.tabIndex = -1;
  sandbox.appendChild(view);

  await t("router: pagina sconosciuta", async () => {
    await go("#/inesistente");
    return ok(view.textContent.includes("Pagina non trovata") && document.title.startsWith("Pagina non trovata"));
  });
  await t("router: hash con markup resta testo", async () => {
    window.__xss = undefined;
    await go("#/%3Cimg%20src%3Dx%20onerror%3Dwindow.__xss%3D1%3E");
    await sleep(50);
    return ok(!view.querySelector("img") && view.textContent.includes("<img") && window.__xss === undefined, view.innerHTML.slice(0, 200));
  });
  await t("router: una pagina il cui mount lancia mostra la scheda di errore", async () => {
    app._setPageModule("grafici", { meta: {}, mount() { throw new Error("guasto <b>x</b>"); } });
    await go("#/grafici/NVDA");
    const card = view.querySelector(".error-card");
    return ok(card && card.textContent.includes("guasto <b>x</b>") && !card.querySelector("b") && card.textContent.includes("Riprova"), view.textContent);
  });
  await t("router: mount asincrono che rifiuta", async () => {
    app._setPageModule("grafici", { meta: {}, async mount() { await sleep(5); throw new api.ApiError(500, "internal", "Errore interno finto."); } });
    await go("#/grafici/NVDA?z=1");
    return ok(view.textContent.includes("Errore interno finto.") && view.textContent.includes("HTTP 500"));
  });
  await t("router: cleanup e segnale annullato quando si cambia pagina", async () => {
    let cleaned = 0;
    let signal = null;
    app._setPageModule("grafici", { meta: {}, mount(root, ctx) { signal = ctx.signal; root.append("G"); return () => { cleaned += 1; }; } });
    await go("#/grafici/AAA");
    await go("#/inesistente2");
    return ok(cleaned === 1 && signal && signal.aborted, `cleaned=${cleaned} aborted=${signal && signal.aborted}`);
  });
  await t("router: cambi di hash rapidi montano una sola pagina, timer puliti", async () => {
    const live = new Set();
    let mounts = 0;
    let cleanups = 0;
    let staleSetQuery = null;
    app._setPageModule("grafici", {
      meta: {},
      async mount(root, ctx) {
        mounts += 1;
        const me = ctx.params[0];
        await sleep(me === "A" ? 120 : 40);
        root.append("pagina " + me);
        const timer = setInterval(() => {}, 1000);
        live.add(timer);
        if (me === "A") staleSetQuery = () => ctx.setQuery({ stale: 1 });
        return () => { clearInterval(timer); live.delete(timer); cleanups += 1; };
      },
    });
    location.hash = "#/grafici/A";
    const p1 = app.route();
    location.hash = "#/grafici/B";
    const p2 = app.route();
    location.hash = "#/grafici/C";
    const p3 = app.route();
    await Promise.all([p1, p2, p3]);
    await sleep(200);
    const text = norm(view.textContent);
    const before = location.hash;
    if (staleSetQuery) staleSetQuery();
    const hashKept = location.hash === before;
    return ok(text === "pagina C" && live.size === 1 && hashKept, `testo="${text}" timer vivi=${live.size} mount=${mounts} cleanup=${cleanups} hash=${location.hash}`);
  });
  await t("router: forma vecchia #ENI.MI diventa #/titolo/ENI.MI", async () => {
    handlers.unshift(titoloHandlers(snapshotFixture({ ticker: "ENI.MI" })));
    await go("#ENI.MI");
    handlers.shift();
    return ok(location.hash.split("?")[0] === "#/titolo/ENI.MI", location.hash);
  });
  app._setPageModule("grafici", null);

  // ---------------- Titolo with fake data
  await t("titolo: dati del server con markup restano testo, nessun NaN/null", async () => {
    window.__xss = undefined;
    handlers.unshift(titoloHandlers(snapshotFixture()));
    await go("#/titolo/EVL");
    await sleep(300);
    handlers.shift();
    const text = norm(view.textContent);
    const injected = [...view.querySelectorAll("img, script, u, em, i:not(.tac-key), b")]
      .find((e) => e.tagName !== "B" || e.textContent === "NMS");
    if (injected) return "markup inserito: " + injected.outerHTML;
    if (window.__xss !== undefined) return "script eseguito";
    if (!text.includes("<img src=x onerror=window.__xss=1>Evil & Co")) return "nome mancante";
    if (!text.includes("<script>window.__xss=2</script>Descrizione")) return "descrizione mancante";
    if (!text.includes("164,79 $")) return "prezzo non formattato";
    if (!text.includes("consenso: acquisto deciso")) return "consenso non tradotto";
    return cleanText(view);
  });
  await t("titolo: indice senza valuta, senza Azienda, senza dimensione", async () => {
    handlers.unshift(titoloHandlers(snapshotFixture({ ticker: "^GSPC", name: "S&P 500", kind: "index",
      fundamentals: { currency: "USD", is_fund: true, kind: "index" } })));
    await go("#/titolo/%5EGSPC");
    await sleep(300);
    handlers.shift();
    const text = norm(view.textContent);
    const links = [...view.querySelectorAll(".links-row a")].map((a) => a.textContent).join("|");
    return ok(text.includes("164,79 punti") && !links.includes("Azienda") && !links.includes("Il fondo") && text.includes("L'indice") && !text.includes("Patrimonio gestito") && text.includes("non si compra direttamente"), links)
      === true ? cleanText(view) : "testo: " + text.slice(0, 400);
  });
  await t("titolo: cambio con 4 decimali", async () => {
    handlers.unshift(titoloHandlers(snapshotFixture({ ticker: "EURUSD=X", name: "EUR/USD", kind: "fx",
      technicals: { ...snapshotFixture().technicals, price: 1.10934, volume: 0, avg_volume_30d: 0 }, fundamentals: { currency: "USD", kind: "fx" } })));
    await go("#/titolo/EURUSD%3DX");
    await sleep(300);
    handlers.shift();
    const text = norm(view.textContent);
    return ok(text.includes("1,1093") && text.includes("Il cambio") && !/Volume ultimo giorno/.test(text), text.slice(0, 300));
  });
  await t("titolo: snapshot 500 -> scheda di errore con Riprova", async () => {
    handlers.unshift(titoloHandlers(snapshotFixture(), { snapStatus: 500 }));
    await go("#/titolo/EVL?x=2");
    await sleep(100);
    handlers.shift();
    const text = norm(view.textContent);
    return ok(text.includes("Rotto dal server finto.") && text.includes("Riprova") && text.includes("HTTP 500"), text) === true ? cleanText(view) : text;
  });
  await t("titolo: pagina iniziale con archivio in errore", async () => {
    handlers.unshift(titoloHandlers(snapshotFixture()));
    await go("#/titolo");
    await sleep(300);
    handlers.shift();
    return ok(view.textContent.includes("Archivio non disponibile"), view.textContent.slice(0, 300));
  });
  await t("titolo: lasciare la pagina distrugge il grafico", async () => {
    handlers.unshift(titoloHandlers(snapshotFixture()));
    await go("#/titolo/EVL");
    await sleep(200);
    const had = Boolean(view.querySelector(".tac"));
    await go("#/inesistente3");
    handlers.shift();
    return ok(had && !document.querySelector("#view .tac"));
  });
  view.remove();
}

// ------------------------------------------------------------------ charts

function box(width = 600) {
  const b = document.createElement("div");
  b.style.width = width + "px";
  chartsBox.appendChild(b);
  return b;
}

function isoDays(n, start = Date.UTC(2024, 0, 1)) {
  return Array.from({ length: n }, (_, i) => new Date(start + i * 86400000).toISOString().slice(0, 10));
}

async function testCharts() {
  const charts = await app.loadCharts();
  await t("charts: esporta tutte le funzioni del contratto", () => {
    const names = ["TimeChart", "line", "bars", "scatter", "heatmap", "fan", "histogram", "barList", "sparkline"];
    const missing = names.filter((n) => typeof charts[n] !== "function" || typeof charts.default[n] !== "function");
    return ok(!missing.length, missing.join());
  });
  await t("charts.formatCompact usa le unità di fmt.big", () => eq([charts.formatCompact(1.5e6), charts.formatCompact(2e9), charts.formatCompact(3e12)].join("|"), "1,5 mln|2 mld|3 mila mld"));

  const make = (opts = {}) => new charts.TimeChart(box(), { height: 220, panes: [{ id: "price", weight: 1 }], ...opts });
  await t("TimeChart: dati vuoti", () => {
    const c = make();
    c.setData({ dates: [], panes: {} });
    c.drawNow();
    c.setPreset("1M").setScale("log").setMode("percent").setRange("2024-01-01", "2024-02-01");
    c.drawNow();
    c.toggleTable(true);
    const r = cleanText(c.root);
    c.destroy();
    return r;
  });
  await t("TimeChart: un solo punto", () => {
    const c = make();
    c.setData({ dates: ["2024-01-02"], panes: { price: { series: [{ type: "line", values: [100], name: "Chiusura" }] } } });
    c.drawNow();
    c.setScale("log");
    c.drawNow();
    c.toggleTable(true);
    const r = cleanText(c.root);
    c.destroy();
    return r;
  });
  await t("TimeChart: NaN e null nei dati, valori n/d nella lettura", () => {
    const c = make();
    const v = [100, null, NaN, 103, undefined, 105];
    c.setData({ dates: isoDays(6), panes: { price: { series: [{ type: "line", values: v, name: "A" }, { type: "line", values: [1, 2, 3, 4, 5, 6], name: "B" }] } } });
    c.drawNow();
    const items = c.legendItems(c.layout.panes[0], 2);
    const a = items.find((i) => i.name === "A");
    c.toggleTable(true);
    const r = cleanText(c.root);
    c.destroy();
    return a && a.value === "n/d" ? r : "valore letto: " + (a && a.value);
  });
  await t("TimeChart: candele con NaN", () => {
    const c = make();
    c.setData({ dates: isoDays(5), panes: { price: { series: [{ type: "candles", open: [1, 2, NaN, 4, 5], high: [2, 3, NaN, 5, 6], low: [0.5, 1, null, 3, 4], close: [1.5, 2.5, null, 4.5, 5.5] }] } } });
    c.drawNow();
    c.destroy();
  });
  await t("TimeChart: scala log con valori negativi e zero", () => {
    const c = make({ scale: "log" });
    c.setData({ dates: isoDays(6), panes: { price: { series: [{ type: "line", values: [-5, 0, 10, 100, 1000, 50], name: "X" }] } } });
    c.drawNow();
    const P = c.layout.panes[0];
    const ticks = c.paneTicks(P, 5);
    c.destroy();
    return ok(ticks.length >= 2 && ticks.every((tk) => Number.isFinite(tk.v) && tk.label !== "n/d"), JSON.stringify(ticks));
  });
  await t("TimeChart: scala log con soli valori negativi ripiega sul lineare", () => {
    const c = make({ scale: "log" });
    c.setData({ dates: isoDays(4), panes: { price: { series: [{ type: "line", values: [-5, -4, -3, -2], name: "X" }] } } });
    c.drawNow();
    const P = c.layout.panes[0];
    const r = ok(!P.log && Number.isFinite(P.vlo) && Number.isFinite(P.vhi), JSON.stringify({ log: P.log, lo: P.vlo, hi: P.vhi }));
    c.destroy();
    return r;
  });
  await t("TimeChart: minimo uguale al massimo", () => {
    const c = make();
    c.setData({ dates: isoDays(10), panes: { price: { series: [{ type: "line", values: Array(10).fill(100), name: "X" }] } } });
    c.drawNow();
    const P = c.layout.panes[0];
    const ticks = c.paneTicks(P, 5);
    c.setScale("log");
    c.drawNow();
    const P2 = c.layout.panes[0];
    const ticks2 = c.paneTicks(P2, 5);
    c.destroy();
    const labels = new Set(ticks.map((x) => x.label));
    return ok(P.vlo < 100 && P.vhi > 100 && ticks.length >= 2 && labels.size === ticks.length && ticks2.length >= 1, JSON.stringify({ ticks, ticks2 }));
  });
  await t("TimeChart: modalità percentuale con formato del pannello", () => {
    const c = make();
    c.setData({ dates: isoDays(3), panes: { price: { series: [{ type: "line", values: [100, 110, 121], name: "Chiusura" }], format: (v) => fmt.money(v, "USD") } } });
    c.setMode("percent");
    c.drawNow();
    const P = c.layout.panes[0];
    const v1 = c.legendItems(P, 1).find((i) => i.name === "Chiusura").value;
    const v2 = c.legendItems(P, 2).find((i) => i.name === "Chiusura").value;
    const ticks = c.paneTicks(P, 5).map((x) => x.label);
    c.setMode("price");
    c.drawNow();
    const p2 = c.legendItems(c.layout.panes[0], 2).find((i) => i.name === "Chiusura").value;
    c.destroy();
    return ok(v1 === "+10,00%" && v2 === "+21,00%" && ticks.every((x) => x.endsWith("%")) && norm(p2) === "121,00 $", JSON.stringify({ v1, v2, ticks, p2 }));
  });
  await t("TimeChart: scala log, valori letti uguali ai dati", () => {
    const c = make({ scale: "log" });
    const vals = [1, 10, 100, 1000, 10000];
    c.setData({ dates: isoDays(5), panes: { price: { series: [{ type: "line", values: vals, name: "X" }] } } });
    c.drawNow();
    const P = c.layout.panes[0];
    const got = vals.map((_, i) => c.legendItems(P, i).find((it) => it.name === "X").value);
    const ticks = c.paneTicks(P, 6).map((x) => x.label);
    c.destroy();
    return ok(P.log && got.join("|") === "1,00|10,00|100,00|1.000,00|10.000,00" && ticks.includes("100") && ticks.includes("1.000"), JSON.stringify({ got, ticks }));
  });
  await t("TimeChart: evento hover con indice e valori", async () => {
    const c = make();
    const vals = Array.from({ length: 50 }, (_, i) => 100 + i);
    c.setData({ dates: isoDays(50), panes: { price: { series: [{ type: "line", values: vals, name: "X" }] } } });
    c.drawNow();
    let got = null;
    c.on("hover", (h) => { got = h; });
    const r = c.stage.getBoundingClientRect();
    const L = c.layout;
    const x = r.left + L.plotL + (L.plotR - L.plotL) * 0.5;
    const y = r.top + (L.panes[0].top + L.panes[0].bottom) / 2;
    c.stage.dispatchEvent(new PointerEvent("pointermove", { clientX: x, clientY: y, bubbles: true, pointerType: "mouse" }));
    await sleep(30);
    c.destroy();
    return ok(got && Number.isInteger(got.index) && got.values.price[0].value === vals[got.index] && got.date === isoDays(50)[got.index], JSON.stringify(got));
  });
  await t("TimeChart: setRange emette range, setPreset, toPNG, nome accessibile, tabella", async () => {
    const c = make({ label: "Prezzo di prova" });
    const dates = isoDays(400);
    c.setData({ dates, panes: { price: { series: [{ type: "line", values: dates.map((_, i) => 50 + i), name: "X" }] } }, markers: [{ date: dates[100], kind: "dividend", text: "<b>0,5</b>" }] });
    let range = null;
    c.on("range", (r) => { range = r; });
    c.setRange(dates[10], dates[60]);
    c.drawNow();
    await sleep(30);
    c.setPreset("1M");
    const png = c.toPNG("Titolo");
    c.toggleTable(true);
    const rows = c.tableEl.querySelectorAll("tbody tr").length;
    const label = c.stage.getAttribute("aria-label");
    const btn = c.tableBtn.textContent;
    const markupInTable = c.tableEl.querySelector("b");
    c.destroy();
    return ok(range && png.startsWith("data:image/png") && rows > 0 && label === "Prezzo di prova" && btn === "Grafico" && !markupInTable,
      JSON.stringify({ range, rows, label, btn }));
  });
  await t("TimeChart: destroy toglie il nodo e ferma gli osservatori", () => {
    const b = box();
    const c = new charts.TimeChart(b, { height: 200 });
    c.setData({ dates: isoDays(5), panes: { price: { series: [{ type: "line", values: [1, 2, 3, 4, 5] }] } } });
    c.destroy();
    window.dispatchEvent(new Event("resize"));
    document.documentElement.setAttribute("data-theme", "dark");
    document.documentElement.removeAttribute("data-theme");
    c.destroy();
    return ok(!b.firstChild);
  });

  const robust = [
    ["line", (b, d) => charts.line(b, { series: [{ name: "A", dates: d.dates, values: d.values }, { name: "B", dates: d.dates, values: d.values.map((v) => (v == null ? v : v * 2)) }], yFormat: "pct" })],
    ["fan", (b, d) => charts.fan(b, { dates: d.dates, bands: [{ lower: d.values, upper: d.values.map((v) => (v == null ? v : v + 1)) }], median: d.values })],
    ["bars", (b, d) => charts.bars(b, { categories: d.dates.map((x) => x.slice(0, 7)), series: [{ name: "A", values: d.values.map((v) => (v == null ? v : -v)) }], yFormat: "pct" })],
    ["bars orizzontali impilate", (b, d) => charts.bars(b, { categories: d.dates, series: [{ name: "A", values: d.values }, { name: "B", values: d.values }], stacked: true, horizontal: true })],
    ["scatter", (b, d) => charts.scatter(b, { points: d.values.map((v, i) => ({ x: i, y: v, label: "p<b>" + i })), xLabel: "Rischio", yLabel: "Rendimento" })],
    ["heatmap", (b, d) => charts.heatmap(b, { rows: ["r1"], columns: d.dates, values: [d.values], format: "pct" })],
    ["histogram", (b, d) => charts.histogram(b, { edges: [...d.values.map((_, i) => i), d.values.length], counts: d.values.map((v) => (v == null ? 0 : Math.abs(v))) })],
    ["barList", (b, d) => charts.barList(b, d.values.map((v, i) => ({ label: "voce <i>" + i, value: v, tone: v > 0 ? "up" : "down" })), { format: "pct" })],
    ["sparkline", (b, d) => charts.sparkline(b, d.values, { format: "pct", table: true })],
  ];
  const datasets = {
    normali: { dates: isoDays(12), values: [0.1, -0.05, 0.2, 0.03, -0.1, 0.07, 0.01, 0.02, -0.03, 0.05, 0.06, -0.02] },
    vuoti: { dates: [], values: [] },
    "un punto": { dates: isoDays(1), values: [0.05] },
    "con NaN e null": { dates: isoDays(5), values: [0.1, NaN, null, 0.2, undefined] },
    "tutti uguali": { dates: isoDays(4), values: [0.1, 0.1, 0.1, 0.1] },
  };
  for (const [name, build] of robust) {
    for (const [dname, data] of Object.entries(datasets)) {
      await t(`charts.${name}: dati ${dname}`, () => {
        const b = box(380);
        const c = build(b, data);
        const chart = c.chart || c;
        if (chart.drawNow) chart.drawNow();
        if (chart.toggleTable && chart.tableBtn) chart.toggleTable(true);
        const root = c.root || b;
        const named = root.getAttribute && (root.getAttribute("aria-label") || root.querySelector("[aria-label]"));
        const hasTable = name === "barList" || Boolean(root.querySelector(".tac-tbl, table"));
        const markup = root.querySelector("b, i:not(.tac-key)");
        const r = cleanText(root);
        if (c.destroy) c.destroy();
        b.remove();
        if (!named) return "nessun nome accessibile";
        if (!hasTable) return "nessuna vista Tabella";
        if (markup) return "markup inserito: " + markup.outerHTML;
        return r;
      });
    }
  }
}

// ------------------------------------------------------------------ run

async function main() {
  await testFmt();
  await testUi();
  await testGlossary();
  await testApi();
  await testApp();
  await testCharts();
  const s = document.getElementById("summary");
  s.textContent = `Finito: ${passed} PASS, ${failed} FAIL`;
  s.className = failed ? "fail" : "pass";
  document.body.dataset.fail = String(failed);
  document.body.dataset.done = "1";
  history.replaceState(null, "", location.pathname + location.search);
}

main().catch((err) => {
  line(false, "esecuzione", err && err.stack);
  document.body.dataset.done = "1";
});
