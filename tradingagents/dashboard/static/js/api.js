// Fetch wrapper for the local API: the token on every write, Italian errors,
// background-job polling.

/** An API failure: status (0 when the server did not answer), code (short word), Italian message. */
export class ApiError extends Error {
  constructor(status, code, message, extra = {}) {
    super(message || "Errore sconosciuto.");
    this.name = "ApiError";
    this.status = status;
    this.code = code || "error";
    this.extra = extra || {};
  }
}

const STATUS_TEXT = {
  400: "Richiesta non valida.",
  403: "Richiesta rifiutata dal server per sicurezza. Ricarica la pagina e riprova.",
  404: "Non trovato.",
  405: "Operazione non permessa.",
  409: "Operazione in conflitto con lo stato attuale.",
  413: "Dati inviati troppo grandi.",
  422: "Controllo di sicurezza non superato.",
  500: "Errore interno del server. Il dettaglio è nel terminale in cui hai avviato la dashboard.",
  502: "Il servizio esterno non ha risposto correttamente.",
  503: "Funzione non disponibile in questa installazione.",
};

let cachedToken = null;

/** The per-process token the server wrote into the page. */
export function token() {
  if (cachedToken !== null) return cachedToken;
  const meta = typeof document !== "undefined" ? document.querySelector('meta[name="ta-token"]') : null;
  const value = meta ? meta.getAttribute("content") || "" : "";
  cachedToken = value.startsWith("{{") ? "" : value;
  return cachedToken;
}

function buildUrl(path, params) {
  if (!params) return path;
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "") continue;
    if (Array.isArray(v)) qs.set(k, v.join(","));
    else qs.set(k, typeof v === "boolean" ? (v ? "1" : "0") : String(v));
  }
  const s = qs.toString();
  if (!s) return path;
  return path + (path.includes("?") ? "&" : "?") + s;
}

/** Default time a request may take before it fails with code "timeout" (ms). */
export const DEFAULT_TIMEOUT = 60000;

async function request(method, path, { params, body, signal, timeout = DEFAULT_TIMEOUT } = {}) {
  const headers = { Accept: "application/json" };
  // One controller for the caller's signal and for the timeout, so a server that
  // never answers does not leave the page waiting forever.
  const ctl = new AbortController();
  let timedOut = false;
  const onAbort = () => ctl.abort();
  if (signal) {
    if (signal.aborted) ctl.abort();
    else signal.addEventListener("abort", onAbort, { once: true });
  }
  const timer = timeout > 0 ? setTimeout(() => { timedOut = true; ctl.abort(); }, timeout) : null;
  const init = { method, headers, signal: ctl.signal, cache: "no-store", credentials: "same-origin" };
  if (method !== "GET" && method !== "HEAD") {
    headers["X-TA-Token"] = token();
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
  }
  const failed = (err) => {
    if (err instanceof ApiError) return err;
    if (timedOut) {
      return new ApiError(0, "timeout",
        `Il server non ha risposto entro ${Math.round(timeout / 1000)} secondi. Riprova; se succede ancora, controlla il terminale in cui hai avviato la dashboard.`);
    }
    if ((err && err.name === "AbortError") || ctl.signal.aborted) return new ApiError(0, "aborted", "Operazione annullata.");
    return new ApiError(0, "network",
      "Il server della dashboard non risponde. È ancora acceso? Controlla il terminale in cui l'hai avviato e ricarica la pagina.");
  };
  let response;
  let data = null;
  try {
    response = await fetch(buildUrl(path, params), init);
    const type = response.headers.get("Content-Type") || "";
    if (type.includes("json")) {
      try { data = await response.json(); } catch (err) { if (ctl.signal.aborted) throw err; data = null; }
    } else if (response.ok) {
      return await response.text();
    }
  } catch (err) {
    throw failed(err);
  } finally {
    if (timer) clearTimeout(timer);
    if (signal) signal.removeEventListener("abort", onAbort);
  }
  if (!response.ok) {
    const message = (data && (data.error || data.message)) || STATUS_TEXT[response.status] ||
      `Errore ${response.status}.`;
    const code = (data && data.code) || (response.status === 404 ? "not_found" : "http_" + response.status);
    const extra = {};
    if (data) for (const [k, v] of Object.entries(data)) if (k !== "error" && k !== "code") extra[k] = v;
    throw new ApiError(response.status, code, message, extra);
  }
  return data === null ? {} : data;
}

/** GET a path with optional query parameters. */
export function get(path, params, opts = {}) {
  return request("GET", path, { params, ...opts });
}

/** POST a JSON body (the token is added). */
export function post(path, body, opts = {}) {
  return request("POST", path, { body: body === undefined ? {} : body, ...opts });
}

/** PUT a JSON body (the token is added). */
export function put(path, body, opts = {}) {
  return request("PUT", path, { body: body === undefined ? {} : body, ...opts });
}

/** DELETE a path (the token is added). */
export function del(path, opts = {}) {
  return request("DELETE", path, opts);
}

const sleep = (ms, signal) => new Promise((resolve, reject) => {
  const t = setTimeout(resolve, ms);
  if (signal) {
    signal.addEventListener("abort", () => {
      clearTimeout(t);
      reject(new ApiError(0, "aborted", "Operazione annullata."));
    }, { once: true });
  }
});

/**
 * Start a background job and wait for its result.
 * POSTs body to path; when the answer carries a job_id, polls /api/jobs/{id},
 * calls onProgress(job) on every update and resolves with job.result.
 * An AbortSignal in opts.signal cancels the job on the server too.
 */
export async function job(path, body, { onProgress, signal, interval = 700, method = "POST", timeout } = {}) {
  const started = await request(method, path, { body: body === undefined ? {} : body, signal, timeout });
  if (!started || !started.job_id) return started;
  const id = started.job_id;
  let delay = Math.min(300, interval);
  for (;;) {
    if (signal && signal.aborted) {
      try { await del("/api/jobs/" + encodeURIComponent(id)); } catch { /* best effort */ }
      throw new ApiError(0, "aborted", "Operazione annullata.");
    }
    let current;
    try {
      await sleep(delay, signal);
      current = await get("/api/jobs/" + encodeURIComponent(id), undefined, { signal });
    } catch (err) {
      if (err instanceof ApiError && err.code === "aborted") {
        try { await del("/api/jobs/" + encodeURIComponent(id)); } catch { /* best effort */ }
      }
      throw err;
    }
    if (onProgress) {
      try { onProgress(current); } catch (err) { console.warn("onProgress", err); }
    }
    if (current.status === "done") return current.result;
    if (current.status === "error") {
      throw new ApiError(500, "job_error", current.error || "Il calcolo si è interrotto con un errore.", { job: current });
    }
    if (current.status === "cancelled") throw new ApiError(0, "cancelled", "Calcolo annullato.", { job: current });
    delay = Math.min(interval * 2, delay + 200);
  }
}

let routesPromise = null;

/** The server's route list (cached for the life of the page). */
export function routes() {
  if (!routesPromise) {
    routesPromise = get("/api/meta/routes").then((d) => d.routes || []).catch((err) => {
      routesPromise = null;
      throw err;
    });
  }
  return routesPromise;
}

/** The first route with this method whose pattern matches a predicate or a regular expression. */
export async function findRoute(method, test) {
  let list;
  try { list = await routes(); } catch { return null; }
  const ok = typeof test === "function" ? test : (r) => test.test(r.pattern);
  return list.find((r) => r.method === method && ok(r)) || null;
}

/** True when the server has a route with exactly this method and pattern. */
export async function hasRoute(method, pattern) {
  return Boolean(await findRoute(method, (r) => r.pattern === pattern));
}

const api = { get, post, put, del, job, routes, findRoute, hasRoute, token, ApiError, DEFAULT_TIMEOUT };
export default api;
