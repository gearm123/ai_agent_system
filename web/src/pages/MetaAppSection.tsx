import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { ActionButton } from "../ui";
import { useWidgetChoice, WidgetSelect, WidgetUses } from "./channelShared";
import { block, CopyBlock, muted, Problem, SaveRow, send, useAction } from "./setupShared";

export interface MetaConnection { configured: boolean; widget_id?: string; webhook_url?: string; verify_token?: string; [field: string]: unknown }

type Key = Parameters<ReturnType<typeof useI18n>["t"]>[0];
export interface MetaKind {
  path: string;
  ids: readonly { name: string; label: Key; optional?: boolean }[];
  shown: string; // the field that names what is connected
  paste: Key; needAll: Key; needWidget: Key; confirm: Key; tested: Key;
}

const SECRETS = [{ name: "token", label: "waToken" }, { name: "app_secret", label: "waSecret" }] as const;

/** Connect something through the company's Meta app. The token and app secret are sent once and never come back. */
export function MetaAppSection({ kind, id, check, saved }: { kind: MetaKind; id: string; check?: () => Promise<void>; saved?: () => void }) {
  const { t } = useI18n();
  const [number, setNumber] = useState<MetaConnection | null>(null);
  const [form, setForm] = useState<Record<string, string>>({});
  const choice = useWidgetChoice(number?.widget_id);
  const action = useAction();

  function show(found: MetaConnection) {
    setNumber(found);
    setForm(Object.fromEntries(kind.ids.map(({ name }) => [name, String(found[name] || "")])));
  }

  useEffect(() => {
    action.run(async () => {
      await check?.();
      await choice.load();
      show(await api<MetaConnection>(`/${kind.path}/${id}`));
    });
  }, [id]);

  function save(event: FormEvent) {
    event.preventDefault();
    const filled = (name: string) => Boolean(form[name]?.trim());
    const complete = kind.ids.every((field) => field.optional || filled(field.name)) && (number?.configured || SECRETS.every((field) => filled(field.name)));
    if (!complete || !choice.widget) return action.fail(t(kind.needAll));
    action.submit(async () => {
      await check?.();
      show(await send<MetaConnection>(`/${kind.path}/${id}`, "PUT", { ...form, widget_id: choice.widget!.id }));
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
    show({ configured: false });
    saved?.();
  }

  return (
    <form onSubmit={save} noValidate>
      {!number ? null : !choice.widgets.length ? <p>{t(kind.needWidget)}</p> : (
        <>
          {number.configured ? (
            <>
              <p role="status"><strong>{t("srcConnected")}</strong> · <bdi dir="ltr">{String(number[kind.shown] || "")}</bdi></p>
              <p style={muted}>{t(kind.paste)}</p>
              <CopyBlock label={t("waWebhook")} value={number.webhook_url || ""} />
              <CopyBlock label={t("waVerify")} value={number.verify_token || ""} />
            </>
          ) : null}
          {[...kind.ids, ...SECRETS].map(({ name, label }) => {
            const secret = name === "token" || name === "app_secret";
            return (
              <label key={name} style={block}>{t(label)}
                <input type={secret ? "password" : "text"} dir="ltr" autoComplete={secret ? "new-password" : "off"} value={form[name] || ""}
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
              <ActionButton className="ghost" success={t(kind.tested)} action={test}>{t("waTest")}</ActionButton>{" "}
              <ActionButton className="ghost" success={t("tgDisconnected")} action={disconnect}>{t("tgDisconnect")}</ActionButton>
            </p>
          ) : null}
        </>
      )}
      <Problem text={action.error} />
    </form>
  );
}
