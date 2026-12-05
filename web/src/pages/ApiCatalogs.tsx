import { useI18n } from "../i18n";
import { block, muted } from "./setupShared";

export interface Catalog { path: string; id_field: string; page_param: string; limit_param: string; max_records: number; visitor_visible?: boolean }

const NEW: Catalog = { path: "", id_field: "", page_param: "", limit_param: "", max_records: 1000, visitor_visible: false };
const TEXT = [["path", "catPath"], ["id_field", "catId"], ["page_param", "catPage"], ["limit_param", "catLimit"]] as const;

/** Allowed GET list endpoints that are synced into the knowledge base. Saved with the rest of the section. */
export function ApiCatalogs({ rows, change }: { rows: Catalog[]; change: (rows: Catalog[]) => void }) {
  const { t } = useI18n();
  const edit = (index: number, values: Partial<Catalog>) => change(rows.map((row, at) => (at === index ? { ...row, ...values } : row)));
  return (
    <div style={block}>
      <strong>{t("catTitle")}</strong>
      <small style={muted}>{t("catHelp")}</small>
      {rows.map((row, index) => (
        <div key={index} className="row" style={{ marginBottom: 8, flexWrap: "wrap" }}>
          {TEXT.map(([key, label]) => (
            <input key={key} style={{ width: "auto" }} dir="ltr" list={key === "path" ? "allowed-paths" : undefined} aria-label={t(label)} placeholder={t(label)} value={row[key]} onChange={(event) => edit(index, { [key]: event.target.value })} />
          ))}
          <input style={{ width: 110 }} type="number" min={1} max={5000} aria-label={t("catMax")} title={t("catMax")} value={row.max_records} onChange={(event) => edit(index, { max_records: Number(event.target.value) })} />
          <label className="row"><input style={{ width: "auto" }} type="checkbox" checked={!!row.visitor_visible} onChange={(event) => edit(index, { visitor_visible: event.target.checked })} />{t("catVisitors")}</label>
          <button className="ghost" type="button" onClick={() => change(rows.filter((_, at) => at !== index))}>{t("wpRemove")}</button>
        </div>
      ))}
      <button className="ghost" type="button" onClick={() => change([...rows, NEW])}>{t("catAdd")}</button>
    </div>
  );
}
