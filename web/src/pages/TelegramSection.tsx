import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { ActionButton } from "../ui";
import { useWidgetChoice, WidgetSelect, WidgetUses } from "./channelShared";
import { block, muted, Problem, SaveRow, send, useAction } from "./setupShared";

export interface TelegramBot { configured: boolean; bot_username?: string; widget_id?: string }
export const telegramLink = (username: string) => `https://t.me/${username}`;

/** Connect the company's own Telegram bot. The token is sent once and never comes back. */
export function TelegramSection({ id, check, saved }: { id: string; check?: () => Promise<void>; saved?: () => void }) {
  const { t } = useI18n();
  const [bot, setBot] = useState<TelegramBot | null>(null);
  const [token, setToken] = useState("");
  const choice = useWidgetChoice(bot?.configured ? bot.widget_id : undefined);
  const { widgets, widget } = choice;
  const action = useAction();

  useEffect(() => {
    action.run(async () => {
      await check?.();
      await choice.load();
      setBot(await api<TelegramBot>(`/telegram/${id}`));
    });
  }, [id]);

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

  return (
    <form onSubmit={save} noValidate>
      {!bot ? null : bot.configured ? (
        <>
          <p role="status"><strong>{t("srcConnected")}</strong> · <a href={telegramLink(bot.bot_username || "")} target="_blank" rel="noreferrer"><bdi dir="ltr">@{bot.bot_username}</bdi></a></p>
          <p><a href={telegramLink(bot.bot_username || "")} target="_blank" rel="noreferrer"><bdi dir="ltr">{telegramLink(bot.bot_username || "")}</bdi></a></p>
          <WidgetUses widget={widget} />
          <ActionButton className="ghost" success={t("tgDisconnected")} action={disconnect}>{t("tgDisconnect")}</ActionButton>
        </>
      ) : widgets.length ? (
        <>
          <label style={block}>{t("tgToken")}<input type="password" dir="ltr" autoComplete="new-password" value={token} onChange={(event) => setToken(event.target.value)} /><small style={muted}>{t("tgTokenHelp")}</small></label>
          <WidgetSelect choice={choice} />
          <WidgetUses widget={widget} />
          <SaveRow action={action} />
        </>
      ) : <p>{t("tgNeedWidget")}</p>}
      <Problem text={action.error} />
    </form>
  );
}
