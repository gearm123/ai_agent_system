import { useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { EMBED_SCRIPT, embedNode, embedPython } from "./embedExamples";
import { ActionButton } from "../ui";
import { CopyBlock, muted, Problem, useAction } from "./setupShared";
import { TelegramBot, telegramLink } from "./TelegramSection";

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
  const [telegram, setTelegram] = useState("");
  const action = useAction();

  useEffect(() => {
    action.run(async () => {
      await check();
      setInvites(await api<Invite[]>(`/staff/onboarding/${companyId}/invites`));
      const bot = await api<TelegramBot>(`/telegram/${companyId}`);
      setTelegram(bot.configured && bot.bot_username ? telegramLink(bot.bot_username) : "");
      const widget = (await api<WidgetRow[]>("/staff/widgets")).find((item) => item.agent_name === "website-assistant");
      const bubble = widget?.snippets.bubble || "";
      setSnippet(widget?.display_mode === "inline" ? `<div id="bot-chat"></div>\n${bubble.replace("<script ", '<script data-target="#bot-chat" ')}` : bubble);
      setSecretSet((await api<{ embed_secret_set: boolean }>("/staff/settings")).embed_secret_set);
    });
  }, [version, website, admin]);

  async function reveal() {
    if (secretSet && !window.confirm(t("suRotate"))) return false;
    await check();
    setSecret((await api<{ embed_secret: string }>("/staff/settings/embed-secret", { method: "POST" })).embed_secret);
    setSecretSet(true);
  }

  async function revoke(id: string) {
    await api(`/staff/onboarding/${companyId}/invites/${id}`, { method: "DELETE" });
    saved();
  }

  return (
    <div className="card">
      {!(website && snippet) && !telegram && !admin && !invites.length ? <p>{t("secNothing")}</p> : null}
      {website && snippet ? <CopyBlock key={snippet} label={t("suWidgetSnippet")} value={snippet} /> : null}
      {telegram ? <CopyBlock key={telegram} label={t("suTelegramLink")} value={telegram} /> : null}
      {admin ? (
        <>
          <CopyBlock label={t("suEmbedSnippet")} value={EMBED_SCRIPT} />
          <small style={muted}>{t("suTokenHelp")}</small>
          <CopyBlock label={t("suTokenNode")} value={embedNode(companyId)} />
          <CopyBlock label={t("suTokenPython")} value={embedPython(companyId)} />
          <ActionButton action={reveal} success={t("done")}>{t("suShowSecret")}</ActionButton>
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
              <ActionButton className="ghost" action={() => revoke(item.id)} success={t("revoked")}>{t("suRevokeInvite")}</ActionButton>
            </div>
          ))}
        </>
      ) : null}
      <Problem text={action.error} />
    </div>
  );
}
