import { ActionButton } from "../ui";
import { FormEvent, KeyboardEvent, useEffect, useRef, useState } from "react";
import { api, Me, blobUrl } from "../api";
import { useI18n } from "../i18n";
import { Markdown } from "../Markdown";
import { ChangesCard } from "./Chat";
import { useOutletContext, useSearchParams } from "react-router-dom";

interface Visitor { name?: string; contact?: string }
interface Item {
  escalation_contact?: Visitor | null;
  id: string;
  title: string | null;
  agent_name: string;
  escalation_summary: string | null;
  waiting_seconds: number | null;
  assigned_to: string | null;
}
interface Line {
  id: string;
  role: string;
  type: string;
  author_id?: string | null;
  content: { text?: string; author_name?: string; recording?: string };
}
interface Detail {
  escalation_contact?: Visitor | null;
  handled_by?: string;
  channel?: string;
  id: string;
  title: string | null;
  agent_name: string;
  escalation_summary: string | null;
  messages: Line[];
}

function ContactLine({ visitor }: { visitor?: Visitor | null }) {
  if (!visitor?.name && !visitor?.contact) return null;
  return <div><bdi>{visitor.name}</bdi>{visitor.name && visitor.contact ? " · " : ""}<bdi dir="ltr">{visitor.contact}</bdi></div>;
}

interface WhatsAppContact { phone: string; name: string; known: boolean; agent_off: boolean; quiet_until: string | null }

/** A chat on a number shared with the owner's phone: whether the person is known, and the agent for them. */
function ContactSwitches({ conversationId }: { conversationId: string }) {
  const { t } = useI18n();
  const path = `/conversations/${conversationId}/whatsapp-contact`;
  const [contact, setContact] = useState<WhatsAppContact | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let current = true;
    setContact(null);
    setError("");
    api<WhatsAppContact>(path).then((found) => { if (current) setContact(found); }).catch(() => undefined);
    return () => { current = false; };
  }, [path]);
  if (!contact) return null;
  const save = (change: Partial<WhatsAppContact>) => {
    setError("");
    api<WhatsAppContact>(path, { method: "PUT", body: JSON.stringify(change) }).then(setContact).catch((reason: Error) => setError(reason.message));
  };
  return (
    <div className="banner">
      <bdi>{contact.name}</bdi>{contact.name ? " · " : ""}<bdi dir="ltr">+{contact.phone}</bdi>{" · "}
      <label><input type="checkbox" checked={contact.known} onChange={(event) => save({ known: event.target.checked })} /> {t("waKnown")}</label>{" "}
      <label><input type="checkbox" checked={contact.agent_off} onChange={(event) => save({ agent_off: event.target.checked })} /> {t("waAgentOff")}</label>
      {contact.quiet_until ? <div>{t("waQuietUntil")} {new Date(contact.quiet_until).toLocaleString()}</div> : null}
      {error ? <div className="error">{error}</div> : null}
    </div>
  );
}

const LABELS = { en: { visitor: "Visitor", internal: "Internal" }, he: { visitor: "מבקר", internal: "פנימי" } };

/** A voicemail in the transcript. It is fetched through the app when asked for. */
function Voicemail({ path }: { path: string }) {
  const { t } = useI18n();
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  useEffect(() => () => { if (url) URL.revokeObjectURL(url); }, [url]);
  if (url) return <audio controls autoPlay src={url} />;
  return (
    <>
      <button className="ghost" type="button" onClick={() => blobUrl(path).then(setUrl).catch((reason: Error) => setError(reason.message))}>{t("vcPlay")}</button>
      {error ? <span className="error">{error}</span> : null}
    </>
  );
}

function eventLine(message: Line, conversationId: string) {
  const text = message.content.text || "";
  const old = text.match(/: https:\/\/\S+\/Recordings\/(RE\w+)$/); // lines that carry Twilio's address
  const sid = message.content.recording || old?.[1];
  if (!sid) return text;
  return <>{old ? text.slice(0, old.index) : text} <Voicemail path={`/conversations/${conversationId}/recordings/${sid}`} /></>;
}

export function Inbox() {
  const { t, lang } = useI18n();
  const labels = LABELS[lang];
  const me = useOutletContext<Me>();
  const [tab, setTab] = useState("unassigned");
  const [rows, setRows] = useState<Item[]>([]);
  const [current, setCurrent] = useState<Detail | null>(null);
  const [text, setText] = useState("");
  const [note, setNote] = useState("");
  const [mode, setMode] = useState<"reply" | "note">("reply");
  const currentId = useRef("");
  const bottom = useRef<HTMLDivElement>(null);
  const [error, setError] = useState("");
  const [params] = useSearchParams();
  const requested = params.get("conversation") || "";
  const [shared, setShared] = useState(false); // the company's WhatsApp number is also in the owner's phone

  useEffect(() => {
    api<Item[]>("/inbox/whatsapp").then(() => setShared(true)).catch(() => setShared(false));
  }, [me.user.id]);

  function load() {
    api<Item[]>(tab === "calls" ? "/inbox/calls" : tab === "whatsapp" ? "/inbox/whatsapp" : "/inbox").then((items) => {
      setRows(items.filter((item) => {
        if (tab === "mine") return item.assigned_to === me.user.id;
        if (tab === "unassigned") return !item.assigned_to;
        return true;
      }));
    }).catch((reason: Error) => setError(reason.message));
  }
  useEffect(() => {
    load();
    const timer = window.setInterval(() => {
      load();
      if (currentId.current) refresh(currentId.current);
    }, 10000);
    return () => window.clearInterval(timer);
  }, [tab, me.user.id]);

  useEffect(() => {
    if (!requested) return;
    setTab("all");
    open(requested);
  }, [requested]);

  function refresh(id: string) {
    return api<Detail>(`/conversations/${id}`).then((detail) => {
      if (currentId.current === id) setCurrent(detail);
    }).catch((reason: Error) => setError(reason.message));
  }
  function open(id: string) {
    if (currentId.current !== id) {
      currentId.current = id;
      setText("");
      setNote("");
      setMode("reply");
      setError("");
    }
    refresh(id);
  }
  function act(path: string, body?: unknown) {
    if (!current) return Promise.resolve(false);
    const id = current.id;
    setError("");
    return api(path, { method: "POST", body: body ? JSON.stringify(body) : "{}" })
      .then(() => refresh(id))
      .then(load)
      .then(() => true)
      .catch((reason: Error) => {
        setError(reason.message);
        return false;
      });
  }

  /** For the action buttons: a failed action throws, so the button reports it. */
  async function press(path: string) {
    if (!current) return false;
    const id = current.id;
    setError("");
    await api(path, { method: "POST", body: "{}" });
    await refresh(id);
    await load();
  }

  const composing = current?.channel === "voice" ? "note" : mode;
  const draft = composing === "note" ? note : text;
  const setDraft = composing === "note" ? setNote : setText;

  function send(event: FormEvent) {
    event.preventDefault();
    const value = draft.trim();
    if (!current || !value) return;
    const id = current.id;
    const restore = setDraft;
    restore("");
    act(`/conversations/${id}/${composing}`, { text: value }).then((ok) => {
      if (!ok && currentId.current === id) restore(value);
    });
  }

  function suggest() {
    if (!current) return false;
    const id = current.id;
    return api<{ text: string }>(`/conversations/${id}/suggest-reply`, { method: "POST" }).then((result) => {
      if (currentId.current !== id) return;
      setText(result.text);
      setMode("reply");
    });
  }

  const voiceCall = current?.channel === "voice"; // a finished call has no one to answer, only notes
  const readOnly = (voiceCall || (tab === "whatsapp" && current?.channel === "whatsapp")) && current?.handled_by !== "human";
  const lines = (current?.messages || []).filter((message) => (message.type === "text" || message.type === "event" || message.type === "note" || message.type === "changes") && message.content.text);
  const lastLine = lines.length ? lines[lines.length - 1].id : "";

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end" });
  }, [current?.id, lastLine]);

  function speaker(message: Line) {
    if (message.role === "model") return t("agent");
    if (message.role === "staff") return message.author_id === me.user.id ? t("you") : message.content.author_name || t("team");
    return message.content.author_name || labels.visitor;
  }

  return (
    <div className="panel inbox">
      <aside className="list">
        <div className="tabs">
          {(["unassigned", "mine", "all", "calls", ...(shared ? (["whatsapp"] as const) : [])] as const).map((name) => (
            <button key={name} type="button" className={tab === name ? "active" : ""} onClick={() => setTab(name)}>{t(name === "calls" ? "callsTab" : name === "whatsapp" ? "suWhatsApp" : name)}</button>
          ))}
        </div>
        {rows.length === 0 ? <p className="empty">{t("emptyInbox")}</p> : null}
        {rows.map((row) => (
          <button className={current?.id === row.id ? "queue-row active" : "queue-row"} key={row.id} type="button" onClick={() => open(row.id)}>
            <strong>{row.title || row.agent_name}</strong>
            <ContactLine visitor={row.escalation_contact} />
            <div>{tab === "whatsapp" ? null : tab === "calls" ? t("fromVoice") : `${t("waiting")} ${Math.round((row.waiting_seconds || 0) / 60)}m`}</div>
          </button>
        ))}
      </aside>
      <section className="thread">
        {current ? (
          <>
            <div className="thread-head inbox-head">
              <strong dir="auto">{current.channel === "voice" ? <>{t("fromVoice")} · <bdi dir="ltr">{current.title}</bdi></> : current.title || current.agent_name}</strong>
              {readOnly ? null : <div className="inbox-actions">
                <ActionButton success={t("done")} action={() => press(`/conversations/${current.id}/claim`)}>{t("claim")}</ActionButton>
                <ActionButton success={t("done")} action={() => press(`/conversations/${current.id}/release`)}>{t("release")}</ActionButton>
                {voiceCall ? null : <ActionButton success={t("done")} action={() => press(`/conversations/${current.id}/return-to-agent`)}>{t("returnAgent")}</ActionButton>}
                {voiceCall ? null : <ActionButton success="" action={suggest}>{t("suggest")}</ActionButton>}
                <ActionButton className="danger" success={t("done")} action={() => press(`/conversations/${current.id}/close`)}>{t("close")}</ActionButton>
              </div>}
            </div>
            {shared && current.channel === "whatsapp" ? <ContactSwitches conversationId={current.id} /> : null}
            {current.escalation_contact ? <div className="banner"><ContactLine visitor={current.escalation_contact} /></div> : null}
            {current.escalation_summary ? <div className="banner" dir="auto">{current.escalation_summary}</div> : null}
            <div className="messages">
              {lines.map((message) => {
                if (message.type === "changes") return <ChangesCard key={message.id} message={{ ...message, content: message.content as Record<string, unknown> }} onDecided={() => refresh(current.id)} />;
                if (message.type === "event") return <div key={message.id} className="inbox-event" dir="auto">{eventLine(message, current.id)}</div>;
                const kind = message.type === "note" ? "note" : message.role === "staff" ? "team" : message.role === "model" ? "agent" : "visitor";
                return (
                  <div key={message.id} className={"inbox-msg " + kind}>
                    <small>{kind === "note" ? `${labels.internal} · ${speaker(message)}` : speaker(message)}</small>
                    <div className="inbox-text" dir="auto">{kind === "agent" ? <div className="md"><Markdown text={message.content.text || ""} /></div> : message.content.text}</div>
                  </div>
                );
              })}
              <div ref={bottom} />
            </div>
            {error ? <p className="error">{error}</p> : null}
            {readOnly ? null : <div className="inbox-compose">
              <div className="tabs">
                {(voiceCall ? (["note"] as const) : (["reply", "note"] as const)).map((name) => (
                  <button key={name} type="button" className={composing === name ? "active" : ""} aria-pressed={composing === name} onClick={() => setMode(name)}>{t(name)}</button>
                ))}
              </div>
              <form className={"inbox-input " + composing} onSubmit={send}>
                <textarea
                  rows={Math.min(6, draft.split("\n").length)}
                  dir="auto"
                  placeholder={t(composing)}
                  value={draft}
                  onChange={(event) => setDraft(event.target.value)}
                  onKeyDown={(event: KeyboardEvent<HTMLTextAreaElement>) => {
                    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                      event.preventDefault();
                      event.currentTarget.form?.requestSubmit();
                    }
                  }}
                />
                <button className="send" type="submit" disabled={!draft.trim()} aria-label={t("send")} title={t("send")}>↑</button>
              </form>
            </div>}
          </>
        ) : <p className="empty">{t("pickConversation")}</p>}
        {!current && error ? <p className="error">{error}</p> : null}
      </section>
    </div>
  );
}
