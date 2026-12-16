import { useEffect, useState } from "react";
import { ActionButton } from "../ui";
import { api } from "../api";
import { useI18n } from "../i18n";

interface Overview {
  playbook: string;
  style: { id: string; content: string }[];
  cards: { id: string; thread_key: string; content: string }[];
}

interface Match {
  thread_key: string;
  her_name: string;
  status: string;
  close_reason?: string;
}

const wrap = { whiteSpace: "pre-wrap" } as const;

function useLoaded<T>(path: string) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api<T>(path).then(setData).catch((reason: Error) => setError(reason.message));
  }, [path]);
  return { data, error };
}

export function DatingMatches() {
  const { t } = useI18n();
  const matches = useLoaded<Match[]>("/matches");
  const overview = useLoaded<Overview>("/staff/dating");
  // A card's key is cut to the length notes are saved with.
  const card = (thread: string) =>
    overview.data?.cards.find((item) => item.thread_key.toLowerCase() === `Match ${thread}`.slice(0, 200).slice(6).toLowerCase());

  return (
    <div className="page">
      <h2>{t("datingMatches")}</h2>
      {matches.error || overview.error ? <p className="error">{matches.error || overview.error}</p> : null}
      {matches.data && matches.data.length === 0 ? <p className="empty">{t("emptyMatches")}</p> : null}
      <div className="cards">
        {matches.data?.map((row) => (
          <article key={row.thread_key} className="card">
            <div>
              <strong dir="auto">{row.her_name || row.thread_key}</strong>{" "}
              {row.status === "closed" ? <span className="pill">{t("matchClosed")}</span> : null}
            </div>
            {card(row.thread_key) ? <p dir="auto" style={wrap}>{card(row.thread_key)?.content}</p> : null}
          </article>
        ))}
      </div>
    </div>
  );
}

export function DatingPlaybook() {
  const { t } = useI18n();
  const { data, error } = useLoaded<Overview>("/staff/dating");
  const [text, setText] = useState<string | null>(null);
  return (
    <div className="page">
      <h2>{t("datingPlaybook")}</h2>
      <p><small>{t("datingPlaybookHint")}</small></p>
      {error ? <p className="error">{error}</p> : null}
      {data ? (
        <>
          <textarea rows={20} aria-label={t("datingPlaybook")} placeholder={t("datingPlaybookTemplate")} maxLength={20000} dir="auto" style={{ width: "100%" }} value={text ?? data.playbook} onChange={(event) => setText(event.target.value)} />
          <div className="row">
            <ActionButton success={t("done")} action={() => api("/staff/agents/dating-coach/playbook", { method: "PUT", body: JSON.stringify({ playbook: text ?? data.playbook }) })}>{t("save")}</ActionButton>
          </div>
        </>
      ) : null}
    </div>
  );
}

export function DatingStyle() {
  const { t } = useI18n();
  const { data, error } = useLoaded<Overview>("/staff/dating");
  return (
    <div className="page">
      <h2>{t("datingStyle")}</h2>
      {error ? <p className="error">{error}</p> : null}
      {data && data.style.length === 0 ? <p className="empty">{t("emptyStyle")}</p> : null}
      <div className="cards">
        {data?.style.map((note) => (
          <article key={note.id} className="card"><p dir="auto" style={wrap}>{note.content}</p></article>
        ))}
      </div>
    </div>
  );
}
