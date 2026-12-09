import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { I18n } from "../i18n";
import { Login } from "./Login";
import { Taskpane } from "./Taskpane";
import "../styles.css";

// Office.js removes history.pushState, so these pages use no browser router.
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <I18n>{window.location.pathname === "/addin/login" ? <Login /> : <Taskpane />}</I18n>
  </StrictMode>,
);
