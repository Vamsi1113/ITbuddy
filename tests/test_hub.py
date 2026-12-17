"""No external traffic or credentials. Exercise both platforms together through the Hub."""
import pytest

import hub
from connectors import itsm, jira_sm, servicenow
from tools import tickets


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    for name in ("JIRA_EMAIL", "JIRA_SITE", "JIRA_API_TOKEN", "SERVICENOW_INSTANCE", "SERVICENOW_USER",
                 "SERVICENOW_PASSWORD", "SERVICENOW_CLIENT_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(itsm.requests, "request", lambda *a, **k: pytest.fail("unexpected network request"))
    monkeypatch.setattr(servicenow, "_users", {})
    monkeypatch.setattr(jira_sm, "_found", {})
    monkeypatch.setenv("TICKET_REQUESTER_EMAIL", "me@example.com")


def enable(monkeypatch):
    for k, v in {"JIRA_EMAIL": "me@example.com", "JIRA_API_TOKEN": "test", "JIRA_SITE": "test.atlassian.net",
                 "SERVICENOW_INSTANCE": "dev123", "SERVICENOW_USER": "service", "SERVICENOW_PASSWORD": "test"}.items():
        monkeypatch.setenv(k, v)


def test_mixed_history_and_failure(monkeypatch):
    enable(monkeypatch)
    calls = []

    def jira(method, path, params):
        assert params["requestOwnership"] == "OWNED_REQUESTS"
        assert params["requestStatus"] == "ALL_REQUESTS"
        calls.append(params["start"])
        key = f"IT-{params['start'] + 1}"
        return {"values": [{"issueKey": key, "currentStatus": {"status": "Complete", "statusCategory": "DONE"},
                            "requestFieldValues": [{"fieldId": "summary", "value": "VPN error"}]}],
                "isLastPage": key == "IT-2"}

    def snow(method, path, params):
        if path.endswith("/sys_user"):
            return {"result": [{"email": "me@example.com", "sys_id": "user1"}]}
        if path.endswith(("/sc_request", "/sc_req_item")):
            assert params["sysparm_query"].startswith("requested_for=user1^")
            return {"result": []}
        assert params["sysparm_query"].startswith("caller_id=user1^")
        assert "active=" not in params["sysparm_query"]
        return {"result": [{"number": "INC0011122", "state": "Waiting for customer",
                            "caller_id": {"value": "user1"}, "short_description": "VPN failure"}]}

    monkeypatch.setattr(jira_sm, "_api", jira)
    monkeypatch.setattr(servicenow, "_api", snow)
    monkeypatch.setattr(servicenow.PROVIDER, "create", lambda *a: {"ref": "INC0011122"})
    linked = tickets.create_ticket("Reported in Tobi", "details")
    assert not tickets.set_status(linked["id"], "closed")
    batches = hub.refresh()
    assert calls == [0, 1]
    csv = hub.parse_export(b"Issue key,Summary,Status\nIT-1,old,Open", "jira")
    rows = hub.history(batches, csv)
    assert len(rows) == 3
    assert sum(r["group"] == "Resolved" for r in rows) == 2
    assert hub.recurring(rows) == [("VPN", 3)]
    row = next(r for r in rows if r["source"] == "servicenow")
    assert row["group"] == "Needs reply" and row["summary"] == "details"
    assert tickets.list_my_tickets("resolved")["count"] == 2
    monkeypatch.setattr(jira_sm, "_api", lambda *a, **kw: (_ for _ in ()).throw(TimeoutError("private server detail")))
    degraded = hub.refresh(batches)
    assert degraded["jira"]["failed"] and not degraded["servicenow"]["failed"]
    assert "private server detail" not in str(degraded)
    assert len([r for r in hub.history(degraded) if r["origin"] == "Last refresh"]) == 2


def test_missing_or_wrong_caller_never_lists_incidents(monkeypatch):
    enable(monkeypatch)
    calls = []

    def api(method, path, **kw):
        calls.append(path)
        return {"result": []}

    monkeypatch.setattr(servicenow, "_api", api)
    with pytest.raises(itsm.ItsmError):
        servicenow.PROVIDER.list_history()
    with pytest.raises(itsm.ItsmError):
        servicenow.PROVIDER.comment("INC0012345", "Test")
    assert all(path.endswith("/sys_user") for path in calls)
    monkeypatch.setenv("TICKET_REQUESTER_EMAIL", "someone^ORactive=true@example.com")
    with pytest.raises(itsm.ItsmError):
        servicenow.PROVIDER.list_open()
    with pytest.raises(itsm.ItsmError):
        jira_sm.PROVIDER.list_history()
    assert len(calls) == 2


def test_jira_comment_rejects_foreign_ticket(monkeypatch):
    enable(monkeypatch)
    monkeypatch.setattr(jira_sm, "_account", lambda: "mine")

    def api(method, path, **kw):
        assert method == "GET"
        return {"reporter": {"accountId": "other"}, "issueKey": "IT-7"}

    monkeypatch.setattr(jira_sm, "_api", api)
    assert not tickets.add_ticket_comment("IT-7", "No")["ok"]


def test_offline_export_is_display_only():
    rows = hub.parse_export(b"Number;Short description;State;Close notes\nINC0034567;Wifi;Resolved;password=SecretAbc123",
                            "servicenow")
    assert "SecretAbc123" not in str(rows)
    assert hub.history({}, rows)[0]["origin"] == "Imported"
    assert hub.history({}) == [] and hub.refresh() == {}
    assert not tickets.add_ticket_comment("INC0034567", "hi")["ok"]


@pytest.mark.parametrize("data", [b"wrong,header", b"ref,title,status\n=BAD,a,open",
                                  b"ref,title,status\nIT-2,x,", b"1" * (hub.MAX_CSV + 1)])
def test_invalid_export(data):
    with pytest.raises(ValueError):
        hub.parse_export(data, "jira")


def test_local_scope_and_resolution(monkeypatch):
    t = tickets.create_ticket("Monitor issue", "Flicker")
    assert tickets.set_status(t["id"], "resolved", "Reseated adapter")
    assert hub.history({})[0]["resolution"] == "Reseated adapter"
    assert tickets.get_ticket(t["ref"])["resolution"] == "Reseated adapter"
    monkeypatch.setattr(tickets.getpass, "getuser", lambda: "another-user")
    assert hub.history({}) == [] and not tickets.get_ticket(t["ref"])["ok"]
    assert not tickets.set_status(t["id"], "open")


def test_hub_streamlit():
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest
    tickets.create_ticket("VPN timeout", "Test")
    app = AppTest.from_string("from hub_ui import render\nrender()").run(timeout=30)
    assert not app.exception
    assert app.metric[0].value == "1" and app.metric[1].value == "1"
    next(x for x in app.selectbox if "Closed" in x.options).select("resolved")
    next(x for x in app.text_area if x.label == "What fixed it?").input("Restarted adapter")
    next(x for x in app.button if x.label == "Save local status").click().run()
    assert not app.exception and app.metric[3].value == "1"
    assert tickets.all_tickets()[0]["resolution"] == "Restarted adapter"


def test_uncertain_post_is_never_automatically_replayed(monkeypatch):
    enable(monkeypatch)
    sent = []

    def ambiguous(*args, **kwargs):
        sent.append(1)
        raise itsm.requests.ReadTimeout("timeout")

    monkeypatch.setattr(itsm.requests, "request", ambiguous)
    monkeypatch.setattr(servicenow, "_caller_id", lambda *a: "user1")
    result = tickets.create_ticket("VPN issue", "Test")
    assert result["delivery_unknown"] and sent == [1]
    assert tickets.sync_pending() == 0 and sent == [1]
    assert hub.history({})[0]["origin"] == "Check delivery"


def test_share_only_explicit_fix(monkeypatch):
    from rag import ingest
    t = tickets.create_ticket("VPN disconnected", "Test", work_notes="Do not index diagnostics")
    note = "Reinstalled the VPN client with IT"
    assert tickets.set_status(t["id"], "resolved", note)
    items = []
    monkeypatch.setattr(ingest, "ingest_ticket", lambda x: items.append(x) or True)
    assert not ingest.ingest_resolved_tickets() and not items
    assert not hub.related("VPN disconnected again", hub.history({}))
    assert tickets.set_status(t["id"], "resolved", note, reuse_fix=True)
    assert ingest.ingest_resolved_tickets() == 1 and items[0]["resolution"] == note
    assert "diagnostics" not in str(items)
    assert hub.related("VPN disconnected again", hub.history({}))[0]["resolution"] == note
    assert tickets.set_status(t["id"], "open")
    assert not ingest.ingest_resolved_tickets()
    assert hub.related("VPN disconnected", hub.history({}))[0]["group"] == "Open"
