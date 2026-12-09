import { useI18n } from "../i18n";
import { Group } from "./sectionLayout";

/** The Word and Excel add-in: its manifest and how to install it. */
export function OfficeSection() {
  const { t } = useI18n();
  return (
    <Group>
      <p><a href="/addin/manifest.xml" download="office-addin-manifest.xml">{t("ofDownload")}</a></p>
      <ol>
        <li>{t("ofStep1")}</li>
        <li>{t("ofStep2")}</li>
        <li>{t("ofStep3")}</li>
      </ol>
      <p className="intro">{t("ofDeploy")}</p>
    </Group>
  );
}
