import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { api, Me } from "./api";
import { useI18n } from "./i18n";

export function Shell() {
  const { t, toggle } = useI18n();
  const navigate = useNavigate();
  const location = useLocation();
  const focusChat = location.pathname === "/chat";
  const [me, setMe] = useState<Me | null>(null);
  const [open, setOpen] = useState(false);
  const [notes, setNotes] = useState<{ unread: number; notifications: { id: string; body: string }[] }>({ unread: 0, notifications: [] });
  const [showNotes, setShowNotes] = useState(false);
  const [menu, setMenu] = useState(false);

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
      {focusChat ? null : (
        <aside className={open ? "sidebar open" : "sidebar"}>
          {sections.filter(([key]) => me.sections.includes(key)).map(([key, path]) => (
            <NavLink key={key} to={path} onClick={() => setOpen(false)}>{t(key)}</NavLink>
          ))}
        </aside>
      )}
      <div className="main">
        <header className={focusChat ? "topbar chat-top" : "topbar"}>
          {focusChat ? null : <button className="ghost menu-toggle" type="button" onClick={() => setOpen(!open)}>☰</button>}
          {focusChat ? (
            <nav className="section-nav">
              {sections.filter(([key]) => me.sections.includes(key)).map(([key, path]) => (
                <NavLink key={key} to={path}>{t(key)}</NavLink>
              ))}
            </nav>
          ) : null}
          {focusChat ? null : (me.company?.logo || me.branding.logo ? <img src={me.company?.logo || me.branding.logo} alt="" /> : null)}
          {focusChat ? null : <h1>{me.company?.name || me.branding.name}</h1>}
          {me.platform_admin ? (
            <select value={me.company?.id || ""} onChange={(event) => { if (!event.target.value) return; api("/auth/switch", { method: "POST", body: JSON.stringify({ company_id: event.target.value }) }).then(() => window.location.reload()); }}>
              <option value="">Platform</option>
              {me.companies.map((company) => <option key={company.id} value={company.id}>{company.name}</option>)}
            </select>
          ) : null}
          <div className="bell">
            <button className="ghost" type="button" onClick={() => setShowNotes(!showNotes)}>{t("notifications")} {notes.unread ? `(${notes.unread})` : ""}</button>
            {showNotes ? (
              <ul>
                {notes.notifications.map((item) => <li key={item.id}>{item.body}</li>)}
                <li><button type="button" onClick={() => api("/staff/notifications/read", { method: "POST", body: JSON.stringify({ ids: [] }) }).then(() => setNotes({ ...notes, unread: 0 }))}>{t("save")}</button></li>
              </ul>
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
