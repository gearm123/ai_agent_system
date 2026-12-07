import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { ActionButton, Button } from "../ui";
import { block, muted, Problem, send, useAction } from "./setupShared";

interface Tool { name: string; description: string; read_only: boolean; enabled: boolean; annotations: { destructiveHint?: boolean } }
interface Server {
  id: string; name: string; url: string; auth_type: string; last_error: string; tools: Tool[];
  status?: "" | "connected" | "expired" | "error"; redirect_uri?: string; link?: { url: string; expires_at: string };
}

const box = { width: "auto", marginInlineEnd: 6 };
const EMPTY = { name: "", url: "", auth_type: "none", header_name: "", secret: "", client_id: "", client_secret: "" };
const PRESETS = [["Notion", "https://mcp.notion.com/mcp"], ["Asana", "https://mcp.asana.com/v2/mcp"], ["Monday", "https://mcp.monday.com/mcp"]];
const STATUS = { "": "suNotConnected", connected: "suConnected", expired: "mcpExpired", error: "mcpFailed" } as const;

/** The company's remote MCP servers. A secret is sent once and never comes back. */
export function McpSection({ id, check, saved }: { id: string; check: () => Promise<void>; saved: () => void }) {
  const { t } = useI18n();
  const [servers, setServers] = useState<Server[]>([]);
  const [form, setForm] = useState(EMPTY);
  const [copied, setCopied] = useState("");
  const action = useAction();
  const base = `/mcp-servers/${id}`;
  const put = (row: Server) => setServers((rows) => [...rows.filter((item) => item.id !== row.id), row].sort((a, b) => a.name.localeCompare(b.name)));

  useEffect(() => {
    action.run(async () => {
      await check();
      setServers(await api<Server[]>(base));
    });
  }, [id]);

  function add(event: FormEvent) {
    event.preventDefault();
    action.submit(async () => {
      await check();
      put(await send<Server>(base, "POST", form));
      setForm(EMPTY);
      saved();
    });
  }

  async function test(server: Server) {
    await check();
    const row = await send<Server>(`${base}/${server.id}/refresh`, "POST", {});
    put(row);
    if (row.last_error) throw new Error(row.last_error);
  }

  async function remove(server: Server) {
    if (!window.confirm(t("mcpConfirm"))) return false;
    await check();
    await api(`${base}/${server.id}`, { method: "DELETE" });
    setServers((rows) => rows.filter((item) => item.id !== server.id));
    saved();
  }

  async function copyLink(server: Server) {
    setCopied("");
    await check();
    const row = await send<Server>(`${base}/${server.id}/link`, "POST", {});
    put(row);
    await navigator.clipboard?.writeText(row.link!.url).then(() => setCopied(server.id)).catch(() => undefined);
  }

  async function revoke(server: Server) {
    setCopied("");
    await check();
    put(await api<Server>(`${base}/${server.id}/link`, { method: "DELETE" }));
  }

  async function disconnect(server: Server) {
    await check();
    put(await send<Server>(`${base}/${server.id}/disconnect`, "POST", {}));
    saved();
  }

  async function reload() {
    await check();
    setServers(await api<Server[]>(base));
  }

  function toggle(server: Server, name: string, change: { enabled?: boolean; read_only?: boolean }) {
    action.submit(async () => {
      await check();
      put(await send<Server>(`${base}/${server.id}/tools`, "PATCH", { name, ...change }));
    });
  }

  const field = (key: keyof typeof EMPTY) => ({ value: form[key], onChange: (event: { target: { value: string } }) => setForm({ ...form, [key]: event.target.value }) });

  return (
    <section className="card">
      <h4>{t("mcpTitle")}</h4>
      <small style={muted}>{t("mcpHelp")}</small>
      {servers.map((server) => (
        <div key={server.id} style={block}>
          <p><strong><bdi dir="ltr">{server.name}</bdi></strong> · <bdi dir="ltr">{server.url}</bdi></p>
          {server.auth_type === "oauth" ? <p>{t(STATUS[server.status ?? ""])}</p> : null}
          <Problem text={server.last_error} />
          {server.auth_type === "oauth" ? (
            <>
              <small style={muted}>{t("mcpLinkHelp")}</small>
              <small style={muted}>{t("mcpRedirect")}: <bdi dir="ltr">{server.redirect_uri}</bdi></small>
              <div className="row">
                <ActionButton action={() => copyLink(server)} success={t("created")}>{t("suCopyLink")}</ActionButton>
                {server.link?.url ? <ActionButton className="ghost" action={() => revoke(server)} success={t("revoked")}>{t("suRevoke")}</ActionButton> : null}
                <ActionButton className="ghost" action={reload} success={t("done")}>{t("suRefresh")}</ActionButton>
                {server.status ? <ActionButton className="ghost" success={t("tgDisconnected")} action={() => disconnect(server)}>{t("tgDisconnect")}</ActionButton> : null}
                {copied === server.id ? <span role="status">{t("suCopied")}</span> : null}
              </div>
              {server.link?.url ? <><pre dir="ltr" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{server.link.url}</pre><small style={muted}>{t("suExpires")}: {new Date(server.link.expires_at).toLocaleString()}</small></> : null}
            </>
          ) : null}
          {server.tools.length ? null : <small style={muted}>{t("mcpNoTools")}</small>}
          {server.tools.length ? <details className="advanced"><summary>{t("secTools")} ({server.tools.filter((tool) => tool.enabled).length}/{server.tools.length})</summary>
          {server.tools.map((tool) => (
            <div key={tool.name}>
              <label style={{ display: "inline-block", marginInlineEnd: 12 }}>
                <input type="checkbox" style={box} disabled={action.busy} checked={tool.enabled} onChange={(event) => toggle(server, tool.name, { enabled: event.target.checked })} />
                <bdi dir="ltr">{tool.name}</bdi>
              </label>
              <label style={{ display: "inline-block" }}>
                <input type="checkbox" style={box} disabled={action.busy} checked={tool.read_only} onChange={(event) => toggle(server, tool.name, { read_only: event.target.checked })} />
                <small>{t("mcpReadOnly")}</small>
              </label>
              {tool.read_only && tool.annotations.destructiveHint ? <small role="alert" style={{ display: "block" }}>⚠️ {t("mcpDestructive")}</small> : null}
              {tool.description ? <small style={muted} dir="auto">{tool.description}</small> : null}
            </div>
          ))}
          </details> : null}
          <div className="row">
            {server.auth_type === "oauth" && !server.status ? null : <ActionButton className="ghost" success={t("mcpTested")} action={() => test(server)}>{t("mcpTest")}</ActionButton>}
            <ActionButton className="ghost" success={t("mcpRemoved")} action={() => remove(server)}>{t("mcpRemove")}</ActionButton>
          </div>
        </div>
      ))}
      {servers.length ? <small style={muted}>{t("mcpNewOff")}</small> : null}
      <form onSubmit={add}>
        <div className="row">
          {PRESETS.map(([label, url]) => <Button key={label} type="button" className="ghost" onClick={() => setForm({ ...form, url, auth_type: "oauth" })}>{label}</Button>)}
        </div>
        <label style={block}>{t("mcpName")}<input dir="ltr" required maxLength={24} {...field("name")} /><small style={muted}>{t("mcpNameHelp")}</small></label>
        <label style={block}>{t("mcpUrl")}<input dir="ltr" type="url" required maxLength={2000} placeholder="https://example.com/mcp" {...field("url")} /></label>
        <label style={block}>{t("mcpAuth")}
          <select {...field("auth_type")}>
            <option value="none">{t("mcpNone")}</option>
            <option value="bearer">{t("mcpBearer")}</option>
            <option value="header">{t("mcpHeader")}</option>
            <option value="oauth">{t("mcpOauth")}</option>
          </select>
        </label>
        {form.auth_type === "header" ? <label style={block}>{t("mcpHeaderName")}<input dir="ltr" required maxLength={100} placeholder="X-API-Key" {...field("header_name")} /></label> : null}
        {form.auth_type === "oauth" ? (
          <>
            <label style={block}>{t("mcpClientId")}<input dir="ltr" maxLength={500} autoComplete="off" {...field("client_id")} /><small style={muted}>{t("mcpClientHelp")}</small></label>
            <label style={block}>{t("mcpClientSecret")}<input type="password" dir="ltr" maxLength={2000} autoComplete="new-password" {...field("client_secret")} /></label>
          </>
        ) : null}
        {form.auth_type === "none" || form.auth_type === "oauth" ? null : <label style={block}>{t("mcpSecret")}<input type="password" dir="ltr" autoComplete="new-password" required {...field("secret")} /><small style={muted}>{t("mcpSecretHelp")}</small></label>}
        <div className="row"><Button type="submit" busy={action.busy}>{t("mcpAdd")}</Button></div>
      </form>
      <Problem text={action.error} />
    </section>
  );
}
