const base = (import.meta.env.VITE_API_BASE || "").replace(/\/$/, "");

export function csrfToken(): string {
  const match = document.cookie.match(/(?:^|; )staff_csrf=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : "";
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

let staffSession = "";
let credentials: RequestCredentials = "include";
let onSignedOut: (() => void) | null = null;

/** The Office task pane signs requests with its session header only, never with the browser's cookie. */
export function headerSessionOnly(signedOut: () => void) {
  credentials = "omit";
  onSignedOut = signedOut;
}

/** The staff app's language, so the server's messages come back in it. */
const staffLang = () => localStorage.getItem("staff-lang") || "en";

export function setStaffSession(token: string) {
  staffSession = token;
}

const failed = () => (staffLang() === "he" ? "הבקשה נכשלה" : "Request failed");

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  const method = (options.method || "GET").toUpperCase();
  if (!(options.body instanceof FormData) && !headers.has("Content-Type") && options.body) {
    headers.set("Content-Type", "application/json");
  }
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) headers.set("X-CSRF-Token", csrfToken());
  if (staffSession) headers.set("X-Staff-Session", staffSession);
  headers.set("X-Staff-Lang", staffLang());
  if (/^\/dating(\/|$)/.test(location.pathname)) headers.set("X-Dating-App", "1");
  const response = await fetch(base + path, { ...options, headers, credentials });
  if (response.status === 401 && staffSession) onSignedOut?.();
  if (response.status === 204) return undefined as T;
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const invalid: { loc?: unknown[]; msg?: string }[] = Array.isArray(body.detail) ? body.detail : [];
    const detail = typeof body.detail === "string"
      ? body.detail
      : invalid.map((item) => `${(item.loc || []).slice(1).join(".")}: ${item.msg}`).join("; ") || failed();
    throw new ApiError(response.status, detail);
  }
  return body as T;
}

async function fetchBlob(path: string): Promise<Blob> {
  const headers = new Headers();
  if (staffSession) headers.set("X-Staff-Session", staffSession);
  headers.set("X-Staff-Lang", staffLang());
  const response = await fetch(base + path, { headers, credentials: "include" });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new ApiError(response.status, typeof body.detail === "string" ? body.detail : failed());
  }
  return response.blob();
}

/** A file that needs the signed-in session, as an address a player can use. */
export const blobUrl = async (path: string) => URL.createObjectURL(await fetchBlob(path));

export async function download(path: string, filename: string): Promise<void> {
  const url = await blobUrl(path);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

export interface Me {
  user: { id: string; name: string; email: string; role: string };
  company: { id: string; name: string; logo: string; colors: Record<string, string> } | null;
  platform_admin: boolean;
  companies: { id: string; name: string }[];
  sections: string[];
  dating_drafts?: boolean;
  branding: { name: string; logo: string; colors: Record<string, string> };
}
