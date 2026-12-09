import { useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { ActionButton } from "../ui";
import { Group } from "./sectionLayout";
import { muted, Problem, useAction } from "./setupShared";

interface Status { configured: boolean; connected: boolean; team_name: string; interactivity_url: string; link: { url: string; expires_at: string } }

/** Install the platform's Slack app for the company, through a link its Slack admin opens. */
export function SlackSection({ id, check }: { id: string; check: () => Promise<void> }) {
  const { t } = useI18n();
  const [status, setStatus] = useState<Status | null>(null);
  const [copied, setCopied] = useState(false);
  const action = useAction();
  const base = `/slack/${id}`;

  const load = () => action.run(async () => {
    await check();
    setStatus(await api<Status>(base));
  });

  useEffect(() => {
    load();
    window.addEventListener("focus", load); // the install happens in another tab
    return () => window.removeEventListener("focus", load);
  }, [id]);

  async function copyLink() {
    setCopied(false);
    await check();
    const row = await api<Status>(`${base}/link`, { method: "POST" });
    setStatus(row);
    await navigator.clipboard?.writeText(row.link.url).then(() => setCopied(true)).catch(() => undefined);
  }

  async function revoke() {
    setCopied(false);
    await check();
    setStatus(await api<Status>(`${base}/link`, { method: "DELETE" }));
  }

  async function disconnect() {
    if (!window.confirm(t("slConfirm"))) return false;
    await check();
    setStatus(await api<Status>(base, { method: "DELETE" }));
  }

  return (
    <Group>
      <p className="intro">{t("slEmails")}</p>
      {status ? <p className="intro">{t("slInteractivity")} <bdi dir="ltr" style={{ wordBreak: "break-all" }}>{status.interactivity_url}</bdi></p> : null}
      {!status ? null : (
        <>
          {status.connected ? (
            <>
              <p role="status"><strong>{t("srcConnected")}</strong> · <bdi>{status.team_name}</bdi></p>
              <ActionButton className="ghost" success={t("slDisconnected")} action={disconnect}>{t("slDisconnect")}</ActionButton>
            </>
          ) : null}
          {!status.configured ? <p>{t("slNotConfigured")}</p> : (
            <>
              <ActionButton success={t("slLinkReady")} action={copyLink}>{t("slCopyLink")}</ActionButton>
              {status.link.url ? (
                <>
                  <p><a href={status.link.url} target="_blank" rel="noreferrer">{t("slAdd")}</a></p>
                  <p><bdi dir="ltr" style={{ wordBreak: "break-all" }}>{status.link.url}</bdi></p>
                  <ActionButton className="ghost" success={t("slRevoked")} action={revoke}>{t("slRevoke")}</ActionButton>
                </>
              ) : null}
              <small style={muted}>{copied ? t("slCopied") : t("slLinkHelp")}</small>
            </>
          )}
        </>
      )}
      <Problem text={action.error} />
    </Group>
  );
}
