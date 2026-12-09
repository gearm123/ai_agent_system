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
  company_api_catalogs: Catalog[]; company_api_name: string; company_api_template: string; company_api_present: boolean;
  company_api_connections: Connection[];
}
interface Connection { id: string; name: string; base_url: string; auth: string; token_set: boolean; guide: string; paths: string[]; write_paths: object[]; catalogs: Catalog[]; template: string; kind?: string; query_fields?: string[]; mutation_fields?: string[]; row_limit?: number }
interface Policy { default: string; rules: object[] }
interface Template { key: string; name: string; base_url: string; auth: string; guide: string; allowed_paths: string[]; write_paths: object[]; write_policy: Policy }

const pretty = (value: object) => JSON.stringify(value, null, 2);

/** The connection being edited: "primary" is the first one, "new" is one not saved yet, otherwise an id. */
function chosen(row: ApiSettings, id: string): Connection {
  const blank = { id, name: "", base_url: "", auth: "bearer", token_set: false, guide: "", paths: [], write_paths: [], catalogs: [], template: "" };
  if (id === "primary") return {
    id, name: row.company_api_name, base_url: row.company_api_base_url, auth: row.company_api_auth || "bearer", token_set: row.company_api_token_set,
    guide: row.company_api_guide, paths: row.company_api_paths, write_paths: row.company_api_write_paths, catalogs: row.company_api_catalogs || [], template: row.company_api_template,
  };
  return row.company_api_connections.find((item) => item.id === id) || blank;
}

const home = (row: ApiSettings) => (row.company_api_present || !row.company_api_connections.length ? "primary" : row.company_api_connections[0].id);

export function AdminSection({ check, saved }: Props) {
  const { t } = useI18n();
  const [selected, setSelected] = useState("primary");
  const [form, setForm] = useState({ rowLimit: "200", type: "rest", queryFields: "", mutationFields: "", name: "", base: "", kind: "bearer", param: "", secret: "", guide: "", paths: "", writes: "approve", origins: "", mappings: "[]", rules: "[]" });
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

  function show(row: ApiSettings, id = home(row)) {
    const one = chosen(row, id);
    setSelected(id);
    setPicked(null);
    setResult("");
    setStored(row);
    setPath(one.paths[0] || "");
    setCatalogs(one.catalogs);
    setForm({ rowLimit: String(one.row_limit || 200), type: one.kind || "rest", queryFields: (one.query_fields || []).join("\n"), mutationFields: (one.mutation_fields || []).join("\n"), name: one.name, base: one.base_url, ...split(one.auth), secret: "", guide: one.guide, paths: one.paths.join("\n"), writes: row.write_policy.default, origins: row.embed_origins.join(", "), mappings: pretty(one.write_paths), rules: pretty(row.write_policy.rules) });
  }

  useEffect(() => {
    action.run(async () => {
      await check();
      show(await api<ApiSettings>("/staff/settings"));
      setTemplates(await api<Template[]>("/staff/company-api/templates"));
    });
  }, []);

  /** Fill a new connection from a template. Nothing is stored until Save. A saved connection is never replaced. */
  function pick(key: string) {
    const found = templates.find((item) => item.key === key);
    if (!found || !stored) return false;
    const first = !stored.company_api_present && !stored.company_api_connections.length;
    if (!first) show(stored, "new");
    setPicked(found);
    setResult("");
    const names = [stored.company_api_present ? stored.company_api_name : "", ...stored.company_api_connections.map((item) => item.name)].map((item) => item.toLowerCase());
    const short = found.name.split(" (")[0];
    let name = short;
    for (let number = 2; names.includes(name.toLowerCase()); number += 1) name = `${short} ${number}`;
    // The write rules are the company's. Only its first connection takes them from the template.
    const policy = first ? { writes: found.write_policy.default, rules: pretty(found.write_policy.rules) } : {};
    setForm((now) => ({ ...now, ...split(found.auth), name, base: found.base_url, guide: found.guide, paths: found.allowed_paths.join("\n"), mappings: pretty(found.write_paths), ...policy }));
    return true;
  }

  /** Save the selected connection, then show it. `company` holds the settings shared by all connections. */
  async function store(row: ApiSettings, values: Omit<Connection, "id" | "token_set">, token: string, company: object) {
    const graphql = values.kind === "graphql" || values.kind === "sql"; // never the first connection's slot
    const first = selected === "primary" && !graphql;
    if (first) {
      return show(await send<ApiSettings>("/staff/settings", "PUT", {
        ...company,
        company_api_mode: values.base_url.trim() ? "live" : "mock",
        company_api_name: values.name,
        company_api_template: values.template,
        company_api_base_url: values.base_url,
        company_api_auth: values.auth,
        ...(token ? { company_api_token: token } : {}),
        company_api_guide: values.guide,
        company_api_paths: values.paths,
        company_api_write_paths: values.write_paths,
        company_api_catalogs: values.catalogs,
      }), "primary");
    }
    const url = "/staff/company-api/connections";
    const body = { ...values, token };
    const creating = selected === "new" || selected === "primary"; // a GraphQL connection is never the first one's slot
    const saved = await send<ApiSettings>(creating ? url : `${url}/${selected}`, creating ? "POST" : "PUT", body);
    const known = row.company_api_connections.map((item) => item.id);
    const id = creating ? saved.company_api_connections.find((item) => !known.includes(item.id))?.id || "primary" : selected;
    // Selected first, so a failure below does not add the connection a second time.
    show(saved, id);
    if (Object.keys(company).length) show(await send<ApiSettings>("/staff/settings", "PUT", company), id);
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
      await store(stored, {
        name: form.name.trim(),
        base_url: form.type === "sql" ? "sql" : form.base,
        auth: form.kind === "header" || form.kind === "query" ? `${form.kind}:${form.param.trim()}` : form.kind,
        guide: form.guide,
        paths: list(form.paths, "\n"),
        write_paths: mappings,
        catalogs: catalogs.filter((item) => item.path.trim()),
        template: picked?.key || chosen(stored, selected).template,
        kind: form.type,
        row_limit: Math.min(1000, Math.max(1, Number(form.rowLimit) || 200)),
        query_fields: list(form.queryFields, "\n"),
        mutation_fields: list(form.mutationFields, "\n"),
      }, form.secret, {
        write_policy: { ...(picked?.write_policy || stored.write_policy), default: form.writes, rules },
        embed_origins: list(form.origins, ","),
      });
      saved();
    });
  }

  /** Save an imported proposal. The secret and the write policy are left as they are. */
  async function applyImport(values: ImportedSettings) {
    if (!stored) return;
    await check();
    const one = chosen(stored, selected);
    const host = values.company_api_base_url.replace(/^\w+:\/\//, "").split("/")[0];
    await store(stored, {
      name: form.name.trim() || host,
      base_url: values.company_api_base_url,
      auth: values.company_api_auth,
      guide: values.company_api_guide,
      paths: values.company_api_paths,
      write_paths: values.company_api_write_paths,
      catalogs: one.catalogs,
      template: one.template,
      kind: "rest",
    }, form.secret, {});
    saved();
  }

  function remove(id: string) {
    if (!window.confirm(t("suDropConfirm"))) return;
    action.submit(async () => {
      await check();
      show(await api<ApiSettings>(`/staff/company-api/connections/${id}`, { method: "DELETE" }));
      saved();
    });
  }

  function tryPath() {
    setResult("");
    test.submit(async () => {
      await check();
      const done = await send<{ ok: boolean; mode: string; detail: string }>("/staff/company-api/test", "POST", { ...(form.type === "graphql" || form.type === "sql" ? { query: path } : { path }), connection: selected === "primary" ? "" : selected });
      if (!done.ok) throw new Error(done.detail);
      setResult(t(done.mode === "live" ? "suTestOk" : "suTestMock"));
    }, t("done"));
  }

  const mono = { fontFamily: "monospace" } as const;
  const one = stored ? chosen(stored, selected) : null;
  const current = {
    company_api_base_url: one?.base_url || "", company_api_auth: one?.auth || "", company_api_guide: one?.guide || "",
    company_api_paths: one?.paths || [], company_api_write_paths: one?.write_paths || [],
  };
  const connections = stored ? [
    ...(stored.company_api_present ? [chosen(stored, "primary")] : []),
    ...stored.company_api_connections,
  ] : [];

  return (
    <div className="cards">
      <section className="card">
        <h4>{t("suConnections")}</h4>
        {stored && !connections.length ? <small style={muted}>{t("suNoApi")}</small> : null}
        {connections.map((item) => (
          <div className="row" key={item.id}>
            <strong>{item.name}</strong>
            <bdi dir="ltr">{item.base_url}</bdi>
            <button type="button" className="ghost" aria-pressed={selected === item.id} onClick={() => stored && show(stored, item.id)}>{t("suEditApi")}</button>
            <button type="button" className="ghost" disabled={action.busy} onClick={() => remove(item.id)}>{t("suDropApi")}</button>
          </div>
        ))}
        {connections.length ? <button type="button" className="ghost" onClick={() => stored && show(stored, "new")}>{t("suAddApi")}</button> : null}
        {selected === "new" ? <p role="status">{t("suNewApi")}</p> : null}
      </section>
      {form.type !== "rest" ? null : <ImportApi
        key={selected}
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
      />}
      <form id="admin-api" className="cards" onSubmit={save}>
        <Step number={3} title={t("stConnect")} help={t("stConnectHelp")}>
          {selected === "primary" && stored?.company_api_present ? null : (
            <label style={block}>{t("suApiType")}
              <select value={form.type} onChange={(event) => { setForm({ ...form, type: event.target.value }); setPath(""); }}>
                <option value="rest">{t("suTypeRest")}</option>
                <option value="graphql">{t("suTypeGraphql")}</option>
                <option value="sql">{t("suTypeSql")}</option>
              </select>
            </label>
          )}
          <label style={block}>{t("suApiName")}<input dir="auto" maxLength={100} required={selected !== "primary"} value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} /></label>
          {form.type === "sql" ? null : <label style={block}>{t("suBaseUrl")}<input type="url" dir="ltr" required={selected !== "primary"} value={form.base} onChange={(event) => setForm({ ...form, base: event.target.value })} /></label>}
          {form.type === "sql" ? null : <label style={block}>{t("suAuth")}
            <select value={form.kind} onChange={(event) => setForm({ ...form, kind: event.target.value })}>
              {["bearer", "header", "query", "basic", "none"].map((kind) => <option key={kind}>{kind}</option>)}
            </select>
          </label>}
          {form.type !== "sql" && (form.kind === "header" || form.kind === "query") ? <label style={block}>{t("suAuthName")}<input dir="ltr" required value={form.param} onChange={(event) => setForm({ ...form, param: event.target.value })} /></label> : null}
          <label style={block}>{t(form.type === "sql" ? "suSqlUrl" : "suSecret")}{form.type === "sql" ? <small style={muted}>{t("suSqlHint")}</small> : null}<input type="password" autoComplete="new-password" dir="ltr" required={form.type === "sql" && !one?.token_set} placeholder={form.type === "sql" ? "postgresql://user:password@host:5432/database" : t(one?.token_set ? "suSecretSet" : "suSecretNone")} value={form.secret} onChange={(event) => setForm({ ...form, secret: event.target.value })} /></label>
        </Step>
        <Step number={4} title={t("stTest")} help={t("suTestHelp")}>
          <div className="row">
            {form.type === "graphql" || form.type === "sql" ? (
              <textarea dir="ltr" rows={3} spellCheck={false} style={mono} aria-label={t("suTryQuery")} placeholder={form.type === "sql" ? "SELECT … FROM …" : "query { … }"} value={path} onChange={(event) => setPath(event.target.value)} />
            ) : (
              <input dir="ltr" list="allowed-paths" aria-label={t("suPaths")} value={path} onChange={(event) => setPath(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); if (path && !test.busy && selected !== "new") tryPath(); } }} />
            )}
            <datalist id="allowed-paths">{one?.paths.map((item) => <option key={item} value={item} />)}</datalist>
            <Button busy={test.busy} busyText={t("inProgress")} disabled={!path || selected === "new"} onClick={tryPath}>{t(form.type === "graphql" || form.type === "sql" ? "suTryQuery" : "suTest")}</Button>
          </div>
          {result ? <p role="status" style={{ color: "#1a7f37" }}>{result}</p> : null}
          <Problem text={test.error} />
        </Step>
        {form.type === "sql" ? null : <Step number={5} title={t("stSafety")} help={t("stSafetyHelp")}>
          <label style={block}>{t("suWrites")}
            <select value={form.writes} onChange={(event) => setForm({ ...form, writes: event.target.value })}><option value="approve">{t("suApprove")}</option><option value="auto">{t("suAuto")}</option></select>
            <small style={muted}>{t("helpPolicy")}</small>
          </label>
        </Step>}
        <Advanced>
          <label style={block}>{t("suGuide")}<textarea dir="auto" rows={6} value={form.guide} onChange={(event) => setForm({ ...form, guide: event.target.value })} /></label>
          {form.type === "sql" ? (
            <>
              <label style={block}>{t("suTables")}<textarea dir="ltr" rows={3} spellCheck={false} style={mono} value={form.queryFields} onChange={(event) => setForm({ ...form, queryFields: event.target.value })} /><small style={muted}>{t("suTablesHelp")}</small></label>
              <label style={block}>{t("suRowLimit")}<input type="number" min={1} max={1000} dir="ltr" value={form.rowLimit} onChange={(event) => setForm({ ...form, rowLimit: event.target.value })} /></label>
            </>
          ) : form.type === "graphql" ? (
            <>
              <label style={block}>{t("suQueryFields")}<textarea dir="ltr" rows={3} spellCheck={false} style={mono} value={form.queryFields} onChange={(event) => setForm({ ...form, queryFields: event.target.value })} /><small style={muted}>{t("helpGraphqlFields")}</small></label>
              <label style={block}>{t("suMutationFields")}<textarea dir="ltr" rows={3} spellCheck={false} style={mono} value={form.mutationFields} onChange={(event) => setForm({ ...form, mutationFields: event.target.value })} /><small style={muted}>{t("helpMutationFields")}</small></label>
            </>
          ) : (
            <label style={block}>{t("suPaths")}<textarea dir="ltr" rows={3} value={form.paths} onChange={(event) => setForm({ ...form, paths: event.target.value })} /><small style={muted}>{t("helpPaths")}</small></label>
          )}
          {form.type !== "rest" ? null : <ApiCatalogs rows={catalogs} change={setCatalogs} />}
          {form.type !== "rest" ? null : <label style={block}>{t("wpPaths")}<textarea dir="ltr" rows={6} spellCheck={false} style={mono} value={form.mappings} onChange={(event) => setForm({ ...form, mappings: event.target.value })} /><small style={muted}>{t("wpPathsHelp")}</small></label>}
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
