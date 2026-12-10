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

interface Rules {
  who: "new" | "all"; delay_minutes: number; quiet_hours: number; known_on_reply: boolean;
  outside_hours: { enabled: boolean; days: number[]; from: string; to: string };
}
interface Sync { contacts?: { state: string }; history?: { state: string; progress?: number } }

const SYNC_STATES: Record<string, "waSyncRequested" | "waSyncReceiving" | "waSyncDone" | "waSyncDeclined" | "waSyncFailed"> = {
  requested: "waSyncRequested", receiving: "waSyncReceiving", done: "waSyncDone", declined: "waSyncDeclined", failed: "waSyncFailed",
};

/** What Meta was asked to send after connecting. A number connected before that was asked has no state. */
function SyncState({ sync }: { sync: Sync | null }) {
  const { t } = useI18n();
  if (!sync) return <p role="status">{t("waSyncNever")}</p>;
  return (
    <p style={muted}>
      {([["waSyncContacts", sync.contacts], ["waSyncHistory", sync.history]] as const).map(([label, part]) => part ? (
        <span key={label} style={{ display: "block" }}>
          {t(label)}: {t(SYNC_STATES[part.state] || "waSyncRequested")}{part.state === "receiving" && "progress" in part ? ` (${part.progress}%)` : ""}
        </span>
      ) : null)}
    </p>
  );
}

function AnswerRules({ id, saved, check }: { id: string; saved: Rules; check?: () => Promise<void> }) {
  const { t, lang } = useI18n();
  const [rules, setRules] = useState(saved);
  const hours = rules.outside_hours;
  const changeHours = (part: Partial<Rules["outside_hours"]>) => setRules((found) => ({ ...found, outside_hours: { ...found.outside_hours, ...part } }));
  const dayName = (day: number) => new Date(Date.UTC(2023, 0, 1 + day)).toLocaleDateString(lang, { weekday: "short", timeZone: "UTC" }); // 1 Jan 2023 was a Sunday

  async function save() {
    await check?.();
    const found = await send<{ rules: Rules }>(`/whatsapp/${id}/rules`, "PUT", rules);
    setRules(found.rules);
  }

  return (
    <fieldset style={block}>
      <legend>{t("waRules")}</legend>
      <label style={block}>{t("waWho")}{" "}
        <select value={rules.who} onChange={(event) => setRules({ ...rules, who: event.target.value as Rules["who"] })}>
          <option value="new">{t("waWhoNew")}</option>
          <option value="all">{t("waWhoAll")}</option>
        </select>
      </label>
      <label style={block}>{t("waDelay")}{" "}
        <input type="number" min={0} max={720} value={rules.delay_minutes} onChange={(event) => setRules({ ...rules, delay_minutes: Number(event.target.value) })} />
      </label>
      <label style={block}>{t("waQuiet")}{" "}
        <input type="number" min={0} max={720} value={rules.quiet_hours} onChange={(event) => setRules({ ...rules, quiet_hours: Number(event.target.value) })} />
      </label>
      <label style={block}>
        <input type="checkbox" checked={rules.known_on_reply} onChange={(event) => setRules({ ...rules, known_on_reply: event.target.checked })} />{" "}{t("waKnownOnReply")}
      </label>
      <label style={block}>
        <input type="checkbox" checked={hours.enabled} onChange={(event) => changeHours({ enabled: event.target.checked })} />{" "}{t("waOutside")}
      </label>
      {hours.enabled ? (
        <>
          <div className="row">
            {[0, 1, 2, 3, 4, 5, 6].map((day) => (
              <label key={day}><input type="checkbox" checked={hours.days.includes(day)} onChange={(event) => changeHours({ days: event.target.checked ? [...hours.days, day].sort() : hours.days.filter((found) => found !== day) })} /> {dayName(day)}</label>
            ))}
          </div>
          <div className="row">
            <label>{t("vcFrom")} <input type="time" value={hours.from} onChange={(event) => changeHours({ from: event.target.value })} /></label>
            <label>{t("vcTo")} <input type="time" value={hours.to} onChange={(event) => changeHours({ to: event.target.value })} /></label>
          </div>
        </>
      ) : null}
      <ActionButton action={save} success={t("done")}>{t("waRulesSave")}</ActionButton>
    </fieldset>
  );
}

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
          <SyncState sync={(number.sync as Sync | null | undefined) || null} />
          {number.rules ? <AnswerRules key={id} id={id} check={check} saved={number.rules as Rules} /> : null}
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
