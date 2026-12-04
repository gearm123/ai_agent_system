import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { useI18n } from "../i18n";
import { Button, notify } from "../ui";

interface Change {
  id: string; created_at: string; user: string; agent: string; tool: string; target: string; summary: string;
  status: string; reversible: boolean; link: string; message_id: string | null; group_size: number;
}
interface Page { items: Change[]; total: number; page: number; page_size: number }

const STATUS = { applied: "chApplied", accepted: "chAccepted", reverted: "chReverted", revert_conflict: "chConflict" } as const;

export function ChangeHistory() {
  const { t, lang } = useI18n();
  const [filter, setFilter] = useState({ status: "", date_from: "", date_to: "", page: 1 });
  const [data, setData] = useState<Page>({ items: [], total: 0, page: 1, page_size: 50 });
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    let stale = false;
    const query = new URLSearchParams({ ...filter, page: String(filter.page) });
    api<Page>(`/staff/changes?${query}`).then((result) => { if (!stale) { setData(result); setLoaded(true); } }).catch((reason: Error) => { if (!stale) setError(reason.message); });
    return () => { stale = true; };
  }, [filter, reload]);

  function change(part: Partial<typeof filter>) {
    setError("");
    setFilter((current) => ({ ...current, page: 1, ...part }));
  }

  function decide(row: Change, verdict: "accept" | "reject") {
    if (row.group_size > 1 && !window.confirm(t("chGroup").replace("{count}", String(row.group_size)))) return;
    setBusy(`${row.message_id}:${verdict}`);
    setError("");
    api<{ content: { items?: { outcome?: string; note?: string; summary: string }[] } }>(`/staff/changes/${row.message_id}/${verdict}`, { method: "POST" })
      .then((result) => {
        const problems = (result.content.items || []).filter((item) => item.outcome === "failed" || item.outcome === "conflict").map((item) => `${item.summary}: ${item.note}`).join("; ");
        if (problems) notify("error", problems);
        else notify("saved", t("done"));
      })
      .catch((reason: Error) => notify("error", reason.message))
      .finally(() => { setBusy(""); setReload((count) => count + 1); });
  }

  const pages = Math.max(1, Math.ceil(data.total / data.page_size));
  const narrow = { width: "auto" } as const;
  return (
    <div className="cards">
      <div className="row" style={{ flexWrap: "wrap" }}>
        <select style={narrow} aria-label={t("chStatus")} value={filter.status} onChange={(event) => change({ status: event.target.value })}>
          <option value="">{t("chAll")}</option>
          {Object.entries(STATUS).map(([value, key]) => <option key={value} value={value}>{t(key)}</option>)}
        </select>
        <label>{t("chFrom")} <input style={narrow} type="date" value={filter.date_from} onChange={(event) => change({ date_from: event.target.value })} /></label>
        <label>{t("chTo")} <input style={narrow} type="date" value={filter.date_to} onChange={(event) => change({ date_to: event.target.value })} /></label>
      </div>
      {error ? <p className="error" role="alert">{error}</p> : null}
      <div style={{ overflowX: "auto" }}>
        <table>
          <thead>
            <tr>{(["chTime", "chUser", "chAgent", "chTool", "chTarget", "chSummary", "chStatus", "chReversible", "chChat"] as const).map((key) => <th key={key}>{t(key)}</th>)}<th /></tr>
          </thead>
          <tbody>
            {data.items.map((row) => (
              <tr key={row.id}>
                <td>{new Date(/Z|\+\d\d:\d\d$/.test(row.created_at) ? row.created_at : row.created_at + "Z").toLocaleString(lang)}</td>
                <td dir="auto">{row.user}</td>
                <td>{row.agent}</td>
                <td>{row.tool}</td>
                <td dir="ltr">{row.target}</td>
                <td dir="auto">{row.summary}</td>
                <td>{row.status in STATUS ? t(STATUS[row.status as keyof typeof STATUS]) : row.status}</td>
                <td>{t(row.reversible ? "chYes" : "chNo")}</td>
                <td>{row.link ? <Link to={row.link}>{t("open")}</Link> : null}</td>
                <td>
                  {row.message_id ? (
                    <div className="row">
                      <Button busy={busy === `${row.message_id}:accept`} busyText={t("inProgress")} disabled={Boolean(busy)} onClick={() => decide(row, "accept")}>{t("changeAccept")}</Button>
                      <Button className="ghost" busy={busy === `${row.message_id}:reject`} busyText={t("inProgress")} disabled={Boolean(busy)} onClick={() => decide(row, "reject")}>{t("reject")}</Button>
                    </div>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {loaded && data.items.length === 0 ? <p className="empty">{t(filter.status || filter.date_from || filter.date_to ? "noChangesFiltered" : "noChanges")}</p> : null}
      <div className="row">
        <button className="ghost" type="button" disabled={filter.page <= 1} onClick={() => change({ page: filter.page - 1 })}>{t("chPrev")}</button>
        <span>{filter.page} / {pages}</span>
        <button className="ghost" type="button" disabled={filter.page >= pages} onClick={() => change({ page: filter.page + 1 })}>{t("chNext")}</button>
      </div>
    </div>
  );
}
