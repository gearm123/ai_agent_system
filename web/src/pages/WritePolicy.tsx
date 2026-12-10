import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { Button, notify } from "../ui";
import { Advanced, Group } from "./sectionLayout";

const TOOLS = ["company_api_request", "email_send", "send_sms", "drive_upload_file", "drive_move_file", "drive_create_draft_document"];
const METHODS = ["POST", "PUT", "PATCH", "DELETE"];
const EXAMPLE = `[{"method": "PATCH", "path": "/orders/{id}", "read": "/orders/{id}"},
 {"method": "POST", "path": "/orders", "delete": "/orders/{id}"}]`;

type Decision = "auto" | "approve" | "block";
interface Rule { tool: string; method: string; path: string; decision: Decision }
interface Stored {
  write_policy: {
    default: "approve" | "auto";
    approve_deletes: boolean;
    approve_bulk_over: number;
    rules: { match: { tool: string; method?: string | null; path?: string | null }; decision: Decision }[];
  };
  company_api_write_paths: object[];
  connected_write_tools?: string[];
}

export function WritePolicy() {
  const { t } = useI18n();
  const [mode, setMode] = useState<"approve" | "auto">("approve");
  const [deletes, setDeletes] = useState(true);
  const [bulk, setBulk] = useState("10");
  const [rules, setRules] = useState<Rule[]>([]);
  const [paths, setPaths] = useState("[]");
  const [loaded, setLoaded] = useState(false);
  const [connected, setConnected] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  function show(row: Stored) {
    const policy = row.write_policy;
    setMode(policy.default);
    setDeletes(policy.approve_deletes);
    setBulk(String(policy.approve_bulk_over));
    setRules(policy.rules.map((rule) => ({ tool: rule.match.tool, method: rule.match.method || "", path: rule.match.path || "", decision: rule.decision })));
    setPaths(JSON.stringify(row.company_api_write_paths || [], null, 2));
    if (row.connected_write_tools) setConnected(row.connected_write_tools);
  }

  useEffect(() => {
    api<Stored>("/staff/settings").then((row) => { show(row); setLoaded(true); }).catch((reason: Error) => setError(reason.message));
  }, []);

  function edit(index: number, change: Partial<Rule>) {
    setRules((rows) => rows.map((row, at) => (at === index ? { ...row, ...change } : row)));
  }

  function save(event: FormEvent) {
    event.preventDefault();
    let mapping: unknown;
    try {
      mapping = JSON.parse(paths.trim() || "[]");
    } catch (reason) {
      setError(`${t("wpBadJson")}: ${(reason as Error).message}`);
      return;
    }
    if (!Array.isArray(mapping)) {
      setError(t("wpNotList"));
      return;
    }
    setError("");
    setSaving(true);
    api<Stored>("/staff/settings", { method: "PUT", body: JSON.stringify({
      write_policy: {
        default: mode,
        approve_deletes: deletes,
        approve_bulk_over: Number(bulk),
        rules: rules.map((rule) => {
          const api_ = rule.tool === "company_api_request";
          return {
            match: { tool: rule.tool, method: (api_ && rule.method) || null, path: (api_ && rule.path.trim()) || null },
            decision: rule.decision,
          };
        }),
      },
      company_api_write_paths: mapping,
    }) }).then((row) => { show(row); notify("saved", t("wpSaved")); })
      .catch((reason: Error) => { setError(reason.message); notify("error", reason.message); })
      .finally(() => setSaving(false));
  }

  const tools = [...TOOLS, ...connected];
  const help = { display: "block", color: "#777", marginTop: 3 } as const;
  const block = { display: "block", marginBottom: 12 } as const;
  const narrow = { width: "auto" } as const;
  return (
    <form className="cards" onSubmit={save}>
      <Group>
        <small style={{ ...help, marginBottom: 12 }}>{t("helpPolicy")}</small>
        <label style={block}>
          <strong style={{ display: "block", marginBottom: 4 }}>{t("wpMode")}</strong>
          <select value={mode} onChange={(event) => setMode(event.target.value as "approve" | "auto")}>
            <option value="approve">{t("wpModeApprove")}</option>
            <option value="auto">{t("wpModeAuto")}</option>
          </select>
        </label>
        <label style={block}>
          <input type="checkbox" style={{ width: "auto", marginInlineEnd: 8 }} checked={deletes} onChange={(event) => setDeletes(event.target.checked)} />
          {t("wpDeletes")}
        </label>
        <label style={block}>
          <strong style={{ display: "block", marginBottom: 4 }}>{t("wpBulk")}</strong>
          <input type="number" min={0} step={1} required value={bulk} onChange={(event) => setBulk(event.target.value)} />
        </label>
      </Group>
      <Advanced>
        <strong>{t("wpRules")}</strong>
        <small style={{ ...help, marginBottom: 8 }}>{t("wpRulesHelp")}</small>
        {rules.map((rule, index) => (
          <div key={index} className="row" style={{ marginBottom: 8, flexWrap: "wrap" }}>
            <select style={narrow} aria-label={t("wpTool")} value={rule.tool} onChange={(event) => edit(index, { tool: event.target.value })}>
              {(tools.includes(rule.tool) ? tools : [...tools, rule.tool]).map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
            <select style={narrow} aria-label={t("wpMethod")} disabled={rule.tool !== "company_api_request"} value={rule.method} onChange={(event) => edit(index, { method: event.target.value })}>
              <option value="">{t("wpAnyMethod")}</option>
              {(!rule.method || METHODS.includes(rule.method) ? METHODS : [...METHODS, rule.method]).map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
            <input style={narrow} dir="ltr" aria-label={t("wpPath")} placeholder={`${t("wpPath")} /orders/*`} disabled={rule.tool !== "company_api_request"} value={rule.path} onChange={(event) => edit(index, { path: event.target.value })} />
            <select style={narrow} aria-label={t("wpDecision")} value={rule.decision} onChange={(event) => edit(index, { decision: event.target.value as Decision })}>
              <option value="auto">{t("wpAuto")}</option>
              <option value="approve">{t("wpApprove")}</option>
              <option value="block">{t("wpBlock")}</option>
            </select>
            <button className="ghost" type="button" onClick={() => { setRules((rows) => rows.filter((_, at) => at !== index)); }}>{t("wpRemove")}</button>
          </div>
        ))}
        <button className="ghost" type="button" onClick={() => { setRules((rows) => [...rows, { tool: TOOLS[0], method: "", path: "", decision: "approve" }]); }}>{t("wpAdd")}</button>
        <label style={{ ...block, marginTop: 16 }}>
          <strong style={{ display: "block", marginBottom: 4 }}>{t("wpPaths")}</strong>
          <textarea rows={10} dir="ltr" spellCheck={false} style={{ fontFamily: "monospace" }} value={paths} onChange={(event) => setPaths(event.target.value)} />
          <small style={help}>{t("wpPathsHelp")}</small>
          <pre dir="ltr" style={{ ...help, overflowX: "auto" }}>{EXAMPLE}</pre>
        </label>
      </Advanced>
      <Button type="submit" busy={saving} disabled={!loaded}>{t("save")}</Button>
      {error ? <p className="error" role="alert">{error}</p> : null}
    </form>
  );
}
