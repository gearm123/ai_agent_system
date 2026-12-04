import { FormEvent, ReactNode, useEffect, useRef, useState } from "react";
import { NavLink, useOutletContext } from "react-router-dom";
import { api, Me } from "../api";
import { useI18n } from "../i18n";
import { WritePolicy } from "./WritePolicy";
import { CompanyData } from "./CompanyData";
import { ChangeHistory } from "./ChangeHistory";
import { Onboard } from "./Onboard";

export function Admin({ page }: { page: string }) {
  const { t } = useI18n();
  const me = useOutletContext<Me>();
  const [worker, setWorker] = useState<boolean | null>(null);
  // A manager has no admin section, only the change history.
  const tabs = me.sections.includes("admin") ? ["users", "agents", "sources", "policies", "schedules", "widgets", "settings"] : [];
  if (me.sections.includes("reports")) tabs.push("changes");
  if (me.platform_admin) tabs.push("companies", "onboard");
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
      {page === "changes" ? <ChangeHistory /> : null}
      {page === "onboard" && me.platform_admin ? <Onboard me={me} /> : null}
      {page === "users" ? <Users /> : null}
      {page === "agents" ? <Agents /> : null}
      {page === "sources" ? <Sources /> : null}
      {page === "policies" ? <Policies /> : null}
      {page === "schedules" ? <Schedules /> : null}
      {page === "widgets" ? <Widgets /> : null}
      {page === "settings" ? <Settings /> : null}
      {page === "settings" && (me.user.role === "admin" || me.platform_admin) ? <WritePolicy /> : null}
      {page === "settings" && me.company && (me.user.role === "admin" || me.platform_admin) ? <CompanyData company={me.company} platform={me.platform_admin} /> : null}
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
      <AccessKeys />
    </div>
  );
}

function AccessKeys() {
  const [keys, setKeys] = useState<{ id: string; prefix: string; created_at: string }[]>([]);
  const [created, setCreated] = useState("");
  const [error, setError] = useState("");
  function load() { api<typeof keys>("/staff/access-keys").then(setKeys).catch((reason: Error) => setError(reason.message)); }
  useEffect(load, []);
  function act(path: string, method: string) {
    setError("");
    api<{ key?: string }>(path, { method }).then((result) => { setCreated(result.key || ""); load(); }).catch((reason: Error) => setError(reason.message));
  }
  return (
    <section className="card">
      <strong>Access keys</strong>
      <small style={helpStyle}>A personal key acts as you in this company. Keep it private.</small>
      <button type="button" onClick={() => act("/staff/access-keys", "POST")}>Create access key</button>
      {created ? <><CopyBox label="New key (shown only once)" value={created} /></> : null}
      {error ? <p role="alert">{error}</p> : null}
      {keys.map((item) => (
        <div key={item.id} className="row">
          <span>{item.prefix}… · created {localTime(item.created_at)}</span>
          <button className="ghost" type="button" onClick={() => act(`/staff/access-keys/${item.id}`, "DELETE")}>Revoke</button>
        </div>
      ))}
    </section>
  );
}

type SaveState = { kind: "idle" | "saving" | "saved" | "error"; text: string };

function useSave() {
  const [status, setStatus] = useState<SaveState>({ kind: "idle", text: "" });
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  function run<T>(request: () => Promise<T>, done?: (result: T) => void) {
    window.clearTimeout(timer.current);
    setStatus({ kind: "saving", text: "Saving…" });
    request().then((result) => {
      done?.(result);
      setStatus({ kind: "saved", text: "Saved" });
      timer.current = window.setTimeout(() => setStatus({ kind: "idle", text: "" }), 3000);
    }).catch((reason: Error) => setStatus({ kind: "error", text: reason.message || "Could not save" }));
  }
  return { status, saving: status.kind === "saving", run };
}

function SaveNote({ status }: { status: SaveState }) {
  if (status.kind === "idle") return null;
  const color = status.kind === "saved" ? "#1a7f37" : status.kind === "error" ? "#c62828" : "#777";
  return <span role={status.kind === "error" ? "alert" : "status"} style={{ color, marginInlineStart: 10 }}>{status.text}</span>;
}

function localTime(value: string) {
  if (!value) return "never";
  const zoned = /(Z|[+-]\d\d:?\d\d)$/.test(value) ? value : value + "Z";
  return new Date(zoned).toLocaleString();
}

const tagStyle = { display: "inline-block", background: "#f1f1ee", borderRadius: 999, padding: "2px 9px", fontSize: 12, marginInlineEnd: 6, marginBottom: 6 } as const;
const helpStyle = { display: "block", color: "#777", marginTop: 3 } as const;
const checkStyle = { width: "auto", marginInlineEnd: 8 } as const;

function Tags({ label, items }: { label: string; items?: string[] }) {
  if (!items?.length) return null;
  return <div style={{ marginTop: 8 }}><small style={{ color: "#777", marginInlineEnd: 8 }}>{label}</small>{items.map((item) => <span key={item} style={tagStyle}>{item}</span>)}</div>;
}

type AgentRow = { name: string; title: string; description?: string; enabled: boolean; model: string | null; tools: string[]; data_sources?: string[]; instructions: string; playbook?: string };

function useEnabledAgents() {
  const [agents, setAgents] = useState<AgentRow[]>([]);
  useEffect(() => { api<AgentRow[]>("/staff/agents/admin").then((rows) => setAgents(rows.filter((item) => item.enabled))).catch(() => undefined); }, []);
  return agents;
}

function Agents() {
  const [rows, setRows] = useState<AgentRow[]>([]);
  function load() { api<AgentRow[]>("/staff/agents/admin").then(setRows).catch(() => undefined); }
  useEffect(load, []);
  return (
    <div className="cards">
      {rows.map((row) => <AgentCard key={row.name} row={row} onSaved={load} />)}
    </div>
  );
}

function Playbook({ initial }: { initial: string }) {
  const [text, setText] = useState(initial);
  const { status, saving, run } = useSave();
  return (
    <form style={{ marginTop: 8 }} onSubmit={(event) => { event.preventDefault(); run(() => api("/staff/agents/dating-coach/playbook", { method: "PUT", body: JSON.stringify({ playbook: text }) })); }}>
      <label>Playbook<textarea rows={10} maxLength={20000} dir="auto" style={{ width: "100%" }} value={text} onChange={(event) => setText(event.target.value)} /></label>
      <button type="submit" disabled={saving}>Save</button>
      <SaveNote status={status} />
      <small style={helpStyle}>How the coach should approach conversations and in what style.</small>
    </form>
  );
}

function AgentCard({ row, onSaved }: { row: AgentRow; onSaved: () => void }) {
  const [open, setOpen] = useState(false);
  const { status, saving, run } = useSave();
  return (
    <article className="card">
      <strong>{row.title}</strong>
      {row.description ? <p>{row.description}</p> : null}
      <p>Model: {row.model}</p>
      <Tags label="Data sources" items={row.data_sources} />
      <Tags label="Tools" items={row.tools} />
      <div style={{ marginTop: 8 }}>
        <label style={{ cursor: "pointer" }}>
          <input type="checkbox" role="switch" style={checkStyle} checked={row.enabled} disabled={saving} onChange={() => run(() => api(`/staff/agents/${row.name}`, { method: "PUT", body: JSON.stringify({ enabled: !row.enabled }) }), onSaved)} />
          <strong style={{ color: row.enabled ? "#1a7f37" : "#777" }}>{row.enabled ? "Enabled" : "Disabled"}</strong>
        </label>
        <SaveNote status={status} />
        <small style={helpStyle}>Only enabled agents can be used by your company.</small>
      </div>
      <button className="ghost" type="button" onClick={() => setOpen(!open)}>{open ? "Hide instructions" : "View instructions"}</button>
      {open ? <pre>{row.instructions}</pre> : null}
      {row.name === "dating-coach" && row.enabled ? <Playbook initial={row.playbook || ""} /> : null}
    </article>
  );
}

const STATUS_COLORS: Record<string, [string, string]> = {
  ready: ["#e3f4e6", "#1a7f37"], failed: ["#fbe7e5", "#c62828"], running: ["#e6effb", "#1d5fb4"], queued: ["#fbf3dc", "#7a5a00"],
};

function folderError(text: string) {
  try {
    const value: unknown = JSON.parse(text || "{}");
    if (!value || typeof value !== "object" || Array.isArray(value)) return "Enter a JSON object, e.g. {\"name\": \"folder id\"}.";
    if (Object.values(value).some((item) => typeof item !== "string")) return "Every value must be text in quotes.";
    return "";
  } catch {
    return "Invalid JSON.";
  }
}

function Sources() {
  const { t } = useI18n();
  const [data, setData] = useState<{ sources: { source: string; label: string; status: string; items: number; processed: number; failed: number; error: string; finished_at: string }[]; connections: { platform: string; connected: boolean; needs_reconnect: boolean; can_send: boolean; account_email: string }[]; drive_folders: Record<string, string> }>({ sources: [], connections: [], drive_folders: {} });
  const [folders, setFolders] = useState("{}");
  const sync = useSave();
  const limits = useSave();
  const invalid = folderError(folders);
  function load() { api<typeof data>("/staff/sources").then((result) => { setData(result); setFolders(JSON.stringify(result.drive_folders || {}, null, 2)); }).catch(() => undefined); }
  useEffect(load, []);
  return (
    <div className="cards">
      <p>Synced content agents can search. Live records come from Settings → Company API.</p>
      {data.connections.map((item) => {
        const needsConnect = !item.connected || item.needs_reconnect || (item.platform === "google" && !item.can_send);
        return (
          <article key={item.platform} className="card row">
            <span>{item.platform} · {item.needs_reconnect ? "Needs reconnect" : item.connected ? item.account_email || "Connected" : "Not connected"}{item.platform === "google" && item.connected ? (item.can_send ? " · send permission: yes" : " · send permission: no") : ""}</span>
            {needsConnect ? <button type="button" onClick={() => api<{ url: string }>(`/staff/sources/${item.platform}/connect`, { method: "POST" }).then((result) => { location.href = result.url; })}>{t("connect")}</button> : null}
          </article>
        );
      })}
      {data.sources.map((item) => {
        const [background, color] = STATUS_COLORS[item.status] || ["#f1f1ee", "#555"];
        return (
          <article key={item.source} className="card">
            <strong>{item.label}</strong> <span style={{ ...tagStyle, background, color, marginInlineStart: 8 }}>{item.status}</span>
            <p>{item.processed || 0} of {item.items || 0} files, {item.failed || 0} failed · Last sync: {localTime(item.finished_at)}</p>
            {item.error ? <p style={{ color: "#c62828" }}>{item.error}</p> : null}
          </article>
        );
      })}
      <div>
        <button type="button" disabled={sync.saving} onClick={() => sync.run(() => api("/staff/sources/sync", { method: "POST" }), load)}>Sync all sources</button>
        <SaveNote status={sync.status} />
        <small style={helpStyle}>Queues a fresh sync of every source.</small>
      </div>
      <details>
        <summary><strong>Advanced: Drive folder limits</strong></summary>
        <Field label="Drive folders (JSON)" help='Folder names and their Drive folder IDs, e.g. {"invoices": "1AbC..."}'><textarea rows={5} value={folders} aria-invalid={!!invalid} onChange={(event) => setFolders(event.target.value)} /></Field>
        {invalid ? <p role="alert" style={{ color: "#c62828" }}>{invalid}</p> : null}
        <button type="button" disabled={!!invalid || limits.saving} onClick={() => limits.run(() => api("/staff/sources/folders", { method: "PUT", body: JSON.stringify({ drive_folders: JSON.parse(folders || "{}") }) }), load)}>{t("save")}</button>
        <SaveNote status={limits.status} />
      </details>
    </div>
  );
}

// The backend's approvable actions (SENSITIVE_ACTIONS in app/core/approval_auth.py); "*" matches any action.
const APPROVABLE_ACTIONS: [string, string][] = [
  ["email_send", "Send email"],
  ["drive_upload_file", "Upload a Drive file"],
  ["drive_move_file", "Move a Drive file"],
  ["drive_create_draft_document", "Create a Drive draft document"],
  ["company_api_request", "Change records through the company API"],
  ["*", "Any other action"],
];

function Policies() {
  const { t } = useI18n();
  const [rows, setRows] = useState<{ id: string; action: string; approver_role: string }[]>([]);
  const [roles, setRoles] = useState<string[]>([]);
  const [action, setAction] = useState("");
  const [role, setRole] = useState("");
  const create = useSave();
  const remove = useSave();
  function load() { api<typeof rows>("/staff/policies").then(setRows).catch(() => undefined); }
  useEffect(load, []);
  useEffect(() => { api<{ roles: string[] }>("/staff/users").then((result) => setRoles(result.roles)).catch(() => undefined); }, []);
  const actionName = (value: string) => APPROVABLE_ACTIONS.find((item) => item[0] === value)?.[1] || value;
  return (
    <div className="cards">
      <form className="card" onSubmit={(event) => { event.preventDefault(); create.run(() => api("/staff/policies", { method: "POST", body: JSON.stringify({ action, approver_role: role, conditions: {} }) }), load); }}>
        <p>Who must approve this kind of action.</p>
        <Field label="Action" help="The kind of change that needs approval.">
          <select value={action} onChange={(event) => setAction(event.target.value)} required>
            <option value="">Choose an action</option>
            {APPROVABLE_ACTIONS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </Field>
        <Field label="Approver role" help="People with this role can approve it.">
          <select value={role} onChange={(event) => setRole(event.target.value)} required>
            <option value="">Choose a role</option>
            {roles.map((item) => <option key={item} value={item}>{item}</option>)}
          </select>
        </Field>
        <button type="submit" disabled={create.saving}>{t("save")}</button>
        <SaveNote status={create.status} />
      </form>
      <SaveNote status={remove.status} />
      {rows.map((row) => <article key={row.id} className="card row"><span>{actionName(row.action)} · {row.approver_role}</span><button className="danger" type="button" onClick={() => remove.run(() => api(`/staff/policies/${row.id}`, { method: "DELETE" }), load)}>Delete</button></article>)}
    </div>
  );
}

const TIMINGS: [string, string][] = [
  ["0 8 * * 1-5", "Every weekday 8:00"],
  ["0 8 * * *", "Every day 8:00"],
  ["0 9 * * 1", "Every Monday 9:00"],
];

function Schedules() {
  const { t } = useI18n();
  const [rows, setRows] = useState<{ id: string; agent_name: string | null; job_kind: string | null; cron: string; task: string; next_run_at: string }[]>([]);
  const [timing, setTiming] = useState(TIMINGS[0][0]);
  const [custom, setCustom] = useState("0 8 * * 1-5");
  const [chosen, setChosen] = useState("");
  const [task, setTask] = useState("");
  const agents = useEnabledAgents();
  const agent = chosen || (agents.find((item) => item.name === "orchestrator") || agents[0])?.name || "";
  const cron = timing === "custom" ? custom : timing;
  const create = useSave();
  const remove = useSave();
  function load() { api<typeof rows>("/staff/schedules").then(setRows).catch(() => undefined); }
  useEffect(load, []);
  return (
    <div className="cards">
      <form className="card" onSubmit={(event: FormEvent) => { event.preventDefault(); create.run(() => api("/staff/schedules", { method: "POST", body: JSON.stringify({ agent_name: agent, cron, task }) }), load); }}>
        <Field label="Agent" help="The enabled agent that runs on this schedule.">
          <select value={agent} onChange={(event) => setChosen(event.target.value)} required>
            {agents.map((item) => <option key={item.name} value={item.name}>{item.title}</option>)}
          </select>
        </Field>
        <Field label="Timing" help="Times are in the company timezone.">
          <select value={timing} onChange={(event) => setTiming(event.target.value)}>
            {TIMINGS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            <option value="custom">Custom cron</option>
          </select>
        </Field>
        {timing === "custom" ? <Field label="Cron expression" help="Minute, hour, day of month, month, day of week."><input value={custom} onChange={(event) => setCustom(event.target.value)} required /></Field> : null}
        <Field label="Task" help="What the agent should do on each run."><input value={task} onChange={(event) => setTask(event.target.value)} /></Field>
        <button type="submit" disabled={create.saving || !agent}>{t("save")}</button>
        <SaveNote status={create.status} />
      </form>
      <SaveNote status={remove.status} />
      {rows.map((row) => <article key={row.id} className="card row"><span>{row.agent_name || row.job_kind} · {TIMINGS.find((item) => item[0] === row.cron)?.[1] || row.cron} · Next run: {row.next_run_at ? localTime(row.next_run_at) : "not scheduled"}{row.task ? ` · ${row.task}` : ""}</span><button className="danger" type="button" onClick={() => remove.run(() => api(`/staff/schedules/${row.id}`, { method: "DELETE" }), load)}>Delete</button></article>)}
    </div>
  );
}

function Widgets() {
  const { t } = useI18n();
  const [rows, setRows] = useState<{ id: string; public_key: string; agent_name: string; snippets?: { hosted: string; iframe: string; bubble: string }; identity_secret?: string }[]>([]);
  const [chosen, setChosen] = useState("");
  const [origins, setOrigins] = useState("");
  const agents = useEnabledAgents();
  const agent = chosen || (agents.find((item) => item.name === "website-assistant") || agents[0])?.name || "";
  const create = useSave();
  function load() { api<typeof rows>("/staff/widgets").then(setRows).catch(() => undefined); }
  useEffect(load, []);
  return (
    <div className="cards">
      <form className="card" onSubmit={(event) => { event.preventDefault(); create.run(() => api("/staff/widgets", { method: "POST", body: JSON.stringify({ agent_name: agent, allowed_origins: origins.split(",").map((item) => item.trim()).filter(Boolean) }) }), (created) => { setRows((current) => [created as (typeof rows)[number], ...current]); }); }}>
        <Field label="Agent" help="The enabled agent that answers in this widget.">
          <select value={agent} onChange={(event) => setChosen(event.target.value)} required>
            {agents.map((item) => <option key={item.name} value={item.name}>{item.title}</option>)}
          </select>
        </Field>
        <Field label="Allowed website(s)" help="Sites that may show the widget, comma-separated."><input placeholder="https://shop.example" value={origins} onChange={(event) => setOrigins(event.target.value)} /></Field>
        <button type="submit" disabled={create.saving || !agent}>{t("save")}</button>
        <SaveNote status={create.status} />
      </form>
      {rows.map((row) => (
        <article key={row.id} className="card">
          <strong>{row.public_key}</strong> · {row.agent_name}
          {row.identity_secret ? <p>Secret: {row.identity_secret}</p> : null}
          <RotateSecret id={row.id} onSaved={load} />
          <WidgetSettings row={row as WidgetRow} onSaved={load} />
        </article>
      ))}
    </div>
  );
}

function CopyBox({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div>
      <strong style={{ display: "block", marginBottom: 4 }}>{label}</strong>
      <pre style={{ fontFamily: "monospace", whiteSpace: "pre-wrap", overflowWrap: "anywhere", margin: "0 0 6px" }}>{value}</pre>
      <button type="button" onClick={() => { navigator.clipboard?.writeText(value).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); }).catch(() => undefined); }}>{copied ? "Copied" : "Copy"}</button>
    </div>
  );
}

function RotateSecret({ id, onSaved }: { id: string; onSaved: () => void }) {
  const { status, saving, run } = useSave();
  const [secret, setSecret] = useState("");
  return (
    <div style={{ margin: "10px 0" }}>
      <button type="button" disabled={saving} onClick={() => run(() => api<{ identity_secret: string }>(`/staff/widgets/${id}`, { method: "PATCH", body: JSON.stringify({ rotate_identity_secret: true }) }), (result) => { setSecret(result.identity_secret); onSaved(); })}>Rotate identity secret (for signed-in visitors)</button>
      <SaveNote status={status} />
      <small style={helpStyle}>Replaces the secret your site uses to sign in visitors.</small>
      {secret ? (
        <div style={{ marginTop: 8 }}>
          <CopyBox key={secret} label="New identity secret" value={secret} />
          <small style={helpStyle}>Shown once. Use it to sign visitor identities on your server.</small>
        </div>
      ) : null}
    </div>
  );
}

type WidgetRow = {
  id: string; public_key: string; greeting?: string; branding?: { logo?: string; position?: string; colors?: { primary?: string } };
  display_mode?: string; launcher_label?: string; teaser_text?: string; auto_open?: boolean; auto_open_delay?: number;
  customer_signin?: boolean; handoff_mode?: string; handoff_email?: string; snippets?: { hosted: string; iframe: string; bubble: string };
};

function WidgetSettings({ row, onSaved }: { row: WidgetRow; onSaved: () => void }) {
  const { t } = useI18n();
  const [f, setF] = useState({
    greeting: row.greeting || "", primary: row.branding?.colors?.primary || "#1f6b4a", logo: row.branding?.logo || "",
    position: row.branding?.position || "right", display_mode: row.display_mode || "bubble", launcher_label: row.launcher_label || "",
    teaser_text: row.teaser_text || "", auto_open: !!row.auto_open, auto_open_delay: row.auto_open_delay ?? 5,
    customer_signin: !!row.customer_signin, handoff_mode: row.handoff_mode || "team", handoff_email: row.handoff_email || "",
  });
  const { status, saving, run } = useSave();
  const set = (patch: Partial<typeof f>) => setF({ ...f, ...patch });
  const bubble = row.snippets?.bubble || "";
  const snippet = f.display_mode === "inline"
    ? `<div id="bot-chat"></div>\n${bubble.replace("<script ", '<script data-target="#bot-chat" ')}`
    : bubble;
  function save(event: React.FormEvent) {
    event.preventDefault();
    run(() => api(`/staff/widgets/${row.id}`, {
      method: "PATCH",
      body: JSON.stringify({
        greeting: f.greeting, display_mode: f.display_mode, launcher_label: f.launcher_label, teaser_text: f.teaser_text,
        auto_open: f.auto_open, auto_open_delay: Number(f.auto_open_delay) || 0, customer_signin: f.customer_signin,
        handoff_mode: f.handoff_mode, handoff_email: f.handoff_email,
        branding: { logo: f.logo, position: f.position, colors: { primary: f.primary } },
      }),
    }), onSaved);
  }
  return (
    <form className="cards" onSubmit={save}>
      <Field label="Greeting" help="First message visitors see."><input value={f.greeting} onChange={(e) => set({ greeting: e.target.value })} /></Field>
      <Field label="Primary color" help="Color of the launcher button."><input type="color" value={f.primary} onChange={(e) => set({ primary: e.target.value })} /></Field>
      <Field label="Logo URL" help="Web address of your logo image."><input value={f.logo} onChange={(e) => set({ logo: e.target.value })} /></Field>
      <Field label="Position" help="Side of the page where the widget sits."><select value={f.position} onChange={(e) => set({ position: e.target.value })}><option value="right">Right</option><option value="left">Left</option></select></Field>
      <Field label="Display mode" help="Floating bubble, side panel, or inside your page."><select value={f.display_mode} onChange={(e) => set({ display_mode: e.target.value })}><option value="bubble">Bubble</option><option value="panel">Panel</option><option value="inline">Inline</option></select></Field>
      <Field label="Launcher label" help="Optional text on the launcher button."><input maxLength={30} value={f.launcher_label} onChange={(e) => set({ launcher_label: e.target.value })} /></Field>
      <Field label="Teaser text" help="Short invitation shown next to the bubble."><input maxLength={120} value={f.teaser_text} onChange={(e) => set({ teaser_text: e.target.value })} /></Field>
      <Field label="Auto-open" help="Open the chat by itself once per visit."><input type="checkbox" style={checkStyle} checked={f.auto_open} onChange={(e) => set({ auto_open: e.target.checked })} /></Field>
      <Field label="Auto-open delay (s)" help="Seconds to wait before opening."><input type="number" min={0} max={600} value={f.auto_open_delay} onChange={(e) => set({ auto_open_delay: Number(e.target.value) })} /></Field>
      <Field label="Customer sign-in" help="Let visitors sign in as customers."><input type="checkbox" style={checkStyle} checked={f.customer_signin} onChange={(e) => set({ customer_signin: e.target.checked })} /></Field>
      <Field label="Handoff mode" help="What happens when a person is needed."><select value={f.handoff_mode} onChange={(e) => set({ handoff_mode: e.target.value })}><option value="team">Team</option><option value="notify">Notify</option></select></Field>
      <Field label="Handoff email" help="Address that receives handoff messages."><input type="email" value={f.handoff_email} onChange={(e) => set({ handoff_email: e.target.value })} /></Field>
      <div><button type="submit" disabled={saving}>{t("save")}</button><SaveNote status={status} /></div>
      {bubble ? <CopyBox label="Embed code" value={snippet} /> : null}
      {row.snippets?.hosted ? <CopyBox label="Hosted chat link" value={row.snippets.hosted} /> : null}
      {row.snippets?.iframe ? <CopyBox label="Iframe snippet" value={row.snippets.iframe} /> : null}
    </form>
  );
}

function Field({ label, help, children }: { label: string; help?: string; children: ReactNode }) {
  return (
    <label style={{ display: "block", marginBottom: 12 }}>
      <strong style={{ display: "block", marginBottom: 4 }}>{label}</strong>
      {children}
      {help ? <small style={{ display: "block", color: "#777", marginTop: 3 }}>{help}</small> : null}
    </label>
  );
}

function Settings() {
  const { t } = useI18n();
  const [form, setForm] = useState({ name: "", description: "", extra_instructions: "", website_url: "", timezone: "", business_hours: "{}", branding: "{}", custom_domains: "", embed_origins: "", embed_agent: "" });
  const [api_, setApi] = useState({ mode: "mock", base_url: "", token: "", token_set: false, kind: "bearer", param: "", guide: "", paths: "" });
  const [agentNames, setAgentNames] = useState<string[]>([]);
  const [secret, setSecret] = useState("");
  const [secretSet, setSecretSet] = useState(false);
  const [copied, setCopied] = useState(false);
  const [status, setStatus] = useState<{ kind: "idle" | "saving" | "saved" | "error"; text: string }>({ kind: "idle", text: "" });
  const savedTimer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(savedTimer.current), []);
  useEffect(() => {
    api<{ name: string; description: string; extra_instructions?: string; website_url?: string; timezone: string; business_hours: object; branding: object; custom_domains: string[]; embed_origins: string[]; embed_agent?: string; embed_secret_set?: boolean; company_api_mode?: string; company_api_base_url?: string; company_api_auth?: string; company_api_guide?: string; company_api_paths?: string[]; company_api_token_set?: boolean }>("/staff/settings").then((row) => {
      const auth = row.company_api_auth || "bearer";
      const cut = auth.indexOf(":");
      setSecretSet(!!row.embed_secret_set);
      setApi({ mode: row.company_api_mode || "mock", base_url: row.company_api_base_url || "", token: "", token_set: !!row.company_api_token_set, kind: cut > 0 ? auth.slice(0, cut) : auth, param: cut > 0 ? auth.slice(cut + 1) : "", guide: row.company_api_guide || "", paths: (row.company_api_paths || []).join("\n") });
      setForm({
        name: row.name,
        description: row.description,
        extra_instructions: row.extra_instructions || "",
        website_url: row.website_url || "",
        timezone: row.timezone,
        business_hours: JSON.stringify(row.business_hours || {}, null, 2),
        branding: JSON.stringify(row.branding || {}, null, 2),
        custom_domains: (row.custom_domains || []).join(", "),
        embed_origins: (row.embed_origins || []).join(", "),
        embed_agent: row.embed_agent || "",
      });
    }).catch(() => undefined);
    api<{ name: string; enabled: boolean }[]>("/staff/agents/admin").then((rows) => setAgentNames(rows.filter((item) => item.enabled).map((item) => item.name))).catch(() => undefined);
  }, []);

  function parseJson(text: string, label: string): object | null {
    try { return JSON.parse(text || "{}"); } catch { setStatus({ kind: "error", text: `Invalid JSON in ${label}` }); return null; }
  }

  function save() {
    const hours = parseJson(form.business_hours, "Business hours");
    if (hours === null) return;
    const brand = parseJson(form.branding, "Branding");
    if (brand === null) return;
    setStatus({ kind: "saving", text: "Saving…" });
    window.clearTimeout(savedTimer.current);
    api("/staff/settings", { method: "PUT", body: JSON.stringify({
      name: form.name,
      description: form.description,
      extra_instructions: form.extra_instructions,
      website_url: form.website_url,
      timezone: form.timezone,
      business_hours: hours,
      branding: brand,
      custom_domains: form.custom_domains.split(",").map((item) => item.trim()).filter(Boolean),
      embed_origins: form.embed_origins.split(",").map((item) => item.trim()).filter(Boolean),
      embed_agent: form.embed_agent,
      company_api_mode: api_.mode,
      company_api_base_url: api_.base_url,
      company_api_auth: api_.kind === "header" || api_.kind === "query" ? `${api_.kind}:${api_.param.trim()}` : api_.kind,
      company_api_guide: api_.guide,
      company_api_paths: api_.paths.split("\n").map((item) => item.trim()).filter(Boolean),
      ...(api_.token ? { company_api_token: api_.token } : {}),
    }) }).then(() => {
      setApi((current) => ({ ...current, token: "", token_set: current.token_set || !!current.token }));
      setStatus({ kind: "saved", text: "Saved" });
      savedTimer.current = window.setTimeout(() => setStatus({ kind: "idle", text: "" }), 3000);
    }).catch((reason: Error) => setStatus({ kind: "error", text: reason.message || "Could not save" }));
  }

  const section = { marginBottom: 28 } as const;
  return (
    <>
      <form className="cards" onSubmit={(event) => { event.preventDefault(); save(); }}
        onInvalid={(event) => {
          const field = event.target as HTMLInputElement;
          setStatus({ kind: "error", text: field.validationMessage || "Please check the highlighted field" });
        }}>
        <section style={section}>
          <h3>Company</h3>
          <Field label="Name"><input value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} /></Field>
          <Field label="Description" help="Used by the agents to introduce the company"><textarea rows={3} value={form.description} onChange={(event) => setForm({ ...form, description: event.target.value })} /></Field>
          <Field label={t("extraInstructions")} help={`${t("extraInstructionsHelp")} (${form.extra_instructions.length}/4000)`}><textarea rows={6} maxLength={4000} dir="auto" value={form.extra_instructions} onChange={(event) => setForm({ ...form, extra_instructions: event.target.value })} /></Field>
          <Field label="Website URL" help="Synced as the website data source"><input type="url" placeholder="https://www.example.com" value={form.website_url} onChange={(event) => setForm({ ...form, website_url: event.target.value })} /></Field>
          <Field label="Timezone" help="Used for reminders and times shown to agents"><input placeholder="Asia/Jerusalem" value={form.timezone} onChange={(event) => setForm({ ...form, timezone: event.target.value })} /></Field>
        </section>

        <section style={section}>
          <h3>Embedding in your app</h3>
          <Field label="Embed origins" help="Addresses of apps allowed to show the embedded chat, comma-separated, e.g. https://admin.example.com"><input placeholder="https://admin.example.com" value={form.embed_origins} onChange={(event) => setForm({ ...form, embed_origins: event.target.value })} /></Field>
          <Field label="Embedded chat agent" help="The only agent used in the embedded chat">
            <select value={form.embed_agent} onChange={(event) => setForm({ ...form, embed_agent: event.target.value })}>
              <option value="">First enabled agent</option>
              {agentNames.map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
          </Field>
          <p><strong>Embed secret: {secretSet || secret ? "set" : "not set"}</strong></p>
          <button type="button" onClick={() => api<{ embed_secret: string }>("/staff/settings/embed-secret", { method: "POST" }).then((result) => { setSecret(result.embed_secret); setSecretSet(true); setCopied(false); }).catch((reason: Error) => setStatus({ kind: "error", text: reason.message }))}>Rotate embed secret</button>
          <small style={{ display: "block", color: "#777", marginTop: 3 }}>Copy the new secret to your app's server. Rotating breaks the old one.</small>
          {secret ? (
            <div style={{ marginTop: 8 }}>
              <pre style={{ fontFamily: "monospace", background: "#f4f4f2", padding: 8, overflowX: "auto", margin: 0 }}>{secret}</pre>
              <button type="button" onClick={() => { navigator.clipboard?.writeText(secret).then(() => setCopied(true)).catch(() => undefined); }}>{copied ? "Copied" : "Copy"}</button>
              <small style={{ color: "#777", marginLeft: 8 }}>Shown once</small>
            </div>
          ) : null}
        </section>

        <section style={section}>
          <h3>Company API</h3>
          <Field label="Mode" help="mock = demo data, live = calls your system">
            <select value={api_.mode} onChange={(event) => setApi({ ...api_, mode: event.target.value })}>
              <option value="mock">mock</option>
              <option value="live">live</option>
            </select>
          </Field>
          <Field label="Base URL"><input type="url" placeholder="https://erp.example.com/api" value={api_.base_url} onChange={(event) => setApi({ ...api_, base_url: event.target.value })} /></Field>
          <Field label={`Token ${api_.token_set ? "(set)" : "(not set)"}`} help="Leave empty to keep the saved token"><input type="password" autoComplete="new-password" value={api_.token} onChange={(event) => setApi({ ...api_, token: event.target.value })} /></Field>
          <Field label="Auth style">
            <select value={api_.kind} onChange={(event) => setApi({ ...api_, kind: event.target.value })}>
              <option value="bearer">bearer</option>
              <option value="header">header:&lt;Name&gt;</option>
              <option value="query">query:&lt;param&gt;</option>
              <option value="basic">basic</option>
              <option value="none">none</option>
            </select>
          </Field>
          {api_.kind === "header" || api_.kind === "query" ? <Field label={api_.kind === "header" ? "Header name" : "Query parameter"}><input placeholder={api_.kind === "header" ? "X-Api-Key" : "api_key"} value={api_.param} onChange={(event) => setApi({ ...api_, param: event.target.value })} /></Field> : null}
          <Field label="API guide" help="Describe the endpoints in plain words; agents read this"><textarea rows={8} value={api_.guide} onChange={(event) => setApi({ ...api_, guide: event.target.value })} /></Field>
          <Field label="Allowed paths" help="Path prefixes the agents may call, one per line"><textarea rows={4} placeholder="/v2/stock" value={api_.paths} onChange={(event) => setApi({ ...api_, paths: event.target.value })} /></Field>
        </section>

        <details style={section}>
          <summary><strong>Advanced</strong></summary>
          <Field label="Business hours (JSON)"><textarea rows={4} value={form.business_hours} onChange={(event) => setForm({ ...form, business_hours: event.target.value })} /></Field>
          <Field label="Branding (JSON)"><textarea rows={4} value={form.branding} onChange={(event) => setForm({ ...form, branding: event.target.value })} /></Field>
          <Field label="Custom domains" help="Comma-separated, e.g. ai.example.com"><input placeholder="ai.example.com" value={form.custom_domains} onChange={(event) => setForm({ ...form, custom_domains: event.target.value })} /></Field>
        </details>

        <button type="submit" disabled={status.kind === "saving"}>{status.kind === "saving" ? "Saving…" : "Save"}</button>
        {status.kind === "saved" ? <span role="status" style={{ color: "#1a7f37", marginLeft: 10 }}>{status.text}</span> : null}
        {status.kind === "error" ? <span role="alert" style={{ color: "#c62828", marginLeft: 10 }}>{status.text}</span> : null}
      </form>
      <EmbedDocs />
    </>
  );
}

const EMBED_SCRIPT = `<script src="${window.location.origin}/admin-embed.js" data-token-url="/api/assistant-token" async></script>`;
const EMBED_NODE = `const crypto = require("crypto");
const b64 = (buf) => Buffer.from(buf).toString("base64url");
app.get("/api/assistant-token", (req, res) => {
  const body = b64(JSON.stringify({
    company_id: "YOUR_COMPANY_ID",
    email: req.user.email,
    exp: Math.floor(Date.now() / 1000) + 600,
  }));
  const sig = b64(crypto.createHmac("sha256", process.env.EMBED_SECRET).update(body).digest());
  res.json({ token: body + "." + sig });
});`;
const EMBED_PYTHON = `import base64, hashlib, hmac, json, os, time

def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

@app.get("/api/assistant-token")
def assistant_token(user=Depends(current_user)):
    body = b64(json.dumps({
        "company_id": "YOUR_COMPANY_ID",
        "email": user.email,
        "exp": int(time.time()) + 600,
    }).encode())
    sig = b64(hmac.new(os.environ["EMBED_SECRET"].encode(), body.encode(), hashlib.sha256).digest())
    return {"token": body + "." + sig}`;
const EMBED_PHP = `<?php
function b64($raw) { return rtrim(strtr(base64_encode($raw), '+/', '-_'), '='); }
$body = b64(json_encode([
    'company_id' => 'YOUR_COMPANY_ID',
    'email' => $currentUser->email,
    'exp' => time() + 600,
]));
$sig = b64(hash_hmac('sha256', $body, getenv('EMBED_SECRET'), true));
header('Content-Type: application/json');
echo json_encode(['token' => $body . '.' . $sig]);`;

function EmbedDocs() {
  return (
    <section>
      <h3>Embed in your app</h3>
      <p>Add this tag to your app's pages. It shows an "AI assistant" button (add data-position="left" for the left side).</p>
      <textarea rows={2} readOnly aria-label="Embed script" value={EMBED_SCRIPT} />
      <p>Your server must answer the token URL for the signed-in user with JSON {"{ \"token\": \"...\" }"}. The token is base64url(JSON with company_id, email and exp, at most 15 minutes ahead), a dot, then base64url(HMAC-SHA256 of that body using your embed secret). Keep the secret on your server. Add your app's address to the embed origins above.</p>
      <h4>Node</h4>
      <textarea rows={12} readOnly aria-label="Node example" value={EMBED_NODE} />
      <h4>Python</h4>
      <textarea rows={14} readOnly aria-label="Python example" value={EMBED_PYTHON} />
      <h4>PHP</h4>
      <textarea rows={11} readOnly aria-label="PHP example" value={EMBED_PHP} />
    </section>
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
