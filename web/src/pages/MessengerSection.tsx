import { MetaAppSection, MetaKind } from "./MetaAppSection";

const MESSENGER: MetaKind = {
  path: "meta", shown: "page_name", link: true,
  ids: [{ name: "page_id", label: "fbPageId" }, { name: "instagram_id", label: "fbInstagramId", optional: true }],
  paste: "fbPaste", needAll: "fbNeedAll", needWidget: "fbNeedWidget", confirm: "fbConfirm", tested: "fbTested",
};

export function MessengerSection(props: { id: string; check?: () => Promise<void>; saved?: () => void; chooser?: boolean }) {
  return <MetaAppSection kind={MESSENGER} {...props} />;
}
