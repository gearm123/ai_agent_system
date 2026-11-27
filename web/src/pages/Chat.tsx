import { FormEvent, useEffect, useState } from "react";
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
  const [query, setQuery] = useState("");
  const [current, setCurrent] = useState("");
  const [open, setOpen] = useState<OpenThread | null>(null);
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [showSteps, setShowSteps] = useState(false);

  function loadThreads(search = query) {
    api<Thread[]>(`/staff/conversations?q=${encodeURIComponent(search)}`).then(setThreads).catch((reason: Error) => setError(reason.message));
  }

  useEffect(() => {
    api<Agent[]>("/staff/agents").then((rows) => {
      setAgents(rows);
      if (rows[0]) setAgent(rows[0].name);
    }).catch((reason: Error) => setError(reason.message));
    loadThreads("");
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
    if (!value || !agent) return;
    setText("");
    let id = current;
    if (!id) {
      const created = await api<{ id: string }>("/staff/conversations", { method: "POST", body: JSON.stringify({ agent_name: agent }) });
      id = created.id;
      setCurrent(id);
    }
    const file = (document.getElementById("file") as HTMLInputElement).files?.[0];
    const documents = file ? [await readFile(file)] : [];
    (document.getElementById("file") as HTMLInputElement).value = "";
    try {
      await api(`/staff/conversations/${id}/messages`, {
        method: "POST",
        body: JSON.stringify({ agent_name: agent, message: value, documents }),
      });
      loadThreads();
      setOpen(await api<OpenThread>(`/staff/conversations/${id}/messages`));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Request failed");
    }
  }

  const steps = (open?.messages || []).filter((message) => message.type === "function_call" || message.type === "function_response" || message.type === "delegation");

  return (
    <div className="panel">
      {embedded ? null : (
        <aside className="list">
          <div className="row">
            <input placeholder={t("search")} value={query} onChange={(event) => { setQuery(event.target.value); loadThreads(event.target.value); }} />
          </div>
          <div className="row">
            <select value={agent} onChange={(event) => setAgent(event.target.value)}>
              {agents.map((item) => <option key={item.name} value={item.name}>{item.title}</option>)}
            </select>
            <button type="button" onClick={() => { setCurrent(""); setOpen(null); }}>{t("newChat")}</button>
          </div>
          {threads.map((thread) => (
            <button className="ghost" key={thread.id} type="button" onClick={() => { setCurrent(thread.id); setAgent(thread.agent_name); }}>
              <strong>{thread.title || thread.agent_name}</strong>
              <div>{new Date(thread.updated_at).toLocaleString()}</div>
            </button>
          ))}
        </aside>
      )}
      <section className="thread">
        {open?.handled_by === "human" ? <div className="banner">{t("banner")}</div> : null}
        <div className="messages">
          {(open?.messages || []).filter((message) => message.type === "text" || message.type === "event").map((message) => (
            <div key={message.id} className={"bubble " + message.role} dir="auto">
              <small>{message.role === "user" ? t("you") : message.role === "staff" ? t("team") : message.role === "event" ? "" : t("agent")}</small>
              <div>{String(message.content.text || "")}</div>
            </div>
          ))}
          {(open?.approvals || []).map((item) => <div key={item.id} className="banner">{item.summary} · {item.status}</div>)}
        </div>
        {steps.length ? (
          <div className="card">
            <button className="ghost" type="button" onClick={() => setShowSteps(!showSteps)}>{t("steps")}</button>
            {showSteps ? steps.map((step) => <pre key={step.id}>{step.type}: {JSON.stringify(step.content)}</pre>) : null}
          </div>
        ) : null}
        {error ? <p className="error">{error}</p> : null}
        <form className="composer" onSubmit={send}>
          <input id="file" type="file" hidden />
          <button className="ghost" type="button" onClick={() => document.getElementById("file")?.click()}>+</button>
          <textarea rows={2} placeholder={t("placeholder")} value={text} onChange={(event) => setText(event.target.value)} />
          <button type="submit">{t("send")}</button>
        </form>
      </section>
    </div>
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
