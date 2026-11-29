import { FormEvent, KeyboardEvent, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";

interface Agent { name: string; title: string; description: string }
interface Thread { id: string; agent_name: string; title: string; handled_by: string; updated_at: string }
interface Msg { id: string; role: string; type: string; content: Record<string, unknown> }
interface OpenThread {
  handled_by: string;
  messages: Msg[];
  approvals: { id: string; status: string; summary: string }[];
}

export function Chat({ embedded = false }: { embedded?: boolean }) {
  const { t } = useI18n();
  const [agents, setAgents] = useState<Agent[]>([]);
  const [agent, setAgent] = useState("");
  const [threads, setThreads] = useState<Thread[]>([]);
  const [current, setCurrent] = useState("");
  const [open, setOpen] = useState<OpenThread | null>(null);
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [showSteps, setShowSteps] = useState(false);
  const [sending, setSending] = useState(false);
  const [pending, setPending] = useState("");
  const [pane, setPane] = useState<"list" | "thread">(() => (window.matchMedia("(max-width: 800px)").matches ? "list" : "thread"));
  const bottom = useRef<HTMLDivElement>(null);

  function loadThreads() {
    api<Thread[]>("/staff/conversations?q=").then(setThreads).catch((reason: Error) => setError(reason.message));
  }

  function remember(id: string) {
    if (!embedded && id) localStorage.setItem("staff-chat", id);
  }

  useEffect(() => {
    Promise.all([
      api<Agent[]>("/staff/agents"),
      api<Thread[]>("/staff/conversations?q="),
    ]).then(([rows, chats]) => {
      setAgents(rows);
      setThreads(chats);
      const saved = embedded ? "" : localStorage.getItem("staff-chat") || "";
      const match = chats.find((item) => item.id === saved) || chats[0];
      if (match) {
        setCurrent(match.id);
        setAgent(match.agent_name);
        remember(match.id);
      } else {
        setAgent(rows.find((item) => item.name === "office-assistant")?.name || rows[0]?.name || "");
      }
    }).catch((reason: Error) => setError(reason.message));
  }, []);

  useEffect(() => {
    if (!current) return;
    const load = () => api<OpenThread>(`/staff/conversations/${current}/messages`).then(setOpen).catch(() => undefined);
    load();
    const timer = window.setInterval(load, 4000);
    return () => window.clearInterval(timer);
  }, [current]);

  async function send(event: FormEvent) {
    event.preventDefault();
    const value = text.trim();
    const speaking = threads.find((item) => item.id === current)?.agent_name || agent;
    if (!value || !speaking) return;
    setText("");
    setError("");
    setPending(value);
    setSending(true);
    let id = current;
    try {
      if (!id) {
        const created = await api<{ id: string }>("/staff/conversations", { method: "POST", body: JSON.stringify({ agent_name: speaking }) });
        id = created.id;
        setCurrent(id);
        remember(id);
      }
      const file = (document.getElementById("file") as HTMLInputElement).files?.[0];
      const documents = file ? [await readFile(file)] : [];
      (document.getElementById("file") as HTMLInputElement).value = "";
      await api(`/staff/conversations/${id}/messages`, {
        method: "POST",
        body: JSON.stringify({ agent_name: speaking, message: value, documents }),
      });
      loadThreads();
      setOpen(await api<OpenThread>(`/staff/conversations/${id}/messages`));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Request failed");
      if (id) setOpen(await api<OpenThread>(`/staff/conversations/${id}/messages`).catch(() => null));
    } finally {
      setSending(false);
      setPending("");
    }
  }

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end" });
  }, [open, pending, sending]);

  const steps = (open?.messages || []).filter((message) => message.type === "function_call" || message.type === "function_response" || message.type === "delegation");
  const threadAgent = threads.find((item) => item.id === current)?.agent_name || agent;
  const speakerTitle = agents.find((item) => item.name === threadAgent)?.title || t("agent");

  function speaker(role: string) {
    if (role === "user") return t("you");
    if (role === "staff") return t("team");
    return speakerTitle;
  }

  function selectThread(thread: Thread) {
    setCurrent(thread.id);
    setAgent(thread.agent_name);
    setOpen(null);
    setPane("thread");
    remember(thread.id);
  }

  function startChat() {
    setCurrent("");
    setOpen(null);
    setPane("thread");
    setAgent(agents.find((item) => item.name === "office-assistant")?.name || agent);
    if (!embedded) localStorage.removeItem("staff-chat");
  }

  return (
    <div className={embedded ? "panel" : "chat-app pane-" + pane}>
      {embedded ? null : (
        <aside className="chat-history">
          <button className="chat-new" type="button" onClick={startChat}>
            <ComposeIcon />
            {t("newChat")}
          </button>
          {threads.map((thread) => (
            <button className={thread.id === current ? "chat-row active" : "chat-row"} key={thread.id} type="button" onClick={() => selectThread(thread)}>
              <strong>{thread.title || agents.find((item) => item.name === thread.agent_name)?.title || thread.agent_name}</strong>
              <time>{age(thread.updated_at)}</time>
            </button>
          ))}
        </aside>
      )}
      <section className="chat-stage">
        <div className="chat-column">
          {embedded ? null : <button className="chat-back" type="button" onClick={() => setPane("list")}>{t("threads")}</button>}
          {open?.handled_by === "human" ? <div className="banner">{t("banner")}</div> : null}
          <div className="messages">
            {(open?.messages || []).filter((message) => message.type === "text" || message.type === "event" || message.type === "notice").map((message) => (
              <div key={message.id} className={"bubble " + message.role} dir="auto">
                {message.role === "staff" ? <small>{speaker(message.role)}</small> : null}
                <div>{String(message.content.text || "")}</div>
              </div>
            ))}
            {pending ? (
              <div className="bubble user" dir="auto">
                <div>{pending}</div>
              </div>
            ) : null}
            {sending ? <div className="status" role="status">{speakerTitle} {t("working")}</div> : null}
            {(open?.approvals || []).map((item) => <div key={item.id} className="banner">{item.summary} · {item.status}</div>)}
            <div ref={bottom} />
          </div>
          {steps.length ? (
            <div className="steps">
              <button className="ghost" type="button" onClick={() => setShowSteps(!showSteps)}>{t("steps")}</button>
              {showSteps ? steps.map((step) => <pre key={step.id}>{step.type}: {JSON.stringify(step.content)}</pre>) : null}
            </div>
          ) : null}
          {error ? <p className="error">{error}</p> : null}
          <form className="composer" onSubmit={send}>
            <input id="file" type="file" hidden />
            <button className="plus" type="button" aria-label="Attach" onClick={() => document.getElementById("file")?.click()}>+</button>
            <textarea
              rows={1}
              placeholder={current ? t("followUp") : t("placeholder")}
              value={text}
              disabled={sending}
              onChange={(event) => setText(event.target.value)}
              onKeyDown={(event: KeyboardEvent<HTMLTextAreaElement>) => {
                if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  event.currentTarget.form?.requestSubmit();
                }
              }}
            />
            <select className="agent-chip" aria-label={t("agent")} value={threadAgent} disabled={Boolean(current) || sending} onChange={(event) => setAgent(event.target.value)}>
              {agents.map((item) => <option key={item.name} value={item.name}>{item.title}</option>)}
            </select>
            {text.trim() ? <button className="send" type="submit" disabled={sending} aria-label={t("send")}>↑</button> : null}
          </form>
        </div>
      </section>
    </div>
  );
}

function age(iso: string) {
  const then = new Date(iso).getTime();
  if (!Number.isFinite(then)) return "";
  const minutes = Math.max(0, Date.now() - then) / 60000;
  if (minutes < 1) return "now";
  if (minutes < 60) return `${Math.floor(minutes)}m`;
  const hours = minutes / 60;
  if (hours < 24) return `${Math.floor(hours)}h`;
  const days = hours / 24;
  if (days < 14) return `${Math.floor(days)}d`;
  const weeks = days / 7;
  if (weeks < 8) return `${Math.floor(weeks)}w`;
  return new Date(iso).toLocaleDateString();
}

function ComposeIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 16 16" aria-hidden="true">
      <path d="M11.4 1.9a1.5 1.5 0 0 1 2.1 2.1L5.4 12.1 2.2 13.2l1.1-3.2 8.1-8.1Z" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" />
      <path d="M10.2 3.1 12.3 5.2" fill="none" stroke="currentColor" strokeWidth="1.3" />
    </svg>
  );
}

function readFile(file: File) {
  return new Promise<{ name: string; mime_type: string; data_base64: string }>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const data = String(reader.result || "");
      const comma = data.indexOf(",");
      resolve({ name: file.name, mime_type: file.type || "application/octet-stream", data_base64: data.slice(comma + 1) });
    };
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}
