import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { localTime, RemoveUser } from "./Admin";
import { ActionButton, Button } from "../ui";
import { ApiCatalogs, Catalog } from "./ApiCatalogs";
import { ImportApi, ImportedSettings, Step } from "./ImportApi";
import { Advanced, Group } from "./sectionLayout";
import { block, Company, muted, Problem, SaveRow, send, useAction, WebsitePages } from "./setupShared";

interface Props { id: string; check: () => Promise<void>; saved: () => void }
interface Source { source: string; status: string; items: number; processed: number; failed: number; error: string; finished_at: string; enabled: boolean; sitemap_pages?: number; page_limit?: number }
interface Sources { sources: Source[]; connections: { platform: string; connected: boolean; account_email: string | null }[] }
interface WidgetRow { id: string; agent_name: string; display_mode: string; handoff_mode: string; handoff_email: string; allowed_origins: string[]; language: string }

const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const SYNC = { pending: "suPending", running: "suRunning", ready: "suDone", partial: "suPartial", failed: "suFailed", idle: "suIdle" } as const;
const list = (text: string, by: string) => text.split(by).map((item) => item.trim()).filter(Boolean);

export function WebsiteSection({ id, check, saved, websiteUrl }: Props & { websiteUrl: string }) {
  const { t } = useI18n();
  const [url, setUrl] = useState(websiteUrl);
  const [stored, setStored] = useState(websiteUrl);
  const [row, setRow] = useState<WidgetRow | null>(null);
  const [form, setForm] = useState({ display_mode: "bubble", handoff_mode: "team", handoff_email: "", origins: "", language: "en" });
  const [source, setSource] = useState<Source | null>(null);
  const [loaded, setLoaded] = useState(false);
  const action = useAction();

  useEffect(() => {
    action.run(async () => {
      await check();
      const found = (await api<WidgetRow[]>("/staff/widgets")).find((item) => item.agent_name === "website-assistant");
      if (found) {
        setRow(found);
        setForm({ display_mode: found.display_mode, handoff_mode: found.handoff_mode, handoff_email: found.handoff_email, origins: found.allowed_origins.join(", "), language: found.language });
      }
      setLoaded(true);
    });
    const load = () => api<Sources>("/staff/sources").then((data) => setSource(data.sources.find((item) => item.source === "website") || null)).catch(() => undefined);
    load();
    const timer = window.setInterval(load, 3000);
    return () => window.clearInterval(timer);
  }, []);

  async function startSync() {
    const done = await send<{ website_url: string }>(`/staff/onboarding/${id}/website`, "POST", { url });
    setStored(done.website_url);
    setUrl(done.website_url);
    return done.website_url;
  }

  function save(event: FormEvent) {
    event.preventDefault();
    const email = form.handoff_email.trim();
    if (form.handoff_mode === "notify" && !EMAIL.test(email)) return action.fail(t("suNeedEmail"));
    action.submit(async () => {
      await check();
      const site = url !== stored || !source || source.status === "idle" ? await startSync() : stored;
      const origins = list(form.origins, ",").map((item) => item.replace(/\/+$/, ""));
      if (!origins.length) origins.push(new URL(site).origin);
      const body = { display_mode: form.display_mode, handoff_mode: form.handoff_mode, handoff_email: email, allowed_origins: origins, language: form.language };
      const widget = row
        ? await send<WidgetRow>(`/staff/widgets/${row.id}`, "PATCH", body)
        : await send<WidgetRow>("/staff/widgets", "POST", { ...body, agent_name: "website-assistant" });
      setRow(widget);
      setForm((old) => ({ ...old, origins: widget.allowed_origins.join(", ") }));
      saved();
    });
  }

  const status = source && source.status in SYNC ? (source.status as keyof typeof SYNC) : "idle";
  return (
    <form className="cards" onSubmit={save} noValidate>
      <Group title={t("secSite")}>
        <label style={block}>{t("suUrl")}<input dir="ltr" placeholder="https://www.example.com" value={url} onChange={(event) => setUrl(event.target.value)} /></label>
        <p role="status">{t("suStatus")}: {t(SYNC[status])} · {t("suFailed")}: {source?.failed || 0} · {t("suLastSync")}: {source?.finished_at ? localTime(source.finished_at) : "—"}</p>
        {source ? <WebsitePages source={source} /> : null}
        <Problem text={source?.error || ""} />
        {stored ? <ActionButton className="ghost" success={t("syncQueued")} action={async () => { await check(); await startSync(); }}>{t("suSyncAgain")}</ActionButton> : null}
      </Group>
      <Group title={t("secWidget")}>
        <label style={block}>{t("suDisplay")}
          <select value={form.display_mode} onChange={(event) => setForm({ ...form, display_mode: event.target.value })}>
            <option value="bubble">{t("suBubble")}</option><option value="panel">{t("suPanel")}</option><option value="inline">{t("suInline")}</option>
          </select>
        </label>
        <label style={block}>{t("suLanguage")}
          <select value={form.language} onChange={(event) => setForm({ ...form, language: event.target.value })}><option value="en">English</option><option value="he">עברית</option></select>
        </label>
        <label style={block}>{t("suOrigins")}<input dir="ltr" placeholder="https://www.example.com" value={form.origins} onChange={(event) => setForm({ ...form, origins: event.target.value })} /></label>
      </Group>
      <Group title={t("suHandoff")}>
        <label style={block}>{t("suHandoff")}
          <select value={form.handoff_mode} onChange={(event) => setForm({ ...form, handoff_mode: event.target.value })}><option value="team">{t("suTeam")}</option><option value="notify">{t("suNotify")}</option></select>
        </label>
        <label style={block}>{t("suEmail")}<input type="email" dir="ltr" value={form.handoff_email} onChange={(event) => setForm({ ...form, handoff_email: event.target.value })} /></label>
      </Group>
      {loaded ? <SaveRow action={action} /> : <Problem text={action.error} />}
    </form>
  );
}

interface ApiSettings {
  company_api_base_url: string; company_api_auth: string; company_api_token_set: boolean; company_api_guide: string;
  company_api_paths: string[]; company_api_write_paths: object[]; write_policy: Policy; embed_origins: string[];
  company_api_catalogs: Catalog[];
}
interface Policy { default: string; rules: object[] }
interface Template { key: string; name: string; base_url: string; auth: string; guide: string; allowed_paths: string[]; write_paths: object[]; write_policy: Policy }

const pretty = (value: object) => JSON.stringify(value, null, 2);

export function AdminSection({ check, saved }: Props) {
  const { t } = useI18n();
  const [form, setForm] = useState({ base: "", kind: "bearer", param: "", secret: "", guide: "", paths: "", writes: "approve", origins: "", mappings: "[]", rules: "[]" });
  const [templates, setTemplates] = useState<Template[]>([]);
  const [picked, setPicked] = useState<Template | null>(null);
  const [stored, setStored] = useState<ApiSettings | null>(null);
  const [path, setPath] = useState("");
  const [catalogs, setCatalogs] = useState<Catalog[]>([]);
  const [result, setResult] = useState("");
  const action = useAction();
  const test = useAction();

  function split(auth: string) {
    const cut = auth.indexOf(":");
    return { kind: cut > 0 ? auth.slice(0, cut) : auth, param: cut > 0 ? auth.slice(cut + 1) : "" };
  }

  function show(row: ApiSettings) {
    setPicked(null);
    setStored(row);
    setPath(row.company_api_paths[0] || "");
    setCatalogs(row.company_api_catalogs || []);
    setForm({ base: row.company_api_base_url, ...split(row.company_api_auth || "bearer"), secret: "", guide: row.company_api_guide, paths: row.company_api_paths.join("\n"), writes: row.write_policy.default, origins: row.embed_origins.join(", "), mappings: pretty(row.company_api_write_paths), rules: pretty(row.write_policy.rules) });
  }

  useEffect(() => {
    action.run(async () => {
      await check();
      show(await api<ApiSettings>("/staff/settings"));
      setTemplates(await api<Template[]>("/staff/company-api/templates"));
    });
  }, []);

  /** Fill the section from a template. Nothing is stored until Save. */
  function pick(key: string) {
    const found = templates.find((item) => item.key === key);
    if (!found || (form.base && !window.confirm(t("suReplaceApi")))) return false;
    setPicked(found);
    setResult("");
    setForm({ ...form, ...split(found.auth), base: found.base_url, guide: found.guide, paths: found.allowed_paths.join("\n"), writes: found.write_policy.default, mappings: pretty(found.write_paths), rules: pretty(found.write_policy.rules) });
    return true;
  }

  function save(event: FormEvent) {
    event.preventDefault();
    if (!stored) return;
    setResult("");
    action.submit(async () => {
      const [mappings, rules] = [form.mappings, form.rules].map((text) => {
        try {
          const value = JSON.parse(text.trim() || "[]");
          if (Array.isArray(value)) return value as object[];
        } catch (reason) {
          throw new Error(`${t("wpBadJson")}: ${(reason as Error).message}`);
        }
        throw new Error(t("wpNotList"));
      });
      await check();
      show(await send<ApiSettings>("/staff/settings", "PUT", {
        company_api_mode: form.base.trim() ? "live" : "mock",
        company_api_base_url: form.base,
        company_api_auth: form.kind === "header" || form.kind === "query" ? `${form.kind}:${form.param.trim()}` : form.kind,
        ...(form.secret ? { company_api_token: form.secret } : {}),
        company_api_guide: form.guide,
        company_api_paths: list(form.paths, "\n"),
        company_api_write_paths: mappings,
        company_api_catalogs: catalogs.filter((item) => item.path.trim()),
        write_policy: { ...(picked?.write_policy || stored.write_policy), default: form.writes, rules },
        embed_origins: list(form.origins, ","),
      }));
      saved();
    });
  }

  /** Save an imported proposal. The secret and the write policy are left as they are. */
  async function applyImport(values: ImportedSettings) {
    await check();
    show(await send<ApiSettings>("/staff/settings", "PUT", { ...values, ...(values.company_api_base_url ? { company_api_mode: "live" } : {}) }));
    saved();
  }

  function tryPath() {
    setResult("");
    test.submit(async () => {
      await check();
      const done = await send<{ ok: boolean; mode: string; detail: string }>("/staff/company-api/test", "POST", { path });
      if (!done.ok) throw new Error(done.detail);
      setResult(t(done.mode === "live" ? "suTestOk" : "suTestMock"));
    }, t("done"));
  }

  const mono = { fontFamily: "monospace" } as const;
  const current = stored || { company_api_base_url: "", company_api_auth: "", company_api_guide: "", company_api_paths: [], company_api_write_paths: [] };

  return (
    <div className="cards">
      <ImportApi
        current={current}
        ready={Boolean(stored)}
        check={check}
        apply={applyImport}
        picker={(discard) => (
          <label style={block}>{t("suTemplate")}
            <select value={picked?.key || ""} disabled={!stored} onChange={(event) => { if (pick(event.target.value)) discard(); }}>
              <option value="">{t("suPickTemplate")}</option>
              {templates.map((item) => <option key={item.key} value={item.key}>{item.name}</option>)}
            </select>
          </label>
        )}
        shown={{ paths: list(form.paths, "\n"), mappings: form.mappings }}
        template={picked ? (
          <div style={block}>
            <small style={muted}>{t("suTemplateHelp")}</small>
            <Button type="submit" form="admin-api" busy={action.busy}>{t("imApply")}</Button>
          </div>
        ) : null}
      />
      <form id="admin-api" className="cards" onSubmit={save}>
        <Step number={3} title={t("stConnect")} help={t("stConnectHelp")}>
          <label style={block}>{t("suBaseUrl")}<input type="url" dir="ltr" value={form.base} onChange={(event) => setForm({ ...form, base: event.target.value })} /></label>
          <label style={block}>{t("suAuth")}
            <select value={form.kind} onChange={(event) => setForm({ ...form, kind: event.target.value })}>
              {["bearer", "header", "query", "basic", "none"].map((kind) => <option key={kind}>{kind}</option>)}
            </select>
          </label>
          {form.kind === "header" || form.kind === "query" ? <label style={block}>{t("suAuthName")}<input dir="ltr" required value={form.param} onChange={(event) => setForm({ ...form, param: event.target.value })} /></label> : null}
          <label style={block}>{t("suSecret")}<input type="password" autoComplete="new-password" dir="ltr" placeholder={t(stored?.company_api_token_set ? "suSecretSet" : "suSecretNone")} value={form.secret} onChange={(event) => setForm({ ...form, secret: event.target.value })} /></label>
        </Step>
        <Step number={4} title={t("stTest")} help={t("suTestHelp")}>
          <div className="row">
            <input dir="ltr" list="allowed-paths" aria-label={t("suPaths")} value={path} onChange={(event) => setPath(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); if (path && !test.busy) tryPath(); } }} />
            <datalist id="allowed-paths">{stored?.company_api_paths.map((item) => <option key={item} value={item} />)}</datalist>
            <Button busy={test.busy} busyText={t("inProgress")} disabled={!path} onClick={tryPath}>{t("suTest")}</Button>
          </div>
          {result ? <p role="status" style={{ color: "#1a7f37" }}>{result}</p> : null}
          <Problem text={test.error} />
        </Step>
        <Step number={5} title={t("stSafety")} help={t("stSafetyHelp")}>
          <label style={block}>{t("suWrites")}
            <select value={form.writes} onChange={(event) => setForm({ ...form, writes: event.target.value })}><option value="approve">{t("suApprove")}</option><option value="auto">{t("suAuto")}</option></select>
            <small style={muted}>{t("helpPolicy")}</small>
          </label>
        </Step>
        <Advanced>
          <label style={block}>{t("suGuide")}<textarea dir="auto" rows={6} value={form.guide} onChange={(event) => setForm({ ...form, guide: event.target.value })} /></label>
          <label style={block}>{t("suPaths")}<textarea dir="ltr" rows={3} value={form.paths} onChange={(event) => setForm({ ...form, paths: event.target.value })} /><small style={muted}>{t("helpPaths")}</small></label>
          <ApiCatalogs rows={catalogs} change={setCatalogs} />
          <label style={block}>{t("wpPaths")}<textarea dir="ltr" rows={6} spellCheck={false} style={mono} value={form.mappings} onChange={(event) => setForm({ ...form, mappings: event.target.value })} /><small style={muted}>{t("wpPathsHelp")}</small></label>
          <label style={block}>{t("suRules")}<textarea dir="ltr" rows={3} spellCheck={false} style={mono} value={form.rules} onChange={(event) => setForm({ ...form, rules: event.target.value })} /><small style={muted}>{t("helpRules")}</small></label>
          <label style={block}>{t("suEmbedOrigins")}<input dir="ltr" placeholder="https://admin.example.com" value={form.origins} onChange={(event) => setForm({ ...form, origins: event.target.value })} /><small style={muted}>{t("helpOrigins")}</small></label>
        </Advanced>
        {stored ? <SaveRow action={action} /> : <Problem text={action.error} />}
      </form>
    </div>
  );
}

export function InternalSection({ id, check, saved }: Props) {
  const { t } = useI18n();
  const [google, setGoogle] = useState<Company | null>(null);
  const [link, setLink] = useState({ url: "", expires_at: "" });
  const [copied, setCopied] = useState(false);
  const [msLink, setMsLink] = useState({ url: "", expires_at: "" });
  const [msCopied, setMsCopied] = useState(false);
  const [direct, setDirect] = useState(false);
  const [files, setFiles] = useState<{ id: string; name: string }[]>([]);
  const action = useAction();

  async function load() {
    await check();
    setGoogle(await api<Company>(`/staff/onboarding/${id}`));
    setLink(await api<typeof link>(`/staff/onboarding/${id}/google-link`));
    setMsLink(await api<typeof link>(`/staff/onboarding/${id}/microsoft-link`));
    setDirect((await api<{ google_direct: boolean }>("/staff/sources")).google_direct);
    setFiles(await api<{ id: string; name: string }[]>(`/staff/onboarding/${id}/uploads`));
  }
  useEffect(() => { action.run(load); }, []);

  /** Only for a company the signed-in admin is a member of: their own Google account is the right one. */
  async function connectMine() {
    await check();
    window.location.assign((await send<{ url: string }>("/staff/sources/google/connect", "POST", { return_to: "setup" })).url);
  }

  async function copyLink() {
    setCopied(false);
    const made = await send<typeof link>(`/staff/onboarding/${id}/google-link`, "POST", {});
    setLink(made);
    await navigator.clipboard?.writeText(made.url).then(() => setCopied(true)).catch(() => undefined);
  }

  async function revoke() {
    setCopied(false);
    setLink(await api<typeof link>(`/staff/onboarding/${id}/google-link`, { method: "DELETE" }));
  }

  async function copyMsLink() {
    setMsCopied(false);
    const made = await send<typeof link>(`/staff/onboarding/${id}/microsoft-link`, "POST", {});
    setMsLink(made);
    await navigator.clipboard?.writeText(made.url).then(() => setMsCopied(true)).catch(() => undefined);
  }

  async function revokeMs() {
    setMsCopied(false);
    setMsLink(await api<typeof link>(`/staff/onboarding/${id}/microsoft-link`, { method: "DELETE" }));
  }

  function upload(chosen: File[]) {
    action.submit(async () => {
      await check();
      try {
        for (const file of chosen) {
          if (file.size > 20 * 1024 * 1024) throw new Error(`${file.name}: > 20 MB`);
          const body = new FormData();
          body.append("file", file);
          await api("/uploads", { method: "POST", body });
        }
      } finally {
        await load();
        saved();
      }
    });
  }

  return (
    <div className="cards">
      <Group title="Google">
      <p>{google?.google ? <>{t("suConnected")}: <bdi>{google.google_email}</bdi> · {new Date(google.google_connected_at).toLocaleString()}</> : t("suNotConnected")}</p>
      {direct ? <ActionButton action={connectMine} success="">{t("suConnectMine")}</ActionButton> : null}
      <small style={muted}>{t("suLinkHelp")}</small>
      <div className="row">
        <ActionButton action={copyLink} success={t("created")}>{t("suCopyLink")}</ActionButton>
        {link.url ? <ActionButton className="ghost" action={revoke} success={t("revoked")}>{t("suRevoke")}</ActionButton> : null}
        <ActionButton className="ghost" action={load} success={t("done")}>{t("suRefresh")}</ActionButton>
        {copied ? <span role="status">{t("suCopied")}</span> : null}
      </div>
      {link.url ? <><pre dir="ltr" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{link.url}</pre><small style={muted}>{t("suExpires")}: {new Date(link.expires_at).toLocaleString()}</small></> : null}
      </Group>
      <Group title="Microsoft 365">
      <p>{google?.microsoft ? <>{t("suConnected")}: <bdi>{google.microsoft_email}</bdi> · {new Date(google.microsoft_connected_at).toLocaleString()}</> : t("suNotConnected")}</p>
      {google ? <p>{t("source_onedrive")}: {t(`status_${google.onedrive.status}` as never) || google.onedrive.status}{google.onedrive.status === "not_set_up" ? "" : ` · ${t("srcFiles").replace("{done}", String(google.onedrive.processed)).replace("{total}", String(google.onedrive.items))}, ${t("srcFailed").replace("{count}", String(google.onedrive.failed))}`}{google.onedrive.error ? <> · <span style={{ color: "#c62828" }}>{google.onedrive.error}</span></> : null}</p> : null}
      <small style={muted}>{t("suMsLinkHelp")}</small>
      <div className="row">
        <ActionButton action={copyMsLink} success={t("created")}>{t("suCopyLink")}</ActionButton>
        {msLink.url ? <ActionButton className="ghost" action={revokeMs} success={t("revoked")}>{t("suRevoke")}</ActionButton> : null}
        {msCopied ? <span role="status">{t("suCopied")}</span> : null}
      </div>
      {msLink.url ? <><pre dir="ltr" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{msLink.url}</pre><small style={muted}>{t("suExpires")}: {new Date(msLink.expires_at).toLocaleString()}</small></> : null}
      </Group>
      <Group title={t("source_uploads")}>
      <label style={block}>{t("suUpload")}<input type="file" multiple disabled={action.busy} onChange={(event) => { const chosen = Array.from(event.target.files || []); event.target.value = ""; if (chosen.length) upload(chosen); }} /></label>
      {action.busy ? <p role="status">{t("suUploading")}</p> : null}
      {files.length ? <><p>{t("suUploaded")}</p><ul>{files.map((item) => <li key={item.id} dir="auto">{item.name}</li>)}</ul></> : null}
      </Group>
      <Problem text={action.error} />
    </div>
  );
}

interface Person { id: string; name: string; email: string; role: string; active: boolean; last_admin: boolean }

export function People({ check, saved, version }: { check: () => Promise<void>; saved: () => void; version: number }) {
  const { t } = useI18n();
  const [people, setPeople] = useState<Person[]>([]);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("staff");
  const action = useAction();

  async function load() {
    await check();
    setPeople((await api<{ users: Person[] }>("/staff/users")).users);
  }
  useEffect(() => { action.run(load); }, [version]);

  function invite(event: FormEvent) {
    event.preventDefault();
    const address = email.trim();
    if (!EMAIL.test(address)) return action.setError(`${t("email")}?`);
    action.submit(async () => {
      await check();
      await send("/staff/users/invite", "POST", { email: address, role });
      setEmail("");
      saved();
    }, t("invited"));
  }

  return (
    <form className="card" onSubmit={invite} noValidate>
      <h4>{t("suPeople")}</h4>
      <div className="row">
        <input type="email" dir="ltr" aria-label={t("email")} placeholder={t("email")} value={email} onChange={(event) => setEmail(event.target.value)} />
        <select style={{ width: "auto" }} aria-label={t("role")} value={role} onChange={(event) => setRole(event.target.value)}>{["staff", "support", "manager", "admin"].map((item) => <option key={item}>{item}</option>)}</select>
        <Button type="submit" busy={action.busy} busyText={t("inProgress")}>{t("suInvite")}</Button>
      </div>
      <ul>{people.map((person) => <li key={person.id}><bdi>{person.email || person.name}</bdi> · {person.role} · {t(person.active ? "suActive" : "suInvited")} <RemoveUser id={person.id} who={person.email || person.name} lastAdmin={person.last_admin} done={async () => { await load(); saved(); }} /></li>)}</ul>
      <Problem text={action.error} />
    </form>
  );
}
