import { FormEvent, useEffect, useState } from "react";
import { NavLink, useOutletContext } from "react-router-dom";
import { api, Me } from "../api";
import { useI18n } from "../i18n";

export function Admin({ page }: { page: string }) {
  const { t } = useI18n();
  const me = useOutletContext<Me>();
  const [worker, setWorker] = useState<boolean | null>(null);
  const tabs = ["users", "agents", "sources", "policies", "schedules", "widgets", "settings"];
  if (me.platform_admin) tabs.push("companies");
  useEffect(() => {
    const load = () => api<{ running: boolean }>("/staff/worker").then((result) => setWorker(result.running)).catch(() => undefined);
    load();
    const timer = window.setInterval(load, 15000);
    return () => window.clearInterval(timer);
  }, []);
  return (
    <div className="page">
      <h2>{t("admin")}</h2>
      {worker === false ? <p className="warning">{t("workerDown")}</p> : null}
      <div className="tabs">
        {tabs.map((name) => <NavLink key={name} to={"/admin/" + name}>{t(name as "users")}</NavLink>)}
      </div>
      {page === "users" ? <Users /> : null}
      {page === "agents" ? <Agents /> : null}
      {page === "sources" ? <Sources /> : null}
      {page === "policies" ? <Policies /> : null}
      {page === "schedules" ? <Schedules /> : null}
      {page === "widgets" ? <Widgets /> : null}
      {page === "settings" ? <Settings /> : null}
      {page === "companies" ? <Companies /> : null}
    </div>
  );
}

function Users() {
  const { t } = useI18n();
  const [data, setData] = useState<{ users: { id: string; name: string; email: string; role: string; active: boolean }[]; roles: string[] }>({ users: [], roles: [] });
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("staff");
  const [link, setLink] = useState("");
  function load() { api<typeof data>("/staff/users").then(setData).catch(() => undefined); }
  useEffect(load, []);
  return (
    <div className="cards">
      <form className="card row" onSubmit={(event) => { event.preventDefault(); api<{ link: string }>("/staff/users/invite", { method: "POST", body: JSON.stringify({ email, role }) }).then((result) => { setLink(result.link); load(); }); }}>
        <input type="email" placeholder={t("email")} value={email} onChange={(event) => setEmail(event.target.value)} required />
        <select value={role} onChange={(event) => setRole(event.target.value)}>{data.roles.map((item) => <option key={item}>{item}</option>)}</select>
        <button type="submit">{t("invite")}</button>
      </form>
      {link ? <p>{link}</p> : null}
      {data.users.map((user) => (
        <article key={user.id} className="card row">
          <span>{user.name} · {user.email}</span>
          <select value={user.role} onChange={(event) => api(`/staff/users/${user.id}`, { method: "PATCH", body: JSON.stringify({ role: event.target.value }) }).then(load)}>
            {data.roles.map((item) => <option key={item}>{item}</option>)}
          </select>
          <button className="ghost" type="button" onClick={() => api(`/staff/users/${user.id}`, { method: "PATCH", body: JSON.stringify({ active: !user.active }) }).then(load)}>{user.active ? "Deactivate" : "Activate"}</button>
        </article>
      ))}
    </div>
  );
}

function Agents() {
  const [rows, setRows] = useState<{ name: string; title: string; enabled: boolean; model: string | null; tools: string[]; instructions: string }[]>([]);
  const [open, setOpen] = useState("");
  function load() { api<typeof rows>("/staff/agents/admin").then(setRows).catch(() => undefined); }
  useEffect(load, []);
  return (
    <div className="cards">
      {rows.map((row) => (
        <article key={row.name} className="card">
          <strong>{row.title}</strong>
          <p>{row.model}</p>
          <button type="button" onClick={() => api(`/staff/agents/${row.name}`, { method: "PUT", body: JSON.stringify({ enabled: !row.enabled }) }).then(load)}>{row.enabled ? "Disable" : "Enable"}</button>
          <button className="ghost" type="button" onClick={() => setOpen(open === row.name ? "" : row.name)}>View</button>
          {open === row.name ? <pre>{`${row.instructions}\n${row.tools.join(", ")}`}</pre> : null}
        </article>
      ))}
    </div>
  );
}

function Sources() {
  const { t } = useI18n();
  const [data, setData] = useState<{ sources: { source: string; label: string; status: string; items: number; processed: number; failed: number; error: string; finished_at: string }[]; connections: { platform: string; connected: boolean; needs_reconnect: boolean; can_send: boolean; account_email: string }[]; drive_folders: Record<string, string> }>({ sources: [], connections: [], drive_folders: {} });
  const [folders, setFolders] = useState("{}");
  function load() { api<typeof data>("/staff/sources").then((result) => { setData(result); setFolders(JSON.stringify(result.drive_folders || {}, null, 2)); }).catch(() => undefined); }
  useEffect(load, []);
  return (
    <div className="cards">
      {data.connections.map((item) => {
        const needsConnect = !item.connected || item.needs_reconnect || (item.platform === "google" && !item.can_send);
        return (
          <article key={item.platform} className="card row">
            <span>{item.platform} · {item.needs_reconnect ? "Needs reconnect" : item.connected ? item.account_email || "Connected" : "Not connected"}{item.platform === "google" && item.connected ? (item.can_send ? " · send permission: yes" : " · send permission: no") : ""}</span>
            {needsConnect ? <button type="button" onClick={() => api<{ url: string }>(`/staff/sources/${item.platform}/connect`, { method: "POST" }).then((result) => { location.href = result.url; })}>{t("connect")}</button> : null}
          </article>
        );
      })}
      {data.sources.map((item) => <article key={item.source} className="card">{item.label} · {item.status} ({item.processed || 0} of {item.items || 0} files, {item.failed || 0} failed) {item.error} {item.finished_at}</article>)}
      <button type="button" onClick={() => api("/staff/sources/sync", { method: "POST" }).then(load)}>{t("sync")}</button>
      <textarea rows={5} value={folders} onChange={(event) => setFolders(event.target.value)} />
      <button type="button" onClick={() => api("/staff/sources/folders", { method: "PUT", body: JSON.stringify({ drive_folders: JSON.parse(folders) }) }).then(load)}>{t("save")}</button>
    </div>
  );
}

function Policies() {
  const { t } = useI18n();
  const [rows, setRows] = useState<{ id: string; action: string; approver_role: string }[]>([]);
  const [action, setAction] = useState("");
  const [role, setRole] = useState("");
  function load() { api<typeof rows>("/staff/policies").then(setRows).catch(() => undefined); }
  useEffect(load, []);
  return (
    <div className="cards">
      <form className="row" onSubmit={(event) => { event.preventDefault(); api("/staff/policies", { method: "POST", body: JSON.stringify({ action, approver_role: role, conditions: {} }) }).then(load); }}>
        <input placeholder="action" value={action} onChange={(event) => setAction(event.target.value)} required />
        <input placeholder={t("role")} value={role} onChange={(event) => setRole(event.target.value)} required />
        <button type="submit">{t("save")}</button>
      </form>
      {rows.map((row) => <article key={row.id} className="card row"><span>{row.action} · {row.approver_role}</span><button className="danger" type="button" onClick={() => api(`/staff/policies/${row.id}`, { method: "DELETE" }).then(load)}>Delete</button></article>)}
    </div>
  );
}

function Schedules() {
  const { t } = useI18n();
  const [rows, setRows] = useState<{ id: string; agent_name: string | null; job_kind: string | null; cron: string; task: string; next_run_at: string }[]>([]);
  const [cron, setCron] = useState("0 8 * * 1-5");
  const [agent, setAgent] = useState("orchestrator");
  const [task, setTask] = useState("");
  function load() { api<typeof rows>("/staff/schedules").then(setRows).catch(() => undefined); }
  useEffect(load, []);
  return (
    <div className="cards">
      <form className="row" onSubmit={(event: FormEvent) => { event.preventDefault(); api("/staff/schedules", { method: "POST", body: JSON.stringify({ agent_name: agent, cron, task }) }).then(load); }}>
        <input value={agent} onChange={(event) => setAgent(event.target.value)} />
        <input value={cron} onChange={(event) => setCron(event.target.value)} />
        <input placeholder="task" value={task} onChange={(event) => setTask(event.target.value)} />
        <button type="submit">{t("save")}</button>
      </form>
      {rows.map((row) => <article key={row.id} className="card row"><span>{row.agent_name || row.job_kind} · {row.cron} · {row.next_run_at}</span><button className="danger" type="button" onClick={() => api(`/staff/schedules/${row.id}`, { method: "DELETE" }).then(load)}>Delete</button></article>)}
    </div>
  );
}

function Widgets() {
  const { t } = useI18n();
  const [rows, setRows] = useState<{ id: string; public_key: string; agent_name: string; snippets?: { hosted: string; iframe: string; bubble: string }; identity_secret?: string }[]>([]);
  const [agent, setAgent] = useState("customer-support");
  const [origins, setOrigins] = useState("");
  function load() { api<typeof rows>("/staff/widgets").then(setRows).catch(() => undefined); }
  useEffect(load, []);
  return (
    <div className="cards">
      <form className="row" onSubmit={(event) => { event.preventDefault(); api("/staff/widgets", { method: "POST", body: JSON.stringify({ agent_name: agent, allowed_origins: origins.split(",").map((item) => item.trim()).filter(Boolean) }) }).then((created) => { setRows([created as (typeof rows)[number], ...rows]); }); }}>
        <input value={agent} onChange={(event) => setAgent(event.target.value)} />
        <input placeholder="https://shop.example" value={origins} onChange={(event) => setOrigins(event.target.value)} />
        <button type="submit">{t("save")}</button>
      </form>
      {rows.map((row) => (
        <article key={row.id} className="card">
          <strong>{row.public_key}</strong> · {row.agent_name}
          {row.identity_secret ? <p>Secret: {row.identity_secret}</p> : null}
          {row.snippets ? <pre>{row.snippets.hosted + "\n" + row.snippets.iframe + "\n" + row.snippets.bubble}</pre> : null}
          <button type="button" onClick={() => api(`/staff/widgets/${row.id}`, { method: "PATCH", body: JSON.stringify({ rotate_identity_secret: true }) }).then(load)}>Rotate secret</button>
        </article>
      ))}
    </div>
  );
}

function Settings() {
  const { t } = useI18n();
  const [form, setForm] = useState({ name: "", description: "", website_url: "", timezone: "", business_hours: "{}", branding: "{}", custom_domains: "", embed_origins: "" });
  const [secret, setSecret] = useState("");
  useEffect(() => {
    api<{ name: string; description: string; website_url?: string; timezone: string; business_hours: object; branding: object; custom_domains: string[]; embed_origins: string[] }>("/staff/settings").then((row) => {
      setForm({
        name: row.name,
        description: row.description,
        website_url: row.website_url || "",
        timezone: row.timezone,
        business_hours: JSON.stringify(row.business_hours || {}, null, 2),
        branding: JSON.stringify(row.branding || {}, null, 2),
        custom_domains: (row.custom_domains || []).join(", "),
        embed_origins: (row.embed_origins || []).join(", "),
      });
    }).catch(() => undefined);
  }, []);
  return (
    <form className="cards" onSubmit={(event) => {
      event.preventDefault();
      api("/staff/settings", { method: "PUT", body: JSON.stringify({
        name: form.name,
        description: form.description,
        website_url: form.website_url,
        timezone: form.timezone,
        business_hours: JSON.parse(form.business_hours || "{}"),
        branding: JSON.parse(form.branding || "{}"),
        custom_domains: form.custom_domains.split(",").map((item) => item.trim()).filter(Boolean),
        embed_origins: form.embed_origins.split(",").map((item) => item.trim()).filter(Boolean),
      }) });
    }}>
      <input value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} />
      <label>Description</label>
      <textarea rows={3} aria-label="Description" value={form.description} onChange={(event) => setForm({ ...form, description: event.target.value })} />
      <label>Website URL</label>
      <input type="url" aria-label="Website URL" placeholder="https://www.example.com" value={form.website_url} onChange={(event) => setForm({ ...form, website_url: event.target.value })} />
      <input value={form.timezone} onChange={(event) => setForm({ ...form, timezone: event.target.value })} />
      <textarea rows={4} value={form.business_hours} onChange={(event) => setForm({ ...form, business_hours: event.target.value })} />
      <textarea rows={4} value={form.branding} onChange={(event) => setForm({ ...form, branding: event.target.value })} />
      <input placeholder="ai.example.com" value={form.custom_domains} onChange={(event) => setForm({ ...form, custom_domains: event.target.value })} />
      <input placeholder="https://erp.example.com" value={form.embed_origins} onChange={(event) => setForm({ ...form, embed_origins: event.target.value })} />
      <button type="submit">{t("save")}</button>
      <button type="button" onClick={() => api<{ embed_secret: string }>("/staff/settings/embed-secret", { method: "POST" }).then((result) => setSecret(result.embed_secret))}>Rotate embed secret</button>
      {secret ? <p>{secret}</p> : null}
    </form>
  );
}

function Companies() {
  const { t } = useI18n();
  const [id, setId] = useState("");
  const [name, setName] = useState("");
  const [message, setMessage] = useState("");
  const [quick, setQuick] = useState({ business_name: "", website_url: "", lead_email: "", description: "" });
  const [quickMessage, setQuickMessage] = useState("");
  const [snippet, setSnippet] = useState("");
  return (
    <>
    <form className="card" onSubmit={(event) => { event.preventDefault(); api("/staff/companies", { method: "POST", body: JSON.stringify({ id, name, agents: ["orchestrator"] }) }).then(() => setMessage("Created")).catch((error: Error) => setMessage(error.message)); }}>
      <input placeholder="id" value={id} onChange={(event) => setId(event.target.value)} required />
      <input placeholder="name" value={name} onChange={(event) => setName(event.target.value)} required />
      <button type="submit">{t("save")}</button>
      {message ? <p>{message}</p> : null}
    </form>
    <form className="card" onSubmit={(event) => {
      event.preventDefault();
      setQuickMessage("");
      setSnippet("");
      api<{ company_id: string; snippet: string }>("/staff/companies/quick-setup", { method: "POST", body: JSON.stringify(quick) })
        .then((result) => { setSnippet(result.snippet); setQuickMessage("Created " + result.company_id); })
        .catch((error: Error) => setQuickMessage(error.message));
    }}>
      <h3>Quick setup</h3>
      <input placeholder="Business name" aria-label="Business name" value={quick.business_name} onChange={(event) => setQuick({ ...quick, business_name: event.target.value })} required />
      <input placeholder="Website URL" aria-label="Website URL" value={quick.website_url} onChange={(event) => setQuick({ ...quick, website_url: event.target.value })} required />
      <input type="email" placeholder="Lead email" aria-label="Lead email" value={quick.lead_email} onChange={(event) => setQuick({ ...quick, lead_email: event.target.value })} required />
      <textarea rows={3} placeholder="Description (optional)" aria-label="Description" value={quick.description} onChange={(event) => setQuick({ ...quick, description: event.target.value })} />
      <button type="submit">{t("save")}</button>
      {quickMessage ? <p>{quickMessage}</p> : null}
      {snippet ? (
        <>
          <textarea rows={3} readOnly value={snippet} aria-label="Embed snippet" />
          <button type="button" onClick={() => navigator.clipboard?.writeText(snippet).then(() => setQuickMessage("Copied")).catch(() => undefined)}>Copy</button>
        </>
      ) : null}
    </form>
    </>
  );
}
