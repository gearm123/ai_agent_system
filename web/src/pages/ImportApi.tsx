import { ChangeEvent, useState } from "react";
import { useI18n } from "../i18n";
import { Button } from "../ui";
import { block, muted, Problem, send, useAction } from "./setupShared";

export interface ImportedSettings {
  company_api_base_url: string; company_api_auth: string; company_api_guide: string;
  company_api_paths: string[]; company_api_write_paths: object[];
}
interface Endpoint { method: string; path: string; tag: string; summary: string }
interface Proposal { base_url: string; auth: string; guide: string; allowed_paths: string[]; write_paths: object[] }
interface Answer { kind: "openapi" | "ai"; limit: number; endpoints: Endpoint[]; proposal: Proposal | null; warnings: string[] }
interface Draft { base: string; auth: string; guide: string; paths: string; mappings: string }

const lines = (text: string) => text.split("\n").map((item) => item.trim()).filter(Boolean);
const mono = { fontFamily: "monospace" } as const;

/** A stable spelling, so two mappings that differ only in key order compare equal. */
const spell = (item: object) => JSON.stringify(item, Object.keys(item).sort());

function parsed(text: string): object[] | null {
  try {
    const value = JSON.parse(text.trim() || "[]");
    return Array.isArray(value) && value.every((item) => item && typeof item === "object") ? value : null;
  } catch {
    return null;
  }
}

function changes(before: string[], after: string[]) {
  return [...before.filter((item) => !after.includes(item)).map((item) => `- ${item}`), ...after.filter((item) => !before.includes(item)).map((item) => `+ ${item}`)];
}

export function ImportApi({ current, check, apply }: { current: ImportedSettings; check: () => Promise<void>; apply: (values: ImportedSettings) => Promise<void> }) {
  const { t } = useI18n();
  const [url, setUrl] = useState("");
  const [text, setText] = useState("");
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [tags, setTags] = useState<string[]>([]);
  const [paths, setPaths] = useState<string[]>([]);
  const [draft, setDraft] = useState<Draft | null>(null);
  const action = useAction();

  function reset() {
    setAnswer(null);
    setTags([]);
    setPaths([]);
    setDraft(null);
  }

  function read(selection: { tags: string[]; paths: string[] }) {
    setDraft(null);
    action.submit(async () => {
      await check();
      const found = await send<Answer>("/staff/company-api/import", "POST", { ...(url.trim() ? { url } : { text }), ...selection });
      setAnswer(found);
      const made = found.proposal;
      if (made) setDraft({ base: made.base_url, auth: made.auth, guide: made.guide, paths: made.allowed_paths.join("\n"), mappings: JSON.stringify(made.write_paths, null, 2) });
    }, t("done"));
  }

  function upload(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) return;
    reset();
    setUrl("");
    action.submit(async () => setText(await file.text()), "");
  }

  function save() {
    if (!draft) return;
    const mappings = parsed(draft.mappings);
    if (!mappings) return action.fail(t("wpBadJson"));
    action.submit(async () => {
      await apply({ company_api_base_url: draft.base.trim(), company_api_auth: draft.auth.trim(), company_api_guide: draft.guide, company_api_paths: lines(draft.paths), company_api_write_paths: mappings });
      reset();
    });
  }

  const toggle = (list: string[], set: (next: string[]) => void, item: string) => set(list.includes(item) ? list.filter((other) => other !== item) : [...list, item]);
  const endpoints = answer?.endpoints || [];
  const chosen = endpoints.filter((row) => tags.includes(row.tag) || paths.includes(row.path)).length;
  const box = (key: string, list: string[], set: (next: string[]) => void, note: string) => (
    <label key={key} style={{ display: "block" }}>
      <input type="checkbox" style={{ width: "auto", marginInlineEnd: 6 }} checked={list.includes(key)} onChange={() => toggle(list, set, key)} />
      <span dir="ltr">{key}</span> <small>{note}</small>
    </label>
  );

  const mapped = draft ? parsed(draft.mappings) : null;
  const diff = draft ? [
    ...(draft.base.trim() !== current.company_api_base_url ? [`base URL: ${current.company_api_base_url || "-"} → ${draft.base.trim() || "-"}`] : []),
    ...(draft.auth.trim() !== current.company_api_auth ? [`auth: ${current.company_api_auth} → ${draft.auth.trim()}`] : []),
    ...changes(current.company_api_paths, lines(draft.paths)).map((item) => `path ${item}`),
    ...(mapped ? changes(current.company_api_write_paths.map(spell), mapped.map(spell)).map((item) => `write ${item}`) : []),
  ] : [];
  const guideChanged = draft !== null && draft.guide !== current.company_api_guide;
  const field = (key: keyof Draft, label: string, rows: number) => draft ? (
    <label style={block}>{label}
      {rows > 1
        ? <textarea dir="ltr" rows={rows} spellCheck={false} style={mono} value={draft[key]} onChange={(event) => setDraft({ ...draft, [key]: event.target.value })} />
        : <input dir="ltr" value={draft[key]} onChange={(event) => setDraft({ ...draft, [key]: event.target.value })} />}
    </label>
  ) : null;

  return (
    <details style={{ marginTop: 16 }}>
      <summary>{t("imTitle")}</summary>
      <small style={muted}>{t("imHelp")}</small>
      <label style={block}>{t("imUrl")}<input type="url" dir="ltr" value={url} onChange={(event) => { reset(); setUrl(event.target.value); }} /></label>
      <label style={block}>{t("imFile")}<input type="file" accept=".json,.yaml,.yml,.txt,.md" onChange={upload} /></label>
      <label style={block}>{t("imText")}<textarea dir="ltr" rows={5} spellCheck={false} disabled={Boolean(url.trim())} value={text} onChange={(event) => { reset(); setText(event.target.value); }} /></label>
      <Button busy={action.busy} busyText={t("inProgress")} disabled={!(url.trim() || text.trim())} onClick={() => { reset(); read({ tags: [], paths: [] }); }}>{t("imRead")}</Button>
      <Problem text={action.error} />
      {endpoints.length ? (
        <fieldset style={{ marginBlock: 12 }}>
          <legend>{t("imPick")}</legend>
          <strong>{t("imTags")}</strong>
          {[...new Set(endpoints.map((row) => row.tag))].map((tag) => box(tag, tags, setTags, `(${endpoints.filter((row) => row.tag === tag).length})`))}
          <details>
            <summary>{t("imByPath")}</summary>
            <div style={{ maxHeight: 240, overflow: "auto" }}>
              {[...new Set(endpoints.map((row) => row.path))].map((path) => box(path, paths, setPaths, endpoints.filter((row) => row.path === path).map((row) => row.method).join(" ")))}
            </div>
          </details>
          <p role="status">{t("imSelected")}: {chosen} / {answer?.limit}</p>
          <Button busy={action.busy} busyText={t("inProgress")} disabled={!chosen || chosen > (answer?.limit || 0)} onClick={() => read({ tags, paths })}>{t("imGenerate")}</Button>
        </fieldset>
      ) : null}
      {draft && answer ? (
        <div>
          <h5>{t("imProposed")}{answer.kind === "ai" ? ` · ${t("imAi")}` : ""}</h5>
          {answer.warnings.map((item) => <small key={item} style={muted} dir="ltr">{item}</small>)}
          {field("base", t("suBaseUrl"), 1)}
          {field("auth", t("suAuth"), 1)}
          {field("guide", t("suGuide"), 8)}
          {field("paths", t("suPaths"), 4)}
          {field("mappings", t("wpPaths"), 8)}
          <strong>{t("imDiff")}</strong>
          {diff.length ? <pre dir="ltr" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{diff.join("\n")}</pre> : null}
          {guideChanged ? <details><summary>{t("imGuideChanged")}</summary><pre dir="auto" style={{ whiteSpace: "pre-wrap" }}>{current.company_api_guide || "-"}</pre></details> : null}
          {!diff.length && !guideChanged ? <p>{t("imSame")}</p> : null}
          {current.company_api_base_url && draft.base.trim() !== current.company_api_base_url ? <p className="error">{t("imHost")}</p> : null}
          <div className="row">
            <Button busy={action.busy} onClick={save}>{t("imApply")}</Button>
            <button type="button" className="ghost" onClick={reset}>{t("imDiscard")}</button>
          </div>
        </div>
      ) : null}
    </details>
  );
}
