import { FormEvent, useState } from "react";
import { useI18n } from "../i18n";
import { Button } from "../ui";
import { block, Company, muted, send, useAction } from "./setupShared";

const num = (text: string) => (text.trim() === "" ? null : Number(text));

/** Platform admins only: the one model all of this company's agents use. */
export function ModelSection({ company, check, onSaved }: { company: Company; check: () => Promise<void>; onSaved: (row: Company) => void }) {
  const { t } = useI18n();
  const [model, setModel] = useState(company.model || "");
  const action = useAction();
  function submit(event: FormEvent) {
    event.preventDefault();
    action.submit(async () => {
      await check();
      onSaved(await send<Company>(`/staff/onboarding/${company.company_id}/model`, "PUT", { model }));
    });
  }
  return (
    <section className="card">
      <h4>{t("mdTitle")}</h4>
      <small style={muted}>{t("mdHelp")}</small>
      <form onSubmit={submit}>
        <label style={block}>{t("mdModel")}
          <select dir="ltr" value={model} onChange={(event) => setModel(event.target.value)}>
            {(company.models || []).map((item) => <option key={item.id} value={item.id}>{`${item.id} — $${item.input} / $${item.output} ${t("mdPer")}`}</option>)}
          </select>
        </label>
        <Button type="submit" busy={action.busy}>{t("mdSave")}</Button>
      </form>
    </section>
  );
}

/** Platform admins only: this company's monthly AI usage limit, this month's top-up, and how much is used. */
export function UsageSection({ company, check, onSaved }: { company: Company; check: () => Promise<void>; onSaved: (row: Company) => void }) {
  const { t } = useI18n();
  const usage = company.usage;
  const [limit, setLimit] = useState(usage?.monthly_limit_ils == null ? "" : String(usage.monthly_limit_ils));
  const [topup, setTopup] = useState(usage?.topup_ils ? String(usage.topup_ils) : "");
  const action = useAction();
  const percent = usage?.percent ?? null;

  function submit(event: FormEvent) {
    event.preventDefault();
    action.submit(async () => {
      await check();
      onSaved(await send<Company>(`/staff/onboarding/${company.company_id}/usage-limit`, "PUT", { monthly_limit_ils: num(limit), topup_ils: num(topup) }));
    });
  }

  return (
    <section className="card">
      <h4>{t("usTitle")}</h4>
      <small style={muted}>{t("usHelp")}</small>
      <form onSubmit={submit}>
        <label style={block}>{t("usLimit")}<input type="number" min="0" step="1" dir="ltr" value={limit} placeholder={t("usNoLimit")} onChange={(event) => setLimit(event.target.value)} /></label>
        <label style={block}>{t("usTopup")}<input type="number" min="0" step="1" dir="ltr" value={topup} onChange={(event) => setTopup(event.target.value)} /></label>
        <Button type="submit" busy={action.busy}>{t("usSave")}</Button>
      </form>
      {usage ? (
        <div style={{ marginTop: 12 }}>
          <p>
            {t("usThisMonth")} ({usage.month}): <bdi dir="ltr"><strong>₪{usage.usage_ils.toFixed(2)}</strong>{percent == null ? "" : ` · ${percent}%`}</bdi>
          </p>
          {percent == null ? <small style={muted}>{t("usNoLimit")}</small> : (
            <div dir="ltr" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.min(100, percent)} style={{ position: "relative", height: 14, background: "#e5e5e5", borderRadius: 7, overflow: "hidden" }}>
              <div style={{ width: `${Math.min(100, percent)}%`, height: "100%", background: percent >= 100 ? "#c0392b" : percent >= 90 ? "#e67e22" : percent >= 60 ? "#d4a017" : "#2e8b57" }} />
              {[60, 90].map((mark) => <span key={mark} title={`${mark}%`} style={{ position: "absolute", top: 0, bottom: 0, left: `${mark}%`, width: 2, background: "#333" }} />)}
            </div>
          )}
          {percent == null ? null : <small dir="ltr" style={muted}>60% · 90%</small>}
          <p>{t("usSyncCost")}: <bdi dir="ltr">{(company.sync_cost_ils ?? 0).toFixed(2)} ₪</bdi></p>
        </div>
      ) : null}
    </section>
  );
}
