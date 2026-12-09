import { useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { Button, notify, useRun } from "../ui";

export interface Company {
  company_id: string; name: string; description: string; business_type: string; extra_instructions: string; website_url: string;
  purposes: string[]; website_synced: boolean; widgets: number; api: boolean; google: boolean; uploads: number; users: number;
  google_email: string; google_connected_at: string;
  onedrive: { status: string; items: number; processed: number; failed: number; error: string };
  microsoft: boolean; microsoft_email: string; microsoft_connected_at: string;
  model?: string; models?: { id: string; input: number; cached: number; output: number }[];
  usage?: { month: string; monthly_limit_ils: number | null; topup_ils: number; usage_ils: number; percent: number | null };
  sync_cost_ils?: number;
  monitoring?: { last_activity: string | null; conversations: number; telegram: number; whatsapp: number; messenger: number; instagram: number; handoffs: number; failed_runs: number; sync_errors: number; cost: number; sync_cost: number };
}

export const PURPOSES = [["website", "suWebsite"], ["admin", "suAdmin"], ["internal", "suInternal"], ["telegram", "suTelegram"], ["whatsapp", "suWhatsApp"], ["meta", "suMeta"]] as const;

export const block = { display: "block", marginBottom: 12 } as const;
export const muted = { display: "block", color: "#777", marginBlock: 4 } as const;

export function send<T>(path: string, method: string, body: unknown) {
  return api<T>(path, { method, body: JSON.stringify(body) });
}

/** Switch the signed-in company and reload, so every request is about the company being set up. */
export function openSetup(id: string, page = "/app/admin/setup") {
  return send("/auth/switch", "POST", { company_id: id }).then(() => window.location.assign(page));
}

/** `run` is for loading: an error shows inline. `submit` is for a user's action: it also says how it went. */
export function useAction() {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  function start(work: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    return work().catch((reason: Error) => { setError(reason.message); throw reason; }).finally(() => setBusy(false));
  }
  const run = (work: () => Promise<unknown>) => { start(work).catch(() => undefined); };
  function submit(work: () => Promise<unknown>, success: string = t("suSaved")) {
    start(work).then((result) => { if (result !== false && success) notify("saved", success); }).catch((reason: Error) => notify("error", reason.message || t("couldNotSave")));
  }
  function fail(text: string) {
    setError(text);
    notify("error", text);
  }
  return { busy, error, setError, fail, run, submit };
}

export function Problem({ text }: { text: string }) {
  return text ? <p className="error" role="alert">{text}</p> : null;
}

export function SaveRow({ action }: { action: ReturnType<typeof useAction> }) {
  const { t } = useI18n();
  return (
    <div className="row">
      <Button type="submit" busy={action.busy}>{t("save")}</Button>
    </div>
  );
}

export interface WebsiteSync { enabled: boolean; processed: number; sitemap_pages?: number; page_limit?: number }

/** "Pages read / in sitemap / limit" and the editable limit. Saving queues a sync. */
export function WebsitePages({ source, saved }: { source: WebsiteSync; saved?: () => void }) {
  const { t } = useI18n();
  const [value, setValue] = useState<string | null>(null);
  const { busy, run } = useRun();
  const limit = value ?? String(source.page_limit || 50);
  const valid = /^\d+$/.test(limit) && Number(limit) >= 1 && Number(limit) <= 500;
  const save = () => run(async () => {
    await send("/staff/sources/website/limit", "PUT", { page_limit: Number(limit) });
    saved?.();
  }, `${t("suSaved")} · ${t("syncQueued")}`);
  return (
    <div style={block}>
      <p>{t("suPageCounts")}: <bdi dir="ltr">{source.processed || 0} / {source.sitemap_pages || 0} / {source.page_limit || 50}</bdi></p>
      <div className="row">
        <label>{t("suPageLimit")} <input type="number" min={1} max={500} disabled={!source.enabled} value={limit} aria-invalid={!valid} onChange={(event) => setValue(event.target.value)} /></label>
        <Button className="ghost" busy={busy} disabled={!valid || !source.enabled} onClick={save}>{t("suSaveLimit")}</Button>
      </div>
      {source.enabled ? null : <small style={muted}>{t("websiteOff")}</small>}
    </div>
  );
}

export function CopyBlock({ label, value }: { label: string; value: string }) {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);
  return (
    <div style={block}>
      <strong>{label}</strong>
      <pre dir="ltr" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{value}</pre>
      <button className="ghost" type="button" onClick={() => navigator.clipboard?.writeText(value).then(() => setCopied(true)).catch(() => undefined)}>{t(copied ? "suCopied" : "suCopy")}</button>
    </div>
  );
}
