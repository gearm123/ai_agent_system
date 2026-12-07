import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { ActionButton } from "../ui";
import { useWidgetChoice, WidgetSelect, WidgetUses } from "./channelShared";
import { block, CopyBlock, muted, Problem, SaveRow, send, useAction } from "./setupShared";

export interface WhatsAppNumber {
  configured: boolean; phone_number_id?: string; waba_id?: string; widget_id?: string;
  display_number?: string; webhook_url?: string; verify_token?: string;
}

const EMPTY = { phone_number_id: "", waba_id: "", token: "", app_secret: "" };
const FIELDS = [["phone_number_id", "waPhoneId"], ["waba_id", "waAccountId"], ["token", "waToken"], ["app_secret", "waSecret"]] as const;

/** Connect the company's WhatsApp number. The token and app secret are sent once and never come back. */
export function WhatsAppSection({ id, check, saved }: { id: string; check?: () => Promise<void>; saved?: () => void }) {
  const { t } = useI18n();
  const [number, setNumber] = useState<WhatsAppNumber | null>(null);
  const [form, setForm] = useState(EMPTY);
  const choice = useWidgetChoice(number?.widget_id);
  const action = useAction();

  function show(found: WhatsAppNumber) {
    setNumber(found);
    setForm({ ...EMPTY, phone_number_id: found.phone_number_id || "", waba_id: found.waba_id || "" });
  }

  useEffect(() => {
    action.run(async () => {
      await check?.();
      await choice.load();
      show(await api<WhatsAppNumber>(`/whatsapp/${id}`));
    });
  }, [id]);

  function save(event: FormEvent) {
    event.preventDefault();
    const secrets = number?.configured || (form.token.trim() && form.app_secret.trim());
    if (!form.phone_number_id.trim() || !form.waba_id.trim() || !secrets || !choice.widget) return action.fail(t("waNeedAll"));
    action.submit(async () => {
      await check?.();
      show(await send<WhatsAppNumber>(`/whatsapp/${id}`, "PUT", { ...form, widget_id: choice.widget!.id }));
      saved?.();
    });
  }

  async function test() {
    await check?.();
    await api(`/whatsapp/${id}/test`, { method: "POST" });
  }

  async function disconnect() {
    if (!window.confirm(t("waConfirm"))) return false;
    await check?.();
    await api(`/whatsapp/${id}`, { method: "DELETE" });
    show({ configured: false });
    saved?.();
  }

  return (
    <form onSubmit={save} noValidate>
      {!number ? null : !choice.widgets.length ? <p>{t("waNeedWidget")}</p> : (
        <>
          {number.configured ? (
            <>
              <p role="status"><strong>{t("srcConnected")}</strong> · <bdi dir="ltr">{number.display_number}</bdi></p>
              <p style={muted}>{t("waPaste")}</p>
              <CopyBlock label={t("waWebhook")} value={number.webhook_url || ""} />
              <CopyBlock label={t("waVerify")} value={number.verify_token || ""} />
            </>
          ) : null}
          {FIELDS.map(([name, label]) => {
            const secret = name === "token" || name === "app_secret";
            return (
              <label key={name} style={block}>{t(label)}
                <input type={secret ? "password" : "text"} dir="ltr" autoComplete={secret ? "new-password" : "off"} value={form[name]}
                  onChange={(event) => setForm({ ...form, [name]: event.target.value })} />
                {secret && number.configured ? <small style={muted}>{t("waKeep")}</small> : null}
              </label>
            );
          })}
          <WidgetSelect choice={choice} />
          <WidgetUses widget={choice.widget} />
          <SaveRow action={action} />
          {number.configured ? (
            <p>
              <ActionButton className="ghost" success={t("waTested")} action={test}>{t("waTest")}</ActionButton>{" "}
              <ActionButton className="ghost" success={t("tgDisconnected")} action={disconnect}>{t("tgDisconnect")}</ActionButton>
            </p>
          ) : null}
        </>
      )}
      <Problem text={action.error} />
    </form>
  );
}
