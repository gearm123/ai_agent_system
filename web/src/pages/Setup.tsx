import { FormEvent, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, Me } from "../api";
import { useI18n } from "../i18n";
import { STARTERS } from "./onboardingStarters";
import { McpSection } from "./McpSection";
import { Handover } from "./SetupHandover";
import { TelegramSection } from "./TelegramSection";
import { AdminSection, InternalSection, People, WebsiteSection } from "./SetupSections";
import { block, Company, muted, openSetup, Problem, PURPOSES, SaveRow, send, useAction } from "./setupShared";

/** One page that sets up the selected company, or creates a new one. Platform admins only. */
export function Setup({ me }: { me: Me }) {
  const { t } = useI18n();
  const [params] = useSearchParams();
  const id = params.get("new") ? "" : me.company?.id || "";
  const [company, setCompany] = useState<Company | null>(null);
  const [version, setVersion] = useState(0);
  const action = useAction();
  const purposes = useAction();

  useEffect(() => {
    if (!id) return;
    action.run(async () => setCompany(await api<Company>(`/staff/onboarding/${id}`)));
    const refused = params.get("connection_error");
    if (refused) purposes.fail(refused);
  }, [id]);

  /** The sections write to the selected company, which another tab may have changed. */
  async function check() {
    const now = await api<Me>("/me");
    if (now.company?.id !== id) throw new Error(t("suSwitched"));
  }
  const saved = () => setVersion((count) => count + 1);

  function toggle(key: string, on: boolean) {
    if (!company) return;
    const chosen = on ? [...company.purposes, key] : company.purposes.filter((item) => item !== key);
    purposes.submit(async () => {
      setCompany(await send<Company>(`/staff/onboarding/${id}/purposes`, "PUT", { purposes: chosen }));
      saved();
    });
  }

  if (id && !company) return <Problem text={action.error} />;
  const has = (key: string) => Boolean(company?.purposes.includes(key));
  const section = { check, saved, id };
  const people = <People check={check} saved={saved} version={version} />;
  return (
    <div className="cards">
      <Link to="/admin/customers">{t("suBack")}</Link>
      {company ? <h3 dir="auto">{company.name} <small>({company.company_id})</small></h3> : <h3>{t("suNew")}</h3>}
      <Basics key={id} company={company} check={check} onSaved={setCompany} />
      <fieldset className="card">
        <legend>{t("suPurposes")}</legend>
        {company ? null : <small style={muted}>{t("suSaveFirst")}</small>}
        {PURPOSES.map(([key, label]) => (
          <label key={key} style={{ marginInlineEnd: 18 }}>
            <input type="checkbox" style={{ width: "auto", marginInlineEnd: 6 }} disabled={!company || purposes.busy} checked={has(key)} onChange={(event) => toggle(key, event.target.checked)} />
            {t(label)}
          </label>
        ))}
        <Problem text={purposes.error} />
      </fieldset>
      {company && has("website") ? <WebsiteSection {...section} websiteUrl={company.website_url} /> : null}
      {company && has("admin") ? <AdminSection {...section}>{has("internal") ? null : people}</AdminSection> : null}
      {company && has("admin") ? <McpSection {...section} /> : null}
      {company && has("internal") ? <InternalSection {...section}>{people}</InternalSection> : null}
      {company && has("telegram") ? <TelegramSection key={version} {...section} /> : null}
      {company ? <Handover companyId={id} check={check} version={version} website={has("website")} admin={has("admin")} saved={saved} /> : null}
    </div>
  );
}

function Basics({ company, check, onSaved }: { company: Company | null; check: () => Promise<void>; onSaved: (row: Company) => void }) {
  const { t, lang } = useI18n();
  const [form, setForm] = useState({ name: company?.name || "", description: company?.description || "", business_type: company?.business_type || "", extra_instructions: company?.extra_instructions || "" });
  const action = useAction();

  function pick(key: string) {
    const starter = STARTERS.find((item) => item.key === key);
    const text = form.extra_instructions;
    const typed = text.trim() && !STARTERS.some((item) => item.text.en === text || item.text.he === text);
    if (starter && typed && !window.confirm(t("suReplace"))) return;
    setForm({ ...form, business_type: key, extra_instructions: starter ? starter.text[lang] : text });
  }

  function save(event: FormEvent) {
    event.preventDefault();
    action.submit(async () => {
      if (company) {
        await check();
        onSaved(await send<Company>(`/staff/onboarding/${company.company_id}`, "PATCH", form));
        return;
      }
      await openSetup((await send<Company>("/staff/onboarding", "POST", form)).company_id);
    });
  }

  return (
    <form className="card" onSubmit={save}>
      <h4>{t("suBasics")}</h4>
      <label style={block}>{t("suName")}<input dir="auto" required maxLength={200} value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} /></label>
      <label style={block}>{t("suDescription")}<textarea dir="auto" rows={2} maxLength={2000} value={form.description} onChange={(event) => setForm({ ...form, description: event.target.value })} /></label>
      <label style={block}>{t("suType")}
        <select value={form.business_type} onChange={(event) => pick(event.target.value)}>
          <option value="">{t("suChooseType")}</option>
          {STARTERS.map((item) => <option key={item.key} value={item.key}>{item.label[lang]}</option>)}
        </select>
      </label>
      <label style={block}>{t("extraInstructions")} ({form.extra_instructions.length}/4000)<textarea dir="auto" rows={7} maxLength={4000} value={form.extra_instructions} onChange={(event) => setForm({ ...form, extra_instructions: event.target.value })} /><small style={{ display: "block", color: "#777", marginBlock: 4 }}>{t("extraInstructionsHelp")}</small></label>
      <SaveRow action={action} />
    </form>
  );
}
