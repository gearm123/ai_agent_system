import { useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";

interface Approval {
  id: string;
  agent_name: string;
  conversation_id: string;
  action: string;
  summary: string;
  status: string;
  payload: { args?: Record<string, unknown>; _user_id?: string };
  decided_by: string;
}

export function Approvals() {
  const { t } = useI18n();
  const [scope, setScope] = useState("pending");
  const [rows, setRows] = useState<Approval[]>([]);
  const [edits, setEdits] = useState<Record<string, Record<string, string>>>({});
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [error, setError] = useState("");

  function load() {
    api<Approval[]>(`/staff/approvals?scope=${scope}`).then(setRows).catch((reason: Error) => setError(reason.message));
  }
  useEffect(() => {
    load();
    const timer = window.setInterval(load, 10000);
    return () => window.clearInterval(timer);
  }, [scope]);

  return (
    <div className="page">
      <h2>{t("approvals")}</h2>
      <div className="tabs">
        <button type="button" className={scope === "pending" ? "active" : ""} onClick={() => setScope("pending")}>{t("pending")}</button>
        <button type="button" className={scope === "history" ? "active" : ""} onClick={() => setScope("history")}>{t("history")}</button>
      </div>
      <div className="cards">
        {rows.map((row) => {
          const args = row.payload.args || {};
          return (
            <article key={row.id} className="card">
              <strong>{row.summary}</strong>
              <p>{row.agent_name} · {row.action} · {row.payload._user_id || ""}</p>
              {Object.entries(args).filter(([, value]) => typeof value === "string").map(([key, value]) => (
                <label key={key}>{key}
                  <textarea rows={4} defaultValue={String(value)} onChange={(event) => setEdits({ ...edits, [row.id]: { ...(edits[row.id] || {}), [key]: event.target.value } })} />
                </label>
              ))}
              {row.status === "pending" ? (
                <div className="row">
                  <button type="button" onClick={() => api(`/staff/approvals/${row.id}/approve`, { method: "POST", body: JSON.stringify({ edits: edits[row.id] || {} }) }).then(load).catch((reason: Error) => setError(reason.message))}>{t("approve")}</button>
                  <input placeholder={t("reason")} value={reasons[row.id] || ""} onChange={(event) => setReasons({ ...reasons, [row.id]: event.target.value })} />
                  <button className="danger" type="button" onClick={() => api(`/staff/approvals/${row.id}/reject`, { method: "POST", body: JSON.stringify({ reason: reasons[row.id] || "" }) }).then(load).catch((reason: Error) => setError(reason.message))}>{t("reject")}</button>
                </div>
              ) : <p>{row.status} · {row.decided_by}</p>}
            </article>
          );
        })}
      </div>
      {error ? <p className="error">{error}</p> : null}
    </div>
  );
}
