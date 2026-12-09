import { FormEvent, useEffect, useState } from "react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { api, Me } from "../api";
import { useI18n } from "../i18n";
import { SignIn } from "../pages/SignIn";
import { officeHost } from "./office";

/** The sign-in dialog: the staff app's sign-in, then a one-time code back to the task pane. */
export function Login() {
  const { t } = useI18n();
  const [start] = useState(() => new URLSearchParams(window.location.search));
  const [host, setHost] = useState<string | null>(null);
  const [existing, setExisting] = useState<Me | null | undefined>(undefined);
  const [finish, setFinish] = useState(start.has("signed_in"));

  useEffect(() => { officeHost().then(setHost); }, []);
  useEffect(() => {
    api<Me>("/me").then(setExisting).catch(() => setExisting(null));
  }, []);

  if (host === null || existing === undefined) return null;
  // Without a pane to answer there is nothing to sign in to.
  if (!window.Office?.context?.ui?.messageParent) return <div className="addin-note"><p>{t("adOpenIn")}</p></div>;
  if (finish) return <Finish />;
  if (existing && !start.has("choice") && !start.has("error")) {
    return (
      <div className="addin-note">
        <button type="button" onClick={() => setFinish(true)}>{t("adContinue").replace("{name}", existing.user.name)}</button>
        <button className="ghost" type="button" onClick={() => api("/auth/sign-out", { method: "POST" }).then(() => setExisting(null))}>{t("adOther")}</button>
      </div>
    );
  }
  return (
    <MemoryRouter initialEntries={["/sign-in" + window.location.search]}>
      <Routes>
        <Route path="/sign-in" element={<SignIn next="addin" extra={(email) => <CodeForm email={email} />} />} />
        <Route path="/chat" element={<Finish />} />
      </Routes>
    </MemoryRouter>
  );
}

/** The sign-in email also has a 6-digit code, so the link need not be copied out of the mail app. */
function CodeForm({ email }: { email: string }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [code, setCode] = useState("");
  const [problem, setProblem] = useState("");

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!email.trim()) {
      setProblem(t("adCodeNeedsEmail"));
      return;
    }
    setProblem("");
    api<{ status: string; choice_token?: string }>("/auth/code", { method: "POST", body: JSON.stringify({ email, code }) })
      .then((result) => navigate(result.status === "choose" ? "/sign-in?choice=" + result.choice_token : "/chat"))
      .catch((reason: Error) => setProblem(reason.message));
  }

  return (
    <form className="signin" onSubmit={submit}>
      <p className="intro">{t("adCodeHelp")}</p>
      <input aria-label={t("adCode")} placeholder={t("adCode")} value={code} onChange={(event) => setCode(event.target.value)} inputMode="numeric" autoComplete="one-time-code" maxLength={12} dir="ltr" required />
      <button type="submit">{t("signIn")}</button>
      {problem ? <p className="error">{problem}</p> : null}
    </form>
  );
}

function Finish() {
  const { t } = useI18n();
  const [message, setMessage] = useState("");

  useEffect(() => {
    let cancel = false;
    api<{ code: string }>("/addin/code", { method: "POST" })
      .then(({ code }) => {
        if (cancel) return;
        window.Office.context.ui.messageParent(JSON.stringify({ code }));
        setMessage(t("adDone"));
      })
      .catch((reason: Error) => { if (!cancel) setMessage(reason.message); });
    return () => { cancel = true; };
  }, []);

  return <div className="addin-note"><p>{message}</p></div>;
}
