"""Replays of employee feedback. Only simulated users, browsers and service desk writes."""
import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent import graph, operations, runner
from agent.operations import demo
from agent.ticket_help import service_draft
from connectors import itsm, servicenow as sn
from desktop.bridge import for_the_guide
from tools import tickets, windows


@pytest.fixture
def flow(monkeypatch):
    monkeypatch.setattr(itsm.requests, "request", lambda *a, **k: pytest.fail("Unexpected live traffic"))
    monkeypatch.setattr(sn, "_caller_id", lambda *a: "me")
    monkeypatch.setenv("SERVICENOW_INSTANCE", "example")
    monkeypatch.setenv("SERVICENOW_USER", "example")
    monkeypatch.setenv("SERVICENOW_PASSWORD", "fake")
    monkeypatch.setenv("JIRA_API_TOKEN", "")
    return graph.build_graph(MemorySaver())


@pytest.mark.parametrize("text", ["close the password reset tab", "close one of the tabs in Chrome",
                                  "refresh this page", "switch to the next tab", "minimize this window",
                                  "reopen the last tab", "dismiss this dialog", "scroll to the bottom"])
def test_navigation_never_creates_tickets(text, flow, monkeypatch):
    monkeypatch.setattr(windows, "open_windows", lambda: [])
    assert not for_the_guide(text)
    result = runner.start(flow, text, mode="autopilot")
    assert result["status"] == "done"
    state = result["state"]
    assert not state.get("ticket") and "ticket" not in state["report"].lower()
    assert not any("ticket" in c.get("send", "").lower() for c in state["choices"])
    if text.startswith("close"):
        assert "Ctrl+W" in state["report"]


def test_named_tab_approval_and_failure(flow, monkeypatch):
    monkeypatch.setattr(windows, "open_windows", lambda: [
        dict(hwnd=32, process="chrome.exe", title="Password reset - Google Chrome")])
    calls = []

    def fake_run(r, tool, args=None, **kwargs):
        calls.append((tool, args))
        return {"ok": False, "error": windows.TAB_HELP}

    monkeypatch.setattr(graph, "_run", fake_run)
    initial = runner.start(flow, "close the password reset tab", mode="autopilot")
    assert initial["status"] == "needs_approval" and calls == []
    assert "ticket" not in str(initial["approval"]).lower()
    result = runner.resume(flow, initial["task_id"], True)["state"]
    assert calls == [("close_window", {"name": "browser", "what": "tab", "tab": "password reset"})]
    assert "Ctrl+W" in result["report"] and not result.get("ticket")


def test_tab_ambiguity_and_read_only(flow, monkeypatch):
    from types import SimpleNamespace
    tab = SimpleNamespace(window_text=lambda: "Password Reset", is_selected=lambda: True)
    assert windows._matching_tab([tab, tab], "reset") is None
    assert windows._matching_tab([tab], "missing") is None
    monkeypatch.setattr(graph.policy, "is_read_only", lambda: True)
    assert "Ctrl+W" in runner.start(flow, "close the password reset tab")["state"]["report"]


def test_person_summary_and_drafts_are_local(flow, local_demo_snapshot):
    people = demo.register("Employees")
    assert len(people) == len(demo.register("Microsoft access")) == 60
    for person in people:
        assert demo.access(person)["licence"] in ("Assigned", "Scheduled")
    state = runner.start(flow, "Show demo joiner group access for Ananya Rao.")["state"]
    assert all(w in state["report"] for w in ("Microsoft 365 E3", "Not enabled", "Copilot", "Siddharth Joshi"))
    for option in state["choices"][:2]:
        draft = runner.start(flow, option["send"], followup="exact", mode="autopilot")["state"]
        assert "Nothing sent" in draft["report"] and "Ananya Rao" in draft["report"]
        assert not draft.get("ticket") and draft["tool_calls"] == 0
    answer = operations.chat("stock", "Show demo asset allocation for Ananya Rao.")[0]
    assert answer.count("TCS-HYD-LT-") == 1 and "4521" in answer and "Rohan" not in answer
    assert not demo.missing_access(demo.named_employee("Meera Nair"))


@pytest.mark.parametrize("initial,can_update", [("", True), ("", False), ("Already filled by IT", False)])
def test_incident_body_verified_without_duplicate_submission(flow, monkeypatch, initial, can_update):
    record = dict(number="INC0123456", sys_id="newid", caller_id="me", state="New", priority="4 - Low",
                  description=initial)
    writes = []

    def api(method, path, **kw):
        if method == "GET":
            if path.endswith("sys_journal_field"):
                return {"result": []}
            return {"result": [dict(record)]}
        writes.append((method, kw["json"]))
        if method == "POST":
            record["short_description"] = kw["json"]["short_description"]
            return {"result": dict(record)}
        assert path.endswith("/incident/newid") and method == "PATCH"
        if not can_update:
            raise itsm.ItsmError("Field denied")
        record.update(kw["json"])
        return {"result": dict(record)}

    monkeypatch.setattr(sn, "_api", api)
    monkeypatch.setattr(graph.live, "capture", lambda *a: None)
    first = runner.start(flow, "My laptop keyboard is physically damaged. Raise a ticket for IT In servicenow requesting a replacement.")
    assert not writes and first["status"] == "needs_approval"
    preview = first["approval"]["what_changes"]
    assert "Requested action" in preview and "ServiceNow" in preview
    state = runner.resume(flow, first["task_id"], True)["state"]
    assert state["ticket"]["description_verified"] == can_update
    assert [w[0] for w in writes] == (["POST"] if initial else ["POST", "PATCH"])
    body = writes[0][1]["description"]
    assert body in preview and "TOBI Demo" not in body and "Requester" not in body
    assert "4 - Low" in state["report"]
    detail = runner.start(flow, "Help me resolve INC0123456")["state"]["report"]
    assert "external keyboard" in detail
    assert ("Saved description on this PC" in detail) == (not can_update and not initial)
    assert (initial or body) in detail


def test_personal_request_needs_review_and_demo_stays_local(flow):
    initial = runner.start(flow, "Draft a ticket for my Copilot access")
    assert initial["status"] == "done" and "business reason" in initial["state"]["report"]
    again = runner.start(flow, initial["state"]["choices"][0]["fill"] + "I prepare monthly reports")
    assert again["status"] == "needs_approval" and "monthly reports" in again["approval"]["what_changes"]
    assert not tickets.all_tickets()
    if demo.available():
        demo_only = runner.start(flow, "Raise a Teams access request for Ananya Rao")
        expected = "Nothing sent"
    else:
        demo_only = runner.start(flow, "Draft demo Teams access for Alex Example")
        expected = "local demo directory"
    assert demo_only["status"] == "done" and expected in demo_only["state"]["report"]
    assert not tickets.all_tickets()


def test_caller_in_description_is_omitted():
    title, body = service_draft("[TOBI Demo] VPN outage", "Caller: Example User\nVPN drops on calls.", "incident")
    assert title == "VPN outage" and "Example User" not in body and "VPN drops on calls" in body
