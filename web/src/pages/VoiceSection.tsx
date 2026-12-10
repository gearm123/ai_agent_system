import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { block, CopyBlock, muted, Problem, SaveRow, send, useAction } from "./setupShared";

interface Voice { enabled: boolean; greeting: string; language: string; voice: string; voices: string[]; webhook_url: string }

/** Phone calls answered by the assistant, on the same Twilio number. */
export function VoiceSection({ id, check }: { id: string; check?: () => Promise<void> }) {
  const { t } = useI18n();
  const [voice, setVoice] = useState<Voice | null>(null);
  const action = useAction();
  const change = (part: Partial<Voice>) => setVoice((found) => (found ? { ...found, ...part } : found));

  useEffect(() => {
    action.run(async () => {
      await check?.();
      setVoice(await api<Voice>(`/twilio/${id}/voice`));
    });
  }, [id]);

  function save(event: FormEvent) {
    event.preventDefault();
    if (!voice) return;
    action.submit(async () => {
      await check?.();
      setVoice(await send<Voice>(`/twilio/${id}/voice`, "PUT", { enabled: voice.enabled, greeting: voice.greeting, language: voice.language, voice: voice.voice }));
    });
  }

  return (
    <form onSubmit={save} noValidate>
      <h3>{t("vcTitle")}</h3>
      {voice ? (
        <>
          <label style={block}><input type="checkbox" checked={voice.enabled} onChange={(event) => change({ enabled: event.target.checked })} /> {t("vcOn")}</label>
          <label style={block}>{t("vcGreeting")}<textarea rows={2} dir="auto" maxLength={500} value={voice.greeting} onChange={(event) => change({ greeting: event.target.value })} /></label>
          <label style={block}>{t("vcLanguage")}
            <select value={voice.language} onChange={(event) => change({ language: event.target.value })}>
              <option value="en">English</option>
              <option value="he">עברית</option>
            </select>
          </label>
          <label style={block}>{t("vcVoice")}
            <select dir="ltr" value={voice.voice} onChange={(event) => change({ voice: event.target.value })}>
              {voice.voices.map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
          </label>
          <SaveRow action={action} />
          <p style={muted}>{t("vcPaste")}</p>
          <CopyBlock label={t("smsWebhook")} value={voice.webhook_url} />
          <p style={muted}>{t("vcAlwaysOn")}</p>
        </>
      ) : null}
      <Problem text={action.error} />
    </form>
  );
}
