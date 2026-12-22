"""Primary Calendar + local reminders. Fake Google, isolated storage, no browser or notifications."""
from datetime import datetime, timedelta, timezone
import time
from urllib.parse import parse_qs, urlparse

import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent import graph, meetings, runner
from agent.meeting_reminders import MeetingReminders
from connectors import gcal, gdrive
from safety import audit, policy
from tools import tickets

LINK = "https://meet.google.com/abc-defg-hij"


def row(minutes=5, **changes):
    start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=minutes)
    return dict({"start": {"dateTime": start.isoformat()}, "end": {"dateTime": (start+timedelta(hours=1)).isoformat()},
                 "id": "e1", "summary": "Release review", "hangoutLink": LINK}, **changes)


@pytest.fixture
def calendar(monkeypatch):
    monkeypatch.setattr(gcal, "ensure", lambda _: None)
    monkeypatch.setattr(gcal, "_access", lambda: ("test", "fake"))
    rows = [row()]

    class Reply:
        status_code = 200

        def json(self):
            return {"items": rows}

    def get(url, **kw):
        assert url == gcal.URL and kw["allow_redirects"] is False
        assert "description" not in kw["params"]["fields"]
        return Reply()
    monkeypatch.setattr(gcal.requests, "get", get)
    return rows


@pytest.fixture
def chat():
    workflow = graph.build_graph(MemorySaver())
    previous = None

    def ask(text):
        nonlocal previous
        result = runner.start(workflow, text, journey=previous, mode="autopilot")
        previous = result.get("state", {}).get("journey")
        return result
    return workflow, ask


def test_event_and_approved_alert(calendar, chat):
    workflow, ask = chat
    response = ask("I have a meet in 5 minutes")
    state = response["state"]
    assert "Release review" in state["report"] and LINK in state["report"] and "UTC" in state["report"]
    assert "Release review" not in str(audit.task_events(response["task_id"]))
    assert LINK not in str(workflow.get_state({"configurable": {"thread_id": response["task_id"]}}).values)
    card = ask(state["choices"][0]["send"])
    assert card["status"] == "needs_approval" and "Release review" in card["approval"]["what_changes"]
    assert not (gcal.DIR / "reminders.db").exists()
    done = runner.resume(workflow, card["task_id"], True)["state"]
    assert "reminder is set" in done["report"]
    notices = []
    worker = MeetingReminders(notices.append)
    start = datetime.fromisoformat(calendar[0]["start"]["dateTime"]).timestamp()
    worker.check(start-1)
    assert not notices
    worker.check(start)
    worker.check(start+1)
    assert len(notices) == 1 and LINK in notices[0] and "Release review" in notices[0]
    assert not tickets.all_tickets()


def test_decline_and_ambiguous(calendar, chat):
    workflow, ask = chat
    # Both fixtures must start at the same instant, even across a clock tick.
    calendar.append(dict(calendar[0], id="second", summary="Second event"))
    state = ask("I have a meeting in 5 minutes")["state"]
    assert "Which meeting" in state["report"]
    assert "Which meeting" in ask("yes")["state"]["report"]
    assert "Second event" in ask("Show meeting 2")["state"]["report"]
    card = ask("yes")
    assert "Second event" in card["approval"]["what_changes"]
    runner.resume(workflow, card["task_id"], False)
    assert not (gcal.DIR / "reminders.db").exists()


def test_private_titles_and_links(calendar, chat):
    _, ask = chat
    calendar[:] = [row(status="cancelled"), row(attendees=[{"self": True, "responseStatus": "declined"}]),
                   row(start={"date": "2026-12-21"}), row(eventType="workingLocation")]
    assert "no current" in ask("Check my calendar")["state"]["report"]
    calendar.append(row(summary="[Join](https://fake.test)", hangoutLink="https://meet.google.com.evil/abc-defg-hij"))
    report = ask("When is my next meeting?")["state"]["report"]
    assert "https:" not in report and "no Google Meet link" in report
    calendar[-1]["conferenceData"] = {"entryPoints": [{"entryPointType": "video", "uri": LINK+"?authuser=0"}]}
    report = ask("what's on my calendar")["state"]["report"]
    assert LINK in report and "authuser" not in report


def test_changed_before_approval_and_read_only(calendar, chat, monkeypatch):
    workflow, ask = chat
    ask("I have a meet in 5 minutes")
    card = ask("yes")
    calendar[0] = row(minutes=40)
    done = runner.resume(workflow, card["task_id"], True)["state"]
    assert "couldn’t confirm" in done["report"]
    assert "don’t see" in ask("I have a meet in 5 minutes")["state"]["report"]
    monkeypatch.setattr(policy, "is_read_only", lambda: True)
    assert ask("remind me 5 minutes before")["state"]["outcome"] == "refused"
    assert not (gcal.DIR / "reminders.db").exists()


def test_cancelled_at_delivery(calendar, chat):
    workflow, ask = chat
    ask("When is my next meeting?")
    card = ask("yes")
    runner.resume(workflow, card["task_id"], True)
    calendar.clear()
    notices = []
    MeetingReminders(notices.append).check(time.time()+301)
    assert notices and LINK not in notices[0]


def test_connect_is_approved_and_separate(monkeypatch, chat):
    workflow, ask = chat
    monkeypatch.setattr(gcal, "ensure", lambda _: None)
    opened = []
    monkeypatch.setattr(gdrive.os, "startfile", opened.append)
    response = ask("I have a meet in 5 minutes")["state"]
    assert "read-only" in response["report"]
    card = ask("Connect Google Calendar")
    assert card["status"] == "needs_approval" and not opened
    assert "Google tab" in runner.resume(workflow, card["task_id"], True)["state"]["report"]
    assert parse_qs(urlparse(opened[0]).query)["scope"] == [gcal.SCOPE]
    assert not gdrive._session.get("pending")
    gcal._session["pending"]["error"] = "test finished"


def test_setup_does_not_replace_troubleshooting():
    for q in ("check meeting readiness", "my meeting audio isn't working", "can't join my meeting",
              "teams camera problem", "create a calendar event", "how do i join my meeting"):
        assert not meetings.intent(q)


def test_calendar_callback_and_refresh_are_isolated(monkeypatch):
    import urllib.request
    opened = []
    monkeypatch.setattr(gcal, "ensure", lambda _: None)
    monkeypatch.setattr(gdrive.os, "startfile", opened.append)
    monkeypatch.setenv("GOOGLE_CALENDAR_CLIENT_ID", "calendar-test")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "drive-test")
    grants = []

    def exchange(data, *, client):
        assert client == "GOOGLE_CALENDAR"
        grants.append(data["grant_type"])
        return dict(scope=gcal.SCOPE, access_token="short", refresh_token="fake-calendar-refresh")

    monkeypatch.setattr(gdrive, "_token_call", exchange)
    assert gcal.calendar_connect()["ok"]
    assert parse_qs(urlparse(opened[0]).query)["client_id"] == ["calendar-test"]
    pending = gcal._session["pending"]
    callback = pending["redirect"] + "/?state=" + pending["state"] + "&code=example"
    assert b"Google Calendar is connected" in urllib.request.urlopen(callback, timeout=4).read()
    assert not gdrive._session and not gdrive._TOKEN_FILE.exists()
    assert b"fake-calendar-refresh" not in (gcal.DIR / "token.bin").read_bytes()
    gcal._session.clear()
    assert gcal._access()[1] == "short"
    assert grants == ["authorization_code", "refresh_token"]


def test_desktop_alert_opens_chat_and_keeps_join_link(monkeypatch):
    import winsound
    from desktop.bridge import Api
    calls = []
    bridge = Api.__new__(Api)
    bridge._visible = False
    bridge._push = lambda **event: calls.append(event)
    bridge._note_unread = lambda: None
    bridge.show_chat = lambda: calls.append("opened")
    monkeypatch.setattr(winsound, "MessageBeep", lambda: calls.append("sound"))
    bridge._meeting_notice(f"[Join Google Meet]({LINK})")
    assert calls[0]["meeting"] and LINK in calls[0]["text"]
    assert calls[1:] == ["sound", "opened"]


def test_early_reminder_deduplicated_and_offline(calendar, chat, monkeypatch):
    calendar[:] = [row(20)]
    workflow, ask = chat
    for _ in range(2):
        ask("When is my next meeting?")
        card = ask("5 minutes before")
        runner.resume(workflow, card["task_id"], True)
    monkeypatch.setattr(gcal, "_events", lambda: {"ok": False})
    notices = []
    MeetingReminders(notices.append).check(time.time()+901)
    assert len(notices) == 1 and "couldn’t recheck" in notices[0] and LINK not in notices[0]
