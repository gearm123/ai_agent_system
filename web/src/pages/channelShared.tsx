import { useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { block } from "./setupShared";

export interface WidgetRow { id: string; public_key: string; agent_name: string; handoff_mode: string; handoff_email: string }

const describe = (row: WidgetRow) => `${row.agent_name} · ${row.public_key.slice(0, 10)}…`;

/** The widget whose agent and handoff settings a chat app uses: the saved one, else the one picked. */
export function useWidgetChoice(saved?: string) {
  const [widgets, setWidgets] = useState<WidgetRow[]>([]);
  const [chosen, setChosen] = useState("");
  const load = async () => setWidgets(await api<WidgetRow[]>("/staff/widgets"));
  const usual = widgets.find((item) => item.agent_name === "website-assistant") || widgets[0];
  const widget = widgets.find((item) => item.id === (chosen || saved || usual?.id));
  return { widgets, widget, setChosen, load };
}

export function WidgetSelect({ choice }: { choice: ReturnType<typeof useWidgetChoice> }) {
  const { t } = useI18n();
  return (
    <label style={block}>{t("suWidget")}
      <select value={choice.widget?.id || ""} onChange={(event) => choice.setChosen(event.target.value)}>
        {choice.widgets.map((item) => <option key={item.id} value={item.id}>{describe(item)}</option>)}
      </select>
    </label>
  );
}

export function WidgetUses({ widget }: { widget?: WidgetRow }) {
  const { t } = useI18n();
  return widget ? (
    <p>
      {t("tgAgent")}: <bdi>{describe(widget)}</bdi><br />
      {t("suHandoff")}: {t(widget.handoff_mode === "notify" ? "suNotify" : "suTeam")}
      {widget.handoff_mode === "notify" && widget.handoff_email ? <> · <bdi>{widget.handoff_email}</bdi></> : null}
    </p>
  ) : null;
}
