import { useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { Company, openSetup, Problem, PURPOSES, useAction } from "./setupShared";
import { Button } from "../ui";

export function Customers() {
  const { t } = useI18n();
  const [rows, setRows] = useState<Company[]>([]);
  const action = useAction();
  const [loaded, setLoaded] = useState(false);
  const demo = useAction();
  const load = async () => { setRows(await api<Company[]>("/staff/onboarding")); setLoaded(true); };
  useEffect(() => { action.run(load); }, []);
  function resetDemo() {
    if (!window.confirm(t("demoConfirm"))) return;
    demo.submit(async () => {
      await api("/staff/onboarding/demo", { method: "POST" });
      action.run(load);
    }, t("demoDone"));
  }
  return (
    <div className="cards">
      <button type="button" onClick={() => window.location.assign("/app/admin/setup?new=1")}>{t("suNew")}</button>
      <Button className="ghost" busy={demo.busy} busyText={t("demoWorking")} onClick={resetDemo}>{t("demoButton")}</Button>
      <Problem text={demo.error ? `${t("demoFailed")}: ${demo.error}` : action.error} />
      {loaded && !rows.length ? <p className="empty">{t("noCustomers")}</p> : null}
      {rows.map((row) => {
        const configured = [
          ...PURPOSES.filter(([key]) => row.purposes.includes(key)).map(([, label]) => t(label)),
          row.website_synced && t("suSynced"),
          row.widgets > 0 && `${t("suWidget")}: ${row.widgets}`,
          row.api && t("suApi"),
          row.google && t("suGoogle"),
          row.uploads > 0 && `${t("suDocs")}: ${row.uploads}`,
          row.users > 0 && `${t("suUsers")}: ${row.users}`,
        ].filter(Boolean);
        const seen = row.monitoring;
        const week = new Date(Date.now() - 7 * 86400000).toISOString().slice(0, 10);
        const activity = `/app/reports?tab=activity&date_from=${week}`;
        const numbers = seen ? [
          ["monLast", seen.last_activity ? new Date(seen.last_activity).toLocaleString() : "—", "/app/reports?tab=activity"],
          ["monConversations", seen.conversations, activity],
          ["monTelegram", seen.telegram, activity],
          ["monWhatsApp", seen.whatsapp, activity],
          ["monMessenger", seen.messenger, activity],
          ["monInstagram", seen.instagram, activity],
          ["monHandoffs", seen.handoffs, "/app/inbox"],
          ["monFailed", seen.failed_runs, `${activity}&status=failed`],
          ["monSync", seen.sync_errors, "/app/admin/sources"],
          ["monCost", `$${seen.cost}`, "/app/reports?tab=usage"],
          ["monSyncCost", `$${seen.sync_cost}`, "/app/admin/setup"],
          ["monUsage", row.usage?.percent == null ? "—" : `${row.usage.percent}%`, "/app/admin/setup"],
        ] as const : [];
        return (
          <article key={row.company_id} className="card row" style={{ flexWrap: "wrap" }}>
            <span><strong dir="auto">{row.name}</strong> <small>({row.company_id})</small><br />{configured.join(" · ") || t("suNone")}</span>
            <button className="ghost" type="button" disabled={action.busy} onClick={() => action.submit(() => openSetup(row.company_id), "")}>{t("suEdit")}</button>
            <div className="row" style={{ flexBasis: "100%", flexWrap: "wrap" }}>
              {numbers.map(([label, value, page]) => (
                <button key={label} className="ghost" type="button" disabled={action.busy} onClick={() => action.submit(() => openSetup(row.company_id, page), "")}>
                  {t(label)}: <bdi><strong>{value}</strong></bdi>
                </button>
              ))}
            </div>
          </article>
        );
      })}
    </div>
  );
}
