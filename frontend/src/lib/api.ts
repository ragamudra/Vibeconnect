// Thin API client. The browser keeps a random user id (placeholder for real auth; also the "visitor" in
// the usage numbers) and a random session id.
const KEY = "vc_user_id";
export function userId(): string {
  let id = localStorage.getItem(KEY);
  if (!id) {
    id = crypto.randomUUID ? crypto.randomUUID().replace(/-/g, "") : Math.random().toString(36).slice(2) + Date.now();
    localStorage.setItem(KEY, id);
  }
  return id;
}

// Session: one visit to the site, ended by 30 minutes without activity. Random; for the usage numbers.
const SESSION = "vc_session";
const IDLE_MS = 30 * 60 * 1000;
export function sessionId(): string {
  let s: { id: string; at: number } | null = null;
  try { s = JSON.parse(localStorage.getItem(SESSION) || "null"); } catch { /* start a new one */ }
  if (!s || Date.now() - s.at > IDLE_MS) s = { id: crypto.randomUUID ? crypto.randomUUID().replace(/-/g, "") : Math.random().toString(36).slice(2) + Date.now(), at: 0 };
  s.at = Date.now();
  try { localStorage.setItem(SESSION, JSON.stringify(s)); } catch { /* private mode */ }
  return s.id;
}

/** Count a page view (not for admins). Fire and forget. */
export function countVisit() {
  if (adminKey()) return;
  fetch("/api/visit", { method: "POST", keepalive: true, headers: { "X-User-Id": userId(), "X-Session-Id": sessionId() } }).catch(() => {});
}

// Admin key: sent as X-Admin-Key, never in code or URLs. Kept for this tab only (sessionStorage), or,
// with "Remember on this computer", in this browser until sign-out (localStorage).
const ADMIN = "vc_admin_key";
export const adminKey = () => sessionStorage.getItem(ADMIN) ?? localStorage.getItem(ADMIN) ?? "";
export const setAdminKey = (k: string, remember = false) => {
  clearAdminKey();
  (remember ? localStorage : sessionStorage).setItem(ADMIN, k);
};
export const clearAdminKey = () => { sessionStorage.removeItem(ADMIN); localStorage.removeItem(ADMIN); };

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

const headers = () => ({ "Content-Type": "application/json", "X-User-Id": userId(), "X-Session-Id": sessionId(),
  ...(adminKey() ? { "X-Admin-Key": adminKey() } : {}) });

async function send(method: string, path: string, body?: unknown): Promise<Response> {
  const res = await fetch(path, { method, headers: headers(), body: body === undefined ? undefined : JSON.stringify(body) });
  if (res.headers.get("X-Admin-Key-Invalid")) {   // stored key is wrong or locked out: forget it
    clearAdminKey();
    window.dispatchEvent(new Event("vc-admin"));
  }
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const j = await res.json();
      msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch { /* ignore */ }
    throw new ApiError(res.status, msg);
  }
  return res;
}

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  return (await send(method, path, body)).json() as Promise<T>;
}

/** POST and read the reply as it arrives: one JSON event per line (NDJSON). */
export async function postStream(path: string, body: unknown, onEvent: (e: Record<string, unknown>) => void) {
  const res = await send("POST", path, body);
  if (!res.body) throw new ApiError(0, "Streaming is not supported by this browser.");
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (value) buf += dec.decode(value, { stream: true });
    let nl;
    while ((nl = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, nl).trim();
      buf = buf.slice(nl + 1);
      if (line) onEvent(JSON.parse(line));
    }
    if (done) break;
  }
  if (buf.trim()) onEvent(JSON.parse(buf));
}

export const api = {
  get: <T,>(p: string) => req<T>("GET", p),
  post: <T,>(p: string, b?: unknown) => req<T>("POST", p, b ?? {}),
  patch: <T,>(p: string, b?: unknown) => req<T>("PATCH", p, b ?? {}),
  put: <T,>(p: string, b?: unknown) => req<T>("PUT", p, b ?? {}),
};
