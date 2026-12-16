import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { App } from "./App";
import { DatingApp } from "./DatingApp";
import { I18n } from "./i18n";
import "./styles.css";

const dating = /^\/dating(\/|$)/.test(location.pathname);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <I18n>
      <BrowserRouter basename={dating ? "/dating" : "/app"}>
        {dating ? <DatingApp /> : <App />}
      </BrowserRouter>
    </I18n>
  </StrictMode>,
);

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/app/sw.js").catch(() => undefined);
}
