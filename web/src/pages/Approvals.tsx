import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api";
import { useI18n } from "../i18n";

interface Approval {
  id: string;
  agent_name: string;
  conversation_id: string;
  action: string;
  summary: string;
  status: string;
  result: Record<string, unknown> | null;
  requested_by: string;
  payload: { args?: Record<string, unknown>; _user_id?: string };
  decided_by: string;
}

const FIELD_ORDER = ["to", "subject", "body", "cc"];

export function Approvals() {
  const { t } = useI18n();
  const params = useParams();
  const focus = params.approvalId || "";
  const [scope, setScope] = useState("pending");
  const [rows, setRows] = useState<Approval[]>([]);
  const [edits, setEdits] = useState<Record<string, Record<string, string>>>({});
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [error, setError] = useState("");

  function load() {
    const list = api<Approval[]>(`/staff/approvals?scope=${scope}`);
    const one = focus ? api<Approval>(`/staff/approvals/${focus}`).catch(() => null) : Promise.resolve(null);
    Promise.all([list, one]).then(([items, focused]) => {
      const merged = focused && !items.some((item) => item.id === focused.id) ? [focused, ...items] : items;
      setRows(merged);
      if (focus) {
        window.setTimeout(() => document.getElementById(focus)?.scrollIntoView({ block: "start" }), 0);
      }
    }).catch((reason: Error) => setError(reason.message));
  }

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 4000);
    return () => window.clearInterval(timer);
  }, [scope, focus]);

  function decide(id: string, path: "approve" | "reject", body: unknown) {
    api(`/staff/approvals/${id}/${path}`, { method: "POST", body: JSON.stringify(body) })
      .then(load)
      .catch((reason: Error) => setError(reason.message));
  }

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
          const fields = Object.entries(args).filter(([, value]) => typeof value === "string");
          fields.sort((left, right) => {
            const a = FIELD_ORDER.indexOf(left[0]);
            const b = FIELD_ORDER.indexOf(right[0]);
            return (a === -1 ? FIELD_ORDER.length : a) - (b === -1 ? FIELD_ORDER.length : b);
          });
          const currentEdits = edits[row.id] || {};
          return (
            <article key={row.id} id={row.id} className="card">
              <strong>{row.action === "company_api_request" ? row.summary : row.action}</strong>
              {row.action === "company_api_request" ? null : <p>{row.summary}</p>}
              <p>{row.agent_name} · {row.requested_by || row.payload._user_id || ""}</p>
              <p><Link to={`/chat?conversation=${row.conversation_id}`}>{t("conversation")}</Link></p>
              {row.status === "pending" ? fields.map(([key, value]) => (
                <label key={key}>{key}
                  <textarea rows={key === "body" ? 8 : 2} value={currentEdits[key] ?? String(value)} onChange={(event) => {
                    const next = event.target.value;
                    setEdits((current) => ({ ...current, [row.id]: { ...(current[row.id] || {}), [key]: next } }));
                  }} />
                </label>
              )) : fields.map(([key, value]) => (
                <p key={key}>{key}: {currentEdits[key] ?? String(value)}</p>
              ))}
              {row.status === "pending" ? (
                <div className="row">
                  <button type="button" onClick={() => decide(row.id, "approve", { edits: {} })}>{t("approve")}</button>
                  <button type="button" onClick={() => decide(row.id, "approve", { edits: fields.reduce<Record<string, string>>((kept, [key, value]) => {
                    kept[key] = currentEdits[key] ?? String(value);
                    return kept;
                  }, {}) })}>{t("editApprove")}</button>
                  <input placeholder={t("reason")} value={reasons[row.id] || ""} onChange={(event) => setReasons({ ...reasons, [row.id]: event.target.value })} />
                  <button className="danger" type="button" onClick={() => decide(row.id, "reject", { reason: reasons[row.id] || "" })}>{t("reject")}</button>
                </div>
              ) : <p>{row.status}{row.decided_by ? ` · ${row.decided_by}` : ""}</p>}
              {row.status === "approved" ? <p>Waiting for the worker.</p> : null}
              {row.status === "failed" ? (
                <div className="row">
                  <p className="error">{String(row.result?.error || "The send failed")}</p>
                  <button type="button" onClick={() => api(`/staff/approvals/${row.id}/retry`, { method: "POST", body: "{}" }).then(load).catch((reason: Error) => setError(reason.message))}>{t("retry")}</button>
                </div>
              ) : null}
              {row.status === "executed" && row.result ? <pre>{JSON.stringify(row.result, null, 2)}</pre> : null}
            </article>
          );
        })}
      </div>
      {error ? <p className="error">{error}</p> : null}
    </div>
  );
}
