import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { useI18n } from "./i18n";

function stack() {
  let box = document.getElementById("toasts");
  if (!box) {
    box = document.createElement("div");
    box.id = "toasts";
    document.body.appendChild(box);
  }
  return box;
}

/** A message in the corner. Success hides by itself; an error stays until closed. Render it only while it applies. */
export function Toast({ kind, text }: { kind: "saving" | "saved" | "error"; text: string }) {
  const { t } = useI18n();
  const [closed, setClosed] = useState("");
  const key = `${kind}:${text}`;
  useEffect(() => {
    setClosed("");
    if (kind !== "saved") return;
    const timer = window.setTimeout(() => setClosed(key), 3000);
    return () => window.clearTimeout(timer);
  }, [key]);
  if (!text || closed === key) return null;
  return createPortal(
    <div className={`toast ${kind}`} role={kind === "error" ? "alert" : "status"}>
      <span dir="auto">{text}</span>
      {kind === "error" ? <button className="ghost" type="button" aria-label={t("close")} onClick={() => setClosed(key)}>×</button> : null}
    </div>,
    stack(),
  );
}
