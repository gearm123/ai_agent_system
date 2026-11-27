import { FormEvent, useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useI18n } from "../i18n";

export function SignIn() {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const [email, setEmail] = useState("");
  const [message, setMessage] = useState("");
  const [choices, setChoices] = useState<{ company_id: string; name: string }[]>([]);
  const [choiceToken, setChoiceToken] = useState(params.get("choice") || "");
  const [options, setOptions] = useState({ google: false, microsoft: false, name: "", logo: "" });

  useEffect(() => {
    const host = location.hostname;
    api<typeof options>(`/public/branding?host=${encodeURIComponent(host)}`).then((branding) => {
      setOptions(branding as typeof options);
      if (branding.name) document.title = branding.name;
    }).catch(() => undefined);
    const token = params.get("token");
    if (token) {
      api<{ status: string; choice_token?: string; companies?: { company_id: string; name: string }[] }>("/auth/consume", {
        method: "POST",
        body: JSON.stringify({ token }),
      }).then((result) => {
        if (result.status === "choose" && result.choice_token) {
          setChoiceToken(result.choice_token);
          setChoices(result.companies || []);
          return;
        }
        navigate("/chat");
      }).catch((error: Error) => setMessage(error.message));
    }
    if (choiceToken) {
      api<{ companies: { company_id: string; name: string }[] }>(`/auth/choice?token=${encodeURIComponent(choiceToken)}`)
        .then((result) => setChoices(result.companies))
        .catch((error: Error) => setMessage(error.message));
    }
  }, [choiceToken, navigate, params]);

  function submit(event: FormEvent) {
    event.preventDefault();
    api("/auth/email", { method: "POST", body: JSON.stringify({ email }) })
      .then(() => setMessage(t("linkSent")))
      .catch((error: Error) => setMessage(error.message));
  }

  return (
    <form className="signin" onSubmit={submit}>
      {options.logo ? <img src={options.logo} alt="" style={{ width: 48, height: 48 }} /> : null}
      <h1>{options.name || t("signIn")}</h1>
      {choices.length ? (
        <div className="cards">
          <strong>{t("choose")}</strong>
          {choices.map((company) => (
            <button key={company.company_id || "platform"} type="button" onClick={() => api("/auth/choose", { method: "POST", body: JSON.stringify({ choice_token: choiceToken, company_id: company.company_id }) }).then(() => navigate("/chat")).catch((error: Error) => setMessage(error.message))}>
              {company.name}
            </button>
          ))}
        </div>
      ) : (
        <>
          <input type="email" placeholder={t("email")} value={email} onChange={(event) => setEmail(event.target.value)} required />
          <button type="submit">{t("sendLink")}</button>
          {options.google ? <a href="/auth/google/start">{t("google")}</a> : null}
          {options.microsoft ? <a href="/auth/microsoft/start">{t("microsoft")}</a> : null}
        </>
      )}
      {message ? <p className="error">{message}</p> : null}
      {params.get("error") ? <p className="error">{params.get("error")}</p> : null}
    </form>
  );
}
