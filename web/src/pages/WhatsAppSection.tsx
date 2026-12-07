import { MetaAppSection, MetaKind } from "./MetaAppSection";

const WHATSAPP: MetaKind = {
  path: "whatsapp", shown: "display_number",
  ids: [{ name: "phone_number_id", label: "waPhoneId" }, { name: "waba_id", label: "waAccountId" }],
  paste: "waPaste", needAll: "waNeedAll", needWidget: "waNeedWidget", confirm: "waConfirm", tested: "waTested",
};

export function WhatsAppSection(props: { id: string; check?: () => Promise<void>; saved?: () => void; chooser?: boolean }) {
  return <MetaAppSection kind={WHATSAPP} {...props} />;
}
