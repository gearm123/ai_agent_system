import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { Problem, Progress, send, useAction } from "./Onboard";
import { STARTERS } from "./onboardingStarters";

const block = { display: "block", marginBottom: 12 } as const;
type Check = () => Promise<void>;

function Footer({ busy, ready, onContinue, onSkip }: { busy: boolean; ready: boolean; onContinue: () => void; onSkip: () => void }) {
  const { t } = useI18n();
  return (
    <div className="row" style={{ marginTop: 12 }}>
      <button type="button" disabled={busy || !ready} onClick={onContinue}>{t("obContinue")}</button>
      <button className="ghost" type="button" disabled={busy} onClick={onSkip}>{t("obSkip")}</button>
    </div>
  );
}

export function InstructionsStep({ current, check, go }: { current: Progress; check: Check; go: (next: "sources", extra?: object) => Promise<void> }) {
  const { t, lang } = useI18n();
  const [type, setType] = useState(current.business_type);
  const [text, setText] = useState("");
  const [loaded, setLoaded] = useState(false);
  const action = useAction();

  useEffect(() => {
    action.run(async () => {
      await check();
      setText((await api<{ extra_instructions: string }>("/staff/settings")).extra_instructions);
      setLoaded(true);
    });
  }, []);

  function pick(key: string) {
    const starter = STARTERS.find((item) => item.key === key);
    const typed = text.trim() && !STARTERS.some((item) => item.text.en === text || item.text.he === text);
    if (starter && typed && !window.confirm(t("obReplace"))) return;
    setType(key);
    if (starter) setText(starter.text[lang]);
  }

  function save(event: FormEvent) {
    event.preventDefault();
    if (!text.trim()) return action.setError(t("obNeedText"));
    action.run(async () => {
      await check();
      await send("/staff/settings", "PUT", { extra_instructions: text });
      await go("sources", { business_type: type });
    });
  }

  return (
    <form className="card" onSubmit={save} noValidate>
      <label style={block}>{t("obType")}
        <select value={type} disabled={!loaded} onChange={(event) => pick(event.target.value)}>
          <option value="">{t("obChooseType")}</option>
          {STARTERS.map((item) => <option key={item.key} value={item.key}>{item.label[lang]}</option>)}
        </select>
      </label>
      <label style={block}>{t("extraInstructions")} ({text.length}/4000)<textarea dir="auto" rows={9} maxLength={4000} disabled={!loaded} value={text} onChange={(event) => setText(event.target.value)} /></label>
      <Problem text={action.error} />
      <div className="row">
        <button type="submit" disabled={action.busy || !loaded}>{t("obNext")}</button>
        <button className="ghost" type="button" disabled={action.busy} onClick={() => action.run(() => go("sources"))}>{t("obSkip")}</button>
      </div>
    </form>
  );
}

interface Sources {
  sources: { source: string; label: string; enabled: boolean }[];
  connections: { platform: string; connected: boolean; needs_reconnect: boolean; account_email: string | null }[];
}

export function SourcesStep({ current, check, go }: { current: Progress; check: Check; go: (next: "sources" | "staff") => Promise<void> }) {
  const { t } = useI18n();
  const [data, setData] = useState<Sources>({ sources: [], connections: [] });
  const [files, setFiles] = useState<{ id: string; name: string }[]>([]);
  const action = useAction();
  const google = data.connections.find((item) => item.platform === "google");

  async function load() {
    await check();
    setData(await api<Sources>("/staff/sources"));
    setFiles(await api<{ id: string; name: string }[]>(`/staff/onboarding/${current.company_id}/uploads`));
  }

  useEffect(() => {
    const refused = new URLSearchParams(window.location.search).get("connection_error");
    action.run(() => load().then(() => { if (refused) throw new Error(refused); }));
  }, []);

  function connect() {
    action.run(async () => {
      await check();
      await go("sources"); // the saved step is where the consent screen returns to
      window.location.assign((await send<{ url: string }>("/staff/sources/google/connect", "POST", { return_to: "onboard" })).url);
    });
  }

  function upload(chosen: File[]) {
    action.run(async () => {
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
      }
    });
  }

  const enabled = data.sources.filter((item) => item.enabled);
  return (
    <div className="card">
      <p>{google?.needs_reconnect ? t("obReconnect") : google?.connected ? `${t("obConnected")} ${google.account_email || ""}` : t("obNotConnected")}</p>
      <button type="button" disabled={action.busy} onClick={connect}>{t("obConnect")}</button>
      <p>{t("obEnabled")}: {enabled.map((item) => item.label).join(", ") || "-"}</p>
      <label style={block}>{t("obUpload")}<input type="file" multiple disabled={action.busy} onChange={(event) => { const chosen = Array.from(event.target.files || []); event.target.value = ""; if (chosen.length) upload(chosen); }} /></label>
      {action.busy ? <p role="status">{t("obUploading")}</p> : null}
      {files.length ? <><p>{t("obUploaded")}</p><ul>{files.map((item) => <li key={item.id} dir="auto">{item.name}</li>)}</ul></> : null}
      <small style={{ display: "block", color: "#777" }}>{t("obSourcesNote")}</small>
      <Problem text={action.error} />
      <Footer busy={action.busy} ready={Boolean(google?.connected) || files.length > 0} onContinue={() => action.run(() => go("staff"))} onSkip={() => action.run(() => go("staff"))} />
    </div>
  );
}

const ROLES = ["staff", "support", "manager", "admin"];
interface Person { id: string; name: string; email: string; role: string; active: boolean }

export function StaffStep({ check, go }: { check: Check; go: (next: "summary") => Promise<void> }) {
  const { t } = useI18n();
  const [people, setPeople] = useState<Person[]>([]);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("staff");
  const [link, setLink] = useState("");
  const action = useAction();

  async function load() {
    await check();
    setPeople((await api<{ users: Person[] }>("/staff/users")).users);
  }

  useEffect(() => { action.run(load); }, []);

  function invite(event: FormEvent) {
    event.preventDefault();
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim())) return action.setError(t("obBadEmail"));
    setLink("");
    action.run(async () => {
      await check();
      setLink((await send<{ link: string }>("/staff/users/invite", "POST", { email: email.trim(), role })).link);
      setEmail("");
      await load();
    });
  }

  return (
    <div className="card">
      <form className="row" onSubmit={invite} noValidate style={{ flexWrap: "wrap" }}>
        <input type="email" dir="ltr" aria-label={t("email")} placeholder={t("email")} value={email} onChange={(event) => setEmail(event.target.value)} />
        <select style={{ width: "auto" }} aria-label={t("role")} value={role} onChange={(event) => setRole(event.target.value)}>{ROLES.map((item) => <option key={item}>{item}</option>)}</select>
        <button type="submit" disabled={action.busy}>{t("obInvite")}</button>
      </form>
      {link ? <><p>{t("invite")}:</p><pre dir="ltr">{link}</pre></> : null}
      <p>{t("obPeople")}</p>
      {people.length ? (
        <ul>{people.map((person) => <li key={person.id}><bdi>{person.email || person.name}</bdi> · {person.role} · {t(person.active ? "obActive" : "obInvited")}</li>)}</ul>
      ) : <p className="empty">{t("obNobody")}</p>}
      <Problem text={action.error} />
      <Footer busy={action.busy} ready={people.length > 0} onContinue={() => action.run(() => go("summary"))} onSkip={() => action.run(() => go("summary"))} />
    </div>
  );
}
