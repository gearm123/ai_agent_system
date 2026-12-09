import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import { ActionButton, Button } from "../ui";
import { block, CopyBlock, muted, Problem, send, useAction } from "./setupShared";

interface Delivery { id: string; event: string; status: string; status_code: number | null; attempts: number; created_at: string }
interface Endpoint { id: string; url: string; enabled: boolean; events: string[]; deliveries: Delivery[]; secret?: string }

const box = { width: "auto", marginInlineEnd: 6 };
const EMPTY = { url: "", enabled: true, events: [] as string[] };

/** The company's signed webhooks. A signing secret is shown once, when it is made or rotated. */
export function WebhooksSection({ id, check, saved }: { id: string; check: () => Promise<void>; saved: () => void }) {
  const { t } = useI18n();
  const [events, setEvents] = useState<string[]>([]);
  const [rows, setRows] = useState<Endpoint[]>([]);
  const [form, setForm] = useState(EMPTY);
  const [editing, setEditing] = useState("");
  const [secret, setSecret] = useState<{ id: string; value: string } | null>(null);
  const action = useAction();
  const base = `/webhooks/${id}`;
  const put = (row: Endpoint) => setRows((list) => list.map((item) => (item.id === row.id ? row : item)));

  async function load() {
    await check();
    const data = await api<{ events: string[]; endpoints: Endpoint[] }>(base);
    setEvents(data.events);
    setRows(data.endpoints);
  }

  useEffect(() => { action.run(load); }, [id]);

  const pick = (name: string, on: boolean) => setForm((now) => ({ ...now, events: on ? [...now.events, name] : now.events.filter((item) => item !== name) }));

  function submit(event: FormEvent) {
    event.preventDefault();
    action.submit(async () => {
      await check();
      if (editing) {
        put(await send<Endpoint>(`${base}/${editing}`, "PATCH", form));
      } else {
        const row = await send<Endpoint>(base, "POST", form);
        const { secret: value, ...shown } = row;
        setRows((list) => [...list, shown]);
        setSecret({ id: row.id, value: value ?? "" });
      }
      setEditing("");
      setForm(EMPTY);
      saved();
    });
  }

  function edit(row: Endpoint) {
    setEditing(row.id);
    setForm({ url: row.url, enabled: row.enabled, events: row.events });
  }

  async function remove(row: Endpoint) {
    if (!window.confirm(t("whConfirm"))) return false;
    await check();
    await api(`${base}/${row.id}`, { method: "DELETE" });
    setRows((list) => list.filter((item) => item.id !== row.id));
    saved();
  }

  async function rotate(row: Endpoint) {
    if (!window.confirm(t("whRotateConfirm"))) return false;
    await check();
    const { secret: value, ...shown } = await send<Endpoint>(`${base}/${row.id}/rotate`, "POST", {});
    put(shown as Endpoint);
    setSecret({ id: row.id, value: value ?? "" });
  }

  async function test(row: Endpoint) {
    await check();
    put(await send<Endpoint>(`${base}/${row.id}/test`, "POST", {}));
  }

  async function refresh() {
    await load();
  }

  return (
    <section className="card">
      <h4>{t("whTitle")}</h4>
      <small style={muted}>{t("whHelp")}</small>
      {rows.map((row) => (
        <div key={row.id} style={block}>
          <p><bdi dir="ltr">{row.url}</bdi> · {row.enabled ? t("whOn") : t("whOff")}</p>
          <small style={muted} dir="ltr">{row.events.join(", ") || t("whNoEvents")}</small>
          {secret?.id === row.id ? <><CopyBlock label={t("whSecret")} value={secret.value} /><small role="status" style={muted}>{t("whSecretOnce")}</small></> : null}
          <div className="row">
            <Button type="button" className="ghost" onClick={() => edit(row)}>{t("whEdit")}</Button>
            <ActionButton className="ghost" success={t("whSecretNew")} action={() => rotate(row)}>{t("whRotate")}</ActionButton>
            <ActionButton className="ghost" success={t("whQueued")} action={() => test(row)}>{t("whTest")}</ActionButton>
            <ActionButton className="ghost" success={t("mcpRemoved")} action={() => remove(row)}>{t("mcpRemove")}</ActionButton>
          </div>
          {row.deliveries.length ? (
            <details className="advanced">
              <summary>{t("whLog")} ({row.deliveries.length})</summary>
              <table>
                <thead><tr><th>{t("whEvent")}</th><th>{t("whStatus")}</th><th>{t("whAttempts")}</th><th>{t("whTime")}</th></tr></thead>
                <tbody>
                  {row.deliveries.map((item) => (
                    <tr key={item.id}>
                      <td><bdi dir="ltr">{item.event}</bdi></td>
                      <td><bdi dir="ltr">{item.status}{item.status_code ? ` (${item.status_code})` : ""}</bdi></td>
                      <td>{item.attempts}</td>
                      <td>{new Date(item.created_at).toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <ActionButton className="ghost" success={t("done")} action={refresh}>{t("suRefresh")}</ActionButton>
            </details>
          ) : null}
        </div>
      ))}
      <form onSubmit={submit}>
        <label style={block}>{t("whUrl")}<input dir="ltr" type="url" required maxLength={2000} placeholder="https://example.com/hooks" value={form.url} onChange={(event) => setForm({ ...form, url: event.target.value })} /></label>
        <label style={block}><input type="checkbox" style={box} checked={form.enabled} onChange={(event) => setForm({ ...form, enabled: event.target.checked })} />{t("whEnabled")}</label>
        <div style={block}>
          {events.map((name) => (
            <label key={name} style={{ display: "block" }}>
              <input type="checkbox" style={box} checked={form.events.includes(name)} onChange={(event) => pick(name, event.target.checked)} />
              <bdi dir="ltr">{name}</bdi>
            </label>
          ))}
        </div>
        <div className="row">
          <Button type="submit" busy={action.busy}>{editing ? t("whSave") : t("whAdd")}</Button>
          {editing ? <Button type="button" className="ghost" onClick={() => { setEditing(""); setForm(EMPTY); }}>{t("whCancel")}</Button> : null}
        </div>
      </form>
      <details className="advanced">
        <summary>{t("whVerify")}</summary>
        <small style={muted}>{t("whVerifyHelp")}</small>
        <pre dir="ltr" style={{ whiteSpace: "pre-wrap" }}>{`X-Webhook-Signature: t=<unix>,v1=<hex>
expected = HMAC_SHA256(secret, t + "." + raw_body).hex()
compare in constant time; reject if |now - t| > 5 min
X-Webhook-Id: unique per event, use it to ignore repeats`}</pre>
      </details>
      <Problem text={action.error} />
    </section>
  );
}
