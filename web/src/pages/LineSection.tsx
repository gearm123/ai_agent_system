import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { ActionButton } from "../ui";
import { useWidgetChoice, WidgetSelect, WidgetUses } from "./channelShared";
import { block, CopyBlock, muted, Problem, SaveRow, send, useAction } from "./setupShared";

interface LineConnection { configured: boolean; webhook_url: string; channel_id?: string; bot_name?: string; widget_id?: string }

/** The company's LINE Messaging API channel. The secret and access token are sent once and never come back. */
export function LineSection({ id, check, saved }: { id: string; check?: () => Promise<void>; saved?: () => void }) {
  const { t } = useI18n();
  const [connection, setConnection] = useState<LineConnection | null>(null);
  const [channelId, setChannelId] = useState("");
  const [secret, setSecret] = useState("");
  const [token, setToken] = useState("");
  const choice = useWidgetChoice(connection?.widget_id);
  const { widgets, widget } = choice;
  const action = useAction();

  function show(found: LineConnection) {
    setConnection(found);
    setChannelId(found.channel_id || "");
    setSecret("");
    setToken("");
  }

  useEffect(() => {
    action.run(async () => {
      await check?.();
      await choice.load();
      show(await api<LineConnection>(`/line/${id}`));
    });
  }, [id]);

  function save(event: FormEvent) {
    event.preventDefault();
    if (!channelId.trim() || !widget || (!connection?.configured && (!secret.trim() || !token.trim()))) return action.fail(t("lnNeedAll"));
    action.submit(async () => {
      await check?.();
      show(await send<LineConnection>(`/line/${id}`, "PUT", { channel_id: channelId.trim(), channel_secret: secret.trim(), access_token: token.trim(), widget_id: widget.id }));
      saved?.();
    });
  }

  async function test() {
    await check?.();
    show(await api<LineConnection>(`/line/${id}/test`, { method: "POST" }));
  }

  async function disconnect() {
    if (!window.confirm(t("lnConfirm"))) return false;
    await check?.();
    await api(`/line/${id}`, { method: "DELETE" });
    show({ configured: false, webhook_url: connection!.webhook_url });
    saved?.();
  }

  return (
    <form onSubmit={save} noValidate>
      {!connection ? null : !widgets.length ? <p>{t("lnNeedWidget")}</p> : (
        <>
          {connection.configured ? <p role="status"><strong>{t("srcConnected")}</strong> · <bdi>{connection.bot_name}</bdi></p> : null}
          <label style={block}>{t("lnChannelId")}<input dir="ltr" inputMode="numeric" autoComplete="off" value={channelId} onChange={(event) => setChannelId(event.target.value)} /></label>
          <label style={block}>{t("lnSecret")}<input type="password" dir="ltr" autoComplete="new-password" value={secret} onChange={(event) => setSecret(event.target.value)} />
            {connection.configured ? <small style={muted}>{t("waKeep")}</small> : null}</label>
          <label style={block}>{t("lnToken")}<input type="password" dir="ltr" autoComplete="new-password" value={token} onChange={(event) => setToken(event.target.value)} />
            {connection.configured ? <small style={muted}>{t("waKeep")}</small> : null}</label>
          <WidgetSelect choice={choice} />
          <WidgetUses widget={widget} />
          <SaveRow action={action} />
          <CopyBlock label={t("lnWebhook")} value={connection.webhook_url} />
          <p style={muted}>{t("lnNote1")}<br />{t("lnNote2")}<br />{t("lnNote3")}</p>
          {connection.configured ? (
            <p>
              <ActionButton className="ghost" success={t("lnTested")} action={test}>{t("waTest")}</ActionButton>{" "}
              <ActionButton className="ghost" success={t("tgDisconnected")} action={disconnect}>{t("tgDisconnect")}</ActionButton>
            </p>
          ) : null}
        </>
      )}
      <Problem text={action.error} />
    </form>
  );
}
