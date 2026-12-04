import { useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { Company, openSetup, Problem, PURPOSES, useAction } from "./setupShared";

export function Customers() {
  const { t } = useI18n();
  const [rows, setRows] = useState<Company[]>([]);
  const action = useAction();
  useEffect(() => { action.run(async () => setRows(await api<Company[]>("/staff/onboarding"))); }, []);
  return (
    <div className="cards">
      <button type="button" onClick={() => window.location.assign("/app/admin/setup?new=1")}>{t("suNew")}</button>
      <Problem text={action.error} />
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
        return (
          <article key={row.company_id} className="card row">
            <span><strong dir="auto">{row.name}</strong> <small>({row.company_id})</small><br />{configured.join(" · ") || t("suNone")}</span>
            <button className="ghost" type="button" disabled={action.busy} onClick={() => action.run(() => openSetup(row.company_id))}>{t("suEdit")}</button>
          </article>
        );
      })}
    </div>
  );
}
