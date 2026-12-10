import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { block, CopyBlock, muted, Problem, SaveRow, send, useAction } from "./setupShared";

interface Hours { days: number[]; from: string; to: string; timezone: string }
interface Voice { enabled: boolean; greeting: string; language: string; voice: string; voices: string[]; webhook_url: string; transfer_numbers: string[]; hours: Hours; ring_seconds: number }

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

  const changeHours = (part: Partial<Hours>) => setVoice((found) => (found ? { ...found, hours: { ...found.hours, ...part } } : found));

  function save(event: FormEvent) {
    event.preventDefault();
    if (!voice) return;
    action.submit(async () => {
      await check?.();
      setVoice(await send<Voice>(`/twilio/${id}/voice`, "PUT", { enabled: voice.enabled, greeting: voice.greeting, language: voice.language, voice: voice.voice, transfer_numbers: voice.transfer_numbers, hours: voice.hours, ring_seconds: voice.ring_seconds }));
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
          <label style={block}>{t("vcNumbers")}<textarea rows={3} dir="ltr" value={voice.transfer_numbers.join("\n")} onChange={(event) => change({ transfer_numbers: event.target.value.split("\n") })} /></label>
          <fieldset style={block}>
            <legend>{t("vcHours")}</legend>
            <div className="row">
              {t("vcDays").split(",").map((name, day) => (
                <label key={day}><input type="checkbox" checked={voice.hours.days.includes(day)} onChange={(event) => changeHours({ days: event.target.checked ? [...voice.hours.days, day].sort() : voice.hours.days.filter((found) => found !== day) })} /> {name}</label>
              ))}
            </div>
            <div className="row">
              <label>{t("vcFrom")} <input type="time" value={voice.hours.from} onChange={(event) => changeHours({ from: event.target.value })} /></label>
              <label>{t("vcTo")} <input type="time" value={voice.hours.to} onChange={(event) => changeHours({ to: event.target.value })} /></label>
              <label>{t("vcZone")} <input dir="ltr" value={voice.hours.timezone} onChange={(event) => changeHours({ timezone: event.target.value })} /></label>
            </div>
          </fieldset>
          <label style={block}>{t("vcRing")} <input type="number" min={5} max={60} value={voice.ring_seconds} onChange={(event) => change({ ring_seconds: Number(event.target.value) })} /></label>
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
