import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { ActionButton } from "../ui";
import { useWidgetChoice, WidgetSelect, WidgetUses } from "./channelShared";
import { block, CopyBlock, muted, Problem, SaveRow, send, useAction } from "./setupShared";

export interface MetaConnection { configured: boolean; platform?: boolean; platform_available?: boolean; widget_id?: string; webhook_url?: string; verify_token?: string; [field: string]: unknown }

type Key = Parameters<ReturnType<typeof useI18n>["t"]>[0];
export interface MetaKind {
  path: string;
  ids: readonly { name: string; label: Key; optional?: boolean }[];
  shown: string; // the field that names what is connected
  link?: boolean; // with the platform app the customer connects through a link; otherwise the IDs are typed here
  paste: Key; needAll: Key; needWidget: Key; confirm: Key; tested: Key;
}

const SECRETS = [{ name: "token", label: "waToken" }, { name: "app_secret", label: "waSecret" }] as const;

/** Connect something through the company's Meta app or the platform's. The token and app secret are sent once and never
 * come back. `chooser` is the platform admin's setup page, which picks between the two apps and makes connect links. */
export function MetaAppSection({ kind, id, check, saved, chooser }: { kind: MetaKind; id: string; check?: () => Promise<void>; saved?: () => void; chooser?: boolean }) {
  const { t } = useI18n();
  const [number, setNumber] = useState<MetaConnection | null>(null);
  const [form, setForm] = useState<Record<string, string>>({});
  const [picked, setPicked] = useState<boolean | null>(null);
  const [link, setLink] = useState({ url: "", expires_at: "" });
  const [copied, setCopied] = useState(false);
  const choice = useWidgetChoice(number?.widget_id);
  const action = useAction();
  const platform = picked ?? (number?.configured ? Boolean(number.platform) : Boolean(link.url));
  const byLink = platform && Boolean(kind.link);
  const secrets = platform ? SECRETS.slice(0, 1) : SECRETS;
  const stored = (name: string) => Boolean(number?.configured) && !(name === "app_secret" && number?.platform);
  const linkPath = `/staff/onboarding/${id}/facebook-link`;

  function show(found: MetaConnection) {
    setNumber(found);
    setForm(Object.fromEntries(kind.ids.map(({ name }) => [name, String(found[name] || "")])));
  }

  async function load() {
    await check?.();
    await choice.load();
    if (chooser && kind.link) setLink(await api<typeof link>(linkPath));
    show(await api<MetaConnection>(`/${kind.path}/${id}`));
  }

  useEffect(() => { action.run(load); }, [id]);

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

  async function refresh() {
    await load();
    saved?.();
  }

  function save(event: FormEvent) {
    event.preventDefault();
    if (byLink) return;
    const filled = (name: string) => Boolean(form[name]?.trim());
    const complete = kind.ids.every((field) => field.optional || filled(field.name)) && secrets.every((field) => stored(field.name) || filled(field.name));
    if (!complete || !choice.widget) return action.fail(t(kind.needAll));
    action.submit(async () => {
      await check?.();
      show(await send<MetaConnection>(`/${kind.path}/${id}`, "PUT", { ...form, widget_id: choice.widget!.id, platform }));
      saved?.();
    });
  }

  async function test() {
    await check?.();
    await api(`/${kind.path}/${id}/test`, { method: "POST" });
  }

  async function disconnect() {
    if (!window.confirm(t(kind.confirm))) return false;
    await check?.();
    await api(`/${kind.path}/${id}`, { method: "DELETE" });
    setPicked(platform);
    show({ configured: false, platform_available: number?.platform_available });
    saved?.();
  }

  return (
    <form onSubmit={save} noValidate>
      {!number ? null : !choice.widgets.length ? <p>{t(kind.needWidget)}</p> : (
        <>
          {chooser ? (
            <fieldset style={block}>
              <legend>{t("maMode")}</legend>
              {([[true, "maPlatform"], [false, "maOwn"]] as const).map(([value, label]) => (
                <label key={label} style={{ marginInlineEnd: 16 }}>
                  <input type="radio" name={`${kind.path}-mode`} checked={platform === value} onChange={() => setPicked(value)}
                    disabled={value ? !number.platform_available : Boolean(kind.link && number.configured && number.platform)} />{" "}{t(label)}
                </label>
              ))}
              {!number.platform_available ? <small style={muted}>{t("maUnavailable")}</small> : null}
            </fieldset>
          ) : null}
          {number.configured ? (
            <p role="status"><strong>{t("srcConnected")}</strong> · <bdi dir="ltr">{String(number[kind.shown] || "")}</bdi></p>
          ) : byLink ? <p role="status">{t("srcNotConnected")}</p> : null}
          {number.configured && !number.platform && !platform ? (
            <>
              <p style={muted}>{t(kind.paste)}</p>
              <CopyBlock label={t("waWebhook")} value={number.webhook_url || ""} />
              <CopyBlock label={t("waVerify")} value={number.verify_token || ""} />
            </>
          ) : null}
          {byLink ? (
            number.configured && number.platform ? (
              <>
                {number.instagram_id ? <p>{t("fbInstagramLinked")}: <bdi dir="ltr">{String(number.instagram_id)}</bdi></p> : null}
                <WidgetUses widget={choice.widget} />
              </>
            ) : number.configured ? <p style={muted}>{t("maSwitch")}</p> : chooser ? (
              <>
                <WidgetSelect choice={choice} />
                <WidgetUses widget={choice.widget} />
                <small style={muted}>{t("fbLinkHelp")}</small>
                <div className="row">
                  <ActionButton action={copyLink} success={t("created")}>{t("suCopyLink")}</ActionButton>
                  {link.url ? <ActionButton className="ghost" action={revoke} success={t("revoked")}>{t("suRevoke")}</ActionButton> : null}
                  <ActionButton className="ghost" action={refresh} success={t("done")}>{t("suRefresh")}</ActionButton>
                  {copied ? <span role="status">{t("suCopied")}</span> : null}
                </div>
                {link.url ? <><pre dir="ltr" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{link.url}</pre><small style={muted}>{t("suExpires")}: {new Date(link.expires_at).toLocaleString()}</small></> : null}
              </>
            ) : null
          ) : (
            <>
              {platform ? <p style={muted}>{t("waPlatformHelp")}</p> : null}
              {[...kind.ids, ...secrets].map(({ name, label }) => {
                const secret = name === "token" || name === "app_secret";
                return (
                  <label key={name} style={block}>{t(label)}
                    <input type={secret ? "password" : "text"} dir="ltr" autoComplete={secret ? "new-password" : "off"} value={form[name] || ""}
                      onChange={(event) => setForm({ ...form, [name]: event.target.value })} />
                    {secret && stored(name) ? <small style={muted}>{t("waKeep")}</small> : null}
                  </label>
                );
              })}
              <WidgetSelect choice={choice} />
              <WidgetUses widget={choice.widget} />
              <SaveRow action={action} />
            </>
          )}
          {number.configured ? (
            <p>
              {byLink ? null : <><ActionButton className="ghost" success={t(kind.tested)} action={test}>{t("waTest")}</ActionButton>{" "}</>}
              <ActionButton className="ghost" success={t("tgDisconnected")} action={disconnect}>{t("tgDisconnect")}</ActionButton>
            </p>
          ) : null}
        </>
      )}
      <Problem text={action.error} />
    </form>
  );
}
