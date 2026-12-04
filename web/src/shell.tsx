import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { api, Me } from "./api";
import { useI18n } from "./i18n";

export function CompanyPicker({ me }: { me: Me }) {
  return (
    <select value={me.company?.id || ""} onChange={(event) => { api("/auth/switch", { method: "POST", body: JSON.stringify({ company_id: event.target.value }) }).then(() => window.location.reload()); }}>
      <option value="">Platform</option>
      {me.companies.map((company) => <option key={company.id} value={company.id}>{company.name}</option>)}
    </select>
  );
}

export function Shell() {
  const { t, toggle } = useI18n();
  const navigate = useNavigate();
  const location = useLocation();
  const focusChat = location.pathname === "/chat";
  const [me, setMe] = useState<Me | null>(null);
  const [notes, setNotes] = useState<{ unread: number; notifications: { id: string; body: string; status: string; href: string }[] }>({ unread: 0, notifications: [] });
  const [showNotes, setShowNotes] = useState(false);
  const [menu, setMenu] = useState(false);
  const bellRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api<Me>("/me").then(setMe).catch(() => navigate("/sign-in"));
  }, [navigate]);

  useEffect(() => {
    if (!me) return;
    const colors = me.branding?.colors || {};
    if (colors.primary) document.documentElement.style.setProperty("--primary", colors.primary);
    if (colors.background) document.documentElement.style.setProperty("--background", colors.background);
    if (colors.text) document.documentElement.style.setProperty("--text", colors.text);
    const load = () => api<typeof notes>("/staff/notifications").then(setNotes).catch(() => undefined);
    load();
    const timer = window.setInterval(load, 30000);
    return () => window.clearInterval(timer);
  }, [me]);

  useEffect(() => {
    if (!showNotes) return;
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") setShowNotes(false);
    }
    function onPointer(event: MouseEvent) {
      if (!bellRef.current?.contains(event.target as Node)) setShowNotes(false);
    }
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onPointer);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onPointer);
    };
  }, [showNotes]);

  function reloadNotes() {
    api<typeof notes>("/staff/notifications").then(setNotes).catch(() => undefined);
  }

  function markRead(ids: string[]) {
    api("/staff/notifications/read", { method: "POST", body: JSON.stringify({ ids }) }).then(reloadNotes).catch(() => undefined);
  }

  function openNote(item: { id: string; href: string; status: string }) {
    const go = () => {
      setShowNotes(false);
      if (item.href) navigate(item.href);
    };
    if (item.status === "read") {
      go();
      return;
    }
    api("/staff/notifications/read", { method: "POST", body: JSON.stringify({ ids: [item.id] }) }).then(() => {
      reloadNotes();
      go();
    }).catch(() => undefined);
  }

  if (!me) return null;
  const sections = [
    ["chat", "/chat"],
    ["approvals", "/approvals"],
    ["inbox", "/inbox"],
    ["reports", "/reports"],
    ["admin", "/admin/users"],
  ] as const;

  return (
    <div className={focusChat ? "shell chat-focus" : "shell"}>
      <div className="main">
        <header className="topbar">
          <nav className="section-nav">
            {sections.filter(([key]) => me.sections.includes(key)).map(([key, path]) => (
              <NavLink key={key} to={path}>{t(key)}</NavLink>
            ))}
            {!me.sections.includes("admin") && me.sections.includes("reports") ? <NavLink to="/admin/changes">{t("changes")}</NavLink> : null}
            {me.dating_drafts ? <NavLink to="/drafts">{t("datingDrafts")}</NavLink> : null}
          </nav>
          <span className="company-name">{me.company?.name || (me.platform_admin ? "Platform" : me.branding.name)}</span>
          {me.platform_admin ? <CompanyPicker me={me} /> : null}
          <div className="bell" ref={bellRef}>
            <button className="ghost" type="button" aria-expanded={showNotes} onClick={() => setShowNotes(!showNotes)}>{t("notifications")} {notes.unread ? `(${notes.unread})` : ""}</button>
            {showNotes ? (
              <div className="notes" role="menu">
                {notes.notifications.length === 0 ? <p className="empty">{t("emptyReports")}</p> : null}
                {notes.notifications.map((item) => (
                  <div key={item.id} className={item.status === "read" ? "note read" : "note"}>
                    <button className="ghost note-text" type="button" onClick={() => openNote(item)}>{item.body}</button>
                    <div className="row">
                      <button className="ghost" type="button" onClick={() => openNote(item)}>{t("open")}</button>
                      {item.status !== "read" ? <button className="ghost" type="button" onClick={() => markRead([item.id])}>{t("markRead")}</button> : null}
                    </div>
                  </div>
                ))}
                <button className="ghost" type="button" onClick={() => markRead([])}>{t("markAllRead")}</button>
              </div>
            ) : null}
          </div>
          <div className="menu">
            <button className="ghost" type="button" onClick={() => setMenu(!menu)}>{me.user.name}</button>
            {menu ? (
              <div>
                <button className="ghost" type="button" onClick={toggle}>{t("language")}</button>
                <button className="ghost" type="button" onClick={() => api("/auth/sign-out", { method: "POST" }).then(() => navigate("/sign-in"))}>{t("signOut")}</button>
              </div>
            ) : null}
          </div>
        </header>
        <div className="content">
          <Outlet context={me} />
        </div>
      </div>
    </div>
  );
}
