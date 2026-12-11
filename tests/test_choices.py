"""Suggestions in a reply come back as clickable options, and a click really does that task."""
import os

import psutil
import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent import choices, memory, runner, specialists
from agent import graph as graph_module
from agent.router import fast_route
from agent.specialists import COMPUTER_USE
from tools import pdfprint


def _graph_with(monkeypatch, agent, proposal):
    monkeypatch.setattr(graph_module.router, "route", lambda request: {"agent": agent, "question": ""})
    monkeypatch.setattr(graph_module, "_diagnose", lambda state, domain: {"diagnostics": {}, "proposal": proposal})
    return graph_module.build_graph(MemorySaver())


def _fix(tool):
    return {"diagnosis": "Something is using a lot of space.", "fix": tool, "reason": "", "risk": 1, "summary": "Do the fix",
            "what_changes": "x", "steps": [{"tool": tool, "args": {}, "label": "Do the fix"}]}


def _decline(monkeypatch, agent, tool, request):
    monkeypatch.setattr(graph_module.policy, "check_step", lambda domain, tool, args: args)
    graph = _graph_with(monkeypatch, agent, _fix(tool))
    first = runner.start(graph, request)
    return runner.resume(graph, first["task_id"], False)["state"]


def test_after_no_the_other_options_are_buttons(monkeypatch):
    monkeypatch.setattr(specialists, "is_slowness", lambda request: False)     # the plain diagnose-and-fix path
    state = _decline(monkeypatch, "performance", "close_process", "my computer is very slow")
    labels = [c["label"] for c in state["choices"]]
    assert labels == ["See what uses memory", "Open Task Manager", "Raise a ticket"]
    assert state["chat_text"] == "Okay, I'll leave it as it is, nothing was changed. Here's what I can do instead:"
    assert "- Raise a ticket" in state["report"]                    # screens without buttons still read them
    assert state["choices"][-1]["send"] == "Raise a ticket for IT about this: my computer is very slow"


def test_the_declined_action_is_not_offered_again(monkeypatch):
    state = _decline(monkeypatch, "storage", "empty_recycle_bin", "my disk is full")
    assert "Empty the Recycle Bin" not in [c["label"] for c in state["choices"]]


@pytest.mark.parametrize("agent", ["performance", "storage", "network", "devices"])
def test_every_option_is_something_tobi_can_do(agent):
    for option in choices.after_no(agent, {"fix": "x"}, "it broke"):
        pick = COMPUTER_USE.quick_pick(option["send"])
        if "settings" in option["send"]:
            assert pick["task"] == "open_settings", option          # the Settings page, not a web search
        if option["send"].startswith("Raise a ticket"):
            assert fast_route(option["send"])["agent"] == "it_request"


@pytest.mark.parametrize("text, page", [("open storage settings", "storage"), ("open wi-fi settings", "wifi"),
                                        ("can you open the printer settings?", "printers"),
                                        ("open my sound settings", "sound"),
                                        ("Open Windows Settings", "home"), ("open settings", "home"),
                                        ("open windows update settings", "windows_update"),
                                        ("open windows sound settings", "sound")])
def test_open_settings_means_the_windows_page(text, page):
    assert COMPUTER_USE.quick_pick(text) == {"task": "open_settings", "page": page, "reason": ""}


@pytest.mark.parametrize("text", ["Raise a ticket for IT about this: I cannot delete a file", "Show my tickets",
                                  "What is the status of ticket ITB-0003?"])
def test_ticket_buttons_go_to_the_ticket_desk(text):
    assert fast_route(text)["agent"] == "it_request"


def test_an_access_request_still_goes_to_the_workplace_agent():
    assert fast_route("Raise a request for access to the ODC 2 printers because of a project")["agent"] == "workplace"


def test_the_password_question_becomes_three_buttons():
    shown, options = choices.from_question(COMPUTER_USE.PASSWORD_QUESTION)
    assert shown == "Quick check so I send you to the right place. Which one do you mean?"
    tasks = [COMPUTER_USE.quick_pick(o["send"])["task"] for o in options]
    assert tasks == ["password_reset", "hello_sign_in", "password_reset"] and all(o["followup"] == "exact" for o in options)


def test_a_models_question_becomes_buttons_even_with_a_note_after_it():
    shown, options = choices.from_question("Do you mean:\n\n1. Your Wi-Fi\n2. Your VPN\n\n_General guidance._")
    assert [o["label"] for o in options] == ["Your Wi-Fi", "Your VPN"] and options[0]["followup"] == "choice"
    assert shown == "Do you mean:\n\n_General guidance._"


@pytest.mark.parametrize("text", [
    "Here are the steps:\n1. Open Settings\n2. Choose Network",
    "Shall I explain? Do this:\n1. Click Start\n2. Select Settings",
    "To connect:\n1. The VPN app\n2. Your work account",
    "Which one?\n1. Only one option",
    "Which printer do you want?\nSome text in between.\n\nSteps\n1. First\n2. Second"])
def test_how_to_steps_are_never_turned_into_buttons(text):
    assert choices.from_question(text) == (text, [])


def test_which_file_gives_one_button_per_file(tmp_path, monkeypatch):
    for folder in ("a", "b"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "RAGAS.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(pdfprint, "_folders", lambda: [tmp_path])
    monkeypatch.setattr(pdfprint, "_search_roots", lambda: [(tmp_path, 2)])
    plan = COMPUTER_USE.plan_delete_file({"file": "RAGAS"})
    assert sorted(c["label"] for c in plan["choices"]) == ["RAGAS.txt (a)", "RAGAS.txt (b)"]
    clicked = COMPUTER_USE.quick_pick(plan["choices"][0]["send"])       # the click names exactly that file
    again = COMPUTER_USE.plan_delete_file(clicked)
    assert clicked["task"] == "delete_file" and again["fix"] and again["deleted_path"] == clicked["file"]


def test_an_opened_ticket_offers_its_status():
    options = choices.for_outcome({"ticket": {"ref": "ITB-0007"}, "request": "x"}, "escalated", "Opened.")
    assert options[0]["send"] == "What is the status of ticket ITB-0007?"


def test_an_answer_that_offers_a_ticket_gets_the_button():
    labels = [c["label"] for c in choices.for_outcome({"request": "x"}, "no_action", "If it stays, ask me to raise a ticket.")]
    assert labels == ["Raise a ticket"]
    assert choices.for_outcome({"request": "x"}, "no_action", "Your disk is fine.") == []


def test_the_printer_access_answer_lets_the_user_add_a_reason():
    out = specialists.access_proposal({"access": "request_required", "target_name": "ODC 2", "how_to_request": ["Ask IT"]})
    assert out["choices"][0]["fill"].endswith("because ") and out["choices"][1]["send"] == "Which printer should I use?"


@pytest.mark.parametrize("followup, rewritten", [("exact", False), ("choice", True)])
def test_a_clicked_option_is_understood_the_right_way(monkeypatch, followup, rewritten):
    asked = []
    monkeypatch.setattr(memory, "understand", lambda request, history, force=False: asked.append(force) or {"request": request})
    monkeypatch.setattr(graph_module.router, "route", lambda request: {"agent": "none", "question": ""})
    monkeypatch.setattr(specialists, "chat_reply", lambda request, history=None: "Sure.")
    graph = graph_module.build_graph(MemorySaver())
    history = [{"role": "assistant", "text": "Which one?"}]
    runner.start(graph, "Open the Wi-Fi one", history=history, followup=followup)
    assert asked == ([True] if rewritten else [])


def test_an_offer_to_close_apps_gets_one_button_per_closable_app():
    rows = [{"name": "chrome.exe", "pid": 11, "memory_mb": 900, "closable": True},
            {"name": "chrome.exe", "pid": 12, "memory_mb": 500, "closable": True},
            {"name": "explorer.exe", "pid": 13, "memory_mb": 400, "closable": False},
            {"name": "teams.exe", "pid": 14, "memory_mb": 300, "closable": True}]
    state = {"request": "x", "diagnostics": {"get_running_processes": {"top_by_memory": rows}}}
    text = "chrome.exe uses the most. If you'd like to close one of them, just let me know."
    assert [c["send"] for c in choices.for_outcome(state, "no_action", text)] == [
        "Close chrome.exe (PID 11)", "Close teams.exe (PID 14)"]
    assert choices.for_outcome(state, "no_action", "chrome.exe uses the most memory.") == []


def test_the_close_button_closes_exactly_that_process():
    me = psutil.Process(os.getpid())
    request = f"Close {me.name()} (PID {me.pid})"
    assert fast_route(request)["agent"] == "performance"
    plan = specialists.close_proposal(*specialists.close_target(request))
    assert plan["fix"] == "close_process" and plan["steps"][0]["args"] == {"pid": me.pid}
    assert specialists.close_proposal("not-this.exe", me.pid)["fix"] is None
