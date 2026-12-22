"""Google Drive connector: SOPs and documents on Google Drive (a stand-in where SharePoint cannot be reached, for
example from an Azure Virtual Desktop without SharePoint access).

What Tobi can do with it (the same as with SharePoint):
  - keep the SOP library in sync: every `sync_minutes` the SOP folder is checked, new or changed files (Google Docs,
    Word, PDF, Markdown, text) are downloaded and indexed in the knowledge base, removed ones are dropped. Answers and
    the screen guide then follow those SOPs, cited with a link back to Drive.
  - search Drive for documents and read one (text only, treated as untrusted data)
  - share: upload a file from an allowed folder (R1, approved), and share a file with one person or make a view link
    (R2, approved)

Access: the user's own Google account (OAuth for a desktop app, with PKCE). Tobi opens Google's sign-in page in the
browser, the user signs in and allows access there, and Google sends the answer to a one-time address on this computer
(http://127.0.0.1:<port>). Tobi never sees the password. The refresh token is kept encrypted for this Windows user
(DPAPI) in data/gdrive/token.bin. Needs GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env (an OAuth client of type
"Desktop app" from Google Cloud; see CONNECTORS_SETUP.md). The folders are in config.yaml under connectors.gdrive.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import logging
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from appconfig import ROOT, cfg
from connectors.base import ensure, guard
from tools.registry import R0, R1, R2, Param, tool

log = logging.getLogger("gdrive")
API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
DATA = ROOT / "data" / "gdrive"
SYNC_DIR = DATA / "sops"
_STATE = DATA / "state.json"
_TOKEN_FILE = DATA / "token.bin"
FOLDER = "application/vnd.google-apps.folder"
_GOOGLE_DOC = "application/vnd.google-apps.document"
_EXPORT_TEXT = {_GOOGLE_DOC: "text/plain", "application/vnd.google-apps.spreadsheet": "text/csv",
                "application/vnd.google-apps.presentation": "text/plain"}
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_TEXT_TYPES = (".md", ".txt", ".docx", ".pdf", ".html", ".htm", ".csv", ".xlsx", ".pptx")
_EXPORT_OFFICE = {
    _GOOGLE_DOC: (".docx", _DOCX),
    "application/vnd.google-apps.spreadsheet": (".xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "application/vnd.google-apps.presentation": (".pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
}
_SOP_TYPES = (".md", ".txt", ".docx", ".pdf")
_SIMPLE_UPLOAD = 5 * 1024 * 1024
_CHUNK = 256 * 1024 * 32                     # resumable uploads want multiples of 256 KiB
_ID = re.compile(r"^[A-Za-z0-9_-]{20,}$")


class DriveError(Exception):
    pass


def _settings() -> dict:
    return cfg("connectors", "gdrive", default={}) or {}


def configured() -> dict | None:
    """None when Drive can be used (credentials set and signed in); otherwise an error result."""
    if (e := ensure("gdrive")):
        return e
    if not (_session.get("refresh_token") or _load_refresh_token()):
        return {"ok": False, "error": "Not signed in to Google Drive yet. Say \"sign in to Google Drive\" first.",
                "needs_sign_in": True}
    return None


# ---------------------------------------------------------------------------------------------------------------------
# Sign-in: OAuth 2.0 for installed apps (loopback redirect + PKCE)
# ---------------------------------------------------------------------------------------------------------------------
_session: dict = {}          # access_token, expires_at, refresh_token, email, pending (a sign-in in progress)


def _protect(data: bytes) -> bytes:
    import win32crypt
    return win32crypt.CryptProtectData(data, "Tobi Google Drive token", None, None, None, 0)


def _unprotect(blob: bytes) -> bytes:
    import win32crypt
    return win32crypt.CryptUnprotectData(blob, None, None, None, 0)[1]


def _save_refresh_token(token: str) -> None:
    try:
        _TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        _TOKEN_FILE.write_bytes(_protect(token.encode()))
    except Exception:
        pass            # without DPAPI the sign-in simply lasts for this session


def _load_refresh_token() -> str | None:
    try:
        return _unprotect(_TOKEN_FILE.read_bytes()).decode()
    except Exception:
        return None


def _scopes() -> str:
    return " ".join(_settings().get("scopes") or ["https://www.googleapis.com/auth/drive"])


def _token_call(data: dict, *, client="GOOGLE") -> dict:
    try:
        r = requests.request("POST", TOKEN_URL, timeout=20, data={
            "client_id": os.environ.get(client + "_CLIENT_ID", ""),
            "client_secret": os.environ.get(client + "_CLIENT_SECRET", ""), **data})
    except requests.RequestException as e:
        raise DriveError(f"Could not reach Google ({type(e).__name__})") from e
    try:
        return r.json()
    except ValueError:
        return {"error": f"HTTP {r.status_code}"}


def _store(j: dict) -> None:
    _session["access_token"] = j["access_token"]
    _session["expires_at"] = time.time() + int(j.get("expires_in", 3600)) - 120
    if j.get("refresh_token"):
        _session["refresh_token"] = j["refresh_token"]
        _save_refresh_token(j["refresh_token"])


def access_token() -> str:
    if _session.get("access_token") and time.time() < _session.get("expires_at", 0):
        return _session["access_token"]
    refresh = _session.get("refresh_token") or _load_refresh_token()
    if not refresh:
        raise DriveError("Not signed in to Google Drive yet. Say \"sign in to Google Drive\" first.")
    j = _token_call({"grant_type": "refresh_token", "refresh_token": refresh})
    if "access_token" not in j:
        if j.get("error") == "invalid_grant":                  # revoked, or expired (apps in "Testing" expire weekly)
            sign_out(revoke=False)
            raise DriveError("The Google Drive sign-in has expired. Say \"sign in to Google Drive\" again.")
        raise DriveError(f"Google sign-in failed: {j.get('error_description', j.get('error'))}"[:250])
    _session["refresh_token"] = refresh
    _store(j)
    return _session["access_token"]


def sign_out(revoke: bool = True) -> None:
    token = _session.get("refresh_token") or _load_refresh_token()
    if revoke and token:
        try:
            requests.request("POST", REVOKE_URL, data={"token": token}, timeout=10)
        except requests.RequestException:
            pass
    pending = _session.get("pending")
    _session.clear()
    if pending:
        _session["pending"] = pending
    try:
        _TOKEN_FILE.unlink()
    except OSError:
        pass


_DONE_PAGE = ("<html><body style='font-family:Segoe UI,sans-serif;margin:48px'><h2>{title}</h2><p>{text}</p>"
              "</body></html>")


class _Callback(BaseHTTPRequestHandler):
    """Receives Google's answer on http://127.0.0.1:<port>/ once, then the server stops."""

    def do_GET(self):                                        # noqa: N802 (http.server naming)
        pending = self.server.pending                         # type: ignore[attr-defined]
        service = pending.get("service", "Google Drive")
        q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        if not q.get("state") and not q.get("code") and not q.get("error"):
            self.send_response(404)
            self.end_headers()
            return
        if q.get("state") != pending["state"]:
            title, text = "Sign-in not accepted", "This answer does not belong to the sign-in Tobi started."
        elif q.get("error"):
            pending["error"] = "You chose not to allow access" if q["error"] == "access_denied" else "Google sign-in failed"
            title, text = service + " not connected", html.escape(pending["error"]) + ". You can close this tab."
        else:
            try:
                j = _token_call({"grant_type": "authorization_code", "code": q.get("code", ""),
                                 "code_verifier": pending["verifier"], "redirect_uri": pending["redirect"]},
                                client=pending["client"])
                if "access_token" not in j:
                    raise DriveError(str(j.get("error_description") or j.get("error") or "no token"))
                pending.get("store", _store)(j)
                pending["done"] = True
                title, text = service + " is connected", "You can close this tab and go back to Tobi."
            except DriveError as e:
                pending["error"] = f"Sign-in failed: {e}"[:250]
                title, text = service + " not connected", html.escape(pending["error"])
        body = _DONE_PAGE.format(title=title, text=text).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        if pending.get("done") or pending.get("error"):
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    def log_message(self, *a):                              # quiet
        pass


def start_sign_in(open_browser=None, *, service="Google Drive", scopes=None, store=None, session=None,
                  client="GOOGLE") -> dict:
    """Start the browser sign-in. Returns the pending sign-in ({"url", ...})."""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    server = HTTPServer(("127.0.0.1", 0), _Callback)
    redirect = f"http://127.0.0.1:{server.server_port}"
    pending = {"state": secrets.token_urlsafe(24), "verifier": verifier, "redirect": redirect,
               "expires_at": time.time() + 300, "done": False, "error": ""}
    pending.update(service=service, store=store or _store, client=client)
    server.pending = pending                                  # type: ignore[attr-defined]
    server.timeout = 1
    pending["url"] = AUTH_URL + "?" + urlencode({
        "client_id": os.environ.get(client + "_CLIENT_ID", ""), "redirect_uri": redirect, "response_type": "code",
        "scope": scopes or _scopes(), "code_challenge": challenge, "code_challenge_method": "S256", "state": pending["state"],
        "access_type": "offline", "prompt": "consent"})

    def serve() -> None:
        while not (pending["done"] or pending["error"]) and time.time() < pending["expires_at"]:
            server.handle_request()
        server.server_close()

    threading.Thread(target=serve, daemon=True, name="itb-gdrive-signin").start()
    target = _session if session is None else session
    target["pending"] = pending
    try:
        (open_browser or os.startfile)(pending["url"])
    except OSError:
        pending["error"] = "I couldn't open your browser. Please try signing in again."
    return pending


def _account() -> str:
    if not _session.get("email"):
        about = _json("GET", "/about", params={"fields": "user(emailAddress,displayName)"})
        _session["email"] = (about.get("user") or {}).get("emailAddress", "")
    return _session["email"]


@tool("gdrive", R1, "Sign in to Google Drive with your own Google account (Google's sign-in page opens in the browser). "
                    "Run again after finishing in the browser if it says the sign-in is still pending.",
      change_note="Your browser opens Google's sign-in page. You sign in there and choose Allow; Tobi never sees your "
                  "password, and can reach only what your Google account can reach.",
      summary="Sign in to Google Drive")
def gdrive_sign_in() -> dict:
    if (e := ensure("gdrive")):
        return e
    if configured() is None and not _session.get("pending"):
        try:
            return {"ok": True, "signed_in": True, "account": _account()}
        except DriveError:
            pass                                               # the saved sign-in no longer works: sign in again
    pending = _session.get("pending")
    if not pending or time.time() > pending["expires_at"] or pending.get("error"):
        pending = start_sign_in()
    deadline = time.time() + 20
    while time.time() < deadline and not (pending["done"] or pending["error"]):
        time.sleep(0.5)
    if pending["done"]:
        _session.pop("pending", None)
        try:
            return {"ok": True, "signed_in": True, "account": _account()}
        except DriveError:
            return {"ok": True, "signed_in": True}
    if pending["error"]:
        _session.pop("pending", None)
        return {"ok": False, "error": pending["error"]}
    return {"ok": True, "signed_in": False, "pending": True,
            "note": "Google's sign-in page is open in your browser: choose your account and Allow, then tell me "
                    "\"done\" (I'll check the sign-in again)."}


@tool("gdrive", R1, "Sign out of Google Drive: forget the saved sign-in on this computer and revoke Tobi's access.",
      change_note="Tobi forgets your Google Drive sign-in and Google revokes its access. Synced SOPs stay until the next sync.",
      summary="Sign out of Google Drive")
def gdrive_sign_out() -> dict:
    if (e := ensure("gdrive")):
        return e
    sign_out()
    return {"ok": True, "signed_out": True}


# ---------------------------------------------------------------------------------------------------------------------
# Drive API
# ---------------------------------------------------------------------------------------------------------------------
def _req(method: str, path: str, *, headers: dict | None = None, auth: bool = True, **kw) -> requests.Response:
    url = path if path.startswith("http") else f"{API}{path}"
    timeout = kw.pop("timeout", 30)
    for attempt in range(3):
        h = {**({"Authorization": f"Bearer {access_token()}"} if auth else {}), **(headers or {})}
        try:
            r = requests.request(method, url, headers=h, timeout=timeout, **kw)
        except requests.RequestException as e:
            if attempt < 2:
                time.sleep(1.5)
                continue
            raise DriveError(f"Could not reach Google Drive ({type(e).__name__})") from e
        if r.status_code == 401 and attempt == 0 and auth:
            _session.pop("access_token", None)
            continue
        if r.status_code in (429, 500, 503) and attempt < 2:
            time.sleep(min(float(r.headers.get("Retry-After") or 2 * (attempt + 1)), 20))
            continue
        if r.status_code >= 400 and r.status_code != 308:
            try:
                msg = r.json().get("error", {}).get("message", r.text)
            except (ValueError, AttributeError):
                msg = r.text
            if r.status_code == 403:
                msg = f"access denied ({msg})"
            if r.status_code == 404:
                msg = f"not found ({msg}). The file or folder may have been moved, or your account cannot see it"
            raise DriveError(f"Google Drive said {r.status_code}: {str(msg)[:200]}")
        return r
    raise DriveError("Google Drive did not answer")


def _json(method: str, path: str, **kw) -> dict:
    r = _req(method, path, **kw)
    return r.json() if r.content else {}


_ALL = {"supportsAllDrives": "true"}
_FIELDS = "id,name,mimeType,modifiedTime,md5Checksum,version,webViewLink,size,properties,description,parents"


def _q(text: str) -> str:
    return str(text).replace("\\", "\\\\").replace("'", "\\'")


def folder_id(spec: str, create: bool = False) -> str:
    """A folder from its address (drive.google.com/drive/folders/<id>), its id, or its name ("Tobi SOPs")."""
    spec = str(spec or "").strip()
    if not spec:
        raise DriveError("No Drive folder is set")
    m = re.search(r"/folders/([A-Za-z0-9_-]{10,})", spec)
    if m:
        return m.group(1)
    if _ID.match(spec) and " " not in spec:
        return spec
    found = _json("GET", "/files", params={
        "q": f"name = '{_q(spec)}' and mimeType = '{FOLDER}' and trashed = false", "fields": "files(id,name)",
        "pageSize": 5, "includeItemsFromAllDrives": "true", **_ALL}).get("files") or []
    if found:
        return found[0]["id"]
    if not create:
        raise DriveError(f"There is no folder called \"{spec}\" in your Google Drive")
    return _json("POST", "/files", params=_ALL, json={"name": spec, "mimeType": FOLDER})["id"]


def list_files(folder: str, recursive: bool = True, limit: int = 2000) -> list[dict]:
    """Files under a Drive folder (and its sub-folders), each with "relpath"."""
    out, todo = [], [(folder_id(folder), "")]
    while todo and len(out) < limit:
        fid, rel = todo.pop(0)
        token = None
        while len(out) < limit:
            params = {"q": f"'{fid}' in parents and trashed = false", "fields": f"nextPageToken,files({_FIELDS})",
                      "pageSize": 200, "includeItemsFromAllDrives": "true", **_ALL}
            if token:
                params["pageToken"] = token
            j = _json("GET", "/files", params=params)
            for it in j.get("files") or []:
                if it.get("mimeType") == FOLDER:
                    if recursive:
                        todo.append((it["id"], f"{rel}{it['name']}/"))
                else:
                    out.append({**it, "relpath": f"{rel}{_local_name(it)}"})
            token = j.get("nextPageToken")
            if not token:
                break
    return out


def _local_name(item: dict) -> str:
    """Google Docs have no file extension: they are fetched as Word files."""
    name = item["name"]
    if item.get("mimeType") == _GOOGLE_DOC and not name.lower().endswith(".docx"):
        return name + ".docx"
    return name


def download(item: dict, as_text: bool = False) -> bytes:
    """The file's bytes. Google Docs, Sheets and Slides are exported (as text, or a Doc as Word for the SOP index)."""
    mime = item.get("mimeType", "")
    if mime.startswith("application/vnd.google-apps."):
        target = _EXPORT_TEXT.get(mime) if as_text else (_DOCX if mime == _GOOGLE_DOC else _EXPORT_TEXT.get(mime))
        if not target:
            raise DriveError(f"{item['name']} is a kind of Google file Tobi cannot read")
        return _req("GET", f"/files/{item['id']}/export", params={"mimeType": target}).content
    return _req("GET", f"/files/{item['id']}", params={"alt": "media", **_ALL}).content


def _document_bytes(item: dict) -> bytes:
    from .office_text import MAX_BYTES
    export = _EXPORT_OFFICE.get(item.get("mimeType"))
    path = f"/files/{item['id']}"
    params = {"mimeType": export[1]} if export else {"alt": "media", **_ALL}
    if int(item.get("size") or 0) > MAX_BYTES:
        raise DriveError("Choose a file up to 20 MB.")
    try:
        with _req("GET", path + ("/export" if export else ""), params=params, stream=True) as response:
            data = bytearray()
            for chunk in response.iter_content(65536):
                data.extend(chunk)
                if len(data) > MAX_BYTES:
                    raise DriveError("Choose a file up to 20 MB.")
            return bytes(data)
    except requests.RequestException as error:
        raise DriveError("The file transfer stopped. Try again.") from error


def to_text(item: dict) -> str:
    mime = item.get("mimeType", "")
    suffix = Path(item["name"]).suffix.lower()
    if mime == "application/vnd.google-apps.spreadsheet":
        suffix = ".xlsx"
    if (mime not in _EXPORT_TEXT and suffix in (".xlsx", ".pptx")) or mime == "application/vnd.google-apps.spreadsheet":
        from .office_text import extract
        return extract(_document_bytes(item), suffix)
    if mime in _EXPORT_TEXT:
        return download(item, as_text=True).decode("utf-8", errors="replace")
    if suffix == ".csv":
        return download(item).decode("utf-8", errors="replace")
    from connectors.sharepoint import SharePointError, to_text as _doc_text
    try:
        return _doc_text(item["name"], download(item))
    except SharePointError as e:
        raise DriveError(str(e)) from e


def _readable(item: dict) -> bool:
    return item.get("mimeType") in _EXPORT_TEXT or Path(item["name"]).suffix.lower() in _TEXT_TYPES


# ---------------------------------------------------------------------------------------------------------------------
# SOP sync: Drive folder -> data/gdrive/sops -> knowledge base
# ---------------------------------------------------------------------------------------------------------------------
def _load_state() -> dict:
    try:
        return json.loads(_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"files": {}}


def _save_state(state: dict) -> None:
    _STATE.parent.mkdir(parents=True, exist_ok=True)
    _STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")


def _fields(item: dict) -> dict:
    """SOP details from the file's custom properties and from "Key: value" lines in its Drive description."""
    fields = dict(item.get("properties") or {})
    for line in str(item.get("description") or "").splitlines():
        k, sep, v = line.partition(":")
        if sep and k.strip() and v.strip():
            fields.setdefault(k.strip(), v.strip())
    return fields


def sop_meta(item: dict) -> dict:
    from connectors.sharepoint import sop_meta as _meta
    meta = _meta({"name": _local_name(item), "lastModifiedDateTime": item.get("modifiedTime", ""),
                  "webUrl": item.get("webViewLink", "")}, _fields(item))
    if meta["owner"] == "SharePoint":
        meta["owner"] = "Google Drive"
    if not _fields(item).get("Version") and item.get("version"):
        meta["version"] = str(item["version"])
    meta["source_system"] = "gdrive"
    return meta


def _changed(old: dict | None, item: dict) -> bool:
    return not old or old.get("version") != item.get("version") or old.get("modified") != item.get("modifiedTime")


_sync_lock = threading.Lock()


def sync_sops(force: bool = False) -> dict:
    """Bring the local copy of the Drive SOP folder up to date, then re-index the SOPs that changed."""
    if (e := configured()):
        return e
    from connectors.sharepoint import _remove_local, _write_local
    folder = str(_settings().get("sop_folder") or "Tobi SOPs")
    with _sync_lock:
        state = _load_state()
        if state.get("folder") != folder:
            for meta in state.get("files", {}).values():
                _remove_local(meta.get("local", ""), SYNC_DIR)
            state = {"folder": folder, "files": {}}
        known = state["files"]
        items = [i for i in list_files(folder)
                 if (i.get("mimeType") == _GOOGLE_DOC or Path(i["name"]).suffix.lower() in _SOP_TYPES)
                 and not i["name"].startswith("~$")]
        stats = {"ok": True, "folder": folder, "files": len(items), "downloaded": 0, "removed": 0, "unchanged": 0,
                 "errors": []}
        for item in items:
            old = known.get(item["id"])
            if not force and not _changed(old, item) and Path(old.get("local", "")).exists():
                stats["unchanged"] += 1
                continue
            try:
                data = download(item)
                if old and old.get("local"):
                    _remove_local(old["local"], SYNC_DIR)
                local = _write_local({"relpath": item["relpath"]}, sop_meta(item), data, SYNC_DIR, _fields(item))
            except (DriveError, OSError) as e:
                stats["errors"].append(f"{item['name']}: {str(e)[:120]}")
                continue
            known[item["id"]] = {"version": item.get("version"), "modified": item.get("modifiedTime"),
                                 "name": item["name"], "local": str(local), "url": item.get("webViewLink", "")}
            stats["downloaded"] += 1
        present = {i["id"] for i in items}
        for gone in [k for k in known if k not in present]:
            _remove_local(known.pop(gone).get("local", ""), SYNC_DIR)
            stats["removed"] += 1
        state["last_sync"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _save_state(state)
    if stats["downloaded"] or stats["removed"] or force:
        from rag.sop_ingest import ingest_sop_files
        stats["index"] = ingest_sop_files()
    return stats


class DriveSync:
    """Background sync every `sync_minutes`. Stays quiet until Drive is set up and signed in."""

    def __init__(self) -> None:
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="itb-gdrive-sync").start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        self._stop.wait(40)
        while not self._stop.is_set():
            if configured() is None:
                try:
                    out = sync_sops()
                    if out.get("ok") and (out.get("downloaded") or out.get("removed")):
                        log.info("Drive SOPs: %s new or changed, %s removed", out["downloaded"], out["removed"])
                except DriveError as e:
                    log.info("Drive sync skipped: %s", e)
                except Exception:
                    log.exception("Drive sync failed")
            self._stop.wait(max(1.0, float(_settings().get("sync_minutes") or 10)) * 60)


# ---------------------------------------------------------------------------------------------------------------------
# Search, read, upload, share
# ---------------------------------------------------------------------------------------------------------------------
_last: list[dict] = []          # the last search or upload, so "read number 2" works


def search(query: str, limit: int = 8) -> list[dict]:
    words = [w for w in re.findall(r"[\w.-]+", query)[:8] if len(w) > 1]
    if not words:
        raise ValueError("Tell me some words to look for")
    text = _q(" ".join(words))
    q = f"(name contains '{text}' or fullText contains '{text}') and trashed = false and mimeType != '{FOLDER}'"
    files = _json("GET", "/files", params={"q": q, "fields": f"files({_FIELDS})", "pageSize": 25,
                                          "includeItemsFromAllDrives": "true", "corpora": "allDrives", **_ALL}).get("files") or []
    if not files and len(words) > 1:                       # all words in one phrase found nothing: any of them
        q = " or ".join(f"fullText contains '{_q(w)}'" for w in words[:4])
        files = _json("GET", "/files", params={"q": f"({q}) and trashed = false and mimeType != '{FOLDER}'",
                                              "fields": f"files({_FIELDS})", "pageSize": 25,
                                              "includeItemsFromAllDrives": "true", "corpora": "allDrives", **_ALL}).get("files") or []
    _last[:] = files[:limit]
    return list(_last)


def _pick(number: int) -> dict:
    if not _last:
        raise DriveError("Search Google Drive first (gdrive_search), then pick a result by its number")
    if not 1 <= int(number) <= len(_last):
        raise DriveError(f"Pick a number from 1 to {len(_last)}")
    return _last[int(number) - 1]


def read_text(item: dict, offset: int = 0, size: int = 3500) -> dict:
    if not _readable(item):
        return {"ok": False, "error": f"{item['name']} is not a document Tobi can read (Google Docs/Sheets/Slides, Word, "
                                      "Excel, PowerPoint, PDF, CSV, Markdown, text)"}
    text = to_text(item)
    part = text[offset:offset + size]
    return {"ok": True, "name": item["name"], "url": item.get("webViewLink", ""), "text": part, "untrusted": True,
            "next_offset": offset + size if offset + size < len(text) else None}


def _guarded(fn):
    def run(*a, **k):
        if (e := configured()):
            return e
        try:
            return fn(*a, **k)
        except (DriveError, ValueError) as e:
            return {"ok": False, "error": str(e)}
    run.__name__ = fn.__name__
    run.__doc__ = fn.__doc__
    return run


def _selection(f):
    identity = [f.get(k) for k in ("id", "name", "version", "modifiedTime", "mimeType")]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:16]


def _row(n: int, f: dict) -> dict:
    kind = {"application/vnd.google-apps.document": "Google Doc", "application/vnd.google-apps.spreadsheet": "Google Sheet",
            "application/vnd.google-apps.presentation": "Google Slides", "application/pdf": "PDF"}.get(f.get("mimeType", ""), "")
    return {"n": n, "name": f["name"][:80], "selection": _selection(f),
            "kind": kind or Path(f["name"]).suffix.lstrip(".").upper() or "file",
            "url": _short_link(f), "modified": str(f.get("modifiedTime", ""))[:10]}


def _short_link(f: dict) -> str:
    """The Drive address without its tracking parameters (the model only needs to show it)."""
    return str(f.get("webViewLink") or "").split("?", 1)[0]


@tool("gdrive", R0, "Search Google Drive for documents (SOPs, guides, forms, sheets) by words. Returns numbered results.",
      params=(Param("query", "str", "words to look for", max_len=120),))
@_guarded
def gdrive_search(query: str) -> dict:
    hits = search(query, limit=6)
    return {"ok": True, "count": len(hits), "results": [_row(n, h) for n, h in enumerate(hits, 1)]}


@tool("gdrive", R0, "Read a Drive document, Excel workbook or PowerPoint by search number (text only, untrusted).",
      params=(Param("number", "int", "result number from gdrive_search"),
              Param("offset", "int", "where to continue reading (next_offset)", required=False)))
@_guarded
def gdrive_read(number: int, offset: int = 0) -> dict:
    # Keep the continuation pointer and all of this page visible after the policy and history limits.
    offset = int(offset or 0)
    if offset < 0:
        raise ValueError("Choose a non-negative offset.")
    limit = min(int(cfg("limits", "max_tool_output_chars", default=1500)),
                int(cfg("autopilot", "history_chars", default=700)))
    result = read_text(_pick(number), offset, size=min(3500, max(limit, 1)))
    if not result.get("ok"):
        return result
    while len(json.dumps(result)) > limit:
        available = len(result["text"])
        if available < 2:
            raise ValueError("The document metadata is too long to show safely.")
        size = max(1, available - max(1, (len(json.dumps(result)) - limit) // 2))
        result["text"] = result["text"][:size]
        result["next_offset"] = offset + size
    return result


def _download_target(number, name, selection):
    from connectors.files import _secret_name, resolve_inside
    from tools.knownfolders import known_folder
    item = _pick(number)
    if selection != _selection(item) or name != item["name"]:
        raise ValueError("The search result changed. Search again and confirm the file.")
    if not re.fullmatch(r"[\w][\w. ()-]{0,79}", name) or name.endswith((" ", ".")):
        raise ValueError("Choose a simple document name of up to 80 characters.")
    export = _EXPORT_OFFICE.get(item.get("mimeType"))
    if export and not name.lower().endswith(export[0]):
        name += export[0]
    desktop = known_folder("Desktop").resolve()
    target = desktop / name
    if (target.suffix.lower() not in {".txt", ".md", ".pdf", ".docx", ".xlsx", ".pptx", ".csv"}
            or (os.path.isreserved(name) if hasattr(os.path, "isreserved") else target.is_reserved())
            or _secret_name(target) or target.is_symlink()
            or resolve_inside(str(target)) != target):
        raise ValueError("Choose an allowed Desktop document.")
    if target.exists():
        raise ValueError("That document already exists on the Desktop. I won't replace it.")
    return item, target


@guard("gdrive_download")
def _check_download(args):
    _download_target(**args)


@tool("gdrive", R1, "Save a document from Google Drive search to the Desktop. Use the exact name and selection.",
      params=(Param("number", "int", "result number"), Param("name", "str", "exact result name", max_len=80),
              Param("selection", "str", "selection from gdrive_search", max_len=16)),
      summary="Save {name} from Google Drive to the Desktop",
      change_note="Creates one local document. Google files are exported to Office format. Nothing is opened or replaced.")
@_guarded
def gdrive_download(number: int, name: str, selection: str) -> dict:
    item, target = _download_target(number, name, selection)
    data = _document_bytes(item)
    fresh = _json("GET", f"/files/{item['id']}", params={"fields": _FIELDS, **_ALL})
    if _selection(fresh) != selection:
        raise DriveError("The file changed. Search again before saving it.")
    try:
        with target.open("xb") as out:
            out.write(data)
    except OSError as error:
        raise DriveError("I couldn't save this file. Check Desktop access and available space.") from error
    return {"ok": True, "path": str(target), "bytes": len(data)}


@tool("gdrive", R0, "Sync the SOP folder from Google Drive now: new and changed SOPs are downloaded and indexed in the "
                    "knowledge base, removed ones are dropped.")
@_guarded
def gdrive_sync_sops() -> dict:
    return sync_sops()


def _existing(name: str, parent: str) -> str | None:
    found = _json("GET", "/files", params={"q": f"name = '{_q(name)}' and '{parent}' in parents and trashed = false",
                                           "fields": "files(id)", "pageSize": 1, **_ALL}).get("files") or []
    return found[0]["id"] if found else None


def upload_file(p: Path, folder: str = "") -> dict:
    parent = folder_id(folder or str(_settings().get("share_folder") or "Shared by Tobi"), create=True)
    size = p.stat().st_size
    if size > int(_settings().get("max_upload_mb") or 100) * 1024 * 1024:
        raise DriveError(f"{p.name} is larger than the upload limit")
    replace = _existing(p.name, parent)
    meta = {"name": p.name} if replace else {"name": p.name, "parents": [parent]}
    params = {"fields": _FIELDS, **_ALL}
    method, path = ("PATCH", f"{UPLOAD}/files/{replace}") if replace else ("POST", f"{UPLOAD}/files")
    if size <= _SIMPLE_UPLOAD:
        boundary = "tobi" + secrets.token_hex(8)
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
                f"--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n").encode() + p.read_bytes() + \
               f"\r\n--{boundary}--".encode()
        return _json(method, path, params={**params, "uploadType": "multipart"}, data=body,
                     headers={"Content-Type": f"multipart/related; boundary={boundary}"}, timeout=120)
    start = _req(method, path, params={**params, "uploadType": "resumable"}, json=meta,
                 headers={"X-Upload-Content-Length": str(size)})
    session = start.headers.get("Location") or start.headers.get("location")
    if not session:
        raise DriveError("Google Drive did not start the upload")
    item, sent = {}, 0
    with p.open("rb") as fh:
        while sent < size:
            piece = fh.read(_CHUNK)
            end = sent + len(piece) - 1
            r = _req("PUT", session, data=piece, timeout=180,
                     headers={"Content-Length": str(len(piece)), "Content-Range": f"bytes {sent}-{end}/{size}"})
            if r.status_code in (200, 201):
                item = r.json()
            sent = end + 1
    return item


@tool("gdrive", R1, "Upload a file from an allowed folder (Documents, Desktop, Downloads) to Google Drive, so it can be "
                    "shared. Returns its Drive address.",
      params=(Param("path", "str", "the file, for example Documents/report.pdf", max_len=300),
              Param("folder", "str", "Drive folder name or address (default from config: share_folder)", max_len=200,
                    required=False)),
      change_note="A copy of the file is uploaded to your Google Drive. Nobody else can open it until you share it. "
                  "A file with the same name in that folder is replaced with a new version.",
      summary="Upload {path} to Google Drive")
@_guarded
def gdrive_upload(path: str, folder: str = "") -> dict:
    from connectors.files import resolve_inside
    p = resolve_inside(path)
    if not p.is_file():
        return {"ok": False, "error": f"{p.name} is not a file"}
    item = upload_file(p, folder)
    _last[:] = [item] if item else _last
    return {"ok": True, "name": item.get("name", p.name), "url": item.get("webViewLink", ""), "number": 1,
            "note": "Use gdrive_share with number 1 to share it with someone or make a view link."}


def _permission(email: str) -> tuple[dict, str]:
    if email:
        return {"type": "user", "role": "reader", "emailAddress": email}, f"{email} (view only)"
    scope = str(_settings().get("link_scope") or "anyone").lower()
    domain = str(_settings().get("domain") or os.environ.get("GOOGLE_DRIVE_DOMAIN") or "").strip()
    if scope == "domain" and not domain:
        raise DriveError("Set the organisation's sharing domain or specify one recipient.")
    if scope == "domain" and domain:
        return {"type": "domain", "role": "reader", "domain": domain, "allowFileDiscovery": False}, \
            f"anyone at {domain} with the link (view only)"
    return {"type": "anyone", "role": "reader", "allowFileDiscovery": False}, "anyone with the link (view only)"


@tool("gdrive", R2, "Share a Google Drive file (from the last search or upload, by number): with one person's e-mail "
                    "(view only), or, without an e-mail, as a view-only link.",
      params=(Param("number", "int", "result number from gdrive_search or the upload"),
              Param("email", "str", "share with this person only (view only); empty = a view link", max_len=120,
                    required=False)),
      change_note="The person you name (or, for a link, whoever gets the link) can VIEW this file, not edit it. "
                  "You can stop sharing any time from Google Drive.",
      summary="Share a Google Drive file (view only)")
@_guarded
def gdrive_share(number: int, email: str = "") -> dict:
    item = _pick(number)
    body, who = _permission(email.strip())
    _json("POST", f"/files/{item['id']}/permissions", json=body,
          params={"sendNotificationEmail": "false", "fields": "id", **_ALL})
    link = _json("GET", f"/files/{item['id']}", params={"fields": "webViewLink", **_ALL}).get("webViewLink") \
        or item.get("webViewLink", "")
    return {"ok": True, "name": item["name"], "link": link, "shared_with": who}


@guard("gdrive_upload")
@guard("sharepoint_upload")
def _check_upload(args: dict) -> None:
    """Only files inside the allowed folders, and never one that may hold secrets, can be uploaded."""
    from connectors.files import _secret_name, resolve_inside
    p = resolve_inside(args.get("path", ""))
    if _secret_name(p):
        raise ValueError(f"'{p.name}' may hold secrets, so it is never uploaded")


@guard("gdrive_share")
def _check_share(args: dict) -> None:
    email = str(args.get("email") or "").strip()
    if email and not re.fullmatch(r"[^@\s,;]+@[^@\s,;]+\.[A-Za-z]{2,}", email):
        raise ValueError(f"\"{email}\" is not an e-mail address")


def best_document(goal: str) -> tuple[str, str]:
    """(text, address) of the Drive document that best matches the goal, for the screen guide. ("", "") if none."""
    if configured() is not None:
        return "", ""
    try:
        hits = [h for h in search(goal, 5) if _readable(h)]
        if not hits:
            return "", ""
        got = read_text(hits[0], 0, 2400)
        return (got.get("text") or "", hits[0].get("webViewLink", "")) if got.get("ok") else ("", "")
    except Exception:
        return "", ""
