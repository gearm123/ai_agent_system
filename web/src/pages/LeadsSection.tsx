import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { block, muted, Problem, SaveRow, send, useAction } from "./setupShared";
import { Group } from "./sectionLayout";

interface Connection { id: string; name: string; kind: string; template: string }
interface Preset { method: string; path: string; body: string }
interface Settings { lead_connections: Connection[]; lead_config: { enabled: boolean; auto: boolean; connection: string; method: string; path: string; body: string }; lead_presets: Record<string, Preset>; }

const box = { width: "auto", marginInlineEnd: 6 };

/** Website leads: pushing each new lead to one REST Company API connection. Staff are always notified. */
export function LeadsSection({ check, saved }: { id: string; check: () => Promise<void>; saved: () => void }) {
  const { t } = useI18n();
  const [form, setForm] = useState({ enabled: false, auto: false, connection: "", method: "", path: "", body: "" });
  const [connections, setConnections] = useState<Connection[]>([]);
  const [presets, setPresets] = useState<Record<string, Preset>>({});
  const action = useAction();

  function show(data: Settings) {
    setForm(data.lead_config);
    setPresets(data.lead_presets);
    setConnections(data.lead_connections.filter((item) => item.kind === "rest"));
  }

  useEffect(() => { action.run(async () => { await check(); show(await api<Settings>("/staff/settings")); }); }, []);

  const preset = presets[connections.find((item) => item.id === form.connection)?.template ?? ""];

  function submit(event: FormEvent) {
    event.preventDefault();
    action.submit(async () => {
      await check();
      show(await send<Settings>("/staff/settings", "PUT", { lead_config: form }));
      saved();
    });
  }

  return (
    <Group title={t("leadTitle")}>
      <small style={muted}>{t("leadHelp")}</small>
      <form onSubmit={submit}>
        <label style={block}><input type="checkbox" style={box} checked={form.enabled} onChange={(event) => setForm({ ...form, enabled: event.target.checked })} />{t("leadPush")}</label>
        {form.enabled ? (
          <>
            <label style={block}>{t("leadConnection")}
              <select value={form.connection} required onChange={(event) => setForm({ ...form, connection: event.target.value })}>
                <option value="">{t("leadChoose")}</option>
                {connections.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
              </select>
              {connections.length ? null : <small style={muted}>{t("leadNoConnection")}</small>}
            </label>
            <label style={block}>{t("leadMethod")}
              <select value={form.method} onChange={(event) => setForm({ ...form, method: event.target.value })}>
                <option value="">{preset ? preset.method : "POST"}</option>
                {["POST", "PUT", "PATCH"].map((item) => <option key={item}>{item}</option>)}
              </select>
            </label>
            <label style={block}>{t("leadPath")}<input dir="ltr" maxLength={300} placeholder={preset?.path ?? "/contacts"} value={form.path} onChange={(event) => setForm({ ...form, path: event.target.value })} /></label>
            <label style={block}>{t("leadBody")}<textarea dir="ltr" rows={6} maxLength={4000} placeholder={preset?.body ?? '{"name": "{name}", "email": "{email}"}'} value={form.body} onChange={(event) => setForm({ ...form, body: event.target.value })} /></label>
            <small style={muted}>{preset ? t("leadPreset") : t("leadPlaceholders")} <bdi dir="ltr">{"{name} {email} {phone} {interest} {summary}"}</bdi></small>
            <label style={block}><input type="checkbox" style={box} checked={form.auto} onChange={(event) => setForm({ ...form, auto: event.target.checked })} />{t("leadAuto")}</label>
            <small style={muted}>{form.auto ? t("leadAutoHelp") : t("leadApproval")}</small>
          </>
        ) : null}
        <SaveRow action={action} />
      </form>
      <Problem text={action.error} />
    </Group>
  );
}
