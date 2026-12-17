"""Long chats are remembered (saved to disk and compacted), unclear messages are understood, and "my computer is
slow" gets an explanation of why, with choices."""
import json
import time

import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent import graph as graph_module
from agent import memory, runner, specialists
from agent.llm import ModelError


# --- compaction -----------------------------------------------------------------------------------------------------
def _fill(conv, n, start=0):
    for i in range(start, start + n):
        conv.add("user" if i % 2 == 0 else "assistant", f"message {i}")


def test_compaction_folds_the_oldest_turns_into_a_summary():
    seen = {}

    def summarizer(previous, turns):
        seen["turns"] = [t["text"] for t in turns]
        return "SUMMARY: messages 0 to %d" % (len(turns) - 1)

    conv = memory.Conversation(max_turns=10, keep=4, compact=True, summarizer=summarizer, background=False)
    _fill(conv, 11)
    turns = conv.turns()
    assert turns[0] == {"role": "summary", "text": "SUMMARY: messages 0 to 6"}
    assert [t["text"] for t in turns[1:]] == ["message 7", "message 8", "message 9", "message 10"]
    assert seen["turns"][0] == "message 0" and len(seen["turns"]) == 7


def test_the_summary_is_carried_into_the_next_compaction():
    calls = []

    def summarizer(previous, turns):
        calls.append(previous)
        return f"S{len(calls)}"

    conv = memory.Conversation(max_turns=6, keep=2, compact=True, summarizer=summarizer, background=False)
    _fill(conv, 7)
    _fill(conv, 5, start=7)
    assert calls == ["", "S1"]
    assert conv.turns()[0]["text"] == "S2"


def test_compaction_without_the_model_keeps_what_the_user_asked():
    def broken(previous, turns):
        raise ModelError("offline")

    conv = memory.Conversation(max_turns=4, keep=2, compact=True, summarizer=broken, background=False)
    conv.add("user", "my printer on floor 3 is offline")
    conv.add("assistant", "I restarted the spooler.")
    conv.add("user", "thanks, now outlook is slow")
    conv.add("assistant", "Outlook uses 1.2 GB.")
    conv.add("user", "close it")
    summary = conv.turns()[0]
    assert summary["role"] == "summary" and "printer on floor 3" in summary["text"]


def test_without_compaction_the_oldest_turns_are_dropped():
    conv = memory.Conversation(max_turns=3)
    _fill(conv, 5)
    assert [t["text"] for t in conv.turns()] == ["message 2", "message 3", "message 4"]


def test_the_default_keeps_thirty_messages():
    assert memory.MAX_TURNS == 30


# --- saved to disk --------------------------------------------------------------------------------------------------
def test_the_chat_is_saved_and_loaded_back(tmp_path):
    path = tmp_path / "chat.json"
    conv = memory.Conversation(path=path)
    conv.add("user", "my vpn drops every hour, password: Hunter2Secret!")
    conv.add("assistant", "Your VPN client is version 4.1.")
    assert "Hunter2Secret" not in path.read_text(encoding="utf-8")
    again = memory.Conversation(path=path)
    assert [t["role"] for t in again.turns()] == ["user", "assistant"]
    assert again.turns()[1]["text"] == "Your VPN client is version 4.1."
    again.clear()
    assert not path.exists() and memory.Conversation(path=path).turns() == []


def test_chat_save_retries_a_windows_sharing_violation(tmp_path, monkeypatch):
    path = tmp_path / "chat.json"
    conv = memory.Conversation(path=path)
    conv.add("user", "I need help")
    replace = memory.os.replace
    attempts = []

    def locked_once(source, target):
        attempts.append(target)
        if len(attempts) == 1:
            raise PermissionError("file in use")
        return replace(source, target)

    monkeypatch.setattr(memory.os, "replace", locked_once)
    conv.add("assistant", "I can help. password=SensitiveTest123")
    assert len(attempts) >= 2 and not list(tmp_path.glob("*.tmp"))
    assert "SensitiveTest123" not in path.read_text(encoding="utf-8")
    assert memory.Conversation(path=path).turns() == conv.turns()


def test_clear_during_compaction_does_not_bring_back_the_old_chat(tmp_path):
    path = tmp_path / "chat.json"

    def summary(previous, turns):
        conv.clear()
        return "old conversation"

    conv = memory.Conversation(max_turns=2, path=path, compact=True, summarizer=summary, background=False)
    _fill(conv, 3)
    assert conv.turns() == [] and not path.exists()


def test_an_old_saved_chat_is_not_loaded(tmp_path):
    path = tmp_path / "chat.json"
    path.write_text(json.dumps({"saved_at": time.time() - 3 * 86400, "summary": "old",
                                "turns": [{"role": "user", "text": "hi"}]}), encoding="utf-8")
    assert memory.Conversation(path=path).turns() == []


def test_a_damaged_file_starts_a_fresh_chat(tmp_path):
    path = tmp_path / "chat.json"
    path.write_text("{not json", encoding="utf-8")
    assert memory.Conversation(path=path).turns() == []


def test_the_prompt_text_puts_the_summary_first_and_keeps_the_newest_turns():
    history = [{"role": "summary", "text": "The user is on floor 3 of HYD-ODC-2."}] + [
        {"role": "user" if i % 2 == 0 else "assistant", "text": f"turn {i} " + "x" * 200} for i in range(40)]
    text = memory.as_text(history, limit=1500)
    assert text.startswith("CONVERSATION SO FAR") and "floor 3" in text
    assert "turn 39" in text and "turn 0 " not in text and len(text) <= 1500


# --- understanding --------------------------------------------------------------------------------------------------
def test_an_unclear_message_is_understood_and_restated(monkeypatch):
    monkeypatch.setattr("agent.llm.ask_json", lambda system, user, validate: validate(
        {"request": "My computer is slow when Chrome and Teams are open.",
         "restated": "So your computer slows down whenever Chrome and Teams are open.", "ask": ""}))
    got = memory.understand("pc sooo slow wen chrome n teams open")
    assert got["request"] == "My computer is slow when Chrome and Teams are open."
    assert got["restated"].startswith("So your computer")


def test_a_clear_message_gets_no_restatement(monkeypatch):
    monkeypatch.setattr("agent.llm.ask_json", lambda system, user, validate: validate(
        {"request": "My printer is not printing.", "restated": "So your printer isn't printing.", "ask": ""}))
    assert memory.understand("my printer is not printing")["restated"] == ""


def test_understanding_never_breaks_a_request(monkeypatch):
    def broken(*a, **k):
        raise ModelError("offline")

    monkeypatch.setattr("agent.llm.ask_json", broken)
    assert memory.understand("pc v slow") == {"request": "pc v slow", "restated": "", "ask": ""}


@pytest.mark.parametrize("text, plain", [("hi tobi", True), ("thank you so much", True), ("ok", True),
                                         ("hi my outlook is stuck", False)])
def test_greetings_skip_the_understanding_call(text, plain):
    assert memory.is_plain(text) is plain


def _understanding_on(monkeypatch, result):
    monkeypatch.delenv("IT_BUDDY_NO_UNDERSTAND", raising=False)
    called = []
    monkeypatch.setattr(memory, "understand", lambda request, history=None, force=False: called.append(request) or result)
    return called


def test_the_reply_starts_with_what_tobi_understood(monkeypatch):
    _understanding_on(monkeypatch, {"request": "Which apps are using the most memory?",
                                    "restated": "You'd like to know which apps are eating your memory.", "ask": ""})
    routed = {}
    monkeypatch.setattr(graph_module.router, "route", lambda request: routed.setdefault("r", request) and
                        {"agent": "performance", "question": ""})
    monkeypatch.setattr(graph_module, "_diagnose", lambda state, domain: {
        "diagnostics": {}, "outcome": "no_action", "proposal": {"diagnosis": "Chrome uses 2.1 GB.", "fix": None}})
    state = runner.start(graph_module.build_graph(MemorySaver()), "wat apps eatin my ram")["state"]
    assert routed["r"] == "Which apps are using the most memory?"
    assert state["report"].startswith("You'd like to know which apps are eating your memory.\n\nChrome uses 2.1 GB.")
    assert state["original_request"] == "wat apps eatin my ram"


def test_a_message_too_vague_to_act_on_gets_one_question(monkeypatch):
    _understanding_on(monkeypatch, {"request": "it's not working", "restated": "",
                                    "ask": "Which of these isn't working?\n1. The internet\n2. An app\n3. The printer"})
    monkeypatch.setattr(graph_module.router, "route", lambda request: pytest.fail("must not route a guess"))
    state = runner.start(graph_module.build_graph(MemorySaver()), "its not working")["state"]
    assert state["outcome"] == "chat"
    assert [c["label"] for c in state["choices"]] == ["The internet", "An app", "The printer"]


def test_clear_commands_and_greetings_stay_instant(monkeypatch):
    called = _understanding_on(monkeypatch, {"request": "x", "restated": "", "ask": ""})
    monkeypatch.setattr(graph_module.specialists, "chat_reply", lambda request, history=None: "Hi!")
    graph = graph_module.build_graph(MemorySaver())
    runner.start(graph, "hi tobi")
    monkeypatch.setattr(graph_module.router, "route", lambda request: {"agent": "none", "question": ""})
    runner.start(graph, "show my tickets", followup="exact")
    assert called == []


# --- "my computer is slow" ------------------------------------------------------------------------------------------
HEALTH = {"ok": True, "cpu_percent": 35, "ram_percent": 91, "ram_used_gb": 14.5, "ram_total_gb": 15.9, "uptime_hours": 250}
PROCS = {"ok": True, "top_apps": [
    {"name": "chrome.exe", "processes": 24, "memory_mb": 3100, "cpu_percent": 12.0, "pid": 101, "closable": True},
    {"name": "ms-teams.exe", "processes": 6, "memory_mb": 1400, "cpu_percent": 3.0, "pid": 202, "closable": True},
    {"name": "svchost.exe", "processes": 90, "memory_mb": 1600, "cpu_percent": 1.0, "pid": 303, "closable": False},
    {"name": "notepad.exe", "processes": 1, "memory_mb": 20, "cpu_percent": 0.0, "pid": 404, "closable": True}]}
REBOOT = {"ok": True, "restart_pending": True, "days_since_last_restart": 10.4}
DISKS = {"ok": True, "drives": [{"drive": "C:", "total_gb": 237, "free_gb": 9.5, "used_percent": 96}]}


@pytest.mark.parametrize("text, slow", [
    ("my computer is slow", True), ("laptop keeps hanging", True), ("everything freezes when teams is open", True),
    ("my pc is getting really hot", True), ("how much ram do I have", False), ("close chrome.exe (PID 12)", False),
    ("which apps are running", False)])
def test_slowness_is_recognised(text, slow):
    assert specialists.is_slowness(text) is slow


def test_the_findings_name_the_heavy_apps_and_the_reasons():
    f = specialists.slowness_findings(HEALTH, PROCS, REBOOT, DISKS)
    assert [a["app"] for a in f["heavy_apps"]] == ["Chrome", "Teams", "Windows background services"]
    assert f["under_load_now"] is True
    assert any("91% full" in p for p in f["pressure"]) and any("10.4 days" in p for p in f["pressure"])
    assert any("C: drive is 96% full" in p for p in f["pressure"])


def test_the_choices_offer_only_apps_that_may_be_closed():
    f = specialists.slowness_findings(HEALTH, PROCS, REBOOT, DISKS)
    picks = specialists.slowness_choices(f)
    assert [c["label"] for c in picks] == ["Close Chrome", "Close Teams", "Free up disk space", "Open Task Manager"]
    assert picks[0]["send"] == "Close chrome.exe (PID 101)" and "24 processes" in picks[0]["hint"]


def test_without_the_model_the_explanation_still_reasons(monkeypatch):
    def broken(*a, **k):
        raise ModelError("offline")

    monkeypatch.setattr(specialists, "ask_json", broken)
    text = specialists.explain_slowness("my computer is slow", specialists.slowness_findings(HEALTH, PROCS, REBOOT, DISKS))
    assert text.startswith("Yes, I can see why it feels slow") and "**Chrome** (3.0 GB, 12% CPU)" in text
    assert text.rstrip().endswith("?")


def test_a_quiet_computer_is_described_honestly(monkeypatch):
    def broken(*a, **k):
        raise ModelError("offline")

    monkeypatch.setattr(specialists, "ask_json", broken)
    quiet = {**HEALTH, "cpu_percent": 4, "ram_percent": 40}
    text = specialists.explain_slowness("slow", specialists.slowness_findings(quiet, PROCS, {"ok": True}, {"ok": True}))
    assert text.startswith("Right now your computer isn't under heavy load")


def test_slow_computer_runs_the_checks_and_answers_with_choices(monkeypatch):
    results = {"get_system_health": HEALTH, "get_running_processes": PROCS, "check_pending_reboot": REBOOT,
               "get_disk_usage": DISKS}
    ran = []
    monkeypatch.setattr(graph_module, "_run", lambda r, tool, args=None, approved=False, label="":
                        ran.append(tool) or results[tool])
    monkeypatch.setattr(graph_module.router, "route", lambda request: {"agent": "performance", "question": ""})
    monkeypatch.setattr(specialists, "ask_json", lambda system, user, validate: validate(
        {"answer": "Yes, I can see why: **Chrome** is using 3.0 GB. Want me to close it?"}))
    state = runner.start(graph_module.build_graph(MemorySaver()), "my laptop is so slow")["state"]
    assert ran == ["get_system_health", "get_running_processes", "check_pending_reboot", "get_disk_usage"]
    assert state["outcome"] == "no_action" and state["report"].startswith("Yes, I can see why")
    assert [c["label"] for c in state["choices"]][:2] == ["Close Chrome", "Close Teams"]


def test_tobis_own_window_is_never_offered_for_closing():
    import os
    from tools import performance
    assert performance.protection_reason(os.getpid()) == "it is part of Tobi itself"
