import { ChangeEvent, ReactNode, useState } from "react";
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

export function Step({ number, title, help, children }: { number: number; title: string; help: string; children: ReactNode }) {
  return (
    <section style={{ marginBottom: 20 }}>
      <h5 style={{ marginBlock: 4 }}>{number}. {title}</h5>
      <small style={{ ...muted, marginBottom: 8 }}>{help}</small>
      {children}
    </section>
  );
}

interface Mapping { method?: string; path?: string; delete?: string; read?: string; read_only?: boolean }

/** What a set of API settings lets the assistant do, in words instead of JSON. */
function Summary({ paths, mappings }: { paths: string[]; mappings: object[] }) {
  const { t } = useI18n();
  const writes = mappings as Mapping[];
  const reversible = writes.filter((item) => !item.read_only && (item.read || item.delete));
  const row = (key: string, call: string, note: string) => <li key={key}><bdi dir="ltr">{call}</bdi> — {note}</li>;
  return (
    <>
      <strong>{t("rvCalls")}</strong>
      {paths.length || writes.length ? (
        <ul>
          {paths.map((path) => row(path, path, t("rvUnder")))}
          {writes.map((item, index) => row(`${index}`, `${item.method} ${item.path}`, t(item.read_only ? "rvReadOnly" : "rvChange")))}
        </ul>
      ) : <p>{t("rvNoCalls")}</p>}
      <strong>{t("rvUndo")}</strong>
      {reversible.length ? <ul>{reversible.map((item, index) => row(`${index}`, `${item.method} ${item.path}`, t(item.delete ? "rvUndoDelete" : "rvUndoRestore")))}</ul> : <p>{t("rvNoUndo")}</p>}
      <small style={muted}>{t("rvUndoRest")}</small>
    </>
  );
}

interface Props {
  current: ImportedSettings; ready: boolean; check: () => Promise<void>; apply: (values: ImportedSettings) => Promise<void>;
  /** The template picker; it calls `discard` so an older import proposal does not hide the template. */
  picker: (discard: () => void) => ReactNode;
  /** The settings now in the form: saved, or filled from a template and not saved yet. */
  shown: { paths: string[]; mappings: string };
  template: ReactNode;
}

/** Steps 1 and 2: describe the company's system, then review what the assistant may do. */
export function ImportApi({ current, ready, check, apply, picker, shown, template }: Props) {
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
    <>
      <Step number={1} title={t("stDescribe")} help={t("stDescribeHelp")}>
        {picker(reset)}
        <strong>{t("imTitle")}</strong>
        <small style={muted}>{t("imHelp")}</small>
        <label style={block}>{t("imUrl")}<input type="url" dir="ltr" value={url} onChange={(event) => { reset(); setUrl(event.target.value); }} /></label>
        <label style={block}>{t("imFile")}<input type="file" accept=".json,.yaml,.yml,.txt,.md" onChange={upload} /></label>
        <label style={block}>{t("imText")}<textarea dir="ltr" rows={5} spellCheck={false} disabled={Boolean(url.trim())} value={text} onChange={(event) => { reset(); setText(event.target.value); }} /></label>
        <Button busy={action.busy} busyText={t("inProgress")} disabled={!ready || !(url.trim() || text.trim())} onClick={() => { reset(); read({ tags: [], paths: [] }); }}>{t("imRead")}</Button>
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
      </Step>
      <Step number={2} title={t("stReview")} help={t("stReviewHelp")}>
        {draft && answer ? (
          <div>
            <strong style={block}>{t("imProposed")}{answer.kind === "ai" ? ` · ${t("imAi")}` : ""}</strong>
            {answer.warnings.map((item) => <small key={item} style={muted} dir="ltr">{item}</small>)}
            <p>{t("suBaseUrl")}: <bdi dir="ltr">{draft.base || "-"}</bdi> · {t("suAuth")}: <bdi dir="ltr">{draft.auth || "-"}</bdi></p>
            <Summary paths={lines(draft.paths)} mappings={mapped || []} />
            {!diff.length && !guideChanged ? <p>{t("imSame")}</p> : null}
            {current.company_api_base_url && draft.base.trim() !== current.company_api_base_url ? <p className="error">{t("imHost")}</p> : null}
            <details style={block}>
              <summary>{t("stAdvanced")}</summary>
              {field("base", t("suBaseUrl"), 1)}
              {field("auth", t("suAuth"), 1)}
              {field("guide", t("suGuide"), 8)}
              {field("paths", t("suPaths"), 4)}
              {field("mappings", t("wpPaths"), 8)}
              {diff.length ? <><strong>{t("imDiff")}</strong><pre dir="ltr" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{diff.join("\n")}</pre></> : null}
              {guideChanged ? <details><summary>{t("imGuideChanged")}</summary><pre dir="auto" style={{ whiteSpace: "pre-wrap" }}>{current.company_api_guide || "-"}</pre></details> : null}
            </details>
            <div className="row">
              <Button busy={action.busy} onClick={save}>{t("imApply")}</Button>
              <button type="button" className="ghost" onClick={reset}>{t("imDiscard")}</button>
            </div>
          </div>
        ) : (
          <div>
            <Summary paths={shown.paths} mappings={parsed(shown.mappings) || []} />
            {template}
            <details>
              <summary>{t("stAdvanced")}</summary>
              <pre dir="ltr" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify({ allowed_paths: shown.paths, write_paths: parsed(shown.mappings) ?? shown.mappings }, null, 2)}</pre>
            </details>
          </div>
        )}
      </Step>
    </>
  );
}
