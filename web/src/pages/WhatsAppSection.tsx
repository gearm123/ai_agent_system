import { useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { ActionButton } from "../ui";
import { useWidgetChoice, WidgetSelect, WidgetUses } from "./channelShared";
import { MetaAppSection, MetaConnection, MetaKind } from "./MetaAppSection";
import { block, muted, Problem, send, useAction } from "./setupShared";

const WHATSAPP: MetaKind = {
  path: "whatsapp", shown: "display_number",
  ids: [{ name: "phone_number_id", label: "waPhoneId" }, { name: "waba_id", label: "waAccountId" }],
  paste: "waPaste", needAll: "waNeedAll", needWidget: "waNeedWidget", confirm: "waConfirm", tested: "waTested",
};

interface Props { id: string; check?: () => Promise<void>; saved?: () => void; chooser?: boolean }

/** "Connect WhatsApp" (Meta's Embedded Signup, through a link for the customer) next to the manual setup. */
export function WhatsAppSection({ id, check, saved, chooser }: Props) {
  const { t } = useI18n();
  const [number, setNumber] = useState<MetaConnection | null>(null);
  const [manual, setManual] = useState(false);
  const [link, setLink] = useState({ url: "", expires_at: "" });
  const [copied, setCopied] = useState(false);
  const choice = useWidgetChoice(number?.widget_id);
  const action = useAction();
  const linkPath = `/staff/onboarding/${id}/whatsapp-link`;
  const signup = Boolean(chooser && number && !number.configured && number.signup_available);

  async function load() {
    await check?.();
    await choice.load();
    const found = await api<MetaConnection>(`/whatsapp/${id}`);
    if (chooser && !found.configured && found.signup_available) setLink(await api<typeof link>(linkPath));
    setNumber(found);
  }

  useEffect(() => { action.run(load); }, [id]);

  async function reload() {
    await load();
    saved?.();
  }

  async function copyLink() {
    setCopied(false);
    await check?.();
    const made = await send<typeof link>(linkPath, "POST", { widget_id: choice.widget!.id });
    setLink(made);
    await navigator.clipboard?.writeText(made.url).then(() => setCopied(true)).catch(() => undefined);
  }

  async function revoke() {
    setCopied(false);
    await check?.();
    setLink(await api<typeof link>(linkPath, { method: "DELETE" }));
  }

  async function answer(answers: boolean) {
    await check?.();
    setNumber(await send<MetaConnection>(`/whatsapp/${id}/answers`, "PUT", { answers }));
  }

  async function test() {
    await check?.();
    await api(`/whatsapp/${id}/test`, { method: "POST" });
  }

  async function disconnect() {
    if (!window.confirm(t("waAppConfirm"))) return false;
    await check?.();
    await api(`/whatsapp/${id}`, { method: "DELETE" });
    await reload();
  }

  if (!number) return <Problem text={action.error} />;
  const coexistence = number.configured && Boolean(number.coexistence);
  return (
    <>
      {signup ? (
        <fieldset style={block}>
          <legend>{t("waMethod")}</legend>
          {([[false, "waConnect"], [true, "waManual"]] as const).map(([value, label]) => (
            <label key={label} style={{ marginInlineEnd: 16 }}>
              <input type="radio" name="whatsapp-method" checked={manual === value} onChange={() => setManual(value)} />{" "}{t(label)}
            </label>
          ))}
        </fieldset>
      ) : null}
      {coexistence ? (
        <>
          <p role="status">
            <strong>{number.removed ? t("waRemoved") : t("srcConnected")}</strong> · <bdi dir="ltr">{String(number.display_number || "")}</bdi>
          </p>
          <p style={muted}>{t("waAppNumber")}</p>
          <WidgetUses widget={choice.widget} />
        </>
      ) : signup && !manual ? (
        !choice.widgets.length ? <p>{t("waNeedWidget")}</p> : (
          <>
            <p role="status">{t("srcNotConnected")}</p>
            <WidgetSelect choice={choice} />
            <WidgetUses widget={choice.widget} />
            <small style={muted}>{t("waLinkHelp")}</small>
            <div className="row">
              <ActionButton action={copyLink} success={t("created")}>{t("suCopyLink")}</ActionButton>
              {link.url ? <ActionButton className="ghost" action={revoke} success={t("revoked")}>{t("suRevoke")}</ActionButton> : null}
              <ActionButton className="ghost" action={reload} success={t("done")}>{t("suRefresh")}</ActionButton>
              {copied ? <span role="status">{t("suCopied")}</span> : null}
            </div>
            {link.url ? <><pre dir="ltr" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{link.url}</pre><small style={muted}>{t("suExpires")}: {new Date(link.expires_at).toLocaleString()}</small></> : null}
          </>
        )
      ) : (
        <MetaAppSection kind={WHATSAPP} id={id} check={check} saved={() => { action.run(reload); }} chooser={chooser} />
      )}
      {number.configured ? (
        <label style={block}>
          <input type="checkbox" checked={Boolean(number.answers)}
            onChange={(event) => { const on = event.target.checked; action.run(() => answer(on)); }} />{" "}{t("waAnswers")}
        </label>
      ) : null}
      {coexistence ? (
        <p>
          <ActionButton className="ghost" success={t("waTested")} action={test}>{t("waTest")}</ActionButton>{" "}
          <ActionButton className="ghost" success={t("tgDisconnected")} action={disconnect}>{t("tgDisconnect")}</ActionButton>
        </p>
      ) : null}
      <Problem text={action.error} />
    </>
  );
}
