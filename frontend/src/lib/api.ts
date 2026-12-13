// Thin API client. The browser keeps a random user id (placeholder for real auth).
const KEY = "vc_user_id";
export function userId(): string {
  let id = localStorage.getItem(KEY);
  if (!id) {
    id = crypto.randomUUID ? crypto.randomUUID().replace(/-/g, "") : Math.random().toString(36).slice(2) + Date.now();
    localStorage.setItem(KEY, id);
  }
  return id;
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

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json", "X-User-Id": userId(), ...(adminKey() ? { "X-Admin-Key": adminKey() } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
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
  return res.json() as Promise<T>;
}

export const api = {
  get: <T,>(p: string) => req<T>("GET", p),
  post: <T,>(p: string, b?: unknown) => req<T>("POST", p, b ?? {}),
  patch: <T,>(p: string, b?: unknown) => req<T>("PATCH", p, b ?? {}),
  put: <T,>(p: string, b?: unknown) => req<T>("PUT", p, b ?? {}),
};
