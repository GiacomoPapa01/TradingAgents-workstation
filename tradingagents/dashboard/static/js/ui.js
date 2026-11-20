// DOM helpers and components. Every component returns a DOM node.
// Text is always inserted as text; only the `html` prop inserts markup, and it
// is used solely for HTML produced by this server (the agents' reports).

import * as api from "./api.js";
import * as fmt from "./fmt.js";
import { lookup } from "./glossary.js";

// ------------------------------------------------------------------ core helpers

/**
 * Create an element: h("div", {class: "card", onClick: fn}, "text", child, [more]).
 * Props: class/className, style (string or object), dataset, html (trusted markup),
 * on<Event> (listener), boolean attributes, anything else as an attribute.
 */
export function h(tag, props, ...children) {
  const el = tag instanceof Element ? tag : document.createElement(tag);
  if (props && (typeof props !== "object" || props instanceof Node || Array.isArray(props))) {
    children.unshift(props);
    props = null;
  }
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class" || key === "className") {
      const cls = Array.isArray(value) ? value.filter(Boolean).join(" ") : value;
      if (cls) el.setAttribute("class", cls);
    } else if (key === "style") {
      if (typeof value === "string") el.style.cssText = value;
      else for (const [p, v] of Object.entries(value)) {
        if (v === null || v === undefined) continue;
        if (p.startsWith("--")) el.style.setProperty(p, v);
        else el.style[p] = v;
      }
    } else if (key === "dataset") {
      for (const [k, v] of Object.entries(value)) if (v !== undefined && v !== null) el.dataset[k] = v;
    } else if (key === "html") {
      el.innerHTML = value;
    } else if (/^on/i.test(key)) {
      // listeners only: an inline handler string would run markup-like text as code
      if (typeof value === "function") el.addEventListener(key.slice(2).toLowerCase(), value);
    } else if ((key === "href" || key === "src" || key === "action") && /^\s*(javascript|vbscript|data:text\/html)/i.test(String(value))) {
      continue;
    } else if (key === "value" && "value" in el) {
      el.value = value;
    } else if (key === "checked" || key === "selected" || key === "disabled") {
      el[key] = Boolean(value);
      if (value) el.setAttribute(key, "");
    } else if (value === true) {
      el.setAttribute(key, "");
    } else {
      el.setAttribute(key, String(value));
    }
  }
  append(el, children);
  return el;
}

function append(el, children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false || child === true) continue;
    if (Array.isArray(child)) append(el, child);
    else if (child instanceof Node) el.appendChild(child);
    else el.appendChild(document.createTextNode(String(child)));
  }
}

/** Remove every child of el and return it. */
export function clear(el) {
  if (el) while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

/** Replace the content of el with children. */
export function render(el, ...children) {
  clear(el);
  append(el, children);
  return el;
}

/**
 * What to show for a value that may be missing: "n/d" for null, undefined, "" and
 * non-finite numbers, Italian digits for a raw number, the value itself otherwise.
 */
export function show(value) {
  if (value === null || value === undefined || value === "") return fmt.NA;
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return fmt.NA;
    return Number.isInteger(value) ? fmt.int(value) : fmt.num(value, 2);
  }
  if (typeof value === "object" && !(value instanceof Node) && !Array.isArray(value)) return fmt.NA;
  return value;
}

let uid = 0;
/** A unique id for label/aria wiring. */
export function id(prefix = "ta") {
  uid += 1;
  return `${prefix}-${uid}`;
}

// ------------------------------------------------------------------ layout

/** A card: {title, subtitle, actions, body, className, id, headingLevel}. */
export function card({ title, subtitle, actions, body, className, id: elId, headingLevel = 2, label } = {}) {
  const head = title || subtitle || actions
    ? h("div", { class: "card-head" },
      h("div", { class: "titles" },
        title ? h("h" + headingLevel, { class: "card-title" }, title) : null,
        subtitle ? h("div", { class: "card-sub" }, subtitle) : null),
      actions ? h("div", { class: "card-actions" }, actions) : null)
    : null;
  return h("section", { class: ["card", className], id: elId, "aria-label": label || (typeof title === "string" ? title : undefined) },
    head, h("div", { class: "card-body" }, body));
}

/**
 * A responsive grid. columns: a number (equal columns, collapsing on narrow
 * screens), "auto" (as many 260 px columns as fit) or a template like "3fr 2fr".
 */
export function grid(columns, ...children) {
  if (columns === "auto" || columns === "auto-sm") {
    return h("div", { class: ["grid", columns === "auto" ? "g-auto" : "g-auto-sm"] }, children);
  }
  if (typeof columns === "string") {
    return h("div", { class: "grid g-tpl", style: { gridTemplateColumns: columns } }, children);
  }
  const n = Math.max(1, Math.min(6, Number(columns) || 1));
  return h("div", { class: ["grid", "g-" + n], style: { "--cols": String(n) } }, children);
}

/** A page heading: {title, subtitle, actions}. */
export function pageHead({ title, subtitle, actions } = {}) {
  return h("div", { class: "page-head" },
    h("div", { class: "titles" }, h("h1", null, title), subtitle ? h("div", { class: "subtitle" }, subtitle) : null),
    actions ? h("div", { class: "actions no-print" }, actions) : null);
}

/** Key figures: [{label, value, tone, term, sub}]. A term key turns the label into a glossary term. */
export function stats(items) {
  return h("div", { class: "stats" }, (items || []).filter(Boolean).map((item) =>
    h("div", { class: "stat" },
      h("div", { class: "stat-label" }, item.term ? term(item.term, item.label) : item.label),
      h("div", { class: ["stat-value", item.tone] }, show(item.value)),
      item.sub ? h("div", { class: "stat-sub" }, item.sub) : null)));
}

/**
 * A key-value list: [[label, value, term?], ...]. Rows whose value is empty or
 * "n/d" are dropped unless keepEmpty; when nothing is left, an "n/d" note shows.
 */
export function dl(rows, { keepEmpty = false, emptyText = "Dati non disponibili per questo strumento." } = {}) {
  const kept = (rows || []).filter((r) => r && (keepEmpty || show(r[1]) !== fmt.NA));
  if (!kept.length) return h("p", { class: "small muted" }, emptyText);
  return h("dl", { class: "kv" }, kept.map(([label, value, key]) => [
    h("dt", null, key ? term(key, label) : label),
    h("dd", null, show(value)),
  ]));
}

// ------------------------------------------------------------------ table

function cellValue(row, col) {
  return typeof col.value === "function" ? col.value(row) : row[col.key];
}

function isMissing(v) {
  return v === null || v === undefined || v === "" || (typeof v === "number" && !Number.isFinite(v));
}

function compare(a, b) {
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b), "it", { numeric: true, sensitivity: "base" });
}

/**
 * A data table.
 * columns: [{key, label, num, format(value,row), render(row) -> node, value(row), term, sortable, tone(value,row), className}]
 * rows: array of objects; sort: true (every column sortable) or {key, dir: "asc"|"desc"};
 * onRowClick(row); maxHeight (px or css); empty: text when there are no rows; caption.
 */
export function table({ columns, rows, sort, onRowClick, maxHeight, empty = "Nessun dato da mostrare.", caption, label } = {}) {
  const cols = columns || [];
  const data = (rows || []).slice();
  let state = sort && typeof sort === "object" ? { key: sort.key, dir: sort.dir || "desc" } : { key: null, dir: "desc" };
  const sortable = (col) => col.sortable !== false && (sort !== undefined && sort !== false);

  const thead = h("thead");
  const tbody = h("tbody");
  const tableEl = h("table", { class: "tbl", "aria-label": label }, caption ? h("caption", null, caption) : null, thead, tbody);

  function drawHead() {
    render(thead, h("tr", null, cols.map((col) => {
      const labelNode = col.term ? term(col.term, col.label) : col.label;
      const th = h("th", { scope: "col", class: [col.num ? "num" : "", col.className], style: col.width ? { width: col.width } : null });
      if (sortable(col)) {
        if (state.key === col.key) th.setAttribute("aria-sort", state.dir === "asc" ? "ascending" : "descending");
        const text = typeof col.label === "string" ? col.label : col.key;
        // A glossary term is focusable: it sits next to the sort button, never inside it.
        const help = col.term && lookup(col.term) ? term(col.term, "?") : null;
        if (help) {
          help.classList.add("term-help");
          help.setAttribute("aria-label", `Che cosa vuol dire ${text}`);
        }
        th.appendChild(h("button", {
          type: "button", class: "sort", dataset: { col: String(col.key) },
          onClick: () => {
            if (state.key === col.key) state.dir = state.dir === "asc" ? "desc" : "asc";
            else state = { key: col.key, dir: col.num ? "desc" : "asc" };
            drawHead();
            drawBody();
            // the header was redrawn: keep the keyboard focus on the same column
            const again = [...thead.querySelectorAll("button.sort")].find((b) => b.dataset.col === String(col.key));
            if (again) again.focus();
          },
        }, col.term ? col.label : labelNode, h("span", { class: "sr-only" }, ", ordina")));
        if (help) th.append(" ", help);
      } else {
        append(th, [labelNode]);
      }
      return th;
    })));
  }

  function drawBody() {
    let list = data;
    if (state.key) {
      const col = cols.find((c) => c.key === state.key);
      if (col) {
        const sign = state.dir === "desc" ? -1 : 1;
        // missing values stay last in both directions
        list = data.slice().sort((a, b) => {
          const va = cellValue(a, col), vb = cellValue(b, col);
          const an = isMissing(va), bn = isMissing(vb);
          if (an || bn) return an === bn ? 0 : an ? 1 : -1;
          return sign * compare(va, vb);
        });
      }
    }
    if (!list.length) {
      render(tbody, h("tr", null, h("td", { class: "empty-cell", colspan: String(Math.max(1, cols.length)) }, empty)));
      return;
    }
    render(tbody, list.map((row) => {
      const tr = h("tr", null, cols.map((col) => {
        const value = cellValue(row, col);
        let content;
        if (col.render) content = col.render(row);
        else if (col.format) content = show(col.format(value, row));
        else content = show(value);
        const toneClass = col.tone ? (typeof col.tone === "function" ? col.tone(value, row) : fmt.tone(value)) : "";
        return h("td", { class: [col.num ? "num" : "", toneClass, col.className] }, content);
      }));
      if (onRowClick) {
        tr.classList.add("clickable");
        tr.tabIndex = 0;
        tr.addEventListener("click", (e) => {
          if (e.target.closest("a, button, input, select, textarea")) return;
          onRowClick(row);
        });
        tr.addEventListener("keydown", (e) => {
          if (e.key === "Enter") { e.preventDefault(); onRowClick(row); }
        });
      }
      return tr;
    }));
  }

  drawHead();
  drawBody();
  const wrap = h("div", { class: "table-wrap", style: maxHeight ? { maxHeight: typeof maxHeight === "number" ? maxHeight + "px" : maxHeight } : null }, tableEl);
  wrap.setRows = (next) => { data.length = 0; data.push(...(next || [])); drawBody(); };
  return wrap;
}

// ------------------------------------------------------------------ status components

const CHECK_ICON = { ok: "✓", warn: "!", bad: "✕", na: "–" };
const CHECK_WORD = { ok: "positivo", warn: "attenzione", bad: "negativo", na: "non applicabile" };

/** A list of checks: [{status: "ok"|"warn"|"bad"|"na", label, text, term}]. */
export function checks(list) {
  const items = (list || []).filter(Boolean);
  if (!items.length) {
    return h("ul", { class: "checks" }, h("li", null, h("span", { class: "check-ic na", "aria-hidden": "true" }, "–"),
      h("div", null, h("span", { class: "check-text" }, "Nessun controllo disponibile."))));
  }
  return h("ul", { class: "checks" }, items.map((c) => {
    const status = CHECK_ICON[c.status] ? c.status : "na";
    return h("li", null,
      h("span", { class: ["check-ic", status], "aria-hidden": "true" }, CHECK_ICON[status]),
      h("div", null,
        h("span", { class: "check-label" }, c.term ? term(c.term, c.label) : c.label,
          h("span", { class: "sr-only" }, ` (${CHECK_WORD[status]})`)),
        c.text ? h("span", { class: "check-text" }, c.text) : null));
  }));
}

/**
 * A score bar. score is a number of max (default 100), or {value, max, label}.
 * Tone: two thirds or more is good, below 40% is weak.
 */
export function scoreBar(score, { max = 100, label } = {}) {
  let value = score;
  if (score && typeof score === "object") {
    value = score.value;
    if (score.max) max = score.max;
    if (score.label) label = score.label;
  }
  const v = Number(value);
  const ok = Number.isFinite(v) && max > 0;
  const frac = ok ? Math.max(0, Math.min(1, v / max)) : 0;
  const toneClass = !ok ? "" : frac >= 2 / 3 ? "ok" : frac >= 0.4 ? "warn" : "bad";
  const text = ok ? `${fmt.num(v, Number.isInteger(v) ? 0 : 1)} / ${fmt.num(max, 0)}` : fmt.NA;
  return h("div", { class: ["score", toneClass], role: "meter", "aria-valuemin": "0", "aria-valuemax": String(max),
    "aria-valuenow": ok ? String(v) : undefined, "aria-label": label || "Punteggio" },
  h("div", { class: "score-track" }, h("div", { class: "score-fill", style: { width: (frac * 100).toFixed(1) + "%" } })),
  h("span", { class: "score-value" }, text),
  label ? h("span", { class: "score-label" }, label) : null);
}

/** A small rounded label. tone: up, down, ok, warn, bad, na, accent, outline or "". */
export function pill(text, tone = "") {
  return h("span", { class: ["pill", tone] }, text);
}

/** A notice box. kind: info, ok, warn or bad. text may be a string, a node or a list. */
export function notice(kind, text) {
  const k = ["info", "ok", "warn", "bad"].includes(kind) ? kind : "info";
  return h("div", { class: ["notice", k], role: k === "bad" ? "alert" : "status" }, h("div", { class: "notice-body" }, text));
}

/** A spinner with an optional text. */
export function spinner(text = "Caricamento…") {
  return h("span", { class: "spinner", role: "status" }, h("span", { class: "spin", "aria-hidden": "true" }), text);
}

/**
 * A progress bar. Returns the node with methods:
 * set(done, total, message), indeterminate(message), done(message).
 */
export function progress({ label = "Avanzamento" } = {}) {
  const fill = h("div", { class: "progress-fill" });
  const msg = h("span", { class: "msg" }, "");
  const count = h("span", { class: "count" }, "");
  const track = h("div", { class: "progress-track", role: "progressbar", "aria-label": label, "aria-valuemin": "0", "aria-valuemax": "100" }, fill);
  const el = h("div", { class: "progress indeterminate" }, track, h("div", { class: "progress-text" }, msg, count));
  el.set = (done, total, message) => {
    const d = Number(done), t = Number(total);
    if (Number.isFinite(d) && Number.isFinite(t) && t > 0) {
      const p = Math.max(0, Math.min(1, d / t));
      el.classList.remove("indeterminate");
      fill.style.width = (p * 100).toFixed(1) + "%";
      track.setAttribute("aria-valuenow", String(Math.round(p * 100)));
      count.textContent = `${fmt.int(d)} di ${fmt.int(t)}`;
    } else {
      el.classList.add("indeterminate");
      track.removeAttribute("aria-valuenow");
      count.textContent = "";
    }
    if (message !== undefined) msg.textContent = message || "";
    return el;
  };
  el.indeterminate = (message) => el.set(NaN, NaN, message);
  el.done = (message) => { el.set(1, 1, message); count.textContent = ""; return el; };
  return el;
}

/** Steps of a process: list of labels, current index; indexes before it are done. */
export function steps(list, current = 0, { error = false } = {}) {
  return h("ol", { class: "steps", "aria-label": "Fasi" }, (list || []).map((label, i) =>
    h("li", {
      class: ["step", i < current ? "done" : i === current ? (error ? "error" : "active") : ""],
      "aria-current": i === current ? "step" : undefined,
    }, label)));
}

/** Skeleton loading state: lines of grey bars, optionally with a chart block. */
export function skeleton({ lines = 3, block = false, title = true } = {}) {
  const items = [];
  if (title) items.push(h("div", { class: "sk title" }));
  for (let i = 0; i < lines; i += 1) items.push(h("div", { class: "sk", style: { width: (92 - (i % 3) * 14) + "%" } }));
  if (block) items.push(h("div", { class: "sk block" }));
  return h("div", { class: "skeleton", "aria-busy": "true", "aria-label": "Caricamento" }, items);
}

/** An empty state: title, explanation and an optional action ({label, onClick, href, primary} or a node). */
export function empty(title, text, action, { icon = "∅" } = {}) {
  let actionNode = null;
  if (action instanceof Node) actionNode = action;
  else if (action && action.href) actionNode = h("a", { class: ["btn", action.primary !== false ? "primary" : ""], href: action.href }, action.label);
  else if (action && action.label) actionNode = button(action.label, { primary: action.primary !== false, onClick: action.onClick });
  return h("div", { class: "empty" },
    h("div", { class: "empty-ic", "aria-hidden": "true" }, icon),
    title ? h("h2", null, title) : null,
    text ? (text instanceof Node ? text : h("p", null, text)) : null,
    actionNode);
}

// ------------------------------------------------------------------ controls

/** A button: {primary, danger, ghost, small, onClick, type, disabled, title, ariaLabel}. */
export function button(label, { primary, danger, ghost, small, onClick, type = "button", disabled, title, ariaLabel, className } = {}) {
  return h("button", {
    type, title, disabled, "aria-label": ariaLabel,
    class: ["btn", primary && "primary", danger && "danger", ghost && "ghost", small && "small", className],
    onClick,
  }, label);
}

/** A labelled form field: label text (or term node), the control, an optional hint. */
export function field(label, control, hint) {
  const controlEl = control instanceof Node ? control : h("span", null, control);
  const target = controlEl.matches && controlEl.matches("input, select, textarea") ? controlEl : controlEl.querySelector && controlEl.querySelector("input, select, textarea");
  let hintEl = null;
  if (hint) {
    hintEl = h("span", { class: "field-hint", id: id("hint") }, hint);
    if (target) target.setAttribute("aria-describedby", hintEl.id);
  }
  if (target && !target.id) target.id = id("f");
  const labelEl = target
    ? h("label", { class: "field-label", for: target.id }, label)
    : h("span", { class: "field-label" }, label);
  return h("div", { class: "field" }, labelEl, controlEl, hintEl);
}

/**
 * A number input: {value, min, max, step, placeholder, name, onInput, onChange, width}.
 * input.numberValue reads it (commas accepted), NaN when empty.
 */
export function number({ value, min, max, step = "any", placeholder, name, onInput, onChange, width, ariaLabel } = {}) {
  const input = h("input", {
    type: "number", inputmode: "decimal", step: String(step), min: min ?? undefined, max: max ?? undefined,
    placeholder, name, "aria-label": ariaLabel, style: width ? { width } : null,
  });
  if (value !== undefined && value !== null && value !== "") input.value = String(value);
  if (onInput) input.addEventListener("input", () => onInput(fmt.parseNumber(input.value), input));
  if (onChange) input.addEventListener("change", () => onChange(fmt.parseNumber(input.value), input));
  Object.defineProperty(input, "numberValue", { get: () => fmt.parseNumber(input.value) });
  return input;
}

/** A select from options (strings, [value, label] pairs or {value, label, disabled, title}) with value selected. */
export function select(options, value, { onChange, name, ariaLabel } = {}) {
  const el = h("select", { name, "aria-label": ariaLabel });
  for (const opt of options || []) {
    let v, l, extra = {};
    if (Array.isArray(opt)) [v, l] = opt;
    else if (opt && typeof opt === "object") { v = opt.value; l = opt.label ?? opt.value; extra = opt; }
    else { v = opt; l = opt; }
    el.appendChild(h("option", { value: String(v), disabled: extra.disabled, title: extra.title }, l));
  }
  if (value !== undefined && value !== null) el.value = String(value);
  if (onChange) el.addEventListener("change", () => onChange(el.value, el));
  return el;
}

const KIND_IT = { stock: "azione", etf: "ETF", fund: "fondo", crypto: "cripto", index: "indice", bond: "obbligazione", fx: "valuta", currency: "valuta" };

/**
 * A ticker box with suggestions from /api/ticker/search.
 * opts: {value, placeholder, onSubmit(ticker), onSelect(ticker), label, buttonLabel, autofocus, id}.
 * Enter submits what is typed (or the highlighted suggestion).
 */
export function tickerInput({ value = "", placeholder = "Ticker o nome, es. NVDA, ENI.MI", onSubmit, onSelect, label = "Ticker", buttonLabel, autofocus, id: inputId } = {}) {
  const listId = id("suggest");
  const input = h("input", {
    type: "text", value, placeholder, spellcheck: "false", autocomplete: "off", autocapitalize: "characters",
    role: "combobox", "aria-autocomplete": "list", "aria-expanded": "false", "aria-controls": listId,
    "aria-label": label, id: inputId, autofocus,
  });
  const list = h("ul", { class: "suggest", id: listId, role: "listbox", hidden: true, "aria-label": "Suggerimenti" });
  const form = h("form", { class: "ticker-input", action: "#", autocomplete: "off", role: "search" }, input, list,
    buttonLabel ? button(buttonLabel, { primary: true, type: "submit" }) : null);
  let items = [];
  let active = -1;
  let timer = null;
  let seq = 0;

  const close = () => {
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    active = -1;
  };
  const highlight = (i) => {
    active = i;
    [...list.children].forEach((li, j) => li.setAttribute("aria-selected", j === i ? "true" : "false"));
    if (i >= 0 && list.children[i]) {
      input.setAttribute("aria-activedescendant", list.children[i].id);
      list.children[i].scrollIntoView({ block: "nearest" });
    }
  };
  const choose = (ticker) => {
    close();
    input.value = ticker;
    if (onSelect) onSelect(ticker);
    else if (onSubmit) onSubmit(ticker);
  };
  const show = (results) => {
    items = results;
    clear(list);
    if (!results.length) { close(); return; }
    results.forEach((r, i) => {
      const tags = [];
      if (r.kind) tags.push(KIND_IT[r.kind] || r.kind);
      tags.push(r.on_disk ? "sul disco" : r.typed ? "da scaricare" : "non scaricato");
      list.appendChild(h("li", {
        id: `${listId}-${i}`, role: "option", "aria-selected": "false",
        onMousedown: (e) => { e.preventDefault(); choose(r.ticker); },
      }, h("span", { class: "sym" }, r.ticker), h("span", { class: "nm" }, r.name || (r.typed ? "Simbolo digitato" : "")), h("span", { class: "tag" }, tags.join(" · "))));
    });
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    active = -1;
  };
  const query = async () => {
    const q = input.value.trim();
    const mine = ++seq;
    if (!q) { close(); return; }
    try {
      const data = await api.get("/api/ticker/search", { q, limit: 8 });
      if (mine === seq && document.activeElement === input) show(data.results || []);
    } catch {
      if (mine === seq) close();
    }
  };
  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(query, 160);
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" && items.length) {
      e.preventDefault();
      if (list.hidden) { list.hidden = false; input.setAttribute("aria-expanded", "true"); }
      highlight(Math.min(items.length - 1, active + 1));
    } else if (e.key === "ArrowUp" && items.length) {
      e.preventDefault();
      highlight(Math.max(0, active - 1));
    } else if (e.key === "Escape") {
      close();
    }
  });
  input.addEventListener("blur", () => setTimeout(close, 120));
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    clearTimeout(timer);
    seq += 1;
    const picked = !list.hidden && active >= 0 ? items[active] : null;
    const ticker = (picked ? picked.ticker : input.value).trim().toUpperCase();
    close();
    if (!ticker) return;
    input.value = ticker;
    if (onSubmit) onSubmit(ticker);
  });
  form.input = input;
  form.setValue = (v) => { input.value = v || ""; };
  return form;
}

function parseTokens(text) {
  return String(text || "").split(/[\s,;]+/).map((t) => t.trim()).filter(Boolean)
    .map((t) => (t.startsWith("@") || t.startsWith("#") ? t[0] + t.slice(1).toLowerCase() : t.toUpperCase()));
}

/**
 * Chips of tickers. Accepts tickers, "@universe" and "#watchlist".
 * opts: {value: [..], onChange(list), placeholder, label, max}.
 * node.getValue() returns the list; node.setValue(list) replaces it.
 */
export function tickerList({ value = [], onChange, placeholder = "Aggiungi: NVDA, @sp500, #preferiti", label = "Elenco di ticker", max = 200 } = {}) {
  let list = [];
  const input = h("input", { type: "text", placeholder, spellcheck: "false", autocomplete: "off", "aria-label": label });
  const chips = h("span", { class: "chips" });
  const box = h("div", { class: "ticker-list", onClick: (e) => { if (e.target === box) input.focus(); } }, chips, input);
  const changed = () => { if (onChange) onChange(list.slice()); };
  const draw = () => {
    render(chips, list.map((t) => h("span", { class: ["chip", t.startsWith("@") ? "universe" : t.startsWith("#") ? "watchlist" : ""] },
      t,
      h("button", { type: "button", "aria-label": `Rimuovi ${t}`, title: "Rimuovi", onClick: () => { list = list.filter((x) => x !== t); draw(); changed(); input.focus(); } }, "×"))));
  };
  const add = (text) => {
    let added = false;
    for (const t of parseTokens(text)) {
      if (!list.includes(t) && list.length < max) { list.push(t); added = true; }
    }
    draw();
    if (added) changed();
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === "," || e.key === ";" || (e.key === " " && input.value.trim())) {
      if (input.value.trim()) { e.preventDefault(); add(input.value); input.value = ""; }
      else if (e.key === "Enter") e.preventDefault();
    } else if (e.key === "Backspace" && !input.value && list.length) {
      list.pop(); draw(); changed();
    }
  });
  input.addEventListener("paste", (e) => {
    const text = (e.clipboardData || window.clipboardData)?.getData("text");
    if (text && /[\s,;]/.test(text.trim())) { e.preventDefault(); add(text); }
  });
  input.addEventListener("blur", () => { if (input.value.trim()) { add(input.value); input.value = ""; } });
  const wrap = h("div", { class: "ticker-list-wrap" }, box);
  wrap.getValue = () => list.slice();
  wrap.setValue = (next) => { list = []; add((next || []).join(" ")); };
  wrap.input = input;
  add((value || []).join(" "));
  return wrap;
}

/**
 * Rows of ticker and percentage with a running total and a normalise button.
 * opts: {rows: [{ticker, weight}] (weight as a fraction), onChange(rows)}.
 * node.getValue() returns [{ticker, weight}] with weights as fractions.
 */
export function weights({ rows = [], onChange, addLabel = "Aggiungi riga" } = {}) {
  const body = h("div", { class: "stack" });
  const total = h("span", { class: "tot" });
  const totalNote = h("span", { class: "small muted" });
  let data = (rows || []).map((r) => ({ ticker: r.ticker || "", pct: Number.isFinite(r.weight) ? r.weight * 100 : NaN }));
  if (!data.length) data = [{ ticker: "", pct: NaN }];
  const value = () => data.filter((r) => r.ticker).map((r) => ({ ticker: r.ticker, weight: Number.isFinite(r.pct) ? r.pct / 100 : 0 }));
  const changed = () => { updateTotal(); if (onChange) onChange(value()); };
  function updateTotal() {
    const sum = data.reduce((acc, r) => acc + (Number.isFinite(r.pct) ? r.pct : 0), 0);
    total.textContent = `Totale ${fmt.num(sum, 1)}%`;
    const ok = Math.abs(sum - 100) < 0.05;
    total.className = "tot " + (ok ? "ok" : "bad");
    totalNote.textContent = ok ? "I pesi sommano a 100%." : "I pesi devono sommare a 100%: usa Normalizza per riproporzionarli.";
  }
  function draw() {
    render(body, data.map((r, i) => {
      const t = h("input", { type: "text", value: r.ticker, placeholder: "Ticker", spellcheck: "false", "aria-label": `Ticker riga ${i + 1}`, style: { textTransform: "uppercase" } });
      t.addEventListener("change", () => { r.ticker = t.value.trim().toUpperCase(); t.value = r.ticker; changed(); });
      const p = number({ value: Number.isFinite(r.pct) ? +r.pct.toFixed(2) : "", min: 0, max: 100, step: "any", placeholder: "%", ariaLabel: `Peso percentuale riga ${i + 1}` });
      p.addEventListener("input", () => { r.pct = p.numberValue; changed(); });
      const rm = h("button", { type: "button", class: "icon-btn", "aria-label": `Rimuovi riga ${i + 1}`, title: "Rimuovi riga",
        onClick: () => { data.splice(i, 1); if (!data.length) data.push({ ticker: "", pct: NaN }); draw(); changed(); } }, "×");
      return h("div", { class: "weights-row" }, t, p, rm);
    }));
    updateTotal();
  }
  const normalise = () => {
    const sum = data.reduce((acc, r) => acc + (Number.isFinite(r.pct) && r.pct > 0 ? r.pct : 0), 0);
    if (sum > 0) data.forEach((r) => { r.pct = Number.isFinite(r.pct) && r.pct > 0 ? (r.pct / sum) * 100 : 0; });
    else if (data.length) data.forEach((r) => { r.pct = 100 / data.length; });
    draw();
    changed();
  };
  const el = h("div", { class: "weights" },
    h("div", { class: "weights-row small muted", "aria-hidden": "true" }, h("span", null, "Ticker"), h("span", null, "Peso %"), h("span")),
    body,
    h("div", { class: "weights-total" },
      h("span", { class: "btn-row" },
        button(addLabel, { small: true, onClick: () => { data.push({ ticker: "", pct: NaN }); draw(); body.lastChild?.querySelector("input")?.focus(); } }),
        button("Normalizza", { small: true, onClick: normalise })),
      h("span", null, total, " ", totalNote)));
  draw();
  el.getValue = value;
  el.setValue = (next) => { data = (next || []).map((r) => ({ ticker: r.ticker, pct: r.weight * 100 })); if (!data.length) data = [{ ticker: "", pct: NaN }]; draw(); };
  return el;
}

/**
 * Tabs: [{key, label, render(panel)}], {active, onChange(key)}.
 * Panels render lazily the first time they are shown; arrows move between tabs.
 */
export function tabs(list, { active, onChange, label = "Sezioni" } = {}) {
  const items = (list || []).filter(Boolean);
  const base = id("tabs");
  const tablist = h("div", { class: "tablist", role: "tablist", "aria-label": label });
  const panels = h("div");
  const rendered = new Map();
  let current = items.some((t) => t.key === active) ? active : items[0]?.key;

  const buttons = items.map((t) => h("button", {
    type: "button", class: "tab", role: "tab", id: `${base}-tab-${t.key}`, "aria-controls": `${base}-panel-${t.key}`,
    onClick: () => select(t.key, true),
  }, t.label));
  append(tablist, buttons);

  function select(key, user) {
    current = key;
    items.forEach((t, i) => {
      const on = t.key === key;
      buttons[i].setAttribute("aria-selected", on ? "true" : "false");
      buttons[i].tabIndex = on ? 0 : -1;
      let panel = rendered.get(t.key);
      if (on && !panel) {
        panel = h("div", { class: "tab-panel", role: "tabpanel", id: `${base}-panel-${t.key}`, "aria-labelledby": `${base}-tab-${t.key}`, tabindex: "0" });
        rendered.set(t.key, panel);
        panels.appendChild(panel);
        try {
          const out = t.render ? t.render(panel) : null;
          if (out instanceof Node) panel.appendChild(out);
          else if (out && typeof out.then === "function") out.catch((err) => panel.appendChild(notice("bad", err.message || String(err))));
        } catch (err) {
          panel.appendChild(notice("bad", err.message || String(err)));
        }
      }
      if (panel) panel.hidden = !on;
    });
    if (user && onChange) onChange(key);
  }
  tablist.addEventListener("keydown", (e) => {
    const i = items.findIndex((t) => t.key === current);
    let next = -1;
    if (e.key === "ArrowRight") next = (i + 1) % items.length;
    else if (e.key === "ArrowLeft") next = (i - 1 + items.length) % items.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = items.length - 1;
    if (next >= 0) {
      e.preventDefault();
      select(items[next].key, true);
      buttons[next].focus();
    }
  });
  const el = h("div", { class: "tabs" }, tablist, panels);
  if (current) select(current, false);
  el.select = (key) => select(key, false);
  return el;
}

// ------------------------------------------------------------------ overlays

/**
 * A modal dialog: {title, body, confirmLabel, cancelLabel, danger, requireText}.
 * Returns the <dialog> node, which is also thenable: `await ui.modal(...)` gives
 * true when confirmed and false when cancelled. requireText makes the user type
 * that exact text before the confirm button is enabled.
 */
export function modal({ title, body, confirmLabel = "Conferma", cancelLabel = "Annulla", danger = false, requireText } = {}) {
  let resolveResult;
  const result = new Promise((resolve) => { resolveResult = resolve; });
  const titleId = id("modal-title");
  const confirm = button(confirmLabel, { primary: !danger, danger, type: "button" });
  const cancel = button(cancelLabel, { type: "button" });
  let typed = null;
  if (requireText) {
    typed = h("input", { type: "text", autocomplete: "off", spellcheck: "false" });
    confirm.disabled = true;
    typed.addEventListener("input", () => { confirm.disabled = typed.value.trim() !== String(requireText); });
  }
  const dialog = h("dialog", { class: ["modal", danger && "danger"], "aria-labelledby": titleId },
    h("div", { class: "modal-inner" },
      h("div", { class: "modal-head" }, h("h2", { id: titleId }, title || "Conferma")),
      h("div", { class: "modal-body" }, body instanceof Node || Array.isArray(body) ? body : h("p", null, body || "")),
      typed ? field(h("span", null, "Per confermare scrivi ", h("b", null, String(requireText))), typed) : null,
      h("div", { class: "modal-foot" }, cancel, confirm)));
  let settled = false;
  const finish = (value) => {
    if (settled) return;
    settled = true;
    if (dialog.open) dialog.close();
    dialog.remove();
    resolveResult(value);
  };
  confirm.addEventListener("click", () => finish(true));
  cancel.addEventListener("click", () => finish(false));
  dialog.addEventListener("cancel", (e) => { e.preventDefault(); finish(false); });
  dialog.addEventListener("close", () => finish(false));
  document.body.appendChild(dialog);
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.setAttribute("open", "");
  (typed || (danger ? cancel : confirm)).focus();
  dialog.result = result;
  dialog.then = (onOk, onErr) => result.then(onOk, onErr);
  dialog.close_ = finish;
  return dialog;
}

function toastHost() {
  let host = document.getElementById("toast-host");
  if (!host) {
    host = h("div", { class: "toast-host", id: "toast-host", role: "status", "aria-live": "polite" });
    document.body.appendChild(host);
  }
  return host;
}

/** A short message in the corner that disappears by itself. tone: "", ok, warn, bad. */
export function toast(text, { tone = "", timeout = 5000 } = {}) {
  const close = h("button", { type: "button", "aria-label": "Chiudi messaggio" }, "×");
  const el = h("div", { class: ["toast", tone] }, h("span", { class: "toast-text" }, text), close);
  const remove = () => el.remove();
  close.addEventListener("click", remove);
  toastHost().appendChild(el);
  if (timeout > 0) setTimeout(remove, timeout);
  return el;
}

// ------------------------------------------------------------------ glossary terms

let tipEl = null;
let tipOwner = null;

function showTip(owner) {
  const entry = lookup(owner.dataset.term);
  if (!entry) return;
  if (!tipEl) {
    tipEl = h("div", { class: "ta-tip", role: "tooltip", id: "ta-tip", hidden: true });
    document.body.appendChild(tipEl);
  }
  tipOwner = owner;
  render(tipEl, h("b", null, entry.label), entry.text);
  tipEl.hidden = false;
  owner.setAttribute("aria-describedby", "ta-tip");
  const r = owner.getBoundingClientRect();
  const tw = tipEl.offsetWidth, th = tipEl.offsetHeight;
  let left = Math.min(window.innerWidth - tw - 12, Math.max(12, r.left + r.width / 2 - tw / 2));
  let top = r.bottom + 8;
  if (top + th > window.innerHeight - 8) top = Math.max(8, r.top - th - 8);
  tipEl.style.left = left + "px";
  tipEl.style.top = top + "px";
}

function hideTip(owner) {
  if (!tipEl || (owner && owner !== tipOwner)) return;
  tipEl.hidden = true;
  if (tipOwner) tipOwner.removeAttribute("aria-describedby");
  tipOwner = null;
}

/** Hide the glossary tooltip (the router calls it when the page changes under it). */
export function dismissTip() {
  hideTip();
}

if (typeof document !== "undefined") {
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") hideTip(); });
  window.addEventListener("scroll", () => hideTip(), { passive: true, capture: true });
}

/**
 * A label with its glossary explanation on hover and focus.
 * term("sharpe") uses the glossary label; term("sharpe", "Sharpe 3 anni") keeps a custom label.
 * An unknown key renders the plain label.
 */
export function term(key, label) {
  const entry = lookup(key);
  const text = label ?? (entry ? entry.label : key);
  if (!entry) return h("span", null, text);
  const el = h("span", { class: "term", tabindex: "0", "data-term": key }, text);
  el.addEventListener("mouseenter", () => showTip(el));
  el.addEventListener("mouseleave", () => hideTip(el));
  el.addEventListener("focus", () => showTip(el));
  el.addEventListener("blur", () => hideTip(el));
  return el;
}

// ------------------------------------------------------------------ errors

const NOT_CACHED_TEXT = "I dati di questo strumento non sono ancora sul disco.";

/** Find the download route of the data page, if it is installed. */
async function downloadRoute() {
  return api.findRoute("POST", (r) => /download/i.test(r.pattern) && (!r.module || r.module === "routes_data"));
}

/**
 * A readable Italian error card for a failed page or section.
 * opts: {title, onRetry, ticker, compact}. For "not_cached" errors with a
 * ticker it offers to download the data (when the data routes exist).
 */
export function errorCard(err, { title, onRetry, ticker, compact = false } = {}) {
  const e = err && typeof err === "object" ? err : { message: typeof err === "string" ? err : "" };
  const code = typeof e.code === "string" && e.code
    ? e.code
    : (e instanceof TypeError || e instanceof SyntaxError || e instanceof ReferenceError ? "script" : "error");
  let heading = title;
  let explain = typeof e.message === "string" && e.message ? e.message : "Errore senza dettagli.";
  const extra = [];
  if (code === "not_cached") {
    heading = heading || (ticker ? `Mancano i dati di ${ticker}` : "Dati non ancora scaricati");
    explain = (e.message ? e.message + " " : NOT_CACHED_TEXT + " ") + "Scaricarli è gratuito (Yahoo Finance) e richiede pochi secondi.";
  } else if (code === "no_data") {
    heading = heading || "Nessun dato per questo simbolo";
    extra.push(h("p", { class: "small" }, "Controlla di aver scritto il ticker come su Yahoo Finance: per esempio ENI.MI per Milano, VWCE.DE per Xetra, BTC-USD per Bitcoin."));
  } else if (code === "network" || code === "timeout") {
    heading = heading || "Il server non risponde";
  } else if (code === "bad_request") {
    heading = heading || "Richiesta non valida";
  } else if (code === "agents_unavailable") {
    heading = heading || "Analisi con gli agenti non disponibile";
  } else if (code === "script") {
    heading = heading || "Errore nella pagina";
    explain = "Qualcosa nella pagina non ha funzionato. Ricarica; se l'errore si ripete, il dettaglio tecnico è qui sotto. " + (e.message ? `(${e.message})` : "");
  } else {
    heading = heading || "Qualcosa non ha funzionato";
  }
  const actions = h("div", { class: "btn-row" });
  const status = h("div");
  if (code === "not_cached" && ticker) {
    const dl = button(`Scarica i dati di ${ticker}`, { primary: true });
    dl.addEventListener("click", async () => {
      dl.disabled = true;
      const route = await downloadRoute();
      if (!route) {
        render(status, notice("warn", [
          h("p", null, "Il gestore dei download (pagina Dati) non è ancora installato in questa versione, quindi da qui non posso scaricare."),
          h("p", null, "Puoi aprire la scheda del titolo: scarica da sola i prezzi che mancano. ",
            h("a", { href: `#/titolo/${encodeURIComponent(ticker)}` }, `Apri la scheda di ${ticker}`), "."),
        ]));
        dl.disabled = false;
        return;
      }
      const bar = progress({ label: "Download" }).indeterminate("Download in corso…");
      render(status, bar);
      try {
        await api.job(route.pattern, { tickers: [ticker] }, { onProgress: (j) => bar.set(j.done, j.total, j.message || "Download in corso…") });
        bar.done("Dati scaricati.");
        if (onRetry) onRetry();
      } catch (err2) {
        render(status, notice("bad", `Download non riuscito: ${err2.message || err2}`));
        dl.disabled = false;
      }
    });
    actions.appendChild(dl);
  }
  if (onRetry) actions.appendChild(button("Riprova", { primary: code !== "not_cached", onClick: onRetry }));
  const body = [
    h("p", null, explain),
    extra,
    status,
    actions.childNodes.length ? actions : null,
    code && code !== "error" ? h("div", { class: "error-code" }, `codice: ${code}${e.status ? " · HTTP " + e.status : ""}`) : null,
  ];
  if (compact) return h("div", { class: "stack" }, notice("bad", [h("b", null, heading), ...body]));
  return h("section", { class: "card error-card", role: "alert" },
    h("div", { class: "card-head" }, h("div", { class: "titles" }, h("h2", { class: "card-title" }, heading))),
    h("div", { class: "card-body stack" }, body));
}

/** A neutral placeholder where a chart cannot be drawn. */
export function chartPlaceholder(text = "Grafico non disponibile in questa versione: i dati sono nelle tabelle della pagina.") {
  return h("div", { class: "chart-placeholder", role: "img", "aria-label": text }, h("span", null, "▦"), h("span", null, text));
}

const ui = {
  h, clear, render, id, card, grid, pageHead, stats, dl, table, checks, scoreBar, pill, tabs, field, number, select,
  tickerInput, tickerList, weights, button, spinner, progress, steps, skeleton, notice, modal, toast, empty, term,
  errorCard, chartPlaceholder, show, dismissTip,
};
export default ui;
