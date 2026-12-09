import { useEffect, useRef, useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { api, ApiError, headerSessionOnly, Me, setStaffSession } from "../api";
import { useI18n } from "../i18n";
import { Chat, PanelOptions } from "../pages/Chat";
import { CompanyPicker } from "../shell";
import { officeHost } from "./office";
import { runExcelAction } from "./excel";
import { Action, clientInfo, runWordAction } from "./word";

const SESSION_KEY = "addin-session";

export function Taskpane() {
  const { t, toggle } = useI18n();
  const [host, setHost] = useState<string | null>(null); // null until Office is ready
  const [token, setToken] = useState(() => localStorage.getItem(SESSION_KEY) || "");
  const [me, setMe] = useState<Me | null>(null);
  const [error, setError] = useState("");
  const [asking, setAsking] = useState<{ text: string; answer: (yes: boolean) => void } | null>(null);
  const dialog = useRef<any>(null);
  const taken = useRef(new Set<string>());
  const queue = useRef<Promise<unknown>>(Promise.resolve());

  function forget() {
    localStorage.removeItem(SESSION_KEY);
    setStaffSession("");
    setToken("");
    setMe(null);
  }
  headerSessionOnly(forget);

  useEffect(() => { officeHost().then(setHost); }, []);

  useEffect(() => {
    if (!host || !token) return;
    setStaffSession(token);
    api<Me>("/me").then((found) => {
      const colors = found.branding?.colors || {};
      for (const key of ["primary", "background", "text"]) {
        if (colors[key]) document.documentElement.style.setProperty(`--${key}`, colors[key]);
      }
      setError("");
      setMe(found);
    }).catch((reason: Error) => {
      if (!(reason instanceof ApiError && reason.status === 401)) setError(reason.message); // 401 has signed the pane out
    });
  }, [host, token]);

  async function exchange(code: string) {
    try {
      const done = await api<{ session_token: string }>("/addin/session", { method: "POST", body: JSON.stringify({ code }) });
      localStorage.setItem(SESSION_KEY, done.session_token);
      setToken(done.session_token);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Request failed");
    }
  }

  function signIn() {
    setError("");
    const Office = window.Office;
    Office.context.ui.displayDialogAsync(window.location.origin + "/addin/login", { height: 70, width: 40 }, (result: any) => {
      if (result.status !== Office.AsyncResultStatus.Succeeded) {
        setError(t("adDialogFailed"));
        return;
      }
      dialog.current = result.value;
      result.value.addEventHandler(Office.EventType.DialogMessageReceived, (event: { message: string }) => {
        let code = "";
        try { code = String(JSON.parse(event.message).code || ""); } catch { return; }
        if (!code) return;
        dialog.current?.close();
        dialog.current = null;
        exchange(code);
      });
    });
  }

  function signOut() {
    api("/addin/sign-out", { method: "POST" }).catch(() => undefined).finally(forget);
  }

  /** Does one action in the document and reports what happened. */
  async function perform(action: Action) {
    const run = action.tool.startsWith("excel_") ? runExcelAction : runWordAction;
    const result = await run(action.tool, action.args);
    await api(`/addin/actions/${action.id}/result`, { method: "POST", body: JSON.stringify({ result }) });
  }

  /** Each action is taken once, and they run one at a time. */
  function take(key: string, job: () => Promise<void>) {
    if (taken.current.has(key)) return;
    taken.current.add(key);
    queue.current = queue.current.then(job).catch((reason: Error) => setError(reason.message));
  }

  function onThread(data: { client_actions?: Action[]; ready_edits?: string[] }) {
    for (const action of data.client_actions || []) take(action.id, () => perform(action));
    for (const id of data.ready_edits || []) {
      take("approval:" + id, async () => {
        const body = JSON.stringify({ document: clientInfo(host || "").document });
        await perform(await api<Action>(`/addin/approvals/${id}/start`, { method: "POST", body }));
      });
    }
  }

  const panel: PanelOptions = {
    client: () => clientInfo(host || ""),
    onThread,
    decidesHere: (action) => (host === "Word" && action.startsWith("word_")) || (host === "Excel" && action.startsWith("excel_")),
    confirm: (text) => new Promise((resolve) => setAsking({ text, answer: (yes) => { setAsking(null); resolve(yes); } })),
    approvalLink: (id) => <a href={`${window.location.origin}/app/approvals/${id}`} target="_blank" rel="noreferrer">{t("adOpenApproval")}</a>,
  };

  if (host === null) return null;
  if (!host) return <div className="addin-note"><p>{t("adOpenIn")}</p></div>;

  return (
    <div className="addin">
      <header className="addin-bar">
        <span className="addin-host">{[me?.company?.name, t("adIn").replace("{host}", host)].filter(Boolean).join(" · ")}</span>
        {me?.platform_admin ? <CompanyPicker me={me} /> : null}
        <button className="ghost" type="button" onClick={toggle}>{t("language")}</button>
        {token ? <button className="ghost" type="button" onClick={signOut}>{t("signOut")}</button> : null}
      </header>
      {error ? <p className="error addin-note">{error}</p> : null}
      {!token ? (
        <div className="addin-note">
          <p>{t("adSignInHelp")}</p>
          <button type="button" onClick={signIn}>{t("signIn")}</button>
        </div>
      ) : !me ? null : me.platform_admin && !me.company ? (
        <p className="addin-note">{t("chatNeedsCompany")}</p>
      ) : !me.sections.includes("chat") ? (
        <p className="addin-note">{t("adNoChat")}</p>
      ) : (
        <MemoryRouter><Chat panel={panel} /></MemoryRouter>
      )}
      {asking ? (
        <div className="addin-confirm" role="alertdialog">
          <div className="card">
            <p>{asking.text}</p>
            <div className="row">
              <button type="button" onClick={() => asking.answer(true)}>{t("adYes")}</button>
              <button className="ghost" type="button" onClick={() => asking.answer(false)}>{t("cancel")}</button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
