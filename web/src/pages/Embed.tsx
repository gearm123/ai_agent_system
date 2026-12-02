import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api";
import { Chat } from "./Chat";

export function Embed() {
  const [params] = useSearchParams();
  const [ready, setReady] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const token = params.get("token") || "";
    let context = {};
    try { context = JSON.parse(params.get("context") || "{}"); } catch { context = {}; }
    if (!token) {
      setError("A signed employee token is required.");
      return;
    }
    api("/auth/embed", { method: "POST", body: JSON.stringify({ token, context }) })
      .then(() => setReady(true))
      .catch((reason: Error) => setError(reason.message));
  }, [params]);

  if (error) return <p className="error">{error}</p>;
  if (!ready) return null;
  return <div className="embed-frame"><Chat embedded /></div>;
}
