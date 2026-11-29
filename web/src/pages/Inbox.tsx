import { FormEvent, useEffect, useState } from "react";
import { api, Me } from "../api";
import { useI18n } from "../i18n";
import { useOutletContext, useSearchParams } from "react-router-dom";

interface Item {
  id: string;
  title: string | null;
  agent_name: string;
  escalation_summary: string | null;
  waiting_seconds: number | null;
  assigned_to: string | null;
}
interface Detail {
  id: string;
  escalation_summary: string | null;
  messages: { id: string; role: string; type: string; content: { text?: string; author_name?: string } }[];
}

export function Inbox() {
  const { t } = useI18n();
  const me = useOutletContext<Me>();
  const [tab, setTab] = useState("unassigned");
  const [rows, setRows] = useState<Item[]>([]);
  const [current, setCurrent] = useState<Detail | null>(null);
  const [text, setText] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [params] = useSearchParams();
  const requested = params.get("conversation") || "";

  function load() {
    api<Item[]>("/inbox").then((items) => {
      setRows(items.filter((item) => {
        if (tab === "mine") return item.assigned_to === me.user.id;
        if (tab === "unassigned") return !item.assigned_to;
        return true;
      }));
    }).catch((reason: Error) => setError(reason.message));
  }
  useEffect(() => {
    load();
    const timer = window.setInterval(load, 10000);
    return () => window.clearInterval(timer);
  }, [tab, me.user.id]);

  useEffect(() => {
    if (!requested) return;
    setTab("all");
    open(requested);
  }, [requested]);

  function open(id: string) {
    api<Detail>(`/conversations/${id}`).then(setCurrent).catch((reason: Error) => setError(reason.message));
  }
  function act(path: string, body?: unknown) {
    if (!current) return;
    api(path, { method: "POST", body: body ? JSON.stringify(body) : "{}" })
      .then(() => open(current.id))
      .then(load)
      .catch((reason: Error) => setError(reason.message));
  }

  function reply(event: FormEvent) {
    event.preventDefault();
    act(`/conversations/${current?.id}/reply`, { text });
    setText("");
  }

  return (
    <div className="panel inbox">
      <aside className="list">
        <div className="tabs">
          {(["unassigned", "mine", "all"] as const).map((name) => (
            <button key={name} type="button" className={tab === name ? "active" : ""} onClick={() => setTab(name)}>{t(name)}</button>
          ))}
        </div>
        {rows.length === 0 ? <p className="empty">{t("emptyInbox")}</p> : null}
        {rows.map((row) => (
          <button className={current?.id === row.id ? "queue-row active" : "queue-row"} key={row.id} type="button" onClick={() => open(row.id)}>
            <strong>{row.title || row.agent_name}</strong>
            <div>{t("waiting")} {Math.round((row.waiting_seconds || 0) / 60)}m</div>
          </button>
        ))}
      </aside>
      <section className="thread">
        {current ? (
          <>
            <div className="banner">{current.escalation_summary}</div>
            <div className="messages">
              {current.messages.filter((message) => message.type === "text" || message.type === "event" || message.type === "note").map((message) => (
                <div key={message.id} className={"bubble " + message.role} dir="auto">
                  <small>{message.type === "note" ? t("note") : message.content.author_name || message.role}</small>
                  <div>{message.content.text}</div>
                </div>
              ))}
            </div>
            <div className="row toolbar">
              <button type="button" onClick={() => act(`/conversations/${current.id}/claim`)}>{t("claim")}</button>
              <button className="ghost" type="button" onClick={() => act(`/conversations/${current.id}/release`)}>{t("release")}</button>
              <button className="ghost" type="button" onClick={() => act(`/conversations/${current.id}/return-to-agent`)}>{t("returnAgent")}</button>
              <button className="danger" type="button" onClick={() => act(`/conversations/${current.id}/close`)}>{t("close")}</button>
              <button className="ghost" type="button" onClick={() => api<{ text: string }>(`/conversations/${current.id}/suggest-reply`, { method: "POST" }).then((result) => setText(result.text)).catch((reason: Error) => setError(reason.message))}>{t("suggest")}</button>
            </div>
            <form className="composer" onSubmit={reply}>
              <textarea rows={2} placeholder={t("reply")} value={text} onChange={(event) => setText(event.target.value)} />
              <button type="submit">{t("send")}</button>
            </form>
            <form className="composer" onSubmit={(event) => { event.preventDefault(); act(`/conversations/${current.id}/note`, { text: note }); setNote(""); }}>
              <input placeholder={t("note")} value={note} onChange={(event) => setNote(event.target.value)} />
              <button type="submit">{t("note")}</button>
            </form>
          </>
        ) : <p className="empty">{t("pickConversation")}</p>}
        {error ? <p className="error">{error}</p> : null}
      </section>
    </div>
  );
}
