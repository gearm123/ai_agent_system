import { ActionButton, notify } from "../ui";
import { DragEvent, FormEvent, KeyboardEvent,ReactNode, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useI18n } from "../i18n";
import { Markdown } from "../Markdown";

interface Agent { name: string; title: string; description: string }
interface Thread { id: string; agent_name: string; title: string; handled_by: string; updated_at: string; channel?: string }
interface ApprovalLine { id: string; status: string; summary: string; method?: string; path?: string; note?: string; can_decide?: boolean; action?: string }
interface Msg { id: string; role: string; type: string; content: Record<string, unknown> }
interface Run { text: string; files: string[]; asked: number; stopping?: boolean }
interface OpenThread {
  id?: string;
  running?: boolean;
  stopping?: boolean;
  handled_by: string;
  agent_name?: string;
  /** A dating match's chat: the coach's messages can be made its draft. */
  match?: boolean;
  messages: Msg[];
  approvals: ApprovalLine[];
}

const MAX_FILES = 5;
const MAX_FILE_BYTES = 20 * 1024 * 1024;
const ATTACH_TEXT = {
  en: { drop: "Drop files to attach", remove: "Remove", tooBig: "is over 20 MB and was not attached.", tooMany: "was not attached. The limit is 5 files." },
  he: { drop: "שחררו קבצים כדי לצרף", remove: "הסרה", tooBig: "גדול מ-20MB ולא צורף.", tooMany: "לא צורף. אפשר לצרף עד 5 קבצים." },
};

/** Set when the chat is in a side panel (the Office task pane), which has no window.confirm and decides approvals in the staff app. */
export interface PanelOptions {
  confirm: (text: string) => Promise<boolean>;
  approvalLink: (id: string) => ReactNode;
  /** What this host can do, sent with each message so the server offers its client tools. */
  client: () => object;
  /** Every poll of the open chat: the pane picks up the actions waiting for it. */
  onThread: (data: object) => void;
  /** Whether Approve and Reject are offered in the pane for this action. */
  decidesHere: (action: string) => boolean;
}

export function Chat({ embedded = false, panel }: { embedded?: boolean; panel?: PanelOptions }) {
  const { t, lang } = useI18n();
  const attachText = ATTACH_TEXT[lang];
  const [files, setFiles] = useState<File[]>([]);
  const [fileErrors, setFileErrors] = useState<string[]>([]);
  const [dragging, setDragging] = useState(false);
  const [params] = useSearchParams();
  const requested = params.get("conversation") || "";
  const [agents, setAgents] = useState<Agent[]>([]);
  const [agent, setAgent] = useState("");
  const [threads, setThreads] = useState<Thread[]>([]);
  const [current, setCurrent] = useState("");
  const [open, setOpen] = useState<OpenThread | null>(null);
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [runs, setRuns] = useState<Record<string, Run>>({}); // in progress, by conversation
  const [failures, setFailures] = useState<Record<string, string>>({});
  const [activity, setActivity] = useState("");
  const runningRef = useRef(new Set<string>());
  const [switching, setSwitching] = useState(false);
  const [creating, setCreating] = useState(false);
  const [draftName, setDraftName] = useState("");
  const [pane, setPane] = useState<"list" | "thread">(() => (!embedded && !panel && window.matchMedia("(max-width: 800px)").matches ? "list" : "thread"));
  const bottom = useRef<HTMLDivElement>(null);

  const agentRef = useRef("");
  const currentRef = useRef("");
  currentRef.current = current;
  const viewKey = current || `new:${agent}`;
  const run = runs[viewKey];
  // A run this page started, or one the server reports (for example after a reload).
  const resumed = Boolean(current && open?.id === current && open.running);
  const sending = Boolean(run) || resumed;
  const stopping = sending && Boolean(run?.stopping || (resumed && open?.stopping));
  const pending = run && userCount(open) <= run.asked ? run.text : "";

  function savedChat(name: string) {
    if (embedded || !name) return "";
    try {
      const map = JSON.parse(localStorage.getItem("staff-chats") || "{}") as Record<string, string>;
      return map[name] || "";
    } catch {
      return "";
    }
  }

  function remember(id: string, name: string) {
    if (embedded || !id || !name) return;
    localStorage.setItem("staff-chat", id);
    localStorage.setItem("staff-agent", name);
    let map: Record<string, string> = {};
    try { map = JSON.parse(localStorage.getItem("staff-chats") || "{}"); } catch { map = {}; }
    map[name] = id;
    localStorage.setItem("staff-chats", JSON.stringify(map));
  }

  function forget(id: string) {
    if (embedded) return;
    if (localStorage.getItem("staff-chat") === id) localStorage.removeItem("staff-chat");
    let map: Record<string, string> = {};
    try { map = JSON.parse(localStorage.getItem("staff-chats") || "{}"); } catch { map = {}; }
    for (const key of Object.keys(map)) {
      if (map[key] === id) delete map[key];
    }
    localStorage.setItem("staff-chats", JSON.stringify(map));
  }

  async function loadThreads(name: string) {
    const rows = await api<Thread[]>(`/staff/conversations?agent=${encodeURIComponent(name)}`);
    if (agentRef.current === name) setThreads(rows);
    return rows;
  }

  useEffect(() => {
    let cancel = false;
    api<Agent[]>("/staff/agents").then(async (rows) => {
      if (cancel) return;
      setAgents(rows);
      const stored = embedded ? "" : localStorage.getItem("staff-agent") || "";
      let name = rows.find((item) => item.name === stored)?.name || "";
      const savedId = embedded ? "" : localStorage.getItem("staff-chat") || "";
      if (!name && savedId) {
        const recent = await api<Thread[]>("/staff/conversations?q=");
        const match = recent.find((item) => item.id === savedId);
        if (match && rows.some((item) => item.name === match.agent_name)) name = match.agent_name;
      }
      name = name || rows.find((item) => item.name === "office-assistant")?.name || rows[0]?.name || "";
      if (cancel || !name) return;
      agentRef.current = name;
      setAgent(name);
      if (!embedded) localStorage.setItem("staff-agent", name);
      const chats = await api<Thread[]>(`/staff/conversations?agent=${encodeURIComponent(name)}`);
      if (cancel || agentRef.current !== name) return;
      setThreads(chats);
      if (requested) return;
      const picked = chats.find((item) => item.id === (savedChat(name) || savedId)) || chats[0];
      if (picked) {
        setCurrent(picked.id);
        remember(picked.id, name);
      }
    }).catch((reason: Error) => setError(reason.message));
    return () => { cancel = true; };
  }, [requested]);

  useEffect(() => {
    if (!requested) return;
    api<OpenThread>(`/staff/conversations/${requested}/messages`).then((data) => {
      const name = data.agent_name || "";
      if (name) {
        agentRef.current = name;
        setAgent(name);
        remember(requested, name);
        loadThreads(name).catch(() => undefined);
      }
      setCurrent(requested);
      setOpen(data);
      setPane("thread");
    }).catch(() => undefined);
  }, [requested]);

  useEffect(() => {
    if (!current) return;
    let stop = false;
    const load = () => {
      api<OpenThread>(`/staff/conversations/${current}/messages`).then((data) => {
        if (stop) return;
        setOpen(data);
        panel?.onThread(data);
        if (sending) setActivity(actionLabel(data.messages, t, agents));
      }).catch(() => undefined);
    };
    load();
    const timer = window.setInterval(load, sending ? 700 : 4000);
    return () => {
      stop = true;
      window.clearInterval(timer);
      setActivity("");
    };
  }, [sending, current, agents, t]);

  useEffect(() => {
    setDraftName(threads.find((item) => item.id === current)?.title || "");
  }, [current]);

  async function applyName(id: string, value: string) {
    const title = chatTitle(value);
    setThreads((rows) => rows.map((item) => (item.id === id ? { ...item, title } : item)));
    await api(`/staff/conversations/${id}`, { method: "PATCH", body: JSON.stringify({ title }) });
  }

  function addFiles(added: File[]) {
    const next = [...files];
    const problems: string[] = [];
    for (const file of added) {
      if (file.size > MAX_FILE_BYTES) problems.push(`${file.name} ${attachText.tooBig}`);
      else if (next.length >= MAX_FILES) problems.push(`${file.name} ${attachText.tooMany}`);
      else next.push(file);
    }
    setFiles(next);
    setFileErrors(problems);
  }

  function dragFiles(event: DragEvent<HTMLElement>) {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    setDragging(true);
  }

  async function send(event: FormEvent) {
    event.preventDefault();
    const value = text.trim();
    const speaking = agentRef.current || agent;
    let id = current;
    let key = id || `new:${speaking}`;
    if (!value || !speaking || switching || resumed || runningRef.current.has(key)) return;
    setText("");
    setError("");
    const attached = files;
    setFiles([]);
    setFileErrors([]);
    setActivity("");
    const started: Run = { text: value, files: attached.map((file) => file.name), asked: userCount(open) };
    runningRef.current.add(key);
    setRuns((all) => ({ ...all, [key]: started }));
    setFailures((all) => without(all, key));
    try {
      if (!id) {
        const created = await api<{ id: string }>("/staff/conversations", { method: "POST", body: JSON.stringify({ agent_name: speaking }) });
        id = created.id;
        const from = key;
        key = id;
        runningRef.current.delete(from);
        runningRef.current.add(id);
        setRuns((all) => ({ ...without(all, from), [created.id]: started }));
        if (!currentRef.current && agentRef.current === speaking) {
          currentRef.current = id;
          setCurrent(id);
          remember(id, speaking);
        }
      }
      const awaitingFirst = !(open?.messages || []).some((message) => message.role === "user");
      if (awaitingFirst) await applyName(id, draftName);
      const title = chatTitle(value);
      if (agentRef.current === speaking) setThreads((rows) => {
        const existing = rows.find((item) => item.id === id);
        if (existing?.title) return rows;
        const named = { id, agent_name: speaking, title, handled_by: "agent", updated_at: new Date().toISOString() };
        if (!existing) return [named, ...rows];
        return rows.map((item) => (item.id === id ? { ...item, title, updated_at: named.updated_at } : item));
      });
      const documents = await Promise.all(attached.map(readFile));
      await api(`/staff/conversations/${id}/messages`, {
        method: "POST",
        body: JSON.stringify({ agent_name: speaking, message: value, documents, ...(panel ? { client: panel.client() } : {}) }),
      });
      loadThreads(speaking);
      const done = await api<OpenThread>(`/staff/conversations/${id}/messages`);
      if (currentRef.current === id) setOpen(done);
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : "Request failed";
      setFailures((all) => ({ ...all, [key]: message }));
      const after = id ? await api<OpenThread>(`/staff/conversations/${id}/messages`).catch(() => null) : null;
      if (after && currentRef.current === id) setOpen(after);
    } finally {
      runningRef.current.delete(key);
      setRuns((all) => without(all, key));
    }
  }

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end" });
  }, [current, open?.messages.length, pending, sending]);

  const speakerTitle = agents.find((item) => item.name === agent)?.title || t("agent");

  function speaker(role: string) {
    if (role === "user") return t("you");
    if (role === "staff") return t("team");
    return speakerTitle;
  }

  async function stopRun() {
    const id = current;
    if (!id || !sending) return;
    const mark = (value: boolean) => {
      setRuns((all) => (all[id] ? { ...all, [id]: { ...all[id], stopping: value } } : all));
      setOpen((thread) => (thread?.id === id ? { ...thread, stopping: value } : thread));
    };
    mark(true);
    try {
      // The server may not have created the run yet, so ask until it takes the request or the run ends.
      do {
        const answer = await api<{ stopping: boolean }>(`/staff/conversations/${id}/stop`, { method: "POST" });
        if (answer.stopping) return;
        await new Promise((resolve) => window.setTimeout(resolve, 500));
      } while (runningRef.current.has(id));
    } catch (reason) {
      mark(false);
      setError(reason instanceof Error ? reason.message : "Request failed");
    }
  }

  function selectThread(thread: Thread) {
    agentRef.current = thread.agent_name;
    currentRef.current = thread.id;
    setError("");
    setAgent(thread.agent_name);
    setCurrent(thread.id);
    setOpen(null);
    setPane("thread");
    remember(thread.id, thread.agent_name);
  }

  async function chooseAgent(name: string) {
    if (!name || name === agentRef.current) return;
    agentRef.current = name;
    setAgent(name);
    if (!embedded) localStorage.setItem("staff-agent", name);
    setCurrent("");
    setOpen(null);
    setPane("thread");
    setSwitching(true);
    setError("");
    try {
      const rows = await loadThreads(name);
      if (agentRef.current !== name) return;
      const picked = rows.find((item) => item.id === savedChat(name)) || rows[0];
      if (picked) {
        setCurrent(picked.id);
        remember(picked.id, name);
      } else if (!embedded) {
        localStorage.removeItem("staff-chat");
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Request failed");
    } finally {
      if (agentRef.current === name) setSwitching(false);
    }
  }

  async function startChat() {
    const name = agentRef.current || agent;
    if (!name || creating) return;
    const openAlready = !sending && threads.some((item) => item.id === current && !item.title);
    const awaitingFirst = !(open?.messages || []).some((message) => message.role === "user");
    if (openAlready && awaitingFirst) {
      const chosen = chatTitle(draftName);
      if (!chosen) {
        setPane("thread");
        return;
      }
      await applyName(current, chosen);
    }
    setCreating(true);
    setError("");
    try {
      const created = await api<{ id: string }>("/staff/conversations", { method: "POST", body: JSON.stringify({ agent_name: name }) });
      const thread: Thread = {
        id: created.id,
        agent_name: name,
        title: "",
        handled_by: "agent",
        updated_at: new Date().toISOString(),
      };
      setThreads((rows) => [thread, ...rows.filter((item) => item.id !== created.id)]);
      setCurrent(created.id);
      setOpen({ handled_by: "agent", messages: [], approvals: [] });
      setPane("thread");
      remember(created.id, name);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Request failed");
    } finally {
      setCreating(false);
    }
  }

  async function removeThread(id: string) {
    if (!(panel ? await panel.confirm(t("confirmDelete")) : window.confirm(t("confirmDelete")))) return;
    setError("");
    try {
      await api(`/staff/conversations/${id}`, { method: "DELETE" });
      const next = threads.filter((item) => item.id !== id);
      setThreads(next);
      forget(id);
      if (current === id) {
        const fallback = next[0];
        if (fallback) selectThread(fallback);
        else startChat();
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Request failed");
    }
  }

  async function clearChats() {
    if (!threads.length || !(panel ? await panel.confirm(t("confirmClear")) : window.confirm(t("confirmClear")))) return;
    setError("");
    try {
      await api("/staff/conversations", { method: "DELETE" });
      setThreads([]);
      startChat();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Request failed");
    }
  }

  return (
    <div className={"chat-app pane-" + pane + (embedded ? " embedded" : "") + (panel ? " narrow" : "")}>
      {(
        <aside className="chat-history">
          <button className="chat-new" type="button" onClick={startChat} disabled={creating}>
            <ComposeIcon />
            {t("newChat")}
          </button>
          {threads.length ? (
            <button className="chat-clear" type="button" onClick={clearChats}>{t("clearChats")}</button>
          ) : null}
          {threads.map((thread) => (
            <div className={thread.id === current ? "chat-row active" : "chat-row"} key={thread.id}>
              <button className="chat-open" type="button" onClick={() => selectThread(thread)}>
                <strong>{thread.title || t("newChat")}</strong>
                <time>{thread.channel === "slack" ? `${t("fromSlack")} · ` : thread.channel === "teams" ? `${t("fromTeams")} · ` : ""}{age(thread.updated_at)}</time>
              </button>
              <button className="chat-delete" type="button" aria-label={t("deleteChat")} onClick={() => removeThread(thread.id)}>×</button>
            </div>
          ))}
        </aside>
      )}
      <section
        className="chat-stage"
        onDragEnter={dragFiles}
        onDragOver={dragFiles}
        onDragLeave={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
        }}
        onDrop={(event) => {
          if (!event.dataTransfer.types.includes("Files")) return;
          event.preventDefault();
          setDragging(false);
          addFiles(Array.from(event.dataTransfer.files));
        }}
      >
        {dragging ? <div className="drop-overlay">{attachText.drop}</div> : null}
        <div className="chat-column">
          <div className="chat-toolbar">
<button className="chat-back" type="button" onClick={() => setPane("list")}>{t("threads")}</button>
            {embedded ? null : <select className="chat-agent" aria-label={t("agent")} value={agent} disabled={!agent || switching} onChange={(event) => chooseAgent(event.target.value)}>
              {agents.map((item) => <option key={item.name} value={item.name}>{item.title}</option>)}
            </select>}
            {current && open && !(open.messages || []).some((message) => message.role === "user") && !pending ? (
              <input
                className="chat-name"
                aria-label={t("chatName")}
                placeholder={t("chatName")}
                value={draftName}
                maxLength={200}
                disabled={sending || switching}
                onChange={(event) => {
                  const value = event.target.value;
                  setDraftName(value);
                  const title = chatTitle(value);
                  setThreads((rows) => rows.map((item) => (item.id === current ? { ...item, title } : item)));
                }}
                onBlur={() => {
                  if (current) applyName(current, draftName).catch((reason: Error) => setError(reason.message));
                }}
                onKeyDown={(event: KeyboardEvent<HTMLInputElement>) => {
                  if (event.key === "Enter") {
                    event.preventDefault();
                    event.currentTarget.blur();
                  }
                }}
              />
            ) : null}
          </div>
          {open?.handled_by === "human" ? <div className="banner">{t("banner")}</div> : null}
          <div className="messages">
            {(open?.messages || []).filter((message) => !message.content.internal && (message.type === "text" || message.type === "event" || message.type === "notice" || message.type === "changes")).map((message) => (
              message.type === "changes" ? <ChangesCard key={message.id} client={panel?.client} message={message} onDecided={(content) => setOpen((thread) => thread && { ...thread, messages: thread.messages.map((item) => (item.id === message.id ? { ...item, content } : item)) })} /> :
              message.content.approval ? <ApprovalNote key={message.id} item={message.content.approval as ApprovalLine} link={panel?.approvalLink((message.content.approval as ApprovalLine).id)} /> :
              <div key={message.id} className={"bubble " + message.role + (message.type === "text" ? "" : " " + message.type)} dir="auto">
                {message.role === "staff" ? <small>{speaker(message.role)}</small> : null}
                <div className="md">{message.role === "user" || message.role === "staff" || message.type !== "text" ? String(message.content.text || "") : <Markdown text={String(message.content.text || "")} />}</div>
                {open?.match && message.role === "model" && message.type === "text" && isMessage(String(message.content.text || "")) ? (
                  <ActionButton className="secondary" success={t("usedAsDraft")} action={() => api("/staff/drafts/use", { method: "POST", body: JSON.stringify({ conversation_id: open.id, message_id: message.id }) })}>{t("useAsDraft")}</ActionButton>
                ) : null}
                {message.role === "user" ? <SentFiles names={((message.content.documents || []) as { name: string }[]).map((item) => item.name)} /> : null}
              </div>
            ))}
            {pending ? (
              <div className="bubble user" dir="auto">
                <div>{pending}</div>
                <SentFiles names={run?.files || []} />
              </div>
            ) : null}
            {sending ? <Thinking label={stopping ? t("stopping") : activity || t("thinking")} /> : null}
            {(open?.approvals || []).filter((item) => !(open?.messages || []).some((message) => {
              const shown = message.content.approval as ApprovalLine | undefined;
              return shown?.id === item.id && shown.status === item.status;
            })).map((item) => <ApprovalNote key={item.id} item={item} link={panel?.approvalLink(item.id)} onDecided={item.can_decide && (!panel || panel.decidesHere(item.action || "")) ? (status) => setOpen((thread) => thread && { ...thread, approvals: thread.approvals.map((row) => (row.id === item.id ? { ...row, status, can_decide: false } : row)) }) : undefined} />)}
            <div ref={bottom} />
          </div>
          {error || failures[viewKey] ? <p className="error">{error || failures[viewKey]}</p> : null}
          {fileErrors.map((problem, index) => <p className="error" role="alert" dir="auto" key={index}>{problem}</p>)}
          {files.length ? (
            <div className="file-chips">
              {files.map((file, index) => (
                <span className="file-chip" key={index}>
                  <bdi>{file.name}</bdi>
                  <small dir="ltr">{fileSize(file.size)}</small>
                  <button type="button" aria-label={`${attachText.remove} ${file.name}`} onClick={() => { setFiles(files.filter((item) => item !== file)); setFileErrors([]); }}>✕</button>
                </span>
              ))}
            </div>
          ) : null}
          <form className="composer" onSubmit={send}>
            <input id="file" type="file" multiple hidden onChange={(event) => { addFiles(Array.from(event.target.files || [])); event.target.value = ""; }} />
            <button className="plus" type="button" aria-label="Attach" onClick={() => document.getElementById("file")?.click()}>+</button>
            <textarea
              rows={1}
              placeholder={threads.some((item) => item.id === current && item.title) ? t("followUp") : t("placeholder")}
              value={text}
              disabled={switching}
              onChange={(event) => setText(event.target.value)}
              onKeyDown={(event: KeyboardEvent<HTMLTextAreaElement>) => {
                if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  event.currentTarget.form?.requestSubmit();
                }
              }}
            />
            {sending ? (
              <button key="stop" className="send" type="button" onClick={stopRun} disabled={!current || stopping} aria-label={t("stop")} title={t("stop")}>
                <StopIcon />
              </button>
            ) : text.trim() ? <button key="send" className="send" type="submit" disabled={switching} aria-label={t("send")}>↑</button> : null}
          </form>
        </div>
      </section>
    </div>
  );
}

const CHANGE_OUTCOMES = { accepted: "changeAccepted", reverted: "changeReverted", conflict: "changeConflict", cant_undo: "changeCantUndo", failed: "changeFailed" } as const;
interface ChangeLine { id: string; summary: string; reversible: boolean; outcome?: keyof typeof CHANGE_OUTCOMES; note?: string }

export function ChangesCard({ message, onDecided, client }: { message: Msg; onDecided: (content: Record<string, unknown>) => void; client?: () => object }) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const items = (message.content.items || []) as ChangeLine[];
  const decided = Boolean(message.content.decision);
  const undoable = items.some((item) => item.reversible && (!item.outcome || item.outcome === "failed"));

  async function decide(verdict: "accept" | "reject") {
    setBusy(true);
    setProblem("");
    try {
      const done = await api<{ content: Record<string, unknown> }>(`/staff/changes/${message.id}/${verdict}`, { method: "POST", ...(client ? { body: JSON.stringify({ client: client() }) } : {}) });
      onDecided(done.content);
      notify("saved", t("done"));
    } catch (reason) {
      const text = reason instanceof Error ? reason.message : "Request failed";
      setProblem(text);
      notify("error", text);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="changes-card">
      <strong>{t("changesTitle")}</strong>
      <ul>
        {items.map((item) => (
          <li key={item.id}>
            <span dir="auto">{item.summary}</span>
            {item.outcome ? <small className={"change-" + item.outcome}>{t(CHANGE_OUTCOMES[item.outcome])}</small> : null}
            {!item.outcome && !item.reversible ? <small>{t("changeCantUndo")}</small> : null}
            {item.note ? <small dir="auto">{item.note}</small> : null}
          </li>
        ))}
      </ul>
      {!decided ? (
        <div className="changes-actions">
          <button type="button" disabled={busy} onClick={() => decide("accept")}>{t("changeAccept")}</button>
          {undoable ? <button type="button" className="secondary" disabled={busy} onClick={() => decide("reject")}>{t("reject")}</button> : null}
        </div>
      ) : null}
      {problem ? <p className="error" role="alert">{problem}</p> : null}
    </div>
  );
}

const APPROVAL_STATES = { pending: "lineWaiting", approved: "lineApproved", applying: "lineApproved", executed: "lineDone", rejected: "lineRejected", failed: "lineFailed" } as const;

/** `onDecided` is given only when the server says this user may approve the pending item. */
function ApprovalNote({ item, onDecided, link }: { item: ApprovalLine; onDecided?: (status: string) => void; link?: ReactNode }) {
  const { t } = useI18n();
  const decide = async (path: "approve" | "reject", body: object) => {
    const done = await api<{ status: string }>(`/staff/approvals/${item.id}/${path}`, { method: "POST", body: JSON.stringify(body) });
    onDecided?.(done.status);
  };
  const state = APPROVAL_STATES[item.status as keyof typeof APPROVAL_STATES];
  return (
    <div className="banner" dir="auto">
      <div>{state ? t(state) : item.status}: {item.summary}</div>
      <details>
        <summary>{t("details")}</summary>
        <div dir="ltr">{[item.method, item.path, item.status].filter(Boolean).join(" · ")}</div>
        {item.note ? <div dir="auto">{item.note}</div> : null}
      </details>
      {link}
      {onDecided && item.status === "pending" ? (
        <div className="changes-actions">
          <ActionButton success={t("approvedDone")} action={() => decide("approve", { edits: {} })}>{t("approve")}</ActionButton>
          <ActionButton className="danger" success={t("rejectedDone")} action={() => decide("reject", { reason: "" })}>{t("reject")}</ActionButton>
        </div>
      ) : null}
    </div>
  );
}

function SentFiles({ names }: { names: string[] }) {
  if (!names.length) return null;
  return (
    <div className="file-chips sent">
      {names.map((name, index) => <span className="file-chip" key={index}><bdi>{name}</bdi></span>)}
    </div>
  );
}

/** The coach's tagged lines are notes to the user, never a message to send. */
function isMessage(text: string) {
  return text.trim() !== "" && !["🔔", "⏸", "✋", "✓", "📄"].some((tag) => text.trim().startsWith(tag));
}

function userCount(thread: OpenThread | null) {
  return (thread?.messages || []).filter((message) => message.role === "user").length;
}

function without<T>(map: Record<string, T>, key: string) {
  const next = { ...map };
  delete next[key];
  return next;
}

function fileSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function Thinking({ label }: { label: string }) {
  return (
    <div className="thinking" role="status" aria-live="polite">
      <span className="thinking-mark" aria-hidden="true" />
      <span className="thinking-label">{label}</span>
    </div>
  );
}

function fill(template: string, values: Record<string, string>) {
  return template.replace(/\{(\w+)\}/g, (_match, key: string) => values[key] || "");
}

function actionLabel(messages: Msg[], t: (key: "thinking" | "searching" | "searchingFor" | "checking" | "reading" | "savingNote" | "searchingNotes" | "calculating" | "passingOn" | "askingAgent" | "checkingTime" | "checkingInvoices" | "lookingUpOrder" | "lookingUpCustomer" | "lookingUpPurchase" | "summarizing" | "calendar" | "mail" | "uploads" | "website" | "files" | "source_company_records") => string, agents: Agent[]) {
  const call = pendingCall(messages);
  if (!call) return t("thinking");
  const name = String(call.content.name || "");
  const args = (call.content.args || {}) as Record<string, unknown>;
  const fixed: Record<string, "savingNote" | "searchingNotes" | "calculating" | "passingOn" | "checkingTime" | "checkingInvoices" | "lookingUpOrder" | "lookingUpCustomer" | "lookingUpPurchase" | "summarizing"> = {
    save_note: "savingNote",
    search_notes: "searchingNotes",
    calculate: "calculating",
    escalate_to_human: "passingOn",
    get_current_datetime: "checkingTime",
    get_open_invoices: "checkingInvoices",
    get_order: "lookingUpOrder",
    search_orders: "lookingUpOrder",
    get_customer: "lookingUpCustomer",
    search_customers: "lookingUpCustomer",
    get_purchase_order: "lookingUpPurchase",
    search_purchase_orders: "lookingUpPurchase",
    get_business_summary: "summarizing",
  };
  if (fixed[name]) return t(fixed[name]);
  if (name === "delegate_to_agent") {
    const who = String(args.agent_name || "");
    return fill(t("askingAgent"), { agent: agents.find((item) => item.name === who)?.title || who });
  }
  const tool = splitTool(name);
  if (!tool) return t("thinking");
  const where = tool.source ? sourceLabel(tool.source, t) : t("files");
  const what = brief(args);
  if (tool.op === "read_item" || tool.op === "read_items") return fill(t("reading"), { where });
  if (tool.op === "list_items") return fill(t("checking"), { where });
  if (what) return fill(t("searchingFor"), { where, what });
  return fill(t("searching"), { where });
}

function pendingCall(messages: Msg[]) {
  let lastUser = -1;
  messages.forEach((message, index) => {
    if (message.role === "user" && (message.type === "text" || message.type === "event")) lastUser = index;
  });
  const slice = messages.slice(lastUser + 1);
  const answered = new Set(
    slice.filter((message) => message.type === "function_response").map((message) => String(message.content.id || "")),
  );
  for (let index = slice.length - 1; index >= 0; index -= 1) {
    const message = slice[index];
    if (message.type !== "function_call") continue;
    const id = String(message.content.id || "");
    if (!id || !answered.has(id)) return message;
  }
  return null;
}

function splitTool(name: string) {
  const operations = ["search_knowledge", "search_items", "list_items", "read_items", "read_item"];
  for (const op of operations) {
    if (name === op) return { op, source: "" };
    if (name.startsWith(op + "_")) return { op, source: name.slice(op.length + 1) };
  }
  return null;
}

function sourceLabel(source: string, t: (key: "calendar" | "mail" | "uploads" | "website" | "files" | "source_company_records") => string) {
  if (source === "gmail") return "Gmail";
  if (source === "drive") return "Drive";
  if (source === "google_calendar" || source === "outlook_calendar") return t("calendar");
  if (source === "outlook_mail" || source === "email") return t("mail");
  if (source === "uploads") return t("uploads");
  if (source === "website") return t("website");
  if (source === "company_records") return t("source_company_records");
  return source;
}

function brief(args: Record<string, unknown>) {
  const author = String(args.author || "").trim();
  const query = String(args.query || "").trim();
  const text = [query, author].filter(Boolean).join(" · ");
  if (!text) return "";
  return text.length > 48 ? text.slice(0, 45) + "…" : text;
}

function chatTitle(message: string) {
  const line = message.replace(/\s+/g, " ").trim();
  return line.length > 200 ? line.slice(0, 200) : line;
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

function StopIcon() {
  return (
    <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
      <rect width="10" height="10" rx="1.5" fill="currentColor" />
    </svg>
  );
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
