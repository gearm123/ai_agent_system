"""OneDrive and SharePoint document libraries through Microsoft Graph. Calls are synchronous.

A file is named drive_id:item_id everywhere outside this module, because an item id alone only means something
inside its drive.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from app.connectors.microsoft_graph import GRAPH, GraphClient, GraphNotConfigured, _next_link

SITE_LIMIT = 25
DELTA_PAGES = 25
CHILD_PAGES = 5
SEARCH_DRIVES = 6
MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024


def join_id(drive_id: str, item_id: str) -> str:
    return f"{drive_id}:{item_id}"


def split_id(value: str) -> tuple[str, str]:
    """drive_id and item_id of a file name. An id without a drive is an item in the user's own OneDrive."""
    drive_id, sep, item_id = (value or "").strip().partition(":")
    return (drive_id, item_id) if sep else ("", drive_id)


class MicrosoftDriveClient(GraphClient):
    max_download_bytes = MAX_DOWNLOAD_BYTES

    def __init__(self, settings) -> None:
        super().__init__(settings)
        self._own: dict[str, Any] | None = None

    def my_drive(self) -> dict[str, Any]:
        if self._own is None:
            row = self._get(f"{self._principal()}/drive", {"$select": "id,name"})
            self._own = {"id": row.get("id") or "", "name": row.get("name") or "OneDrive"}
        return self._own

    def libraries(self) -> list[dict[str, Any]]:
        """Document libraries of the SharePoint sites this account can open. A site that refuses is left out."""
        found: list[dict[str, Any]] = []
        sites: list[dict[str, Any]] = []
        try:
            response = self._get("/sites", {"search": "*", "$top": str(SITE_LIMIT)})
            sites = (response.get("value") or [])[:SITE_LIMIT]
        except (GraphNotConfigured, RuntimeError):
            return []
        seen = {self.my_drive()["id"]}
        for site in sites:
            site_id = site.get("id")
            if not site_id:
                continue
            try:
                drives = self._get(f"/sites/{quote(str(site_id), safe=',')}/drives", {"$select": "id,name"}).get("value") or []
            except (GraphNotConfigured, RuntimeError):
                continue
            for row in drives:
                if row.get("id") and row["id"] not in seen:
                    seen.add(row["id"])
                    found.append({"id": row["id"], "name": f"{site.get('displayName') or site_id} / {row.get('name') or ''}".strip(" /")})
        return found

    def all_drives(self) -> list[dict[str, Any]]:
        return [self.my_drive(), *self.libraries()]

    def delta(self, drive_id: str, link: str | None = None, max_pages: int = DELTA_PAGES) -> tuple[list[dict], str, bool]:
        """Changed items since link (everything when there is none), the link to continue from, and whether this was the last page."""
        url = _next_link(link) or f"{GRAPH}/drives/{drive_id}/root/delta"
        items: list[dict] = []
        for _ in range(max_pages):
            response = self._get_url(url)
            items.extend(response.get("value") or [])
            done = _next_link(response.get("@odata.deltaLink"))
            if done:
                return items, done, True
            following = _next_link(response.get("@odata.nextLink"))
            if not following:
                return items, url, True
            url = following
        return items, url, False

    def children(self, drive_id: str, item_id: str, limit: int, cursor: str | None = None) -> tuple[list[dict], str | None]:
        """Files and folders directly inside a folder, one page at a time."""
        if _next_link(cursor):
            response = self._get_url(str(cursor))
        else:
            where = "root" if item_id in {"", "root"} else f"items/{quote(item_id)}"
            response = self._get(f"/drives/{drive_id}/{where}/children", {"$top": str(min(limit, 200))})
        return response.get("value") or [], _next_link(response.get("@odata.nextLink"))

    def newest_children(self, drive_id: str, item_id: str, limit: int) -> tuple[list[dict], bool]:
        """The newest files inside one folder, and whether more were there than the limit."""
        rows: list[dict] = []
        cursor = None
        for _ in range(CHILD_PAGES):
            page, cursor = self.children(drive_id, item_id, 200, cursor)
            rows.extend(row for row in page if "file" in row)
            if not cursor:
                break
        rows.sort(key=lambda row: row.get("lastModifiedDateTime") or "", reverse=True)
        return rows[:limit], len(rows) > limit or bool(cursor)

    def shared_with_me(self, limit: int = 100) -> list[dict]:
        """Files other people shared with this account, as their own drive items."""
        try:
            rows = self._get(f"{self._principal()}/drive/sharedWithMe", {"$top": str(limit)}).get("value") or []
        except (GraphNotConfigured, RuntimeError):
            return []
        files = []
        for row in rows:
            remote = row.get("remoteItem") or {}
            drive_id = (remote.get("parentReference") or {}).get("driveId")
            if drive_id and remote.get("id") and "file" in remote:
                files.append({**remote, "parentReference": {**(remote.get("parentReference") or {}), "driveId": drive_id}})
        return files

    def metadata(self, drive_id: str, item_id: str) -> dict[str, Any]:
        return self._get(f"/drives/{drive_id}/items/{quote(item_id)}")

    def search(self, drive_id: str, text: str, limit: int) -> list[dict]:
        safe = text.replace("'", "''")
        response = self._get(f"/drives/{drive_id}/root/search(q='{quote(safe, safe='')}')", {"$top": str(limit)})
        return [row for row in response.get("value") or [] if "file" in row]

    def download(self, drive_id: str, item_id: str) -> bytes:
        if not self.configured():
            raise GraphNotConfigured("Microsoft 365 is not configured.")
        url = f"{GRAPH}/drives/{drive_id}/items/{quote(item_id)}/content"
        headers = {"Authorization": "Bearer " + self._access_token()}
        # Graph answers with a redirect to a pre-signed address; httpx drops the token when the host changes.
        with httpx.stream("GET", url, headers=headers, follow_redirects=True, timeout=60) as response:
            if response.status_code >= 400:
                raise RuntimeError(f"Microsoft Graph returned {response.status_code}")
            if int(response.headers.get("content-length") or 0) > self.max_download_bytes:
                raise RuntimeError("File is larger than the download limit.")
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > self.max_download_bytes:
                    raise RuntimeError("File is larger than the download limit.")
        return bytes(data)
