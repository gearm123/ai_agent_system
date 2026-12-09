import { useEffect, useState } from "react";
import { api, download } from "../api";
import { useI18n } from "../i18n";
import { ActionButton } from "../ui";
import { Group } from "./sectionLayout";
import { muted, Problem, useAction } from "./setupShared";

interface Status { configured: boolean; connected: boolean; tenant_id: string; code: string; messaging_endpoint: string }

/** Link the company's Microsoft tenant to the platform's Teams bot, and download the app package. */
export function TeamsSection({ id, check }: { id: string; check: () => Promise<void> }) {
  const { t } = useI18n();
  const [status, setStatus] = useState<Status | null>(null);
  const action = useAction();
  const base = `/teams/${id}`;

  const load = () => action.run(async () => {
    await check();
    setStatus(await api<Status>(base));
  });

  useEffect(() => {
    load();
    window.addEventListener("focus", load); // the code is used in Teams
    return () => window.removeEventListener("focus", load);
  }, [id]);

  async function makeCode() {
    await check();
    setStatus(await api<Status>(`${base}/code`, { method: "POST" }));
  }

  async function unlink() {
    if (!window.confirm(t("tmConfirm"))) return false;
    await check();
    setStatus(await api<Status>(base, { method: "DELETE" }));
  }

  async function downloadPackage() {
    await check();
    await download(`${base}/package`, "teams-app.zip");
  }

  return (
    <Group>
      <p className="intro">{t("tmEmails")}</p>
      {!status ? null : (
        <>
          <p className="intro">{t("tmEndpoint")} <bdi dir="ltr" style={{ wordBreak: "break-all" }}>{status.messaging_endpoint}</bdi></p>
          {status.connected ? (
            <>
              <p role="status"><strong>{t("srcConnected")}</strong> · <bdi>{status.tenant_id}</bdi></p>
              <ActionButton className="ghost" success={t("tmUnlinked")} action={unlink}>{t("tmUnlink")}</ActionButton>
            </>
          ) : null}
          {!status.configured ? <p>{t("tmNotConfigured")}</p> : (
            <>
              <ActionButton success={t("tmDownloaded")} action={downloadPackage}>{t("tmDownload")}</ActionButton>
              <small style={muted}>{t("tmUpload1")}<br />{t("tmUpload2")}<br />{t("tmUpload3")}</small>
              <ActionButton success={t("tmCodeReady")} action={makeCode}>{t("tmCode")}</ActionButton>
              {status.code ? <p><code dir="ltr">link {status.code}</code></p> : null}
              <small style={muted}>{t("tmCodeHelp")}</small>
            </>
          )}
        </>
      )}
      <Problem text={action.error} />
    </Group>
  );
}
