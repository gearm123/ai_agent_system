import { ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useI18n } from "../i18n";

/** The layout shared by the platform admin's customer setup page and a company's own settings page. */

/** The section named in the URL (?section=), or the fallback. */
export function useSection<K extends string>(keys: readonly K[], fallback: K) {
  const [params, setParams] = useSearchParams();
  const wanted = params.get("section") as K;
  const current = keys.includes(wanted) ? wanted : fallback;
  const search = (key: K) => {
    const next = new URLSearchParams(params);
    next.set("section", key);
    return `?${next}`;
  };
  return { current, search, open: (key: K) => setParams(search(key)) };
}

/** A list of sections beside the content; a scrolling row of tabs on a narrow screen. */
export function SectionLayout<K extends string>({ items, current, search, children }: { items: { key: K; label: string }[]; current: K; search: (key: K) => string; children: ReactNode }) {
  const { t } = useI18n();
  return (
    <div className="sections">
      <nav className="side-nav" aria-label={t("secNav")}>
        {items.map((item) => <Link key={item.key} to={{ search: search(item.key) }} className={item.key === current ? "active" : ""} aria-current={item.key === current ? "page" : undefined}>{item.label}</Link>)}
      </nav>
      <div className="section-body">{children}</div>
    </div>
  );
}

export function SectionHead({ title, help }: { title: string; help: string }) {
  return (
    <header className="section-head">
      <h3>{title}</h3>
      <p>{help}</p>
    </header>
  );
}

/** A card of related fields. */
export function Group({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <section className="card">
      {title ? <h4>{title}</h4> : null}
      {children}
    </section>
  );
}

/** Fields most people never need; closed until asked for. */
export function Advanced({ title, children }: { title?: string; children: ReactNode }) {
  const { t } = useI18n();
  return (
    <details className="card advanced">
      <summary>{title || t("stAdvanced")}</summary>
      <div>{children}</div>
    </details>
  );
}
