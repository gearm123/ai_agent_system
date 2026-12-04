import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useI18n } from "../i18n";

function money(value: number | null) {
  return value == null ? "missing" : `$${value}`;
}

function modelCosts(models: { model: string; cost: number | null }[] | undefined) {
  if (!models || !models.length) return "none";
  return models.map((item) => `${item.model} ${money(item.cost)}`).join(", ");
}

export function Reports() {
  const { t } = useI18n();
  const [params] = useSearchParams();
  const asked = params.get("tab");
  const [tab, setTab] = useState<"briefings" | "activity" | "usage">(asked === "activity" || asked === "usage" ? asked : "briefings");
  const [outputs, setOutputs] = useState<{ id: string; title: string; agent_name: string; created_at: string; snippet: string }[]>([]);
  const [runs, setRuns] = useState<{ id: string; agent_name: string; user_id: string; status: string; started_at: string; input_tokens: number; output_tokens: number; cost: number | null; models: { model: string; cost: number | null }[] }[]>([]);
  const [usage, setUsage] = useState<{ month: string; estimated_cost: number | null; models: { model: string; input_tokens: number; output_tokens: number; cost: number | null }[]; agents: { agent_name: string; runs: number; input_tokens: number; output_tokens: number; estimated_cost: number | null; models: { model: string; cost: number | null }[] }[] }>({ month: "", estimated_cost: null, models: [], agents: [] });
  const [filters, setFilters] = useState({ agent: "", user_id: "", status: params.get("status") || "", date_from: params.get("date_from") || "", date_to: "" });

  useEffect(() => {
    if (tab === "briefings") api<typeof outputs>("/staff/reports/outputs").then(setOutputs).catch(() => undefined);
    if (tab === "usage") api<typeof usage>("/staff/reports/usage").then(setUsage).catch(() => undefined);
  }, [tab]);

  function loadRuns() {
    const query = new URLSearchParams(filters);
    api<typeof runs>(`/staff/reports/runs?${query.toString()}`).then(setRuns).catch(() => undefined);
  }

  useEffect(() => { if (asked === "activity") loadRuns(); }, []);

  const max = Math.max(1, ...usage.models.map((item) => item.input_tokens + item.output_tokens));

  return (
    <div className="page">
      <h2>{t("reports")}</h2>
      <div className="tabs">
        <button type="button" className={tab === "briefings" ? "active" : ""} onClick={() => setTab("briefings")}>{t("briefings")}</button>
        <button type="button" className={tab === "activity" ? "active" : ""} onClick={() => { setTab("activity"); loadRuns(); }}>{t("activity")}</button>
        <button type="button" className={tab === "usage" ? "active" : ""} onClick={() => setTab("usage")}>{t("usage")}</button>
      </div>
      {tab === "briefings" ? (
        <div className="cards">
          {outputs.length === 0 ? <p className="empty">{t("emptyReports")}</p> : null}
          {outputs.map((item) => (
            <article key={item.id} className="card">
              <strong>{item.title}</strong>
              <p>{item.agent_name} · {item.created_at ? new Date(item.created_at).toLocaleString() : ""}</p>
              <p dir="auto">{item.snippet}</p>
            </article>
          ))}
        </div>
      ) : null}
      {tab === "activity" ? (
        <div>
          <div className="row">
            <input placeholder="agent" value={filters.agent} onChange={(event) => setFilters({ ...filters, agent: event.target.value })} />
            <input placeholder="user" value={filters.user_id} onChange={(event) => setFilters({ ...filters, user_id: event.target.value })} />
            <input placeholder="status" value={filters.status} onChange={(event) => setFilters({ ...filters, status: event.target.value })} />
            <input type="date" value={filters.date_from} onChange={(event) => setFilters({ ...filters, date_from: event.target.value })} />
            <input type="date" value={filters.date_to} onChange={(event) => setFilters({ ...filters, date_to: event.target.value })} />
            <button type="button" onClick={loadRuns}>{t("find")}</button>
          </div>
          <table>
            <thead>
              <tr><th>Started</th><th>Agent</th><th>User</th><th>Status</th><th>Tokens</th><th>Cost by model</th></tr>
            </thead>
            <tbody>
              {runs.length === 0 ? <tr><td colSpan={6}>{t("emptyReports")}</td></tr> : null}
              {runs.map((run) => (
                <tr key={run.id}><td>{run.started_at ? new Date(run.started_at).toLocaleString() : ""}</td><td>{run.agent_name}</td><td>{run.user_id}</td><td><span className={"pill " + run.status}>{run.status}</span></td><td>{run.input_tokens + run.output_tokens}</td><td>{modelCosts(run.models)}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {tab === "usage" ? (
        <div className="card">
          <strong>{usage.month} · {money(usage.estimated_cost)}</strong>
          <div className="bars">
            {usage.models.map((item) => (
              <div key={item.model}>
                <span>{item.model} · {money(item.cost)}</span>
                <div className="bar"><span style={{ width: `${((item.input_tokens + item.output_tokens) / max) * 100}%` }} /></div>
              </div>
            ))}
            {usage.agents.map((item) => (
              <div key={item.agent_name}>
                <span>{item.agent_name} · {item.runs} · {money(item.estimated_cost)} · {modelCosts(item.models)}</span>
              </div>
            ))}
          </div>
        </div>
      ) : null}
    </div>
  );
}
