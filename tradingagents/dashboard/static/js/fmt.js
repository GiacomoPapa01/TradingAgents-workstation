// Italian number, money, percent and date formatting.
// Every function renders a missing or non-finite value as "n/d".

export const NA = "n/d";
const LOCALE = "it-IT";

const MONTHS = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"];

/** True when x is a finite number (numeric strings are not accepted). */
export function isNum(x) {
  return typeof x === "number" && Number.isFinite(x);
}

function toNum(x) {
  if (typeof x === "number") return x;
  if (typeof x === "string" && x.trim() !== "") {
    const v = Number(x.replace(",", "."));
    return Number.isFinite(v) ? v : NaN;
  }
  return NaN;
}

const numberFormats = new Map();
function nf(min, max) {
  const key = min + ":" + max;
  let f = numberFormats.get(key);
  if (!f) {
    f = new Intl.NumberFormat(LOCALE, { minimumFractionDigits: min, maximumFractionDigits: max, useGrouping: "always" });
    numberFormats.set(key, f);
  }
  return f;
}

/** A plain number with a fixed number of decimals: num(1234.5) -> "1.234,50". */
export function num(x, digits = 2) {
  const v = toNum(x);
  if (!Number.isFinite(v)) return NA;
  const out = nf(digits, digits).format(v);
  return out === "-0" || /^-0[,]?0*$/.test(out) ? out.slice(1) : out;
}

/** An integer with thousands separators: int(12345.6) -> "12.346". */
export function int(x) {
  return num(x, 0);
}

/**
 * A fraction as a percentage: pct(0.0512) -> "5,1%".
 * opts.signed adds "+" to positive values; opts.digits sets the decimals (default 1).
 */
export function pct(x, opts = {}) {
  const { signed = false, digits = 1 } = typeof opts === "object" && opts ? opts : {};
  const v = toNum(x);
  if (!Number.isFinite(v)) return NA;
  const body = num(v * 100, digits);
  const zero = /^0(,0+)?$/.test(body);
  return (signed && v > 0 && !zero ? "+" : "") + body + "%";
}

/** Decimals that keep a price readable: 71.644,42 / 164,79 / 0,4321. */
function priceDigits(v) {
  const a = Math.abs(v);
  if (a === 0) return 2;
  if (a < 1) return 4;
  return 2;
}

/**
 * An amount with its currency: money(164.79, "USD") -> "164,79 USD".
 * The ISO code is written after the number, which reads well for EUR, USD,
 * GBP and CHF alike; digits defaults to 2 (4 below one unit).
 */
export function money(x, currency, digits) {
  const v = toNum(x);
  if (!Number.isFinite(v)) return NA;
  const d = digits ?? priceDigits(v);
  const cur = (currency || "").trim();
  const symbol = { EUR: "€", USD: "$", GBP: "£" }[cur.toUpperCase()] || cur;
  return num(v, d) + (symbol ? " " + symbol : "");
}

/** A large amount in short Italian units: big(2.3e12, "USD") -> "2,3 mila mld $". */
export function big(x, currency) {
  const v = toNum(x);
  if (!Number.isFinite(v)) return NA;
  const cur = (currency || "").trim();
  const symbol = { EUR: "€", USD: "$", GBP: "£" }[cur.toUpperCase()] || cur;
  const tail = symbol ? " " + symbol : "";
  const units = [[1e12, "mila mld"], [1e9, "mld"], [1e6, "mln"], [1e3, "mila"]];
  const a = Math.abs(v);
  for (const [size, label] of units) {
    if (a >= size) {
      const q = v / size;
      const d = Math.abs(q) >= 100 ? 0 : 1;
      return num(q, d) + " " + label + tail;
    }
  }
  return num(v, 0) + tail;
}

/** A multiple: ratio(1.234) -> "1,23×". */
export function ratio(x, digits = 2) {
  const v = toNum(x);
  if (!Number.isFinite(v)) return NA;
  return num(v, digits) + "×";
}

function parseDate(iso) {
  if (iso instanceof Date) return Number.isNaN(iso.getTime()) ? null : iso;
  if (typeof iso === "number") {
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? null : d;
  }
  if (typeof iso !== "string" || !iso.trim()) return null;
  const s = iso.trim();
  // A bare date is a calendar day, not a UTC instant.
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
  const d = m ? new Date(+m[1], +m[2] - 1, +m[3]) : new Date(s);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** A calendar day: date("2026-11-12") -> "12 nov 2026". */
export function date(iso) {
  const d = parseDate(iso);
  if (!d) return NA;
  return d.getDate() + " " + MONTHS[d.getMonth()] + " " + d.getFullYear();
}

/** A day and time: dateTime("2026-11-12T09:05:00") -> "12 nov 2026, 09:05". */
export function dateTime(iso) {
  const d = parseDate(iso);
  if (!d) return NA;
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return date(d) + ", " + hh + ":" + mm;
}

/** Month and year: monthYear("2026-11-12") -> "nov 2026". */
export function monthYear(iso) {
  const d = parseDate(iso);
  if (!d) return NA;
  return MONTHS[d.getMonth()] + " " + d.getFullYear();
}

/** "up" for a positive value, "down" for a negative one, "" otherwise. */
export function tone(x) {
  const v = toNum(x);
  if (!Number.isFinite(v) || v === 0) return "";
  return v > 0 ? "up" : "down";
}

/** A signed percentage with an arrow, so the sign never rests on colour alone. */
export function delta(x, digits = 1) {
  const v = toNum(x);
  if (!Number.isFinite(v)) return NA;
  const arrow = v > 0 ? "▲ " : v < 0 ? "▼ " : "";
  return arrow + pct(v, { signed: true, digits });
}

/** A duration in seconds: seconds(125) -> "2 min 5 s". */
export function seconds(x) {
  const v = toNum(x);
  if (!Number.isFinite(v)) return NA;
  const s = Math.max(0, Math.round(v));
  if (s < 60) return s + " s";
  const m = Math.floor(s / 60);
  const rest = s % 60;
  if (m < 60) return m + " min" + (rest ? " " + rest + " s" : "");
  const h = Math.floor(m / 60);
  return h + " h " + (m % 60) + " min";
}

/** US dollars, used for the stated cost of the paid analyses: usd(0.2) -> "0,20 $". */
export function usd(x) {
  return money(x, "USD", 2);
}

/** Parse a number typed by a user ("1.234,5", "1234.5", "12%"); NaN when empty or invalid. */
export function parseNumber(text) {
  if (typeof text === "number") return text;
  let s = String(text ?? "").trim().replace(/\s|%|€|\$/g, "");
  if (!s) return NaN;
  if (s.includes(",") && s.includes(".")) s = s.replace(/\./g, "").replace(",", ".");
  else s = s.replace(",", ".");
  const v = Number(s);
  return Number.isFinite(v) ? v : NaN;
}

const fmt = { NA, isNum, num, int, pct, money, big, ratio, date, dateTime, monthYear, tone, delta, seconds, usd, parseNumber };
export default fmt;
