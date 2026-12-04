import { FormEvent, useState } from "react";
import { api, download } from "../api";
import { useI18n } from "../i18n";
import { ActionButton, Button, useRun } from "../ui";

export function CompanyData({ company, platform }: { company: { id: string; name: string }; platform: boolean }) {
  const { t } = useI18n();
  const [typed, setTyped] = useState("");
  const { busy, run } = useRun();
  const help = { display: "block", color: "#777", marginBlock: 4 } as const;

  function remove(event: FormEvent) {
    event.preventDefault();
    if (typed !== company.id) return;
    run(() => api(`/staff/companies/${encodeURIComponent(company.id)}`, { method: "DELETE", body: JSON.stringify({ confirm: typed }) })
      .then(() => window.location.assign("/app")));
  }

  return (
    <section className="cards">
      <h3>{t("dataTitle")}</h3>
      <small style={help}>{t("dataExportHelp")}</small>
      <ActionButton success={t("done")} action={() => download(`/staff/company-export?company_id=${encodeURIComponent(company.id)}`, `${company.id}-export.zip`)}>{t("dataExport")}</ActionButton>
      {platform ? (
        <form onSubmit={remove} style={{ marginTop: 16 }}>
          <small style={help}>{t("dataDeleteHelp")} <strong dir="ltr">{company.id}</strong></small>
          <input dir="ltr" autoComplete="off" aria-label={t("dataDelete")} value={typed} onChange={(event) => setTyped(event.target.value)} />
          <Button type="submit" busy={busy} busyText={t("inProgress")} disabled={typed !== company.id} style={{ marginInlineStart: 8 }}>{t("dataDelete")}</Button>
        </form>
      ) : null}
    </section>
  );
}
