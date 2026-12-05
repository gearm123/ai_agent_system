import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { ActionButton } from "../ui";
import { block, muted, Problem, SaveRow, send, useAction } from "./setupShared";

export interface TelegramBot { configured: boolean; bot_username?: string; widget_id?: string }
interface WidgetRow { id: string; public_key: string; agent_name: string; handoff_mode: string; handoff_email: string }

export const telegramLink = (username: string) => `https://t.me/${username}`;

/** Connect the company's own Telegram bot. The token is sent once and never comes back. */
export function TelegramSection({ id, check, saved }: { id: string; check?: () => Promise<void>; saved?: () => void }) {
  const { t } = useI18n();
  const [bot, setBot] = useState<TelegramBot | null>(null);
  const [widgets, setWidgets] = useState<WidgetRow[]>([]);
  const [token, setToken] = useState("");
  const [chosen, setChosen] = useState("");
  const action = useAction();

  useEffect(() => {
    action.run(async () => {
      await check?.();
      setWidgets(await api<WidgetRow[]>("/staff/widgets"));
      setBot(await api<TelegramBot>(`/telegram/${id}`));
    });
  }, [id]);

  const usual = widgets.find((item) => item.agent_name === "website-assistant") || widgets[0];
  const widget = widgets.find((item) => item.id === (bot?.configured ? bot.widget_id : chosen || usual?.id));
  const describe = (row: WidgetRow) => `${row.agent_name} · ${row.public_key.slice(0, 10)}…`;

  function save(event: FormEvent) {
    event.preventDefault();
    if (!token.trim() || !widget) return action.fail(t("tgNeedToken"));
    action.submit(async () => {
      await check?.();
      setBot(await send<TelegramBot>(`/telegram/${id}`, "PUT", { token: token.trim(), widget_id: widget.id }));
      setToken("");
      saved?.();
    });
  }

  async function disconnect() {
    if (!window.confirm(t("tgConfirm"))) return false;
    await check?.();
    await api(`/telegram/${id}`, { method: "DELETE" });
    setBot({ configured: false });
    saved?.();
  }

  const uses = widget ? (
    <p>
      {t("tgAgent")}: <bdi>{describe(widget)}</bdi><br />
      {t("suHandoff")}: {t(widget.handoff_mode === "notify" ? "suNotify" : "suTeam")}
      {widget.handoff_mode === "notify" && widget.handoff_email ? <> · <bdi>{widget.handoff_email}</bdi></> : null}
    </p>
  ) : null;

  return (
    <form className="card" onSubmit={save} noValidate>
      <h4>{t("suTelegram")}</h4>
      {!bot ? null : bot.configured ? (
        <>
          <p role="status"><strong>{t("srcConnected")}</strong> · <a href={telegramLink(bot.bot_username || "")} target="_blank" rel="noreferrer"><bdi dir="ltr">@{bot.bot_username}</bdi></a></p>
          <p><a href={telegramLink(bot.bot_username || "")} target="_blank" rel="noreferrer"><bdi dir="ltr">{telegramLink(bot.bot_username || "")}</bdi></a></p>
          {uses}
          <ActionButton className="ghost" success={t("tgDisconnected")} action={disconnect}>{t("tgDisconnect")}</ActionButton>
        </>
      ) : widgets.length ? (
        <>
          <label style={block}>{t("tgToken")}<input type="password" dir="ltr" autoComplete="new-password" value={token} onChange={(event) => setToken(event.target.value)} /><small style={muted}>{t("tgTokenHelp")}</small></label>
          <label style={block}>{t("suWidget")}
            <select value={widget?.id || ""} onChange={(event) => setChosen(event.target.value)}>
              {widgets.map((item) => <option key={item.id} value={item.id}>{describe(item)}</option>)}
            </select>
          </label>
          {uses}
          <SaveRow action={action} />
        </>
      ) : <p>{t("tgNeedWidget")}</p>}
      <Problem text={action.error} />
    </form>
  );
}
