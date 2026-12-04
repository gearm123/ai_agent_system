import { ButtonHTMLAttributes, ReactNode, useRef, useState } from "react";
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

/**
 * A message at the top of the screen. Success hides by itself; an error stays until closed.
 * It lives outside React, so it still shows when the button or card that caused it is gone.
 */
export function notify(kind: "saved" | "error", text: string) {
  const box = stack();
  for (const old of Array.from(box.children)) if (old.getAttribute("data-text") === text) old.remove();
  const toast = document.createElement("div");
  toast.className = `toast ${kind}`;
  toast.setAttribute("role", kind === "error" ? "alert" : "status");
  toast.setAttribute("data-text", text);
  const label = document.createElement("span");
  label.dir = "auto";
  label.textContent = `${kind === "error" ? "⚠" : "✓"} ${text}`;
  toast.appendChild(label);
  if (kind === "error") {
    const close = document.createElement("button");
    close.type = "button";
    close.textContent = "×";
    close.setAttribute("aria-label", document.documentElement.lang === "he" ? "סגירה" : "Close");
    close.onclick = () => toast.remove();
    toast.appendChild(close);
  } else {
    window.setTimeout(() => toast.remove(), 5000);
  }
  box.appendChild(toast);
}

/** Run one action at a time and report it. Work that resolves to false was cancelled and says nothing. */
export function useRun() {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  async function run(work: () => unknown, success: string = t("suSaved")) {
    if (running.current) return false;
    running.current = true;
    setBusy(true);
    try {
      if ((await work()) === false) return false;
      if (success) notify("saved", success);
      return true;
    } catch (reason) {
      notify("error", (reason instanceof Error && reason.message) || t("couldNotSave"));
      return false;
    } finally {
      running.current = false;
      setBusy(false);
    }
  }
  return { busy, run };
}

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { busy?: boolean; busyText?: string; children: ReactNode };

/** A button that shows a spinner and cannot be pressed twice while its action runs. */
export function Button({ busy, busyText, disabled, children, type = "button", ...rest }: ButtonProps) {
  const { t } = useI18n();
  return (
    <button {...rest} type={type} disabled={disabled || busy} aria-busy={busy || undefined}>
      {busy ? <><span className="spinner" aria-hidden="true" />{busyText || t("saving")}</> : children}
    </button>
  );
}

/** A Button with its own action: spinner while it runs, then a success or error message. */
export function ActionButton({ action, success, busyText, ...rest }: Omit<ButtonProps, "busy" | "onClick" | "children"> & { children: ReactNode; action: () => unknown; success?: string }) {
  const { t } = useI18n();
  const { busy, run } = useRun();
  return <Button {...rest} busy={busy} busyText={busyText || t("inProgress")} onClick={() => run(action, success)} />;
}
