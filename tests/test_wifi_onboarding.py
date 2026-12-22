"""Guided Wi-Fi and onboarding with simulated employees and service desk writes."""
import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent import graph, runner
from agent.operations import demo
from connectors import itsm, servicenow as sn
from tools import tickets


@pytest.fixture
def flow(monkeypatch):
    monkeypatch.setattr(itsm.requests, "request", lambda *a, **k: pytest.fail("Unexpected live traffic"))
    monkeypatch.setattr(sn, "_caller_id", lambda *a: "me")
    monkeypatch.setenv("SERVICENOW_INSTANCE", "example")
    monkeypatch.setenv("SERVICENOW_USER", "example")
    monkeypatch.setenv("SERVICENOW_PASSWORD", "fake")
    monkeypatch.setenv("JIRA_API_TOKEN", "")
    return graph.build_graph(MemorySaver())


@pytest.fixture
def directory(monkeypatch):
    from agent.operations import REVIEWS
    staff = [dict(employee_id=str(i), name=name, request="REQ123", status="Preboarding",
                  manager="Test Manager", project="Testing", start_date="2026-01-01",
                  asset_tag="", entitlement_model="Laptop", job_title="Analyst", city="Pune")
             for i, name in enumerate(("Alex Example", "Lee Example", "Sam Example"))]
    tables = {"Employees": staff,
              "ServiceNow": [dict(ref="REQ123", assignment_group="Support", status="Open")],
              "Microsoft access": [dict(employee_id=str(i), plan="E3", licence="Assigned",
                                        teams=status, copilot="Not assigned")
                                   for i, status in enumerate(("Not enabled", "Pending", "Enabled"))]}
    monkeypatch.setattr(demo, "available", lambda: True)
    monkeypatch.setattr(demo, "register", tables.__getitem__)
    monkeypatch.setattr(demo, "records", lambda key, name: [dict(row, employee=name)
                                                          for row in REVIEWS[key].sample()])


def test_without_local_snapshot(flow, monkeypatch, tmp_path):
    monkeypatch.setitem(demo.FILES, "Employees", tmp_path / "missing.csv")
    ask = _chat(flow)
    assert "directory" in ask("Show onboarding for Alex Example")["report"]
    guide = ask("I just joined")
    assert "Laptop" in guide["report"] and not any("demo" in c["label"] for c in guide["choices"])
    assert "Microsoft 365" in ask("next")["report"]
    assert "LT-17" in ask("Show example asset allocation")["report"]


def test_personal_access_request(flow):
    ask = _chat(flow)
    ask("I just joined")
    teams = ask("Teams")
    ticket = ask(next(c["send"] for c in teams["choices"] if "request" in c["label"]))
    assert ticket["status"] == "needs_approval" and "Teams" in ticket["approval"]["what_changes"]
    runner.resume(flow, ticket["task_id"], False)
    assert not tickets.all_tickets()


def test_personal_copilot_requires_a_reason(flow):
    ask = _chat(flow)
    ask("I just joined")
    copilot = ask("Copilot")
    reason = ask(next(c["send"] for c in copilot["choices"] if "request" in c["label"]))
    assert "business reason" in reason["report"] and not reason.get("proposal")
    preview = ask("Draft a ticket for my Copilot access because I prepare weekly reports")
    assert "weekly reports" in preview["approval"]["what_changes"]
    runner.resume(flow, preview["task_id"], False)
    assert not tickets.all_tickets()


def _chat(flow):
    journey = None
    def ask(text):
        nonlocal journey
        result = runner.start(flow, text, journey=journey, mode="autopilot")
        journey = result.get("state", {}).get("journey")
        return result.get("state", result)
    return ask


@pytest.fixture
def wifi_chat(flow, monkeypatch):
    from tools import org_context
    monkeypatch.setattr(org_context, "assigned_seat", lambda: dict(odc="HYD-ODC-2", seat="3-B-17", source="demo seat"))
    monkeypatch.setattr(org_context, "environment", lambda: dict(kind="physical"))
    monkeypatch.setattr(org_context, "save_profile", lambda *a: pytest.fail("Overwriting home office"))
    return _chat(flow)


def test_wifi_access_preview_and_decline(wifi_chat, flow):
    state = wifi_chat("My Wi-Fi is not connecting")
    assert "3-B-17" in state["report"] and state["tool_calls"] == 0
    state = wifi_chat(state["choices"][1]["send"])
    assert "city" in state["report"]
    assert "couldn't" in wifi_chat("Pune ODC 99")["report"]
    state = wifi_chat("Pune ODC 1")
    assert "PUN1-Secure" in state["report"] and "permanent" in state["report"]
    assert "how many days" in wifi_chat("Temporary")["report"].lower()
    for invalid in ("-1", "0", "3.5 days"):
        assert wifi_chat(invalid)["journey"]["step"] == "days"
    result = wifi_chat("for 5 days")
    assert result["status"] == "needs_approval"
    assert "ServiceNow" in result["approval"]["summary"]
    assert all(v in result["approval"]["what_changes"] for v in ("Pune ODC 1", "5 days", "PUN1-Secure"))
    assert not tickets.all_tickets()
    assert runner.resume(flow, result["task_id"], False)["state"]["outcome"] == "rejected"
    assert not tickets.all_tickets()


def test_wifi_seat_confirmed_uses_checks_only(wifi_chat, monkeypatch):
    calls = []
    def run(runner, name, args=None, **kwargs):
        calls.append(name)
        assert not kwargs.get("approved")
        return {"ok": True, "ssid": "HYD2-Corp", "website": {"opens": True}}
    monkeypatch.setattr(graph.policy.ToolRunner, "run", run)
    wifi_chat("Can't connect to wifi")
    assert not calls
    reply = wifi_chat("yes")
    assert "test website opened" in reply["report"] and "SOP-IT-NET-002" in reply["report"]
    assert calls == ["get_wifi_info", "check_network_connection"]
    assert "leave your settings" in wifi_chat("It works now")["report"]


def test_wifi_permanent_and_cancel(wifi_chat, flow):
    wifi_chat("My wifi isn't working")
    wifi_chat("No, I'm in Pune")
    assert "stopped" in wifi_chat("cancel")["report"]
    wifi_chat("Unable to connect to WiFi")
    wifi_chat("Pune")
    result = wifi_chat("Permanent")
    assert "Permanent" in result["approval"]["what_changes"]
    runner.resume(flow, result["task_id"], False)
    assert not tickets.all_tickets()


def test_wifi_guest_unknown_and_visiting_rules(wifi_chat, monkeypatch):
    from tools import org_context
    monkeypatch.setattr(org_context, "assigned_seat", lambda: {})
    monkeypatch.setattr(org_context, "environment", lambda: dict(kind="avd"))
    assert "city" in wifi_chat("wifi not connecting")["report"]
    wifi_chat("Hyderabad")
    visit = wifi_chat("I'm visiting")
    assert "managed work laptop" in visit["report"] and "remote desktop" in visit["report"]
    assert visit["tool_calls"] == 0
    wifi_chat("My phone can't connect to wifi")
    assert "no guest" in wifi_chat("Pune")["report"]
    wifi_chat("My phone can't connect to wifi")
    assert "HYD2-Guest" in wifi_chat("Hyderabad")["report"]
    assert not tickets.all_tickets()


def test_directory_seat_scoped_to_login(tmp_path, monkeypatch):
    from tools import org_context
    path = tmp_path / "employee_seats.csv"
    path.write_text("login,odc,floor,seat\nTEST\\someone,HYD-ODC-2,5,5-A-10\nTEST\\me,PUNE-ODC-1,0,G-05\n")
    monkeypatch.setenv("USERDOMAIN", "test")
    monkeypatch.setenv("USERNAME", "Me")
    monkeypatch.setattr(org_context, "cfg", lambda *keys, **kw: str(path) if keys[-1]=="user_seats_file"
                        else {"PUNE-ODC-1": {}, "HYD-ODC-2": {}})
    assert org_context.assigned_seat()["seat"] == "G-05"


def test_onboarding_one_step_at_a_time(directory, flow):
    ask = _chat(flow)
    first = ask("Show onboarding for Alex Example")
    assert "Laptop" in first["report"] and "Teams" not in first["report"]
    assert "asset desk" in ask("guide me")["report"]
    licence = ask("next")
    assert "E3" in licence["report"]
    teams = ask(licence["choices"][0]["send"])
    assert "Not enabled" in teams["report"]
    draft = ask(teams["choices"][0]["send"])
    assert "Nothing sent" in draft["report"] and "Teams access for Alex" in draft["report"]
    assert "Test Manager" in ask("next")["report"]
    assert "BI-Readers" in ask("next")["report"]
    assert "Needs review" in ask("next")["report"]
    assert "Already a member" in ask("next")["report"]
    assert not ask("Finish").get("journey")
    assert not tickets.all_tickets()


def test_onboarding_records_cover_all_employees(directory, flow):
    from agent.operations import onboarding
    for person in demo.register("Employees"):
        steps = onboarding.steps(person)
        assert len(steps) >= 5
        assert [s.draft for s in steps if s.draft] == demo.missing_access(person)
    ask = _chat(flow)
    assert "full name" in ask("Employee onboarding")["report"]
    assert "Alex Example" in ask("Alex Example")["report"]
    assert "guide" in ask("I just joined")["report"]
    assert "Microsoft 365" in ask("next")["report"]


def test_wifi_access_only_posts_the_approved_duration(wifi_chat, flow, monkeypatch):
    writes = []
    record = dict(number="INC0123456", sys_id="newid", caller_id="me", state="New", priority="3")

    def api(method, path, **kw):
        if method == "GET":
            return {"result": [] if path.endswith("sys_journal_field") else [dict(record)]}
        assert method == "POST" and path.endswith("/incident")
        writes.append(kw["json"])
        record.update(kw["json"])
        return {"result": dict(record)}

    monkeypatch.setattr(sn, "_api", api)
    monkeypatch.setattr(graph.live, "capture", lambda *a: None)
    wifi_chat("My wifi isn't working")
    wifi_chat("PUNE-ODC-1")
    wifi_chat("temporary")
    preview = wifi_chat("I need it for 2 weeks")
    assert preview["status"] == "needs_approval" and not writes
    result = runner.resume(flow, preview["task_id"], True)["state"]
    assert len(writes) == 1 and result["ticket"]["ref"] == "INC0123456"
    assert "14 days" in writes[0]["description"] and "PUN1-Secure" in writes[0]["description"]
    assert writes[0]["description"] in preview["approval"]["what_changes"]
    assert "3-B-17" not in str(writes)


def test_no_request_for_restricted_or_unknown_policy(wifi_chat, monkeypatch):
    from tools import org_context
    for rule in ("blocked", None):
        monkeypatch.setattr(org_context, "odc_catalogue", lambda: {
            "HYD-ODC-2": {}, "PUNE-ODC-1": {"wifi": {"corporate": ["Secure"], "visiting_staff": rule}}})
        wifi_chat("My wifi is not connecting")
        result = wifi_chat("PUNE-ODC-1")
        assert "local IT desk" in result["report"]
        assert "proposal" not in result and not tickets.all_tickets()


def test_wifi_read_only_and_switch_to_another_task(directory, wifi_chat, monkeypatch):
    monkeypatch.setattr(graph.policy, "is_read_only", lambda: True)
    wifi_chat("wifi not working")
    wifi_chat("Pune")
    assert wifi_chat("permanent")["outcome"] == "refused"
    wifi_chat("Wi-Fi keeps dropping")
    assert "Alex Example" in wifi_chat("show demo profile for Alex Example")["report"]
    assert not tickets.all_tickets()


def test_no_duplicate_or_cross_employee_drafts(directory, flow):
    ask = _chat(flow)
    for status in ("Pending", "Enabled"):
        person = next(p for p in demo.register("Employees") if demo.access(p)["teams"] == status)
        state = ask(f"Does {person['name']} have Teams access?")
        assert status in state["report"] and not any("Draft" in c["label"] for c in state["choices"])
    ask("Does Alex Example have Teams access?")
    draft = ask("raise a ticket for it")
    assert "Nothing sent" in draft["report"] and "Alex Example" in draft["report"]
    assert not tickets.all_tickets()


def test_wifi_remote_checks_are_on_the_laptop(wifi_chat, flow, monkeypatch):
    from tools import org_context
    monkeypatch.setattr(org_context, "environment", lambda: {"kind": "avd"})
    monkeypatch.setattr(graph.policy.ToolRunner, "run", lambda *a, **k: pytest.fail("Remote host check"))
    wifi_chat("My WiFi is not connecting")
    visible = wifi_chat("yes")
    assert "remote desktop" in visible["report"] and "HYD2-Corp" in visible["report"]
    assert "airplane mode" in wifi_chat("no")["report"]
    assert "Connect" in wifi_chat("yes")["report"]
    assert "ticket" in wifi_chat("no")["report"]
    draft = wifi_chat("Prepare a Wi-Fi support ticket")
    assert draft["status"] == "needs_approval" and "HYD2-Corp" in draft["approval"]["what_changes"]
    runner.resume(flow, draft["task_id"], False)
    assert not tickets.all_tickets()
