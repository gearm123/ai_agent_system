import { useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { EMBED_SCRIPT, embedNode, embedPython } from "./embedExamples";
import { CopyBlock, muted, Problem, useAction } from "./setupShared";

interface Invite { id: string; email: string; role: string; link: string; expired: boolean }
interface WidgetRow { agent_name: string; display_mode: string; snippets: { bubble: string } }
interface Props { companyId: string; check: () => Promise<void>; version: number; website: boolean; admin: boolean; saved: () => void }

/** Everything to pass to the customer, ready to copy. */
export function Handover({ companyId, check, version, website, admin, saved }: Props) {
  const { t } = useI18n();
  const [snippet, setSnippet] = useState("");
  const [secretSet, setSecretSet] = useState(false);
  const [secret, setSecret] = useState("");
  const [invites, setInvites] = useState<Invite[]>([]);
  const action = useAction();

  useEffect(() => {
    action.run(async () => {
      await check();
      setInvites(await api<Invite[]>(`/staff/onboarding/${companyId}/invites`));
      const widget = (await api<WidgetRow[]>("/staff/widgets")).find((item) => item.agent_name === "website-assistant");
      const bubble = widget?.snippets.bubble || "";
      setSnippet(widget?.display_mode === "inline" ? `<div id="bot-chat"></div>\n${bubble.replace("<script ", '<script data-target="#bot-chat" ')}` : bubble);
      setSecretSet((await api<{ embed_secret_set: boolean }>("/staff/settings")).embed_secret_set);
    });
  }, [version, website, admin]);

  function reveal() {
    if (secretSet && !window.confirm(t("suRotate"))) return;
    action.run(async () => {
      await check();
      setSecret((await api<{ embed_secret: string }>("/staff/settings/embed-secret", { method: "POST" })).embed_secret);
      setSecretSet(true);
    });
  }

  function revoke(id: string) {
    action.run(async () => {
      await api(`/staff/onboarding/${companyId}/invites/${id}`, { method: "DELETE" });
      saved();
    });
  }

  return (
    <div className="card">
      <h4>{t("suHandover")}</h4>
      {website && snippet ? <CopyBlock key={snippet} label={t("suWidgetSnippet")} value={snippet} /> : null}
      {admin ? (
        <>
          <CopyBlock label={t("suEmbedSnippet")} value={EMBED_SCRIPT} />
          <small style={muted}>{t("suTokenHelp")}</small>
          <CopyBlock label={t("suTokenNode")} value={embedNode(companyId)} />
          <CopyBlock label={t("suTokenPython")} value={embedPython(companyId)} />
          <button type="button" disabled={action.busy} onClick={reveal}>{t("suShowSecret")}</button>
          {secret ? <><p className="warning">{t("suSecretWarning")}</p><CopyBlock key={secret} label="EMBED_SECRET" value={secret} /></> : null}
        </>
      ) : null}
      {invites.length ? (
        <>
          <small style={muted}>{t("suLinksHelp")}</small>
          {invites.map((item) => (
            <div key={item.id} style={{ marginBottom: 12 }}>
              {item.link
                ? <CopyBlock label={`${t("suLinks")}: ${item.email} · ${item.role}`} value={item.link} />
                : <p><bdi>{item.email}</bdi> · {item.role} · {t(item.expired ? "suExpired" : "suNoLink")}</p>}
              <button className="ghost" type="button" disabled={action.busy} onClick={() => revoke(item.id)}>{t("suRevokeInvite")}</button>
            </div>
          ))}
        </>
      ) : null}
      <Problem text={action.error} />
    </div>
  );
}
