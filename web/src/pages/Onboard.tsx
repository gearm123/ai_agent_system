import { FormEvent, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, Me } from "../api";
import { useI18n } from "../i18n";
import { InstructionsStep, SourcesStep, StaffStep } from "./OnboardMore";

type Step = "company" | "website" | "widget" | "instructions" | "sources" | "staff" | "summary" | "done";
export interface Progress {
  company_id: string; name: string; description: string; website_url: string;
  step: Exclude<Step, "company">; languages: string[]; website_skipped: boolean; business_type: string;
}
const ORDER = ["company", "website", "widget", "instructions", "sources", "staff", "summary"] as const;
const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const ORIGIN = /^https?:\/\/[^\s/;"']+$/;
const help = { display: "block", color: "#777", marginBlock: 4 } as const;
const block = { display: "block", marginBottom: 12 } as const;

export function send<T>(path: string, method: string, body: unknown) {
  return api<T>(path, { method, body: JSON.stringify(body) });
}

/** Switch the signed-in company and reload, so every page shows the one being onboarded. */
function openCompany(id: string) {
  return send("/auth/switch", "POST", { company_id: id }).then(() => window.location.assign("/app/admin/onboard"));
}

export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  function run(work: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    work().catch((reason: Error) => setError(reason.message)).finally(() => setBusy(false));
  }
  return { busy, error, setError, run };
}

export function Problem({ text }: { text: string }) {
  return text ? <p className="error" role="alert">{text}</p> : null;
}

export function Onboard({ me }: { me: Me }) {
  const { t } = useI18n();
  const [rows, setRows] = useState<Progress[] | null>(null);
  const [step, setStep] = useState<Step>("company");
  const [fresh, setFresh] = useState(false);
  const action = useAction();
  const current = fresh ? undefined : rows?.find((row) => row.company_id === me.company?.id && row.step !== "done");

  useEffect(() => {
    api<Progress[]>("/staff/onboarding").then((found) => {
      setRows(found);
      const mine = found.find((row) => row.company_id === me.company?.id && row.step !== "done");
      if (mine) setStep(mine.step);
    }).catch((reason: Error) => action.setError(reason.message));
  }, []);

  function replace(row: Progress) {
    setRows((all) => (all || []).map((item) => (item.company_id === row.company_id ? row : item)));
  }

  /** Save progress, then show that step. */
  async function go(next: Exclude<Step, "company">, extra: object = {}) {
    if (!current) return;
    replace(await send<Progress>(`/staff/onboarding/${current.company_id}`, "PATCH", { step: next, ...extra }));
    setStep(next);
  }

  /** The other steps write to the selected company, which another tab may have changed. */
  async function sameCompany() {
    const now = await api<Me>("/me");
    if (now.company?.id !== current?.company_id) throw new Error(t("obSwitched"));
  }

  if (!rows) return <Problem text={action.error} />;
  const waiting = rows.filter((row) => row.step !== "done" && row.company_id !== current?.company_id);
  const titles = t("obSteps").split("|");
  return (
    <div className="cards">
      {waiting.map((row) => (
        <div key={row.company_id} className="row">
          <span dir="auto">{row.name} · {titles[ORDER.indexOf(row.step as "website")]}</span>
          <button className="ghost" type="button" disabled={action.busy} onClick={() => action.run(() => openCompany(row.company_id))}>{t("obResume")}</button>
        </div>
      ))}
      {current ? <button className="ghost" type="button" onClick={() => { setFresh(true); setStep("company"); }}>{t("obNew")}</button> : null}
      <div className="tabs">
        {ORDER.map((name, index) => (
          <button key={name} type="button" className={step === name ? "active" : ""} disabled={!current || step === "done"} onClick={() => setStep(name)}>{index + 1}. {titles[index]}</button>
        ))}
      </div>
      {current ? <strong dir="auto">{current.name} ({current.company_id})</strong> : null}
      <Problem text={action.error} />
      {step === "company" || !current ? <CompanyStep key={current?.company_id || "new"} current={current} onSaved={(row) => { replace(row); setStep("website"); }} /> : null}
      {current && step === "website" ? <WebsiteStep current={current} check={sameCompany} onSaved={replace} go={go} /> : null}
      {current && step === "widget" ? <WidgetStep current={current} check={sameCompany} go={go} /> : null}
      {current && step === "instructions" ? <InstructionsStep current={current} check={sameCompany} go={go} /> : null}
      {current && step === "sources" ? <SourcesStep current={current} check={sameCompany} go={go} /> : null}
      {current && step === "staff" ? <StaffStep check={sameCompany} go={go} /> : null}
      {current && step === "summary" ? <SummaryStep current={current} check={sameCompany} go={go} /> : null}
      {step === "done" ? <p role="status">{t("obFinished")}</p> : null}
    </div>
  );
}

function CompanyStep({ current, onSaved }: { current?: Progress; onSaved: (row: Progress) => void }) {
  const { t } = useI18n();
  const [form, setForm] = useState({ name: current?.name || "", description: current?.description || "", languages: current?.languages || ["en"], email: "" });
  const [invited, setInvited] = useState<{ id: string; link: string; problem: string } | null>(null);
  const action = useAction();

  async function invite(email: string) {
    return (await send<{ link: string }>("/staff/users/invite", "POST", { email, role: "admin" })).link;
  }

  function save(event: FormEvent) {
    event.preventDefault();
    const email = form.email.trim();
    if (!form.name.trim()) return action.setError(t("obNeedName"));
    if (!form.languages.length) return action.setError(t("obNeedLanguage"));
    if (email && !EMAIL.test(email)) return action.setError(t("obBadEmail"));
    const basics = { name: form.name, description: form.description, languages: form.languages };
    action.run(async () => {
      if (current) {
        const row = await send<Progress>(`/staff/onboarding/${current.company_id}`, "PATCH", basics);
        // The link is shown before moving on; it is not stored.
        if (email) return setInvited({ id: current.company_id, link: await invite(email), problem: "" });
        return onSaved(row);
      }
      const row = await send<Progress>("/staff/onboarding", "POST", basics);
      await send("/auth/switch", "POST", { company_id: row.company_id });
      if (!email) return window.location.assign("/app/admin/onboard");
      // The company exists now, so a failed invite is shown and can be sent again after continuing.
      await invite(email).then(
        (link) => setInvited({ id: row.company_id, link, problem: "" }),
        (reason: Error) => setInvited({ id: row.company_id, link: "", problem: reason.message }),
      );
    });
  }

  if (invited?.id) {
    return (
      <div className="card">
        {invited.link ? <><p>{t("obInviteLink")}</p><pre dir="ltr">{invited.link}</pre></> : <Problem text={invited.problem} />}
        <button type="button" onClick={() => window.location.assign("/app/admin/onboard")}>{t("obContinue")}</button>
      </div>
    );
  }
  return (
    <form className="card" onSubmit={save} noValidate>
      <label style={block}>{t("obName")}<input dir="auto" maxLength={200} value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} /></label>
      <label style={block}>{t("obDescription")}<textarea dir="auto" rows={3} maxLength={2000} value={form.description} onChange={(event) => setForm({ ...form, description: event.target.value })} /></label>
      <div style={block}>
        {t("obLanguages")}
        {([["en", "English"], ["he", "עברית"]] as const).map(([code, label]) => (
          <label key={code} style={{ marginInlineStart: 12 }}>
            <input type="checkbox" style={{ width: "auto", marginInlineEnd: 6 }} checked={form.languages.includes(code)}
              onChange={(event) => setForm({ ...form, languages: event.target.checked ? [...form.languages, code] : form.languages.filter((item) => item !== code) })} />
            {label}
          </label>
        ))}
      </div>
      <label style={block}>{t("obAdminEmail")}<input type="email" dir="ltr" value={form.email} onChange={(event) => setForm({ ...form, email: event.target.value })} /></label>
      <Problem text={action.error} />
      <button type="submit" disabled={action.busy}>{t("obNext")}</button>
    </form>
  );
}

interface Source { source: string; status: string; items: number; processed: number; failed: number; error: string | null }
const SYNC = { pending: "obPending", running: "obRunning", ready: "obDone", failed: "obFailed", idle: "obNotStarted" } as const;

function WebsiteStep({ current, check, onSaved, go }: { current: Progress; check: () => Promise<void>; onSaved: (row: Progress) => void; go: (next: "widget", extra?: object) => Promise<void> }) {
  const { t } = useI18n();
  const [url, setUrl] = useState(current.website_url);
  const [source, setSource] = useState<Source | null>(null);
  const [started, setStarted] = useState(0);
  const action = useAction();

  useEffect(() => {
    const load = () => api<{ sources: Source[] }>("/staff/sources").then((data) => setSource(data.sources.find((item) => item.source === "website") || null)).catch((reason: Error) => action.setError(reason.message));
    load();
    const timer = window.setInterval(load, 3000);
    return () => window.clearInterval(timer);
  }, [started]);

  function start(event: FormEvent) {
    event.preventDefault();
    if (!/^(https?:\/\/)?[^\s/]+\.[^\s]+$/i.test(url.trim())) return action.setError(t("obBadUrl"));
    action.run(async () => {
      const row = await send<Progress>(`/staff/onboarding/${current.company_id}/website`, "POST", { url });
      onSaved(row);
      setUrl(row.website_url);
      setStarted((count) => count + 1);
    });
  }

  const status = source && source.status in SYNC ? (source.status as keyof typeof SYNC) : "idle";
  return (
    <form className="card" onSubmit={start} noValidate>
      <label style={block}>{t("obWebsite")}<input dir="ltr" placeholder="https://www.example.com" value={url} onChange={(event) => setUrl(event.target.value)} /></label>
      <button type="submit" disabled={action.busy}>{t("obSync")}</button>
      <p role="status">{t("obStatus")}: {t(SYNC[status])} · {t("obPages")}: {source?.items || 0}{source?.failed ? ` · ${t("obFailed")}: ${source.failed}` : ""}</p>
      {source?.error ? <Problem text={source.error} /> : null}
      <Problem text={action.error} />
      <div className="row">
        <button type="button" disabled={action.busy || !current.website_url || current.website_skipped} onClick={() => action.run(async () => { await check(); await go("widget"); })}>{t("obContinue")}</button>
        <button className="ghost" type="button" disabled={action.busy} onClick={() => action.run(() => go("widget", { website_skipped: true }))}>{t("obSkip")}</button>
      </div>
    </form>
  );
}

interface WidgetRow {
  id: string; agent_name: string; public_key: string; display_mode: string; handoff_mode: string; handoff_email: string;
  allowed_origins: string[]; language: string; snippets: { bubble: string };
}

function snippetFor(row: WidgetRow) {
  return row.display_mode === "inline" ? `<div id="bot-chat"></div>\n${row.snippets.bubble.replace("<script ", '<script data-target="#bot-chat" ')}` : row.snippets.bubble;
}

/** A blank page holding the real widget script, served from this app. */
function previewPage(row: WidgetRow) {
  const target = row.display_mode === "inline" ? ' data-target="#bot-chat"' : "";
  return `<!doctype html><body style="margin:0"><div id="bot-chat"></div><script src="${window.location.origin}/widget.js" data-key="${encodeURIComponent(row.public_key)}"${target}></script></body>`;
}

function WidgetStep({ current, check, go }: { current: Progress; check: () => Promise<void>; go: (next: "instructions") => Promise<void> }) {
  const { t } = useI18n();
  const [row, setRow] = useState<WidgetRow | null>(null);
  const [form, setForm] = useState({ display_mode: "bubble", handoff_mode: "team", handoff_email: "", origins: "", language: current.languages[0] || "en" });
  const [dirty, setDirty] = useState(false);
  const [version, setVersion] = useState(0);
  const [copied, setCopied] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const action = useAction();

  useEffect(() => {
    action.run(async () => {
      await check();
      const found = (await api<WidgetRow[]>("/staff/widgets")).find((item) => item.agent_name === "website-assistant");
      if (found) {
        setRow(found);
        setForm({ display_mode: found.display_mode, handoff_mode: found.handoff_mode, handoff_email: found.handoff_email, origins: found.allowed_origins.join(", "), language: found.language });
      } else if (current.website_url) {
        setForm((old) => ({ ...old, origins: new URL(current.website_url).origin }));
      }
      setLoaded(true);
    });
  }, []);

  function set(part: Partial<typeof form>) {
    setForm({ ...form, ...part });
    setDirty(true);
  }

  function save(event: FormEvent) {
    event.preventDefault();
    const origins = form.origins.split(",").map((item) => item.trim().replace(/\/+$/, "")).filter(Boolean);
    const email = form.handoff_email.trim();
    if (!origins.length) return action.setError(t("obNeedOrigin"));
    if (!origins.every((item) => ORIGIN.test(item))) return action.setError(t("obBadOrigin"));
    if (form.handoff_mode === "notify" && !email) return action.setError(t("obNeedEmail"));
    if (email && !EMAIL.test(email)) return action.setError(t("obBadEmail"));
    const body = { display_mode: form.display_mode, handoff_mode: form.handoff_mode, handoff_email: email, allowed_origins: origins, language: form.language };
    action.run(async () => {
      await check();
      const saved = row
        ? await send<WidgetRow>(`/staff/widgets/${row.id}`, "PATCH", body)
        : await send<WidgetRow>("/staff/widgets", "POST", { ...body, agent_name: "website-assistant" });
      setRow(saved);
      setDirty(false);
      setCopied(false);
      setVersion((count) => count + 1);
    });
  }

  return (
    <form className="card" onSubmit={save} noValidate>
      <label style={block}>{t("obDisplay")}
        <select value={form.display_mode} onChange={(event) => set({ display_mode: event.target.value })}>
          <option value="bubble">{t("obBubble")}</option><option value="panel">{t("obPanel")}</option><option value="inline">{t("obInline")}</option>
        </select>
      </label>
      <label style={block}>{t("obWidgetLanguage")}
        <select value={form.language} onChange={(event) => set({ language: event.target.value })}>
          {current.languages.map((code) => <option key={code} value={code}>{code === "he" ? "עברית" : "English"}</option>)}
        </select>
      </label>
      <label style={block}>{t("obHandoff")}
        <select value={form.handoff_mode} onChange={(event) => set({ handoff_mode: event.target.value })}>
          <option value="team">{t("obTeam")}</option><option value="notify">{t("obNotify")}</option>
        </select>
      </label>
      <label style={block}>{t("obEmail")}<input type="email" dir="ltr" value={form.handoff_email} onChange={(event) => set({ handoff_email: event.target.value })} /></label>
      <label style={block}>{t("obOrigins")}<input dir="ltr" placeholder="https://www.example.com" value={form.origins} onChange={(event) => set({ origins: event.target.value })} /></label>
      <button type="submit" disabled={action.busy || !loaded}>{t("obSaveWidget")}</button>
      <Problem text={action.error} />
      {row ? (
        <>
          <p>{t("obPreview")}</p>
          <iframe key={`${row.id}-${version}`} title={t("obPreview")} srcDoc={previewPage(row)} style={{ width: "100%", height: 520, border: "1px solid #ddd", borderRadius: 8 }} />
          <small style={help}>{t("obSnippet")}</small>
          <pre dir="ltr">{snippetFor(row)}</pre>
          <button type="button" onClick={() => navigator.clipboard?.writeText(snippetFor(row)).then(() => setCopied(true)).catch(() => undefined)}>{copied ? t("obCopied") : t("obCopy")}</button>
        </>
      ) : null}
      <div style={{ marginTop: 12 }}>
        <button type="button" disabled={action.busy || !row || dirty} onClick={() => action.run(() => go("instructions"))}>{t("obContinue")}</button>
      </div>
    </form>
  );
}

function SummaryStep({ current, check, go }: { current: Progress; check: () => Promise<void>; go: (next: "done") => Promise<void> }) {
  const { t } = useI18n();
  const [list, setList] = useState<{ label: string; set: boolean; page: string }[]>([]);
  const action = useAction();

  useEffect(() => {
    action.run(async () => {
      await check();
      const [users, sources, widgets, settings, uploads] = await Promise.all([
        api<{ users: { role: string }[] }>("/staff/users"),
        api<{ sources: Source[]; connections: { connected: boolean }[] }>("/staff/sources"),
        api<WidgetRow[]>("/staff/widgets"),
        api<{ extra_instructions: string }>("/staff/settings"),
        api<unknown[]>(`/staff/onboarding/${current.company_id}/uploads`),
      ]);
      const widget = widgets.find((item) => item.agent_name === "website-assistant");
      setList([
        { label: t("obCheckCompany"), set: Boolean(current.description), page: "settings" },
        { label: t("obCheckAdmin"), set: users.users.some((user) => user.role === "admin"), page: "users" },
        { label: t("obCheckSite"), set: sources.sources.some((item) => item.source === "website" && item.status === "ready"), page: "sources" },
        { label: t("obCheckWidget"), set: Boolean(widget), page: "widgets" },
        { label: t("obCheckEmail"), set: Boolean(widget?.handoff_email), page: "widgets" },
        { label: t("obCheckOrigins"), set: Boolean(widget?.allowed_origins.length), page: "widgets" },
        { label: t("obCheckInstructions"), set: Boolean(settings.extra_instructions), page: "settings" },
        { label: t("obCheckSources"), set: sources.connections.some((item) => item.connected) || uploads.length > 0, page: "sources" },
        { label: t("obCheckStaff"), set: users.users.some((user) => user.role !== "admin"), page: "users" },
      ]);
    });
  }, []);

  return (
    <div className="card">
      <ul>
        {list.map((item) => (
          <li key={item.label}>{item.set ? "✓" : "✗"} {item.label}: {t(item.set ? "obSet" : "obMissing")} · <Link to={`/admin/${item.page}`}>{t("open")}</Link></li>
        ))}
      </ul>
      <Problem text={action.error} />
      <button type="button" disabled={action.busy || !list.length} onClick={() => action.run(() => go("done"))}>{t("obFinish")}</button>
    </div>
  );
}
