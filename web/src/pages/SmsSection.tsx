import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { ActionButton } from "../ui";
import { useWidgetChoice, WidgetSelect, WidgetUses } from "./channelShared";
import { VoiceSection } from "./VoiceSection";
import { block, CopyBlock, muted, Problem, SaveRow, send, useAction } from "./setupShared";

interface TwilioConnection { configured: boolean; webhook_url: string; account_sid?: string; phone_number?: string; widget_id?: string }

/** The company's Twilio account and SMS number. The auth token is sent once and never comes back. */
export function SmsSection({ id, check, saved }: { id: string; check?: () => Promise<void>; saved?: () => void }) {
  const { t } = useI18n();
  const [connection, setConnection] = useState<TwilioConnection | null>(null);
  const [sid, setSid] = useState("");
  const [token, setToken] = useState("");
  const [phone, setPhone] = useState("");
  const choice = useWidgetChoice(connection?.widget_id);
  const { widgets, widget } = choice;
  const action = useAction();

  function show(found: TwilioConnection) {
    setConnection(found);
    setSid(found.account_sid || "");
    setPhone(found.phone_number || "");
    setToken("");
  }

  useEffect(() => {
    action.run(async () => {
      await check?.();
      await choice.load();
      show(await api<TwilioConnection>(`/twilio/${id}`));
    });
  }, [id]);

  function save(event: FormEvent) {
    event.preventDefault();
    if (!sid.trim() || !phone.trim() || !widget || (!connection?.configured && !token.trim())) return action.fail(t("smsNeedAll"));
    action.submit(async () => {
      await check?.();
      show(await send<TwilioConnection>(`/twilio/${id}`, "PUT", { account_sid: sid.trim(), auth_token: token.trim(), phone_number: phone.trim(), widget_id: widget.id }));
      saved?.();
    });
  }

  async function test() {
    await check?.();
    await api(`/twilio/${id}/test`, { method: "POST" });
  }

  async function disconnect() {
    if (!window.confirm(t("smsConfirm"))) return false;
    await check?.();
    await api(`/twilio/${id}`, { method: "DELETE" });
    show({ configured: false, webhook_url: connection!.webhook_url });
    saved?.();
  }

  return (
    <>
    <form onSubmit={save} noValidate>
      {!connection ? null : !widgets.length ? <p>{t("smsNeedWidget")}</p> : (
        <>
          {connection.configured ? <p role="status"><strong>{t("srcConnected")}</strong> · <bdi dir="ltr">{connection.phone_number}</bdi></p> : null}
          <label style={block}>{t("smsSid")}<input dir="ltr" autoComplete="off" value={sid} onChange={(event) => setSid(event.target.value)} /></label>
          <label style={block}>{t("smsToken")}<input type="password" dir="ltr" autoComplete="new-password" value={token} onChange={(event) => setToken(event.target.value)} />
            {connection.configured ? <small style={muted}>{t("waKeep")}</small> : null}</label>
          <label style={block}>{t("smsPhone")}<input type="tel" dir="ltr" autoComplete="off" placeholder="+972501234567" value={phone} onChange={(event) => setPhone(event.target.value)} /></label>
          <WidgetSelect choice={choice} />
          <WidgetUses widget={widget} />
          <SaveRow action={action} />
          <p style={muted}>{t("smsPaste")}</p>
          <CopyBlock label={t("smsWebhook")} value={connection.webhook_url} />
          {connection.configured ? (
            <p>
              <ActionButton className="ghost" success={t("smsTested")} action={test}>{t("waTest")}</ActionButton>{" "}
              <ActionButton className="ghost" success={t("tgDisconnected")} action={disconnect}>{t("tgDisconnect")}</ActionButton>
            </p>
          ) : null}
        </>
      )}
      <Problem text={action.error} />
    </form>
    {connection?.configured ? <VoiceSection id={id} check={check} /> : null}
    </>
  );
}
