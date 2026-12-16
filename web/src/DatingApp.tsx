import { useEffect, useState } from "react";
import { NavLink, Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { api, ApiError } from "./api";
import { useI18n } from "./i18n";
import { SignIn } from "./pages/SignIn";
import { DatingDrafts } from "./pages/DatingDrafts";
import { DatingMatches, DatingPlaybook, DatingStyle } from "./pages/DatingViews";

/** The staff app at /dating: the dating coach of one company, and nothing else. */
export function DatingApp() {
  return (
    <Routes>
      <Route path="/sign-in" element={<SignIn next="dating" />} />
      <Route path="*" element={<DatingShell />} />
    </Routes>
  );
}

function DatingShell() {
  const { t, toggle } = useI18n();
  const navigate = useNavigate();
  const [state, setState] = useState<"loading" | "ready" | "unavailable">("loading");

  useEffect(() => {
    api("/staff/dating")
      .then(() => setState("ready"))
      .catch((error: ApiError) => (error.status === 401 ? navigate("/sign-in") : setState("unavailable")));
  }, [navigate]);

  const signOut = () => api("/auth/sign-out", { method: "POST" }).then(() => navigate("/sign-in"));

  if (state === "loading") return null;
  if (state === "unavailable") {
    return (
      <div className="page">
        <p className="empty">{t("datingUnavailable")}</p>
        <button type="button" onClick={signOut}>{t("signOut")}</button>
      </div>
    );
  }
  return (
    <div className="shell">
      <div className="main">
        <header className="topbar">
          <nav className="section-nav">
            <NavLink to="/drafts">{t("datingDrafts")}</NavLink>
            <NavLink to="/matches">{t("datingMatches")}</NavLink>
            <NavLink to="/playbook">{t("datingPlaybook")}</NavLink>
            <NavLink to="/style">{t("datingStyle")}</NavLink>
          </nav>
          <button className="ghost" type="button" onClick={toggle}>{t("language")}</button>
          <button className="ghost" type="button" onClick={signOut}>{t("signOut")}</button>
        </header>
        <div className="content">
          <Routes>
            <Route path="/drafts" element={<DatingDrafts />} />
            <Route path="/matches" element={<DatingMatches />} />
            <Route path="/playbook" element={<DatingPlaybook />} />
            <Route path="/style" element={<DatingStyle />} />
            <Route path="*" element={<Navigate to="/drafts" replace />} />
          </Routes>
        </div>
      </div>
    </div>
  );
}
