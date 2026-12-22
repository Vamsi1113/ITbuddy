"""Google Drive connector against a small fake Drive (no network): sign-in, SOP sync, search, read, upload, share."""
import json
import threading
import urllib.request
from urllib.parse import parse_qs, urlparse

import pytest

from connectors import gdrive


class Resp:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, size):
        yield self.content

    def __init__(self, status=200, body=None, raw: bytes | None = None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.content = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
        self.text = self.content.decode("utf-8", "replace")

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


DOC = "application/vnd.google-apps.document"


def _as_docx(markdown: str) -> bytes:
    import io

    import docx
    d = docx.Document()
    for line in markdown.splitlines():
        if line.startswith("## "):
            d.add_heading(line[3:], level=2)
        elif line.startswith("# "):
            d.add_heading(line[2:], level=1)
        elif line.strip():
            d.add_paragraph(line)
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


class FakeDrive:
    def __init__(self):
        self.files = {
            "sopfolder0000000000001": {"name": "Tobi SOPs", "mimeType": gdrive.FOLDER, "parents": ["root"]},
            "vpn000000000000000000001": {"name": "SOP-IT-VPN-001 VPN for remote staff", "mimeType": DOC, "version": "5",
                                         "parents": ["sopfolder0000000000001"],
                                         "text": "# VPN for remote staff\n\n## Connect\n\nOpen GlobalProtect and pick the "
                                                 "Hyderabad gateway, then sign in with your company account.\n",
                                         "description": "ODC: HYD-ODC-2\nVersion: 3.1"},
            "prn000000000000000000001": {"name": "Printer escalation.txt", "mimeType": "text/plain", "version": "2",
                                         "parents": ["sopfolder0000000000001"],
                                         "data": b"Call the print desk on extension 4455 when a printer is broken.\n"},
        }
        self.tokens, self.uploads, self.permissions, self.created = [], [], [], []

    def meta(self, fid):
        f = self.files[fid]
        return {"id": fid, "name": f["name"], "mimeType": f["mimeType"], "version": f.get("version", "1"),
                "modifiedTime": f"2026-12-0{f.get('version', '1')[-1]}T10:00:00Z", "parents": f["parents"],
                "webViewLink": f"https://drive.google.com/file/d/{fid}/view", "description": f.get("description", "")}

    def __call__(self, method, url, **kw):
        u = urlparse(url)
        params = {**{k: v[0] for k, v in parse_qs(u.query).items()}, **{k: str(v) for k, v in (kw.get("params") or {}).items()}}
        path = u.path
        if url == gdrive.TOKEN_URL:
            self.tokens.append(kw["data"])
            return Resp(body={"access_token": "at-1", "expires_in": 3600, "refresh_token": "rt-1"})
        if url == gdrive.REVOKE_URL:
            return Resp(body={})
        if path == "/drive/v3/about":
            return Resp(body={"user": {"emailAddress": "me@example.com"}})
        if path == "/drive/v3/files" and method == "GET":
            q = params["q"]
            if q.startswith("name = 'Tobi SOPs'") or q.startswith("name = 'Shared by Tobi'"):
                name = q.split("'")[1]
                return Resp(body={"files": [{"id": k} for k, f in self.files.items() if f["name"] == name]})
            if " in parents" in q and q.startswith("name = "):
                return Resp(body={"files": []})
            if " in parents" in q:
                parent = q.split("'")[1]
                return Resp(body={"files": [self.meta(k) for k, f in self.files.items() if parent in f["parents"]]})
            if "contains" in q:
                return Resp(body={"files": [self.meta("vpn000000000000000000001")]})
        if path == "/drive/v3/files" and method == "POST":
            fid = f"folder{len(self.created):018d}"
            self.created.append(kw["json"])
            self.files[fid] = {"name": kw["json"]["name"], "mimeType": gdrive.FOLDER, "parents": ["root"]}
            return Resp(body={"id": fid})
        parts = path.split("/")
        if path.startswith("/drive/v3/files/") and path.endswith("/export"):
            text = self.files[parts[4]]["text"]
            if params["mimeType"] == gdrive._DOCX:              # a Google Doc as Word: headings stay headings
                return Resp(raw=_as_docx(text))
            return Resp(raw=text.encode())
        if path.startswith("/drive/v3/files/") and path.endswith("/permissions"):
            self.permissions.append((parts[4], kw["json"]))
            return Resp(body={"id": "perm-1"})
        if path.startswith("/drive/v3/files/") and params.get("alt") == "media":
            return Resp(raw=self.files[parts[4]]["data"])
        if path.startswith("/drive/v3/files/") and params.get("fields") == "webViewLink":
            return Resp(body={"webViewLink": f"https://drive.google.com/file/d/{parts[4]}/view"})
        if path.startswith("/drive/v3/files/") and params.get("fields") == gdrive._FIELDS:
            return Resp(body=self.meta(parts[4]))
        if path == "/upload/drive/v3/files" and method == "POST":
            self.uploads.append((params["uploadType"], kw["headers"]["Content-Type"], kw["data"]))
            return Resp(body={"id": "up00000000000000000001", "name": "report.pdf",
                              "webViewLink": "https://drive.google.com/file/d/up00000000000000000001/view"})
        return Resp(404, {"error": {"message": f"no route {method} {path} {params}"}})


@pytest.fixture
def drive(monkeypatch, tmp_path):
    fake = FakeDrive()
    monkeypatch.setattr(gdrive.requests, "request", fake)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "client-secret")
    monkeypatch.setattr(gdrive, "SYNC_DIR", tmp_path / "gd_sops")
    monkeypatch.setattr(gdrive, "_STATE", tmp_path / "gd_state.json")
    monkeypatch.setattr(gdrive, "_TOKEN_FILE", tmp_path / "gd_token.bin")
    import rag.sop_ingest as si
    monkeypatch.setattr(si, "sop_dirs", lambda: [tmp_path / "gd_sops"])
    gdrive._session.clear()
    gdrive._last.clear()
    yield fake
    gdrive._session.clear()


def _signed_in():
    gdrive._session.update(access_token="at-1", expires_at=9e12, refresh_token="rt-1")


def test_without_sign_in_drive_tools_say_how_to_sign_in(drive):
    out = gdrive.gdrive_search("vpn")
    assert out["ok"] is False and "sign in to Google Drive" in out["error"]


def test_without_credentials_the_connector_needs_setup(monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    out = gdrive.gdrive_sign_in()
    assert out["ok"] is False and "GOOGLE_CLIENT_ID" in out["error"]


def test_browser_sign_in_round_trip(drive):
    """Google sends the browser back to 127.0.0.1 with a code; Tobi swaps it (with the PKCE verifier) for tokens."""
    seen = {}

    def browser(url):
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        seen.update(q)
        back = f"{q['redirect_uri']}/?state={q['state']}&code=the-code"
        threading.Thread(target=lambda: seen.update(page=urllib.request.urlopen(back, timeout=5).read().decode()),
                         daemon=True).start()

    pending = gdrive.start_sign_in(open_browser=browser)
    for _ in range(50):
        if pending["done"] or pending["error"]:
            break
        threading.Event().wait(0.1)
    assert pending["done"] and not pending["error"]
    assert seen["code_challenge_method"] == "S256" and seen["access_type"] == "offline"
    assert seen["scope"] == "https://www.googleapis.com/auth/drive"
    swap = drive.tokens[-1]
    assert swap["grant_type"] == "authorization_code" and swap["code"] == "the-code" and swap["code_verifier"]
    assert gdrive._session["refresh_token"] == "rt-1"
    assert gdrive._load_refresh_token() == "rt-1"                  # kept for the next start (encrypted)
    assert gdrive.configured() is None
    assert gdrive.gdrive_sign_in() == {"ok": True, "signed_in": True, "account": "me@example.com"}


def test_a_forged_answer_is_refused(drive):
    pending = gdrive.start_sign_in(open_browser=lambda url: None)
    page = urllib.request.urlopen(f"{pending['redirect']}/?state=wrong&code=evil", timeout=5).read().decode()
    assert "not accepted" in page and not pending["done"] and not drive.tokens


def test_sops_on_drive_are_synced_into_the_knowledge_base(drive):
    _signed_in()
    out = gdrive.sync_sops()
    assert out["ok"] and out["downloaded"] == 2 and out["index"]["files_scanned"] == 2
    from rag.index import get_document_chunks
    chunks = get_document_chunks("sop/SOP-IT-VPN-001")
    assert chunks and chunks[0].version == "3.1" and chunks[0].region == "|HYD-ODC-2|"
    assert chunks[0].url.startswith("https://drive.google.com/") and "GlobalProtect" in " ".join(c.text for c in chunks)
    again = gdrive.sync_sops()
    assert again["downloaded"] == 0 and again["unchanged"] == 2
    drive.files["vpn000000000000000000001"].update(version="6", text=drive.files["vpn000000000000000000001"]["text"]
                                                   + "\n## Fallback\n\nUse the Pune gateway when the Hyderabad one is down.\n")
    del drive.files["prn000000000000000000001"]
    third = gdrive.sync_sops()
    assert third["downloaded"] == 1 and third["removed"] == 1
    assert "Pune gateway" in " ".join(c.text for c in get_document_chunks("sop/SOP-IT-VPN-001"))


def test_a_markdown_sop_keeps_its_own_details_and_the_drive_copy_wins(drive, monkeypatch, tmp_path):
    """Found in the live run: the Drive copy lost its ODC, and the local kb_sop copy hid the Drive link."""
    _signed_in()
    sop = ("---\nsop_id: SOP-IT-PRN-004\ntitle: Printing in Hyderabad ODC 2\nversion: \"3.1\"\nodc: [HYD-ODC-2]\n"
           "owner: IT Service Desk\n---\n# Printing in Hyderabad ODC 2\n\n## Printers\n\nUse the HYD-2F printer on the "
           "second floor near the pantry. Release the job with your badge at the printer; jobs are kept for 4 hours.\n")
    drive.files = {k: v for k, v in drive.files.items() if v["mimeType"] == gdrive.FOLDER}
    drive.files["prn400000000000000000001"] = {"name": "SOP-IT-PRN-004_printing.md", "mimeType": "text/markdown",
                                               "version": "7", "parents": ["sopfolder0000000000001"], "data": sop.encode()}
    local = tmp_path / "kb_sop"
    local.mkdir()
    (local / "SOP-IT-PRN-004_printing.md").write_text(sop, encoding="utf-8")
    import rag.sop_ingest as si
    monkeypatch.setattr(si, "sop_dirs", lambda: [local, tmp_path / "gd_sops"])
    out = gdrive.sync_sops()
    assert out["downloaded"] == 1 and out["index"]["files_scanned"] == 2, out
    from rag.index import get_document_chunks
    chunks = get_document_chunks("sop/SOP-IT-PRN-004")
    assert chunks, out["index"]
    assert {c.version for c in chunks} == {"3.1"} and {c.region for c in chunks} == {"|HYD-ODC-2|"}
    assert all(c.url.startswith("https://drive.google.com/") for c in chunks) and chunks[0].owner == "IT Service Desk"
    drive.files["prn400000000000000000001"]["description"] = "Version: 4.0"         # a Drive field that is filled in wins
    drive.files["prn400000000000000000001"]["version"] = "8"
    gdrive.sync_sops()
    assert {c.version for c in get_document_chunks("sop/SOP-IT-PRN-004")} == {"4.0"}


def test_search_read_upload_and_share(drive, monkeypatch, tmp_path):
    _signed_in()
    found = gdrive.gdrive_search("vpn sop")
    assert found["ok"] and found["results"][0]["kind"] == "Google Doc"
    read = gdrive.gdrive_read(1)
    assert "GlobalProtect" in read["text"] and read["untrusted"]
    report = tmp_path / "report.pdf"
    report.write_bytes(b"%PDF-1.4 tiny")
    monkeypatch.setattr("connectors.files.resolve_inside", lambda p: report)
    up = gdrive.gdrive_upload("Documents/report.pdf")
    assert up["ok"] and up["url"].startswith("https://drive.google.com/")
    assert drive.created == [{"name": "Shared by Tobi", "mimeType": gdrive.FOLDER}]          # the share folder was made
    kind, ctype, body = drive.uploads[0]
    assert kind == "multipart" and ctype.startswith("multipart/related") and b"%PDF-1.4 tiny" in body
    shared = gdrive.gdrive_share(1, "colleague@example.com")
    assert shared["ok"] and drive.permissions[-1][1] == {"type": "user", "role": "reader", "emailAddress": "colleague@example.com"}
    monkeypatch.delenv("GOOGLE_DRIVE_DOMAIN", raising=False)
    assert not gdrive.gdrive_share(1)["ok"]
    monkeypatch.setattr(gdrive, "_settings", lambda: {"link_scope": "anyone"})
    link = gdrive.gdrive_share(1)
    assert drive.permissions[-1][1] == {"type": "anyone", "role": "reader", "allowFileDiscovery": False}
    assert link["shared_with"] == "anyone with the link (view only)"


def test_an_expired_sign_in_asks_to_sign_in_again(drive, monkeypatch):
    gdrive._session.update(refresh_token="old")
    monkeypatch.setattr(gdrive, "_token_call", lambda data: {"error": "invalid_grant"})
    out = gdrive.gdrive_search("vpn")
    assert out["ok"] is False and "expired" in out["error"]


def test_sharing_and_uploads_need_approval_and_valid_input():
    from connectors.base import GUARDS
    from tools.registry import R0, R1, R2, TOOLS
    assert TOOLS["gdrive_share"].risk == R2 and TOOLS["gdrive_upload"].risk == R1 and TOOLS["gdrive_search"].risk == R0
    with pytest.raises(ValueError):
        GUARDS["gdrive_share"]({"number": 1, "email": "not an address"})
    with pytest.raises(ValueError):
        GUARDS["gdrive_upload"]({"path": "C:/Windows/system32/config/SAM"})


def test_drive_requests_route_to_the_drive_tools():
    from agent.router import fast_route
    assert fast_route("find the VPN SOP on google drive")["agent"] == "autopilot"
    assert fast_route("upload Documents/report.pdf to my drive")["agent"] == "autopilot"
    assert fast_route("sign in to gdrive")["agent"] == "autopilot"
    assert (fast_route("open google drive") or {}).get("agent") != "autopilot"          # just the website


def test_approved_desktop_copy_is_bound_to_result_and_never_replaces(drive, monkeypatch, tmp_path):
    from connectors import files
    from tools import knownfolders
    from tools.registry import TOOLS, R1
    _signed_in()
    monkeypatch.setattr(knownfolders, "known_folder", lambda _: tmp_path)
    monkeypatch.setattr(files, "allowed_folders", lambda: [tmp_path])
    item = gdrive.gdrive_search("vpn")["results"][0]
    assert TOOLS["gdrive_download"].risk == R1
    assert not gdrive.gdrive_download(1, item["name"], "old")["ok"]
    result = gdrive.gdrive_download(1, item["name"], item["selection"])
    assert result["ok"] and (tmp_path / (item["name"] + ".docx")).read_bytes().startswith(b"PK")
    assert not gdrive.gdrive_download(1, item["name"], item["selection"])["ok"]
    for name in ("../unsafe.pdf", "run.exe", "CON.txt", "secretS.csv", "win:app.pdf"):
        gdrive._last[0].update(name=name, mimeType="text/plain")
        assert not gdrive.gdrive_download(1, name, gdrive._selection(gdrive._last[0]))["ok"]


@pytest.mark.parametrize("slides", [False, True])
def test_drive_office_read_pages(drive, slides):
    import io
    import zipfile
    _signed_in()
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    folder, book, target = ("ppt", "presentation", "slides/slide2.xml") if slides else ("xl", "workbook", "worksheets/sheet1.xml")
    entry = '<sldId r:id="r1"/>' if slides else '<sheet name="Inventory" r:id="r1"/>'
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as bundle:
        bundle.writestr(f"{folder}/{book}.xml", f'<root xmlns:r="{rel}">{entry}</root>')
        bundle.writestr(f"{folder}/_rels/{book}.xml.rels", f'<links><rel Id="r1" Target="{target}"/></links>')
        if slides:
            body = "<p><t>Slide body</t></p>" * 150
        else:
            bundle.writestr("xl/sharedStrings.xml", "<sst><si><t>Dell</t></si></sst>")
            body = '<row><c r="A1" t="s"><v>0</v></c><c r="B1"><f>HIDDEN()</f><v>21</v></c></row>' * 100
        bundle.writestr(folder + "/" + target, "<root>" + body + "</root>")
    fid = "prn000000000000000000001"
    drive.files[fid].update(name="demo.pptx" if slides else "demo.xlsx", data=out.getvalue())
    gdrive._last[:] = [drive.meta(fid)]
    text, offset = "", 0
    while offset is not None:
        page = gdrive.gdrive_read(1, offset)
        assert page["untrusted"] and len(json.dumps(page)) <= 700
        text += page["text"]
        offset = page["next_offset"]
        assert offset is None or offset == len(text)
    assert text.count("Slide body" if slides else "A1 Dell | B1 21") == (150 if slides else 100)
    assert "HIDDEN" not in text
    drive.files[fid]["data"] = b"invalid"
    assert not gdrive.gdrive_read(1)["ok"]
