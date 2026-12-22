"""Safety, behaviour and conversation tests, without Windows changes or live models."""
from datetime import datetime, timedelta

import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent import care, graph, runner, specialists, support
from safety import audit, policy
from tools import org_context, tickets


@pytest.fixture
def workflow(monkeypatch):
    for k in ("JIRA_API_TOKEN", "SERVICENOW_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(specialists, "intake", lambda *a: pytest.fail("unexpected model call"))
    return graph.build_graph(MemorySaver())


def test_exact_chat_filters_and_comment_approval(workflow):
    t = tickets.create_ticket("Old case", "Test")
    tickets.set_status(t["id"], "resolved", "Reconnected cable")
    tickets.create_ticket("Other case", "Test")
    result = runner.start(workflow, "Show my resolved tickets", mode="autopilot")
    assert "Old case" in result["state"]["report"] and "Other case" not in result["state"]["report"]
    status = runner.start(workflow, "status of " + t["ref"])
    assert "Reconnected cable" in status["state"]["report"]
    draft = f"Add to ticket {t['ref']}: I can confirm this works"
    pending = runner.start(workflow, draft, followup="exact")
    assert pending["status"] == "needs_approval" and not tickets.all_tickets()[-1]["work_notes"]
    runner.resume(workflow, pending["task_id"], False)
    assert not tickets.all_tickets()[-1]["work_notes"]
    pending = runner.start(workflow, draft, followup="exact")
    done = runner.resume(workflow, pending["task_id"], True)["state"]
    assert done["outcome"] == "done" and "confirm this works" in tickets.all_tickets()[-1]["work_notes"]


def test_meeting_check_is_read_only(workflow, monkeypatch):
    calls = []

    def check(self, tool, args=None, **kw):
        policy.check_step(self.agent, tool, args or {})
        calls.append(tool)
        if tool == "list_devices":
            return {"ok": True, "devices": [{"name": "Headset", "status": "OK"}]}
        return {"ok": True, "verdict": "stable"}

    monkeypatch.setattr(policy.ToolRunner, "run", check)
    result = runner.start(workflow, "Check meeting readiness")["state"]
    assert calls == ["list_devices", "list_devices", "check_connection_quality"]
    assert "Headset" in result["report"] and "stable" in result["report"] and result["choices"]
    urgent = runner.start(workflow, "My call starts in 5 minutes")["state"]
    assert urgent["choices"][0]["send"] == "Check meeting readiness"


def test_shared_desktop_never_enumerates_changes(workflow, monkeypatch):
    monkeypatch.setattr(org_context, "environment", lambda: {"kind": "avd"})
    monkeypatch.setattr(policy.ToolRunner, "run", lambda *a: pytest.fail("no host history"))
    state = runner.start(workflow, "What changed since yesterday?")["state"]
    assert "remote desktop" in state["report"] and state["choices"]


def test_user_confirmation_leaves_ticket_untouched(workflow):
    t = tickets.create_ticket("Device", "Test")
    result = runner.start(workflow, "That fixed it", history=[{"role": "user", "text": "Camera failed"}])["state"]
    assert "settings and tickets" in result["report"]
    assert tickets.get_ticket(t["ref"])["status"] == "open"


def test_reminders_off_quiet_snoozed_and_cooldown(monkeypatch):
    now = datetime(2026, 6, 10, 10)
    alerts, checks = [], []

    def run(self, name):
        policy.check_step(self.agent, name, {})
        checks.append(name)
        return {"ok": True, "percent": 10, "plugged_in": False, "ram_percent": 95}

    monkeypatch.setattr(policy.ToolRunner, "run", run)
    monkeypatch.setattr(org_context, "environment", lambda: {"kind": "physical"})
    monitor = care.Reminders(lambda text, options: alerts.append(text))
    monitor.check(now)
    care.configure(True)
    monitor.check(now.replace(hour=23))
    care.configure(True, (now + timedelta(hours=4)).timestamp())
    monitor.check(now)
    assert not checks
    care.configure(True)
    monitor.check(now)
    monitor.check(now + timedelta(minutes=5))
    monitor.check(now + timedelta(minutes=10))
    assert len(alerts) == 2 and "battery" in alerts[0] and "Memory" in alerts[1]
    monkeypatch.setattr(org_context, "environment", lambda: {"kind": "remote_desktop"})
    monitor.check(now + timedelta(hours=7))
    assert len(checks) == 9


def test_preference_undo_decline_and_state_drift(workflow, monkeypatch):
    from tools import settings
    key = next(iter(settings._PREFERENCES))
    _, names, on, off = settings._PREFERENCES[key]
    monkeypatch.setattr(audit, "list_tasks", lambda n: [{"agent": "settings", "task_id": "abc"}])
    import json
    result = {"ok": True, "setting": key, "now": "on", "previous_values": {n: off for n in names}}
    monkeypatch.setattr(audit, "task_events", lambda tid: [{"event": "tool_call", "tool": "set_user_preference",
                                                           "detail": json.dumps(result)}])
    monkeypatch.setattr(settings, "_reg", lambda *a: on)
    monkeypatch.setattr(policy.ToolRunner, "run", lambda *a, **kw: pytest.fail("unexpected setting change"))
    assert support.undo_proposal()["steps"][0]["args"]["value"] == "off"
    proposal = runner.start(workflow, "Undo last setting")
    assert proposal["status"] == "needs_approval"
    assert runner.resume(workflow, proposal["task_id"], False)["state"]["outcome"] == "rejected"
    proposal = runner.start(workflow, "Undo last setting")
    monkeypatch.setattr(settings, "_reg", lambda *a: off)
    assert runner.resume(workflow, proposal["task_id"], True)["state"]["outcome"] == "refused"


def test_explicit_draft_requires_approval_and_is_redacted(workflow):
    result = runner.start(workflow, "Raise a ticket for IT: Printer jam password=SuperSecret123", followup="exact")
    assert result["status"] == "needs_approval" and not tickets.all_tickets()
    assert "SuperSecret123" not in str(result["approval"])
    done = runner.resume(workflow, result["task_id"], True)["state"]
    assert "Tobi Hub" in done["report"] and "SuperSecret123" not in str(tickets.all_tickets())


def test_single_image_is_previewed_and_requires_approval(monkeypatch):
    import io
    from PIL import Image
    from agent import llm, visual_help
    image = Image.new("RGBA", (30, 40), (85, 60, 24, 0))
    data = io.BytesIO()
    image.save(data, "PNG")
    preview = visual_help.preview(data.getvalue())
    assert Image.open(io.BytesIO(preview)).getpixel((3, 4)) == (255, 255, 255)
    sent = []
    monkeypatch.setattr(llm, "ask_image", lambda system, txt, jpg, **kw: sent.append(jpg) or "password=SecretPass123")
    monkeypatch.setattr(llm, "provider", lambda: "nvidia")
    monkeypatch.setattr(llm, "fast_model", lambda: "nvidia/nemotron-test")
    with pytest.raises(PermissionError):
        visual_help.explain(preview)
    assert not sent
    assert "SecretPass123" not in visual_help.explain(preview, approved=True)
    assert sent == [preview]
    with pytest.raises(PermissionError):
        visual_help.explain(preview, diagram=True)
    assert "SecretPass123" not in visual_help.explain(preview, approved=True, diagram=True)
    assert sent.pop() == preview
    monkeypatch.setattr(llm, "provider", lambda: "bedrock")
    with pytest.raises(ValueError):
        visual_help.explain(preview, approved=True)
    assert sent == [preview]
