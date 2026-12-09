/* The few parts of Office.js (loaded from Microsoft's CDN in addin.html) that these pages use. */
declare global {
  // eslint-disable-next-line no-var
  var Office: any;
}

/** The host's name ("Word", "Excel"), or "" outside Office or when Office.js did not load. */
export async function officeHost(): Promise<string> {
  if (!window.Office) return "";
  const info = await window.Office.onReady();
  return String(info?.host || "");
}
