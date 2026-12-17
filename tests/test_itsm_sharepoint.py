"""ServiceNow, Jira Service Management and SharePoint connectors, against small fake servers (no network)."""
import json
import re
from urllib.parse import parse_qs, unquote, urlparse

import pytest
import requests

from connectors import itsm, jira_sm, servicenow, sharepoint
from tools import tickets


class Resp:
    def __init__(self, status=200, body=None, raw: bytes | None = None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.content = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
        self.text = self.content.decode("utf-8", "replace")

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


# --- a fake ServiceNow instance --------------------------------------------------------------------------------------
class FakeServiceNow:
    def __init__(self):
        self.incidents, self.comments, self.down, self.sent = {}, [], False, []

    def __call__(self, method, url, **kw):
        if self.down:
            raise requests.ConnectionError("down")
        u = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        q.update({k: str(v) for k, v in (kw.get("params") or {}).items()})
        path = u.path
        if path.endswith("/sys_user"):
            return Resp(body={"result": [{"sys_id": "u-admin", "email": "nobody@example.com"}] if "email=nobody@example.com" in q["sysparm_query"] else []})
        if path.endswith("/table/incident") and method == "POST":
            self.sent.append(kw["json"])
            n = f"INC00100{len(self.incidents) + 1:02d}"
            self.incidents[n] = {"sys_id": f"s{len(self.incidents) + 1}", "number": n, "caller_id": kw["json"]["caller_id"], "state": "New",
                                 "short_description": kw["json"]["short_description"], "priority": "3 - Moderate"}
            return Resp(201, {"result": self.incidents[n]})
        if path.endswith(("/table/sc_request", "/table/sc_req_item")) and method == "GET":
            assert q["sysparm_query"].startswith("requested_for=u-admin^")
            return Resp(body={"result": []})
        if path.endswith("/table/incident") and method == "GET":
            assert q["sysparm_query"].startswith("caller_id=u-admin^")
            if "number=" in q.get("sysparm_query", ""):
                n = q["sysparm_query"].split("number=")[1]
                return Resp(body={"result": [self.incidents[n]] if n in self.incidents else []})
            return Resp(body={"result": list(self.incidents.values())})
        if path.endswith("/sys_journal_field"):
            sid = q["sysparm_query"].split("element_id=")[1].split("^")[0]
            return Resp(body={"result": [c for c in self.comments if c["sid"] == sid]})
        if method == "PATCH":
            sid = path.rsplit("/", 1)[1]
            self.comments.append({"sid": sid, "value": kw["json"]["comments"], "sys_created_on": f"2026-12-07 10:0{len(self.comments)}:00",
                                  "sys_created_by": "admin"})
            return Resp(body={"result": {}})
        return Resp(404, {"error": {"message": f"no route {method} {path}"}})


@pytest.fixture
def snow(monkeypatch):
    fake = FakeServiceNow()
    monkeypatch.setattr(itsm.requests, "request", fake)
    monkeypatch.setattr(itsm.time, "sleep", lambda s: None)
    monkeypatch.setenv("SERVICENOW_INSTANCE", "dev12345")
    monkeypatch.setenv("SERVICENOW_USER", "admin")
    monkeypatch.setenv("SERVICENOW_PASSWORD", "pw")
    monkeypatch.setenv("TICKET_REQUESTER_EMAIL", "nobody@example.com")
    for v in ("JIRA_SITE", "JIRA_EMAIL", "JIRA_API_TOKEN", "SERVICENOW_CLIENT_ID"):
        monkeypatch.delenv(v, raising=False)
    servicenow._users.clear()
    return fake


def test_a_ticket_is_raised_in_servicenow_and_kept_here(snow):
    t = tickets.create_ticket("Printer offline", "It says offline. password=Hunter2pass", priority="P2",
                              category="hardware_request", work_notes="diagnose_printing: offline")
    assert t["ref"] == "INC0010001" and t["system"] == "ServiceNow" and t["local_ref"].startswith("ITB-")
    sent = snow.sent[0]
    assert (sent["impact"], sent["urgency"], sent["category"], sent["caller_id"]) == ("1", "2", "hardware", "u-admin")
    assert "Hunter2pass" not in json.dumps(sent) and "diagnose_printing" in sent["work_notes"]
    assert "dev12345.service-now.com" in t["url"]
    snow.incidents["INC0010001"]["state"] = "In Progress"
    for ref in ("INC0010001", t["local_ref"]):              # by its ServiceNow number or by Tobi's own
        got = tickets.get_ticket(ref)
        assert got["status"] == "In Progress" and got["system"] == "ServiceNow"


def test_it_updates_are_announced_once(snow):
    tickets.create_ticket("VPN drops", "VPN drops every hour")
    w = itsm.Watcher(lambda text: None)
    assert w.check() == []                                   # nothing happened yet
    snow.incidents["INC0010001"]["state"] = "In Progress"
    snow.comments.append({"sid": "s1", "value": "Can you send a screenshot?", "sys_created_on": "2026-12-07 09:00:00",
                          "sys_created_by": "jane.it"})
    news = w.check()
    assert len(news) == 1 and "In Progress" in news[0] and "Can you send a screenshot?" in news[0] and "jane.it" in news[0]
    assert w.check() == []                                   # never twice
    tickets.add_ticket_comment("INC0010001", "Here it is")   # the user's own reply is not news
    assert w.check() == []
    snow.incidents["INC0010001"]["state"] = "Resolved"
    news = w.check()
    assert "Resolved" in news[0] and tickets.all_tickets()[0]["status"] == "resolved"


def test_a_ticket_survives_servicenow_being_down(snow):
    snow.down = True
    t = tickets.create_ticket("Teams crashes", "Teams crashes on start")
    assert t["ref"].startswith("ITB-") and t["sync_error"] and t["system"] == "ServiceNow"
    from agent.graph import _ticket_line
    assert "send it there automatically" in _ticket_line(t)
    snow.down = False
    itsm.Watcher(lambda x: None).check()                     # the watcher sends it as soon as ServiceNow answers
    row = tickets.all_tickets()[0]
    assert row["external_ref"] == "INC0010001" and not row["sync_error"]


def test_comments_and_lists_go_to_servicenow(snow):
    tickets.create_ticket("Need Visio", "Please install Visio")
    assert tickets.add_ticket_comment("INC0010001", "It is for the network diagrams")["system"] == "ServiceNow"
    assert snow.comments[-1]["value"] == "It is for the network diagrams"
    listed = tickets.list_my_tickets()["tickets"]
    assert listed[0]["ref"] == "INC0010001" and listed[0]["system"] == "ServiceNow"


# --- a fake Jira Service Management site -----------------------------------------------------------------------------
class FakeJira:
    def __init__(self):
        self.requests, self.comments, self.priority = {}, [], {}

    def __call__(self, method, url, **kw):
        path = urlparse(url).path
        if path == "/rest/servicedeskapi/servicedesk":
            return Resp(body={"values": [{"id": "1", "projectKey": "IT", "projectName": "IT Help"}]})
        if path.endswith("/requesttype"):
            return Resp(body={"values": [{"id": "9", "name": "Ask a question"}, {"id": "11", "name": "Get IT help"}]})
        if path == "/rest/api/3/myself":
            return Resp(body={"accountId": "me-1"})
        if path == "/rest/servicedeskapi/request" and method == "POST":
            body = kw["json"]
            assert body["requestTypeId"] == "11" and body["serviceDeskId"] == "1"
            key = f"IT-{len(self.requests) + 1}"
            self.requests[key] = {"issueKey": key, "reporter": {"accountId": "me-1"}, "currentStatus": {"status": "Waiting for support"},
                                  "requestFieldValues": [{"fieldId": "summary", "value": body["requestFieldValues"]["summary"]}],
                                  "_links": {"web": f"https://acme.atlassian.net/servicedesk/customer/portal/1/{key}"}}
            return Resp(201, self.requests[key])
        if path.startswith("/rest/api/3/issue/") and method == "PUT":
            self.priority[path.rsplit("/", 1)[1]] = kw["json"]["fields"]["priority"]["name"]
            return Resp(204)
        m = re.match(r"/rest/servicedeskapi/request/(IT-\d+)(/comment)?$", path)
        if m and m.group(2) and method == "POST":
            self.comments.append({"key": m.group(1), "body": kw["json"]["body"], "author": {"accountId": "me-1", "displayName": "Me"},
                                  "created": {"iso8601": "2026-12-07T10:00:00"}})
            return Resp(201, {})
        if m and m.group(2):
            return Resp(body={"values": [c for c in self.comments if c["key"] == m.group(1)]})
        if m:
            return Resp(body=self.requests[m.group(1)])
        return Resp(404, {"errorMessage": f"no route {method} {path}"})


@pytest.fixture
def jira(monkeypatch):
    fake = FakeJira()
    monkeypatch.setattr(itsm.requests, "request", fake)
    for v in ("SERVICENOW_INSTANCE", "SERVICENOW_USER", "SERVICENOW_PASSWORD", "JIRA_SERVICE_DESK_ID", "JIRA_REQUEST_TYPE_ID"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("JIRA_SITE", "acme.atlassian.net")
    monkeypatch.setenv("JIRA_EMAIL", "me@acme.com")
    monkeypatch.setenv("JIRA_API_TOKEN", "tok")
    monkeypatch.setenv("TICKET_REQUESTER_EMAIL", "me@acme.com")
    jira_sm._found.clear()
    return fake


def test_jira_service_management_is_used_when_servicenow_is_not_set_up(jira):
    t = tickets.create_ticket("Laptop slow", "Very slow since update", priority="P1")
    assert t["ref"] == "IT-1" and t["system"] == "Jira Service Management" and "portal/1/IT-1" in t["url"]
    assert jira.priority["IT-1"] == "Highest"
    jira.requests["IT-1"]["currentStatus"]["status"] = "In progress"
    jira.comments.append({"key": "IT-1", "body": "Rebooting the update server", "author": {"accountId": "agent-7", "displayName": "Sam (IT)"},
                          "created": {"iso8601": "2026-12-07T09:30:00"}})
    got = tickets.get_ticket("IT-1")
    assert got["status"] == "In progress" and got["comments"][0]["by"] == "Sam (IT)"
    assert tickets.add_ticket_comment("it-1", "Thanks!")["ok"] and jira.comments[-1]["body"] == "Thanks!"
    assert jira_sm.PROVIDER.owns("IT-1") and not jira_sm.PROVIDER.owns("ITB-0001")


def test_without_a_platform_tickets_stay_in_the_built_in_desk(monkeypatch):
    for v in ("SERVICENOW_INSTANCE", "SERVICENOW_USER", "SERVICENOW_PASSWORD", "JIRA_SITE", "JIRA_EMAIL", "JIRA_API_TOKEN"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(itsm.requests, "request", lambda *a, **k: pytest.fail("no platform: no network"))
    t = tickets.create_ticket("Mouse", "Need a new mouse")
    assert t["ref"].startswith("ITB-") and "system" not in t


def test_ticket_requests_are_routed_to_the_service_desk():
    from agent.router import fast_route
    for text in ("status of INC0010023", "what is the status of IT-12", "add to my ticket that it works now", "INC0010023"):
        assert fast_route(text) == {"agent": "it_request", "question": ""}, text
    assert fast_route("find the VPN SOP on SharePoint")["agent"] == "autopilot"


# --- a fake SharePoint site (Microsoft Graph) ------------------------------------------------------------------------
class FakeGraph:
    def __init__(self):
        self.files = {
            "f1": {"name": "SOP-IT-VPN-001 VPN for remote staff.md", "cTag": "c1",
                   "data": b"# VPN for remote staff\n\n## Connect\n\nOpen GlobalProtect and pick the Hyderabad gateway.\n"},
            "f2": {"name": "Printer escalation.txt", "cTag": "c1", "data": b"Call the print desk on extension 4455.\n"},
        }
        self.uploads, self.links = [], []

    def item(self, fid):
        f = self.files[fid]
        return {"id": fid, "name": f["name"], "file": {}, "cTag": f["cTag"], "lastModifiedDateTime": "2026-12-01T10:00:00Z",
                "webUrl": f"https://acme.sharepoint.com/sites/IT/Shared%20Documents/SOPs/{fid}"}

    def __call__(self, method, url, **kw):
        path = unquote(urlparse(url).path)
        if path == "/v1.0/sites/acme.sharepoint.com:/sites/IT":
            return Resp(body={"id": "site-1", "displayName": "IT"})
        if path == "/v1.0/sites/site-1/drives":
            return Resp(body={"value": [{"id": "drive-1", "name": "Documents"}]})
        if path == "/v1.0/drives/drive-1/root:/SOPs:/children":
            return Resp(body={"value": [self.item(f) for f in self.files]})
        m = re.match(r"/v1.0/drives/drive-1/items/(\w+)/(content|listItem|createLink)$", path)
        if m and m.group(2) == "content":
            return Resp(raw=self.files[m.group(1)]["data"])
        if m and m.group(2) == "listItem":
            return Resp(body={"fields": {"Version": "2.0", "ODC": "HYD-ODC-2"} if m.group(1) == "f1" else {}})
        if m and m.group(2) == "createLink":
            self.links.append((m.group(1), kw["json"]))
            return Resp(body={"link": {"webUrl": "https://acme.sharepoint.com/:w:/s/IT/share"}})
        if path.startswith("/v1.0/drives/drive-1/root/search"):
            return Resp(body={"value": [self.item("f1")]})
        if method == "PUT" and path.endswith(":/content"):
            self.uploads.append((path, kw["data"]))
            return Resp(201, {"id": "up1", "name": path.split("/")[-1].rstrip(":"), "webUrl": "https://acme.sharepoint.com/x"})
        return Resp(404, {"error": {"message": f"no route {method} {path}"}})


@pytest.fixture
def sp(monkeypatch, tmp_path):
    fake = FakeGraph()
    monkeypatch.setattr(sharepoint.requests, "request", fake)
    monkeypatch.setattr(sharepoint, "_token", lambda: "token")
    monkeypatch.setattr(sharepoint, "SYNC_DIR", tmp_path / "sp_sops")
    monkeypatch.setattr(sharepoint, "_STATE", tmp_path / "sp_state.json")
    monkeypatch.setenv("M365_CLIENT_ID", "client")
    monkeypatch.setenv("SHAREPOINT_SITE_URL", "https://acme.sharepoint.com/sites/IT")
    import rag.sop_ingest as si
    monkeypatch.setattr(si, "sop_dirs", lambda: [tmp_path / "sp_sops"])
    sharepoint._ids.clear()
    sharepoint._last.clear()
    return fake


def test_sops_on_sharepoint_are_synced_into_the_knowledge_base(sp):
    out = sharepoint.sync_sops()
    assert out["ok"] and out["downloaded"] == 2 and out["index"]["files_scanned"] == 2
    from rag.index import get_document_chunks
    chunks = get_document_chunks("sop/SOP-IT-VPN-001")
    assert chunks and chunks[0].version == "2.0" and "|HYD-ODC-2|" == chunks[0].region
    assert chunks[0].url.startswith("https://acme.sharepoint.com/") and "GlobalProtect" in " ".join(c.text for c in chunks)
    from rag.retrieval import make_citation
    assert "acme.sharepoint.com" in make_citation({"url": chunks[0].url, "doc_type": "sop", "version": "2.0",
                                                   "title": chunks[0].title, "section_path": "Connect"})
    assert get_document_chunks("sop/SP-PRINTER-ESCALATION")          # no SOP id in the name: one is made up
    again = sharepoint.sync_sops()
    assert again["downloaded"] == 0 and again["unchanged"] == 2      # nothing changed: nothing downloaded
    sp.files["f1"].update(cTag="c2", data=sp.files["f1"]["data"] + b"\n## Fallback\n\nUse the Pune gateway when Hyderabad is down.\n")
    del sp.files["f2"]
    third = sharepoint.sync_sops()
    assert third["downloaded"] == 1 and third["removed"] == 1
    assert not get_document_chunks("sop/SP-PRINTER-ESCALATION")
    assert "Pune gateway" in " ".join(c.text for c in get_document_chunks("sop/SOP-IT-VPN-001"))


def test_sharepoint_search_read_upload_and_share(sp, monkeypatch, tmp_path):
    found = sharepoint.sharepoint_search("vpn")
    assert found["ok"] and found["results"][0]["name"].startswith("SOP-IT-VPN-001")
    read = sharepoint.sharepoint_read(1)
    assert "GlobalProtect" in read["text"] and read["untrusted"]
    report = tmp_path / "report.pdf"
    report.write_bytes(b"%PDF-1.4 tiny")
    monkeypatch.setattr("connectors.files.resolve_inside", lambda p: report)
    up = sharepoint.sharepoint_upload("Documents/report.pdf")
    assert up["ok"] and sp.uploads[0][0].endswith("Shared by Tobi/report.pdf:/content")
    link = sharepoint.sharepoint_share_link(1)
    assert link["link"] and sp.links[0][1] == {"type": "view", "scope": "organization"}


def test_sharepoint_needs_a_site_address(monkeypatch):
    monkeypatch.setenv("M365_CLIENT_ID", "client")
    monkeypatch.delenv("SHAREPOINT_SITE_URL", raising=False)
    monkeypatch.setattr(sharepoint, "_settings", lambda: {"site": ""})
    assert "connectors.sharepoint.site" in sharepoint.sharepoint_search("vpn")["error"]


def test_the_risky_sharepoint_and_ticket_tools_need_approval():
    from tools.registry import R0, R1, R2, TOOLS
    assert TOOLS["sharepoint_share_link"].risk == R2 and TOOLS["sharepoint_upload"].risk == R1
    assert TOOLS["add_ticket_comment"].risk == R1 and TOOLS["sharepoint_search"].risk == R0


def test_platform_names_route_to_the_right_agent():
    from agent.router import fast_route
    assert fast_route("raise a ServiceNow ticket for my broken monitor")["agent"] == "it_request"
    assert fast_route("show my open jira requests")["agent"] == "it_request"
    assert fast_route("upload Documents/report.pdf to SharePoint")["agent"] == "autopilot"
    assert fast_route("open sharepoint")["agent"] != "autopilot"           # just the website
