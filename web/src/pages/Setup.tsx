import { FormEvent, ReactNode, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, Me } from "../api";
import { useI18n } from "../i18n";
import { STARTERS } from "./onboardingStarters";
import { McpSection } from "./McpSection";
import { WebhooksSection } from "./WebhooksSection";
import { LeadsSection } from "./LeadsSection";
import { ModelSection, UsageSection } from "./UsageSection";
import { Handover } from "./SetupHandover";
import { TelegramSection } from "./TelegramSection";
import { SmsSection } from "./SmsSection";
import { LineSection } from "./LineSection";
import { OfficeSection } from "./OfficeSection";
import { SlackSection } from "./SlackSection";
import { TeamsSection } from "./TeamsSection";
import { WhatsAppSection } from "./WhatsAppSection";
import { MessengerSection } from "./MessengerSection";
import { AdminSection, InternalSection, People, WebsiteSection } from "./SetupSections";
import { block, Company, openSetup, Problem, PURPOSES, SaveRow, send, useAction } from "./setupShared";
import { Group, SectionHead, SectionLayout, useSection } from "./sectionLayout";
import { PurposeCards, SetupHeader, useSetupStatus } from "./SetupOverview";

const SECTIONS = ["overview", "company", "website", "admin", "internal", "telegram", "whatsapp", "meta", "sms", "line", "slack", "teams", "office", "users", "handover"] as const;
type SectionKey = (typeof SECTIONS)[number];
const TITLES = { overview: "secOverview", company: "suBasics", website: "suWebsite", admin: "suAdmin", internal: "suInternal", telegram: "suTelegram", whatsapp: "suWhatsApp", meta: "suMeta", sms: "suSms", line: "suLine", slack: "suSlack", teams: "suTeams", office: "suOffice", users: "suUsers", handover: "suHandover" } as const;
const HELP = { overview: "secOverviewHelp", company: "secCompanyHelp", website: "secWebsiteHelp", admin: "secAdminHelp", internal: "secInternalHelp", telegram: "secTelegramHelp", whatsapp: "secWhatsAppHelp", meta: "secMetaHelp", sms: "secSmsHelp", line: "secLineHelp", slack: "secSlackHelp", teams: "secTeamsHelp", office: "secOfficeHelp", users: "secUsersHelp", handover: "secHandoverHelp" } as const;

/** One page that sets up the selected company, or creates a new one. Platform admins only. */
export function Setup({ me }: { me: Me }) {
  const { t } = useI18n();
  const [params] = useSearchParams();
  const id = params.get("new") ? "" : me.company?.id || "";
  const [company, setCompany] = useState<Company | null>(null);
  const [version, setVersion] = useState(0);
  const action = useAction();
  const purposes = useAction();
  const { current, search } = useSection(SECTIONS, id ? "overview" : "company");
  const seen = useRef(new Set<SectionKey>());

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

  const status = useSetupStatus(id, check, version, company);

  function toggle(key: string, on: boolean) {
    if (!company) return;
    const chosen = on ? [...company.purposes, key] : company.purposes.filter((item) => item !== key);
    purposes.submit(async () => {
      setCompany(await send<Company>(`/staff/onboarding/${id}/purposes`, "PUT", { purposes: chosen }));
      saved();
    });
  }

  if (id && !company) return <Problem text={action.error} />;
  if (id && !company) return <Problem text={action.error} />;
  const has = (key: string) => Boolean(company?.purposes.includes(key));
  const section = { check, saved, id };
  // A section stays mounted once opened, so switching never throws away what was typed.
  seen.current.add(current);
  const panel = (key: SectionKey, body: () => ReactNode) => {
    if (!seen.current.has(key)) return null;
    const purpose = PURPOSES.find(([name]) => name === key);
    return (
      <div className="cards" data-section={key} hidden={key !== current}>
        <SectionHead title={t(TITLES[key])} help={t(HELP[key])} />
        {!company && key !== "company" ? <Group><p>{t("suSaveFirst")}</p></Group>
          : purpose && !has(key) ? <Group><p>{t("secOff")} <Link to={{ search: search("overview") }}>{t("secOverview")}</Link></p></Group>
          : body()}
      </div>
    );
  };
  return (
    <div className="cards">
      <Link to="/admin/customers">{t("suBack")}</Link>
      {company ? <SetupHeader company={company} status={status} /> : <header className="card setup-head"><h3>{t("suNew")}</h3></header>}
      <SectionLayout items={SECTIONS.map((key) => ({ key, label: t(TITLES[key]) }))} current={current} search={search}>
        {panel("overview", () => <PurposeCards company={company!} status={status} busy={purposes.busy} toggle={toggle} search={search} error={purposes.error} />)}
        {panel("company", () => <><Basics key={id} company={company} check={check} onSaved={(row) => { setCompany(row); saved(); }} />{company ? <ModelSection key={`${id}-${company.model}`} company={company} check={check} onSaved={(row) => { setCompany(row); saved(); }} /> : null}{company ? <UsageSection key={`${id}-${company.usage?.monthly_limit_ils}-${company.usage?.topup_ils}`} company={company} check={check} onSaved={(row) => { setCompany(row); saved(); }} /> : null}</>)}
        {panel("website", () => <><WebsiteSection {...section} websiteUrl={company!.website_url} /><LeadsSection {...section} /></>)}
        {panel("admin", () => <><AdminSection {...section} /><McpSection {...section} /><WebhooksSection {...section} /></>)}
        {panel("internal", () => <InternalSection {...section} />)}
        {panel("telegram", () => <Group><TelegramSection key={version} {...section} /></Group>)}
        {panel("whatsapp", () => <Group><WhatsAppSection key={version} {...section} chooser /><MetaLegalNote /></Group>)}
        {panel("meta", () => <Group><MessengerSection key={version} {...section} chooser /><MetaLegalNote /></Group>)}
        {panel("sms", () => <Group><SmsSection key={version} {...section} /></Group>)}
        {panel("line", () => <Group><LineSection key={version} {...section} /></Group>)}
        {panel("slack", () => <SlackSection {...section} />)}
        {panel("teams", () => <TeamsSection {...section} />)}
        {panel("office", () => <OfficeSection />)}
        {panel("users", () => <People check={check} saved={saved} version={version} />)}
        {panel("handover", () => <Handover companyId={id} check={check} version={version} website={has("website")} admin={has("admin")} saved={saved} />)}
      </SectionLayout>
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
    <form className="cards" onSubmit={save}>
      <Group title={t("secDetails")}>
      <label style={block}>{t("suName")}<input dir="auto" required maxLength={200} value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} /></label>
      <label style={block}>{t("suDescription")}<textarea dir="auto" rows={2} maxLength={2000} value={form.description} onChange={(event) => setForm({ ...form, description: event.target.value })} /></label>
      <label style={block}>{t("suType")}
        <select value={form.business_type} onChange={(event) => pick(event.target.value)}>
          <option value="">{t("suChooseType")}</option>
          {STARTERS.map((item) => <option key={item.key} value={item.key}>{item.label[lang]}</option>)}
        </select>
      </label>
      </Group>
      <Group title={t("extraInstructions")}>
      <label style={block}>{t("extraInstructions")} ({form.extra_instructions.length}/4000)<textarea dir="auto" rows={7} maxLength={4000} value={form.extra_instructions} onChange={(event) => setForm({ ...form, extra_instructions: event.target.value })} /><small style={{ display: "block", color: "#777", marginBlock: 4 }}>{t("extraInstructionsHelp")}</small></label>
      </Group>
      <SaveRow action={action} />
    </form>
  );
}

/** The public pages' addresses, to paste into the Meta app. */
function MetaLegalNote() {
  const { t, lang } = useI18n();
  const pages = [["/privacy", "legalPrivacy"], ["/terms", "legalTerms"], ["/data-deletion", "legalDeletion"]] as const;
  return (
    <small style={{ display: "block", color: "#777" }}>
      {t("legalMeta")}
      {pages.map(([path, label]) => (
        <span key={path} style={{ display: "block" }}>
          <a href={`${path}?lang=${lang}`} target="_blank" rel="noreferrer">{t(label)}</a>: <span dir="ltr">{window.location.origin + path}</span>
        </span>
      ))}
    </small>
  );
}
