import { ActionButton } from "../ui";
import { useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";

interface Draft {
  id: string;
  thread_key: string;
  platform: string;
  her_name: string;
  her_last_messages: string;
  draft_text: string;
  kind: "reply" | "opener" | "your_move" | "her_move" | "let_go";
  status: "pending" | "approved" | "sending" | "not_sent" | "check";
  approved_text: string | null;
  failure_reason: string;
  mode: string;
  mode_reason: string;
}

interface Skipped {
  id: string;
  thread_key: string;
  her_name: string;
  reason: string;
  status: "skipped" | "adopt";
}

const MODES = ["Genuine", "Playful", "Warm", "Close", "Calm"];
const PLATFORMS = ["Tinder", "OkCupid", "Bumble"];

// What the runner types: line breaks and repeated spaces become single spaces.
function oneLine(text: string) {
  return text.trim().split(/\s+/).join(" ");
}

function platformName(host: string) {
  const labels = host.toLowerCase().split(".");
  return PLATFORMS.find((name) => labels.includes(name.toLowerCase())) || host;
}

export function DatingDrafts() {
  const { t } = useI18n();
  const [rows, setRows] = useState<Draft[] | null>(null);
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [skipped, setSkipped] = useState<Skipped[]>([]);
  const [error, setError] = useState("");
  const [modes, setModes] = useState<Record<string, string>>({});

  function load() {
    api<Draft[]>("/staff/drafts").then(setRows).catch((reason: Error) => setError(reason.message));
    api<Skipped[]>("/staff/skipped").then(setSkipped).catch((reason: Error) => setError(reason.message));
  }

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 10000);
    return () => window.clearInterval(timer);
  }, []);

  function decide(id: string, path: "approve" | "skip" | "end" | "retry" | "edit", body?: unknown) {
    setError("");
    return api(`/staff/drafts/${id}/${path}`, { method: "POST", body: body ? JSON.stringify(body) : undefined }).then(load);
  }

  function another(id: string, mode: string) {
    setError("");
    return api(`/staff/drafts/${id}/regenerate`, { method: "POST", body: JSON.stringify({ mode }) })
      .then(() => setEdits(({ [id]: _dropped, ...rest }) => rest))
      .then(load);
  }

  function adopt(id: string) {
    setError("");
    return api(`/staff/skipped/${id}/adopt`, { method: "POST" }).then(load);
  }

  const matches = new Map<string, Draft[]>();
  for (const row of rows || []) matches.set(row.thread_key, [...(matches.get(row.thread_key) || []), row]);

  return (
    <div className="page">
      <h2>{t("datingDrafts")}</h2>
      {error ? <p className="error">{error}</p> : null}
      {rows && rows.length === 0 ? <p className="empty">{t("emptyDrafts")}</p> : null}
      <div className="cards">
        {Array.from(matches.entries()).map(([thread, drafts]) => {
          const latest = drafts[drafts.length - 1];
          const name = [...drafts].reverse().find((row) => row.her_name)?.her_name || thread;
          return (
            <article key={thread} className="card">
              <div>
                <strong dir="auto">{name}</strong>{" "}
                {latest.platform ? <span className="pill">{platformName(latest.platform)}</span> : null}
              </div>
              {drafts.map((row) => {
                const text = edits[row.id] ?? row.draft_text;
                const sendable = row.kind === "reply" || row.kind === "opener";
                return (
                  <div key={row.id}>
                    {row.her_last_messages ? (
                      <>
                        <p>{t("herMessages")}</p>
                        <p dir="auto" style={{ whiteSpace: "pre-wrap" }}>{row.her_last_messages}</p>
                      </>
                    ) : null}
                    {row.status === "approved" || row.status === "sending" ? (
                      <>
                        <p dir="auto" style={{ whiteSpace: "pre-wrap" }}>
                          {row.status === "sending" ? t("sendingNow") : t("approvedWillSend")}: {row.approved_text ?? row.draft_text}
                        </p>
                        {row.status === "approved" ? (
                          <div className="row">
                            <ActionButton className="ghost" success={t("done")} action={() => decide(row.id, "edit", { draft_text: row.draft_text })}>{t("editWithdraw")}</ActionButton>
                          </div>
                        ) : null}
                      </>
                    ) : row.status === "not_sent" || row.status === "check" ? (
                      <>
                        <p className="error" dir="auto">{t(row.status === "check" ? "checkChat" : "notSent")}: {row.failure_reason}</p>
                        <p dir="auto" style={{ whiteSpace: "pre-wrap" }}>{row.draft_text}</p>
                        <div className="row">
                          <ActionButton success={t("approvedDone")} action={() => decide(row.id, "retry")}>{t("retry")}</ActionButton>
                          {row.status === "check" ? <ActionButton className="ghost" success={t("done")} action={() => decide(row.id, "skip")}>{t("dismiss")}</ActionButton> : null}
                        </div>
                      </>
                    ) : sendable ? (
                      <>
                        {row.mode ? <p><span className="pill">{row.mode}</span> <span dir="auto">{row.mode_reason}</span></p> : null}
                        <label>{t("draft")}
                          <textarea id={`draft-${row.id}`} dir="auto" rows={3} value={text} onChange={(event) => setEdits((current) => ({ ...current, [row.id]: event.target.value }))} />
                        </label>
                        <a href={`#draft-${row.id}`} onClick={(event) => {
                          event.preventDefault();
                          setEdits((current) => ({ ...current, [row.id]: "" }));
                          document.getElementById(`draft-${row.id}`)?.focus();
                        }}>{t("writeOwn")}</a>
                        <p dir="auto" style={{ whiteSpace: "pre-wrap" }}>{t("willSend")}: {oneLine(text)}</p>
                        <div className="row">
                          <ActionButton success={t("approvedDone")} disabled={!text.trim()} action={() => decide(row.id, "approve", { draft_text: text })}>{t("approveSend")}</ActionButton>
                          <ActionButton className="ghost" success={t("done")} action={() => decide(row.id, "skip")}>{t("skip")}</ActionButton>
                        </div>
                        <div className="row">
                          <select value={modes[row.id] || "Genuine"} onChange={(event) => setModes((current) => ({ ...current, [row.id]: event.target.value }))}>
                            {MODES.map((mode) => <option key={mode} value={mode}>{mode}</option>)}
                          </select>
                          <ActionButton className="ghost" success={t("done")} action={() => another(row.id, modes[row.id] || "Genuine")}>{t("anotherDraft")}</ActionButton>
                        </div>
                      </>
                    ) : (
                      <div className="row">
                        <span dir="auto" style={{ whiteSpace: "pre-wrap" }}>{t(`kind_${row.kind}` as "kind_your_move")}: {row.draft_text.replace(/^[^:]*:\s*/, "")}</span>
                        <ActionButton className="ghost" success={t("done")} action={() => decide(row.id, "skip")}>{t("dismiss")}</ActionButton>
                      </div>
                    )}
                  </div>
                );
              })}
              <div className="row">
                <ActionButton className="ghost" success={t("done")} action={() => decide(latest.id, "end")}>{t("endConversation")}</ActionButton>
              </div>
            </article>
          );
        })}
      </div>
      {skipped.length > 0 ? (
        <>
          <h3>{t("skippedChats")} ({skipped.length})</h3>
          <div className="cards">
            {skipped.map((row) => (
              <article key={row.id} className="card">
                <div><strong dir="auto">{row.her_name || row.thread_key}</strong></div>
                <p dir="auto">{row.reason}</p>
                <div className="row">
                  {row.status === "adopt"
                    ? <span className="pill">{t("adoptWaiting")}</span>
                    : <ActionButton success={t("done")} action={() => adopt(row.id)}>{t("adopt")}</ActionButton>}
                </div>
              </article>
            ))}
          </div>
        </>
      ) : null}
    </div>
  );
}
