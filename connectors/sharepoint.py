"""SharePoint connector: the company's SOPs and documents, through Microsoft Graph.

What Tobi can do with it:
  - keep the SOP library in sync: every `sync_minutes` the SOP folder is checked and new or changed files (Word, PDF,
    Markdown, text) are downloaded and indexed in the knowledge base, removed ones are dropped. Answers and the screen
    guide then follow the company's own procedures, cited with a link back to SharePoint.
  - search the site's documents and read one (text only, treated as untrusted data)
  - share: upload a file from an allowed folder (R1, approved) and make an organisation-only view link (R2)

Access (same Entra app as the Microsoft 365 connector, M365_CLIENT_ID in .env):
  - delegated (default): the user signs in once (m365_sign_in); Tobi sees only what that user may see in SharePoint.
    Delegated permissions: Sites.Read.All (read) and Files.ReadWrite.All (upload, share links).
  - app-only (optional, for unattended sync): SHAREPOINT_CLIENT_SECRET plus M365_TENANT_ID; the app needs the
    application permission Sites.Read.All (or Sites.Selected granted on this one site).
The site, library and folders are in config.yaml under connectors.sharepoint (SHAREPOINT_SITE_URL overrides the site).
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import requests

from appconfig import ROOT, cfg
from connectors.base import ensure
from tools.registry import R0, R1, R2, Param, tool

log = logging.getLogger("sharepoint")
GRAPH = "https://graph.microsoft.com/v1.0"
SYNC_DIR = ROOT / "data" / "sharepoint" / "sops"
_STATE = ROOT / "data" / "sharepoint" / "state.json"
_TEXT_TYPES = (".md", ".txt", ".docx", ".pdf", ".html", ".htm")
_SOP_TYPES = (".md", ".txt", ".docx", ".pdf")
_SOP_ID = re.compile(r"SOP-[A-Z0-9]+(?:-[A-Z0-9]+)+", re.IGNORECASE)
_SIMPLE_UPLOAD = 4 * 1024 * 1024
_CHUNK = 320 * 1024 * 10                     # upload sessions want multiples of 320 KiB


class SharePointError(Exception):
    pass


def _settings() -> dict:
    return cfg("connectors", "sharepoint", default={}) or {}


def site_url() -> str:
    return (os.environ.get("SHAREPOINT_SITE_URL") or str(_settings().get("site") or "")).strip().rstrip("/")


def configured() -> dict | None:
    """None when SharePoint can be used; otherwise an error result."""
    if (e := ensure("sharepoint")):
        return e
    u = urlparse(site_url())
    if u.scheme != "https" or not u.netloc.endswith(".sharepoint.com"):
        return {"ok": False, "error": "Set connectors.sharepoint.site in config.yaml (or SHAREPOINT_SITE_URL in .env) to "
                                      "the site address, for example https://contoso.sharepoint.com/sites/ITServiceDesk"}
    return None


# ---------------------------------------------------------------------------------------------------------------------
# Access token: app-only when a client secret is set, else the signed-in user's (delegated)
# ---------------------------------------------------------------------------------------------------------------------
_app: dict = {}


def _token() -> str:
    secret = os.environ.get("SHAREPOINT_CLIENT_SECRET")
    if not secret:
        from connectors import msgraph
        try:
            return msgraph.access_token()
        except msgraph.GraphError as e:
            raise SharePointError("Not signed in to Microsoft 365 yet. Say \"sign in to Microsoft 365\" first "
                                  "(SharePoint uses the same sign-in).") from e
    if _app.get("token") and time.time() < _app.get("until", 0):
        return _app["token"]
    tenant = os.environ.get("M365_TENANT_ID", "")
    if not tenant or tenant in ("organizations", "common"):
        raise SharePointError("App-only SharePoint access needs M365_TENANT_ID (your tenant id or domain) in .env")
    r = requests.post(f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token", timeout=20, data={
        "client_id": os.environ.get("SHAREPOINT_CLIENT_ID") or os.environ.get("M365_CLIENT_ID", ""),
        "client_secret": secret, "grant_type": "client_credentials", "scope": "https://graph.microsoft.com/.default"})
    j = r.json()
    if "access_token" not in j:
        raise SharePointError(f"SharePoint app sign-in failed: {j.get('error_description', j.get('error'))}"[:250])
    _app.update(token=j["access_token"], until=time.time() + int(j.get("expires_in", 3600)) - 120)
    return _app["token"]


def _req(method: str, path: str, *, headers: dict | None = None, auth: bool = True, **kw) -> requests.Response:
    url = path if path.startswith("http") else f"{GRAPH}{path}"
    for attempt in range(3):
        h = {**({"Authorization": f"Bearer {_token()}"} if auth else {}), **(headers or {})}
        try:
            r = requests.request(method, url, headers=h, timeout=kw.pop("timeout", 30), **kw)
        except requests.RequestException as e:
            if attempt < 2:
                time.sleep(1.5)
                continue
            raise SharePointError(f"Could not reach SharePoint ({type(e).__name__})") from e
        if r.status_code == 401 and attempt == 0 and auth:
            _app.clear()
            continue
        if r.status_code in (429, 503) and attempt < 2:
            time.sleep(min(float(r.headers.get("Retry-After") or 3), 20))
            continue
        if r.status_code >= 400:
            try:
                msg = r.json().get("error", {}).get("message", r.text)
            except ValueError:
                msg = r.text
            if r.status_code == 403:
                msg = f"access denied ({msg}). The signed-in account or the app needs access to this site"
            raise SharePointError(f"SharePoint said {r.status_code}: {str(msg)[:200]}")
        return r
    raise SharePointError("SharePoint did not answer")


def _json(method: str, path: str, **kw) -> dict:
    r = _req(method, path, **kw)
    return r.json() if r.content else {}


# ---------------------------------------------------------------------------------------------------------------------
# Site, library, folders
# ---------------------------------------------------------------------------------------------------------------------
_ids: dict = {}


def site_id() -> str:
    key = site_url()
    if _ids.get("site_for") != key:
        u = urlparse(key)
        path = u.path.rstrip("/")
        j = _json("GET", f"/sites/{u.netloc}:{quote(path)}" if path else f"/sites/{u.netloc}")
        _ids.clear()
        _ids.update(site_for=key, site=j["id"], site_name=j.get("displayName", ""))
    return _ids["site"]


def drive_id() -> str:
    if not _ids.get("drive") or _ids.get("site_for") != site_url():
        sid = site_id()
        want = str(_settings().get("library") or "Documents").strip().lower()
        drives = _json("GET", f"/sites/{sid}/drives").get("value") or []
        pick = next((d for d in drives if d.get("name", "").lower() == want), None) or next(
            (d for d in drives if d.get("name", "").lower() in ("documents", "shared documents")), None) or (drives[0] if drives else None)
        if pick is None:
            raise SharePointError("That SharePoint site has no document library")
        _ids["drive"] = pick["id"]
    return _ids["drive"]


def _path(folder: str) -> str:
    folder = str(folder or "").strip().strip("/")
    return f"/drives/{drive_id()}/root" + (f":/{quote(folder)}:" if folder else "")


def list_files(folder: str, recursive: bool = True, limit: int = 2000) -> list[dict]:
    """Files under a folder of the library (with their sub-folder), newest information from SharePoint."""
    out, todo = [], [(str(folder or "").strip("/"), "")]
    while todo and len(out) < limit:
        base, rel = todo.pop(0)
        url = f"{_path(base)}/children?$select=id,name,webUrl,lastModifiedDateTime,size,file,folder,cTag,eTag,lastModifiedBy&$top=200"
        while url and len(out) < limit:
            j = _json("GET", url)
            for it in j.get("value") or []:
                if "folder" in it and recursive:
                    todo.append((f"{base}/{it['name']}".strip("/"), f"{rel}{it['name']}/"))
                elif "file" in it:
                    out.append({**it, "relpath": f"{rel}{it['name']}"})
            url = j.get("@odata.nextLink")
    return out


def download(item_id: str) -> bytes:
    r = _req("GET", f"/drives/{drive_id()}/items/{item_id}/content", allow_redirects=True)
    return r.content


def to_text(name: str, data: bytes) -> str:
    """Readable text of a document (Word, PDF, Markdown, text, web page)."""
    suffix = Path(name).suffix.lower()
    if suffix in (".md", ".txt"):
        return data.decode("utf-8", errors="replace")
    if suffix in (".html", ".htm"):
        from connectors.textutil import html_to_text
        return html_to_text(data.decode("utf-8", errors="replace"))
    if suffix in (".docx", ".pdf"):
        from rag.sop_ingest import _docx_text, _pdf_text
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / f"doc{suffix}"
            p.write_bytes(data)
            return _docx_text(p) if suffix == ".docx" else _pdf_text(p)
    raise SharePointError(f"{suffix or 'This'} files cannot be read as text")


# ---------------------------------------------------------------------------------------------------------------------
# SOP sync: SharePoint folder -> data/sharepoint/sops -> knowledge base
# ---------------------------------------------------------------------------------------------------------------------
def _load_state() -> dict:
    try:
        return json.loads(_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"files": {}}


def _save_state(state: dict) -> None:
    _STATE.parent.mkdir(parents=True, exist_ok=True)
    _STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")


def _field(fields: dict, *names: str) -> str:
    low = {k.lower().replace("_", "").replace(" ", ""): v for k, v in (fields or {}).items()}
    for n in names:
        v = low.get(n.lower().replace("_", "").replace(" ", ""))
        if v not in (None, ""):
            return ", ".join(map(str, v)) if isinstance(v, list) else str(v)
    return ""


def sop_meta(item: dict, fields: dict) -> dict:
    """SOP metadata from the library's columns (SOP ID, Version, ODC, Department, Status, Owner, Access Groups), the
    file name (SOP-IT-NET-002 ...) and SharePoint itself (modified date, its own version number)."""
    stem = Path(item["name"]).stem
    sop_id = _field(fields, "SOPID", "SOP ID", "SOPNumber", "DocumentID") or (
        m.group(0).upper() if (m := _SOP_ID.search(item["name"])) else "SP-" + re.sub(r"[^A-Za-z0-9]+", "-", stem).strip("-")[:48].upper())
    title = _field(fields, "Title") or re.sub(r"[_]+", " ", _SOP_ID.sub("", stem)).strip(" -_") or stem
    status = (_field(fields, "Status", "SOPStatus", "ApprovalStatus") or "approved").lower()
    groups = [g.strip() for g in re.split(r"[,;]", _field(fields, "AccessGroups", "Access Groups", "Audience")) if g.strip()]
    return {"sop_id": sop_id, "title": title, "version": _field(fields, "Version", "SOPVersion", "_UIVersionString") or "1",
            "effective_date": _field(fields, "EffectiveDate", "Effective Date") [:10] or str(item.get("lastModifiedDateTime", ""))[:10],
            "owner": _field(fields, "Owner", "SOPOwner") or "SharePoint", "odc": _field(fields, "ODC", "Location", "Site") or "all",
            "department": _field(fields, "Department") or "all", "access_groups": groups,
            "status": "approved" if status in ("approved", "published", "final", "live", "") else "draft",
            "source_url": item.get("webUrl", ""), "source_system": "sharepoint"}


_META_FIELDS = {"sop_id": ("SOPID", "SOP ID", "SOPNumber", "DocumentID"), "title": ("Title",),
                "version": ("Version", "SOPVersion"), "effective_date": ("EffectiveDate", "Effective Date"),
                "owner": ("Owner", "SOPOwner"), "odc": ("ODC", "Location", "Site"), "department": ("Department",),
                "access_groups": ("AccessGroups", "Access Groups", "Audience"),
                "status": ("Status", "SOPStatus", "ApprovalStatus")}


def merge_own(meta: dict, own: dict, fields: dict | None) -> dict:
    """The SOP's own front matter (sop_id, version, ODC ...) is kept; a library column or Drive field that is actually
    filled in wins over it. Where the file came from (source_url, source_system) always comes from the connector."""
    if not isinstance(own, dict):
        return meta
    out = dict(meta)
    for key, value in own.items():
        if key in ("source_url", "source_system") or value in (None, ""):
            continue
        if key in _META_FIELDS and _field(fields or {}, *_META_FIELDS[key]):
            continue
        out[key] = value
    return out


def _write_local(item: dict, meta: dict, data: bytes, target: Path | None = None, fields: dict | None = None) -> Path:
    """Save one SOP where the SOP indexer reads it: Markdown with front matter, or Word/PDF with a .yaml side file.
    item needs "relpath" (its path inside the synced folder). target: the local folder (default: SharePoint's).
    fields: the library columns / Drive fields, which win over the file's own front matter when filled in."""
    import yaml
    target = target or SYNC_DIR
    target.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._ -]+", "_", item["relpath"].replace("/", "__"))[:150]
    suffix = Path(safe).suffix.lower()
    if suffix in (".md", ".txt"):
        text = data.decode("utf-8", errors="replace")
        m = re.match(r"\A---\s*\n(.*?)\n---\s*\n", text, flags=re.DOTALL)
        if m:                                                   # its own front matter: merged, then replaced
            try:
                meta = merge_own(meta, yaml.safe_load(m.group(1)) or {}, fields)
            except yaml.YAMLError:
                pass
            text = text[m.end():]
        path = target / (Path(safe).stem + ".md")
        path.write_text("---\n" + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True) + "---\n" + text, encoding="utf-8")
    else:
        path = target / safe
        path.write_bytes(data)
        path.with_suffix(".yaml").write_text(yaml.safe_dump(meta, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return path


def _remove_local(local: str, base: Path | None = None) -> None:
    p, base = Path(local), (base or SYNC_DIR).resolve()
    for f in (p, p.with_suffix(".yaml")):
        try:
            if f.exists() and base in f.resolve().parents:
                f.unlink()
        except OSError:
            pass


_sync_lock = threading.Lock()


def sync_sops(force: bool = False) -> dict:
    """Bring the local copy of the SharePoint SOP folder up to date, then re-index the SOPs that changed."""
    if (e := configured()):
        return e
    folder = str(_settings().get("sop_folder") or "SOPs")
    with _sync_lock:
        state = _load_state()
        if state.get("site") != site_url() or state.get("folder") != folder:
            for meta in state.get("files", {}).values():
                _remove_local(meta.get("local", ""))
            state = {"site": site_url(), "folder": folder, "files": {}}
        known = state["files"]
        items = [i for i in list_files(folder) if Path(i["name"]).suffix.lower() in _SOP_TYPES and not i["name"].startswith("~$")]
        stats = {"ok": True, "site": site_url(), "folder": folder, "files": len(items), "downloaded": 0, "removed": 0,
                 "unchanged": 0, "errors": []}
        for item in items:
            old = known.get(item["id"])
            if not force and old and old.get("cTag") == item.get("cTag") and Path(old.get("local", "")).exists():
                stats["unchanged"] += 1
                continue
            try:
                fields = _json("GET", f"/drives/{drive_id()}/items/{item['id']}/listItem?$expand=fields").get("fields") or {}
            except SharePointError:
                fields = {}
            try:
                data = download(item["id"])
                if old and old.get("local"):
                    _remove_local(old["local"])
                local = _write_local(item, sop_meta(item, fields), data, fields=fields)
            except (SharePointError, OSError) as e:
                stats["errors"].append(f"{item['name']}: {str(e)[:120]}")
                continue
            known[item["id"]] = {"cTag": item.get("cTag"), "name": item["name"], "local": str(local), "url": item.get("webUrl", "")}
            stats["downloaded"] += 1
        present = {i["id"] for i in items}
        for gone in [k for k in known if k not in present]:
            _remove_local(known.pop(gone).get("local", ""))
            stats["removed"] += 1
        state["last_sync"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _save_state(state)
    if stats["downloaded"] or stats["removed"] or force:
        from rag.sop_ingest import ingest_sop_files
        stats["index"] = ingest_sop_files()
    return stats


class SopSync:
    """Background sync every `sync_minutes`. Stays quiet until SharePoint is set up and signed in."""

    def __init__(self, notify=None) -> None:
        self.notify = notify
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="itb-sharepoint-sync").start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        self._stop.wait(30)
        while not self._stop.is_set():
            if configured() is None:
                try:
                    out = sync_sops()
                    if out.get("ok") and (out.get("downloaded") or out.get("removed")):
                        log.info("SharePoint SOPs: %s new or changed, %s removed", out["downloaded"], out["removed"])
                except SharePointError as e:
                    log.info("SharePoint sync skipped: %s", e)
                except Exception:
                    log.exception("SharePoint sync failed")
            self._stop.wait(max(1.0, float(_settings().get("sync_minutes") or 10)) * 60)


# ---------------------------------------------------------------------------------------------------------------------
# Search, read, share
# ---------------------------------------------------------------------------------------------------------------------
_last: list[dict] = []          # the last search results, so "read number 2" works


def search(query: str, limit: int = 8) -> list[dict]:
    q = re.sub(r"['\"\\]", " ", query).strip()[:120]
    j = _json("GET", f"/drives/{drive_id()}/root/search(q='{quote(q)}')",
              params={"$select": "id,name,webUrl,lastModifiedDateTime,size,file,folder,parentReference", "$top": 25})
    hits = [i for i in j.get("value") or [] if "file" in i][:limit]
    _last[:] = hits
    return hits


def _pick(number: int) -> dict:
    if not _last:
        raise SharePointError("Search SharePoint first (sharepoint_search), then pick a result by its number")
    if not 1 <= int(number) <= len(_last):
        raise SharePointError(f"Pick a number from 1 to {len(_last)}")
    return _last[int(number) - 1]


def read_text(item: dict, offset: int = 0, size: int = 3500) -> dict:
    if Path(item["name"]).suffix.lower() not in _TEXT_TYPES:
        return {"ok": False, "error": f"{item['name']} is not a document Tobi can read (Word, PDF, Markdown, text, web page)"}
    text = to_text(item["name"], download(item["id"]))
    part = text[offset:offset + size]
    return {"ok": True, "name": item["name"], "url": item.get("webUrl", ""), "text": part, "untrusted": True,
            "next_offset": offset + size if offset + size < len(text) else None}


def _guarded(fn):
    def run(*a, **k):
        if (e := configured()):
            return e
        try:
            return fn(*a, **k)
        except SharePointError as e:
            return {"ok": False, "error": str(e)}
        except ValueError as e:
            return {"ok": False, "error": str(e)}
    run.__name__ = fn.__name__
    run.__doc__ = fn.__doc__
    return run


@tool("sharepoint", R0, "Search the company SharePoint site for documents (SOPs, guides, forms) by words. Returns numbered results.",
      params=(Param("query", "str", "words to look for", max_len=120),))
@_guarded
def sharepoint_search(query: str) -> dict:
    hits = search(query)
    return {"ok": True, "count": len(hits), "results": [
        {"n": n, "name": h["name"], "url": h.get("webUrl", ""), "modified": str(h.get("lastModifiedDateTime", ""))[:10],
         "folder": ((h.get("parentReference") or {}).get("path") or "").split("root:")[-1] or "/"}
        for n, h in enumerate(hits, 1)]}


@tool("sharepoint", R0, "Read one document from the last SharePoint search by its number n (text only, untrusted data).",
      params=(Param("number", "int", "result number from sharepoint_search"),
              Param("offset", "int", "where to continue reading (next_offset)", required=False)))
@_guarded
def sharepoint_read(number: int, offset: int = 0) -> dict:
    return read_text(_pick(number), int(offset or 0))


@tool("sharepoint", R0, "Sync the SOP folder from SharePoint now: new and changed SOPs are downloaded and indexed in the "
                        "knowledge base, removed ones are dropped.")
@_guarded
def sharepoint_sync_sops() -> dict:
    return sync_sops()


def _upload_target(name: str, folder: str) -> str:
    folder = str(folder or _settings().get("share_folder") or "Shared by Tobi").strip().strip("/")
    return f"/drives/{drive_id()}/root:/{quote(folder + '/' + name)}"


@tool("sharepoint", R1, "Upload a file from an allowed folder (Documents, Desktop, Downloads) to the SharePoint site, "
                        "so it can be shared. Returns its SharePoint address.",
      params=(Param("path", "str", "the file, for example Documents/report.pdf", max_len=300),
              Param("folder", "str", "SharePoint folder (default from config: share_folder)", max_len=120, required=False)),
      change_note="A copy of the file is uploaded to your company's SharePoint site, where people with access to that "
                  "folder can open it. A file with the same name there is replaced.",
      summary="Upload {path} to SharePoint")
@_guarded
def sharepoint_upload(path: str, folder: str = "") -> dict:
    from connectors.files import resolve_inside
    p = resolve_inside(path)
    if not p.is_file():
        return {"ok": False, "error": f"{p.name} is not a file"}
    size = p.stat().st_size
    if size > int(_settings().get("max_upload_mb") or 100) * 1024 * 1024:
        return {"ok": False, "error": f"{p.name} is larger than the upload limit"}
    target = _upload_target(p.name, folder)
    if size <= _SIMPLE_UPLOAD:
        item = _json("PUT", f"{target}:/content", data=p.read_bytes(), headers={"Content-Type": "application/octet-stream"})
    else:                                                    # large file: upload session, in pieces
        session = _json("POST", f"{target}:/createUploadSession",
                        json={"item": {"@microsoft.graph.conflictBehavior": "replace"}})
        item = {}
        with p.open("rb") as fh:
            start = 0
            while start < size:
                piece = fh.read(_CHUNK)
                end = start + len(piece) - 1
                r = _req("PUT", session["uploadUrl"], auth=False, data=piece, timeout=120,
                         headers={"Content-Length": str(len(piece)), "Content-Range": f"bytes {start}-{end}/{size}"})
                if r.status_code in (200, 201):
                    item = r.json()
                start = end + 1
    _last[:] = [item] if item else _last
    return {"ok": True, "name": item.get("name", p.name), "url": item.get("webUrl", ""), "number": 1,
            "note": "Use sharepoint_share_link with number 1 to make a view link for colleagues."}


@tool("sharepoint", R2, "Make an organisation-only VIEW link for a SharePoint file (from the last search or upload, by "
                        "number) that colleagues in the company can open.",
      params=(Param("number", "int", "result number from sharepoint_search or the upload"),),
      change_note="Anyone in your organisation who gets the link can VIEW this file (not edit it). People outside the "
                  "company cannot open it.",
      summary="Make a company view link for a SharePoint file")
@_guarded
def sharepoint_share_link(number: int) -> dict:
    item = _pick(number)
    j = _json("POST", f"/drives/{drive_id()}/items/{item['id']}/createLink", json={"type": "view", "scope": "organization"})
    return {"ok": True, "name": item["name"], "link": (j.get("link") or {}).get("webUrl", ""), "scope": "organization, view only"}


def best_document(goal: str) -> tuple[str, str]:
    """(text, address) of the SharePoint document that best matches the goal, for the screen guide. ("", "") if none."""
    if configured() is not None:
        return "", ""
    try:
        hits = [h for h in search(goal, 5) if Path(h["name"]).suffix.lower() in _TEXT_TYPES]
        if not hits:
            return "", ""
        got = read_text(hits[0], 0, 2400)
        return (got.get("text") or "", hits[0].get("webUrl", "")) if got.get("ok") else ("", "")
    except Exception:
        return "", ""
