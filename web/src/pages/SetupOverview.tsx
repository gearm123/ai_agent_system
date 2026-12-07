import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { useI18n } from "../i18n";
import { localTime } from "./Admin";
import { Company, Problem, PURPOSES } from "./setupShared";
import { TelegramBot } from "./TelegramSection";
import { MetaConnection } from "./MetaAppSection";

type Purpose = (typeof PURPOSES)[number][0];
const HELP = { website: "secWebsiteHelp", admin: "secAdminHelp", internal: "secInternalHelp", telegram: "secTelegramHelp", whatsapp: "secWhatsAppHelp", meta: "secMetaHelp" } as const;

interface Status { row: Company; telegram: boolean; whatsapp: boolean; meta: boolean; tools: number; errors: Record<Purpose, number> }

/** Read-only: what is set up and what is failing, refreshed after every save. */
export function useSetupStatus(id: string, check: () => Promise<void>, version: number, company: Company | null) {
  const [status, setStatus] = useState<Status | null>(null);
  useEffect(() => {
    if (!id || !company) return;
    let live = true;
    (async () => {
      await check();
      const [rows, data, servers, bot, number, page] = await Promise.all([
        api<Company[]>("/staff/onboarding"),
        api<{ sources: { source: string; status: string }[] }>("/staff/sources"),
        api<{ last_error: string }[]>(`/mcp-servers/${id}`),
        api<TelegramBot>(`/telegram/${id}`),
        api<MetaConnection>(`/whatsapp/${id}`),
        api<MetaConnection>(`/meta/${id}`),
      ]);
      const failed = data.sources.filter((item) => item.status === "failed" || item.status === "error").map((item) => item.source);
      const website = failed.filter((source) => source === "website").length;
      const records = failed.filter((source) => source === "company_records").length;
      const tools = servers.filter((item) => item.last_error).length;
      const row = rows.find((item) => item.company_id === id);
      if (live && row) setStatus({ row, telegram: bot.configured, whatsapp: number.configured, meta: page.configured, tools, errors: { website, admin: records + tools, internal: failed.length - website - records, telegram: 0, whatsapp: 0, meta: 0 } });
    })().catch(() => undefined);
    return () => { live = false; };
  }, [id, version, company]);
  return status;
}

function useErrorCount() {
  const { t } = useI18n();
  return (count: number) => count === 1 ? t("stOne") : t("stMany").replace("{count}", String(count));
}

export function SetupHeader({ company, status }: { company: Company; status: Status | null }) {
  const { t } = useI18n();
  const count = useErrorCount();
  const on = PURPOSES.filter(([key]) => company.purposes.includes(key));
  const seen = status?.row.monitoring;
  const sync = seen?.sync_errors || 0;
  const runs = seen?.failed_runs || 0;
  const tools = status?.tools || 0;
  const total = sync + tools + runs;
  return (
    <header className="card setup-head">
      <h3><bdi>{company.name}</bdi> <small dir="ltr">({company.company_id})</small></h3>
      <div className="row">
        <span>{t("stActive")}:</span>
        {on.length ? on.map(([key, label]) => <span key={key} className="pill on">{t(label)}</span>) : <span className="pill">{t("stNone")}</span>}
      </div>
      {status ? (
        <div className="row">
          <span>{t("monLast")}: <bdi>{seen?.last_activity ? localTime(seen.last_activity) : t("srcNever")}</bdi></span>
          <span className={total ? "pill error" : "pill"}>{total ? count(total) : t("stNoErrors")}</span>
          {total ? <small>{t("stDetail").replace("{sync}", String(sync)).replace("{tools}", String(tools)).replace("{runs}", String(runs))}</small> : null}
        </div>
      ) : null}
    </header>
  );
}

export function PurposeCards({ company, status, busy, toggle, search, error }: { company: Company; status: Status | null; busy: boolean; toggle: (key: string, on: boolean) => void; search: (key: Purpose) => string; error: string }) {
  const { t } = useI18n();
  const count = useErrorCount();
  function describe(key: Purpose, on: boolean): [string, string] {
    if (!on) return [t("stOff"), "pill"];
    if (!status) return ["…", "pill"];
    if (status.errors[key]) return [count(status.errors[key]), "pill error"];
    const row = status.row;
    const ready = { website: Boolean(row.website_url) && row.widgets > 0, admin: row.api, internal: row.google || row.uploads > 0, telegram: status.telegram, whatsapp: status.whatsapp, meta: status.meta }[key];
    return ready ? [t("srcConnected"), "pill ready"] : [t("status_not_set_up"), "pill"];
  }
  return (
    <>
      <div className="purposes">
        {PURPOSES.map(([key, label]) => {
          const on = company.purposes.includes(key);
          const [text, kind] = describe(key, on);
          return (
            <article key={key} className="card purpose" data-purpose={key}>
              <div className="purpose-top">
                <h4>{t(label)}</h4>
                <input type="checkbox" role="switch" className="switch" aria-label={t(label)} disabled={busy} checked={on} onChange={(event) => toggle(key, event.target.checked)} />
              </div>
              <p>{t(HELP[key])}</p>
              <span className={kind}>{text}</span>
              <Link to={{ search: search(key) }}>{t("secOpen")}</Link>
            </article>
          );
        })}
      </div>
      <Problem text={error} />
    </>
  );
}
