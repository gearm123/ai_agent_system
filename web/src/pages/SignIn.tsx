import { FormEvent, ReactNode, useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, ApiError } from "../api";
import { useI18n } from "../i18n";

type Consumed = { status: string; choice_token?: string; companies?: { company_id: string; name: string }[] };

// A link works once, so it is checked once per page load, however often the effect runs.
const checked = new Map<string, Promise<Consumed>>();

function consume(token: string): Promise<Consumed> {
  let result = checked.get(token);
  if (!result) {
    result = api<Consumed>("/auth/consume", { method: "POST", body: JSON.stringify({ token }) }).catch(async (error: Error) => {
      // A used link in a browser that is already signed in goes straight to the app.
      await api("/me").catch(() => { throw error; });
      return { status: "signed_in" };
    });
    checked.set(token, result);
  }
  return result;
}

/** `next` brings a Google or Microsoft sign-in back to another page than the staff app. */
export function SignIn({ next = "", extra }: { next?: string; extra?: (email: string) => ReactNode }) {
  const { t, lang } = useI18n();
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
  }, []);

  const token = params.get("token");
  useEffect(() => {
    if (!token) return;
    let cancel = false;
    consume(token).then((result) => {
      if (cancel) return;
      if (result.status === "choose" && result.choice_token) {
        setChoiceToken(result.choice_token);
        setChoices(result.companies || []);
        return;
      }
      navigate("/chat", { replace: true });
    }).catch((error: Error) => { if (!cancel) setMessage(error.message); });
    return () => { cancel = true; };
  }, [token]);

  useEffect(() => {
    if (choiceToken) {
      api<{ companies: { company_id: string; name: string }[] }>(`/auth/choice?token=${encodeURIComponent(choiceToken)}`)
        .then((result) => setChoices(result.companies))
        .catch((error: Error) => setMessage(error.message));
    }
  }, [choiceToken]);

  function submit(event: FormEvent) {
    event.preventDefault();
    api<{ status: string }>("/auth/email", { method: "POST", body: JSON.stringify({ email, next }) })
      .then((result) => setMessage(t(result.status === "unregistered" ? "notRegistered" : "linkSent")))
      .catch((error: Error) => setMessage(error instanceof ApiError && error.status === 429 ? t("tooMany") : error.message));
  }

  return (
    <>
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
          {options.google ? <a href={"/auth/google/start" + (next ? "?next=" + next : "")}>{t("google")}</a> : null}
          {options.microsoft ? <a href={"/auth/microsoft/start" + (next ? "?next=" + next : "")}>{t("microsoft")}</a> : null}
        </>
      )}
      {message ? <p className="error">{message}</p> : null}
      {params.get("error") ? <p className="error">{params.get("error")}</p> : null}
    </form>
    {!choices.length && extra ? extra(email) : null}
    <footer style={{ textAlign: "center", fontSize: 13 }}>
      <a href={`/privacy?lang=${lang}`} target="_blank" rel="noreferrer">{t("legalPrivacy")}</a>
      {" · "}
      <a href={`/terms?lang=${lang}`} target="_blank" rel="noreferrer">{t("legalTerms")}</a>
    </footer>
    </>
  );
}
