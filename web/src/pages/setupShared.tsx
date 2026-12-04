import { useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { Toast } from "../ui";

export interface Company {
  company_id: string; name: string; description: string; business_type: string; extra_instructions: string; website_url: string;
  purposes: string[]; website_synced: boolean; widgets: number; api: boolean; google: boolean; uploads: number; users: number;
  google_email: string; google_connected_at: string;
  monitoring?: { last_activity: string | null; conversations: number; handoffs: number; failed_runs: number; sync_errors: number; cost: number };
}

export const PURPOSES = [["website", "suWebsite"], ["admin", "suAdmin"], ["internal", "suInternal"]] as const;

export const block = { display: "block", marginBottom: 12 } as const;
export const muted = { display: "block", color: "#777", marginBlock: 4 } as const;

export function send<T>(path: string, method: string, body: unknown) {
  return api<T>(path, { method, body: JSON.stringify(body) });
}

/** Switch the signed-in company and reload, so every request is about the company being set up. */
export function openSetup(id: string, page = "/app/admin/setup") {
  return send("/auth/switch", "POST", { company_id: id }).then(() => window.location.assign(page));
}

export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState(false);
  function run(work: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    setDone(false);
    work().then(() => setDone(true)).catch((reason: Error) => setError(reason.message)).finally(() => setBusy(false));
  }
  return { busy, error, done, setError, run };
}

export function Problem({ text }: { text: string }) {
  return text ? <p className="error" role="alert">{text}</p> : null;
}

export function SaveRow({ action }: { action: ReturnType<typeof useAction> }) {
  const { t } = useI18n();
  return (
    <>
      {action.error ? <Toast kind="error" text={action.error} /> : null}
      <div className="row">
        <button type="submit" disabled={action.busy}>{t("save")}</button>
        {action.done ? <Toast kind="saved" text={t("suSaved")} /> : null}
      </div>
    </>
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
