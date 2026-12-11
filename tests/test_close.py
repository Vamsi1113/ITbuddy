"""Tobi closes what it can open: app windows (like clicking X), browser tabs (Ctrl+W), and background apps."""
import subprocess
import sys
import time

import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent import graph as graph_module
from agent import runner
from agent.specialists import COMPUTER_USE
from tools import windows

FAKE = [{"hwnd": 11, "title": "Task Manager", "pid": 501, "process": "Taskmgr.exe"},
        {"hwnd": 12, "title": "Settings", "pid": 502, "process": "ApplicationFrameHost.exe"},
        {"hwnd": 13, "title": "YouTube - Google Chrome", "pid": 503, "process": "chrome.exe"}]


@pytest.fixture
def screen(monkeypatch):
    monkeypatch.setattr(windows, "open_windows", lambda: [dict(w) for w in FAKE])
    monkeypatch.setattr(windows, "is_admin_window", lambda w: w["process"] == "Taskmgr.exe")


@pytest.mark.parametrize("text, name, what", [
    ("close the task manager itself", "task manager", "app"),
    ("u only close the task magaer app", "task magaer", "app"),
    ("can u close settings by urself", "settings", "app"),
    ("quit msword", "word", "app"),
    ("close the youtube tab in chrome", "chrome", "tab"),
    ("close this tab", "browser", "tab"),
])
def test_close_requests_are_recognised(screen, text, name, what):
    pick = COMPUTER_USE.quick_pick(text)
    assert pick["task"] == "close_app" and pick["name"] == name and pick["what"] == what


@pytest.mark.parametrize("text", ["close it", "close my ticket ITB-0003", "stop guiding", "close chrome.exe (PID 12)",
                                  "close the printer queue", "I closed the window", "close the vpn connection"])
def test_other_closes_are_not_window_closes(screen, text):
    pick = COMPUTER_USE.quick_pick(text)
    assert not pick or pick["task"] != "close_app"


def test_typos_still_find_the_window(screen):
    assert [w["title"] for w in windows.find("task magaer")] == ["Task Manager"]
    assert [w["title"] for w in windows.find("settings")] == ["Settings"]
    assert windows.find("excel") == []


def test_an_admin_window_warns_about_the_windows_prompt(screen):
    p = COMPUTER_USE.plan_close_app({"name": "task manager", "what": "app"})
    assert p["summary"] == "Close Task Manager" and "UAC" in p["what_changes"]
    assert p["steps"] == [{"tool": "close_window", "args": {"name": "task manager", "what": "app"}, "label": "Close Task Manager"}]


def test_nothing_open_means_nothing_to_close(screen):
    p = COMPUTER_USE.plan_close_app({"name": "excel", "what": "app"})
    assert p["fix"] is None and "isn't open" in p["diagnosis"]


def test_a_tab_is_closed_with_its_own_plan(screen):
    p = COMPUTER_USE.plan_close_app({"name": "chrome", "what": "tab", "tab": "youtube"})
    assert p["summary"] == "Close the youtube tab in Chrome"
    assert p["steps"][0]["args"] == {"name": "chrome", "what": "tab", "tab": "youtube"}


def test_closing_goes_through_the_approval_card_then_closes(monkeypatch, screen):
    closed = []
    monkeypatch.setattr(graph_module.policy, "check_step", lambda domain, tool, args: args)
    monkeypatch.setattr(graph_module, "_run", lambda r, tool, args=None, approved=False, label="":
                        closed.append((tool, args, approved)) or {"ok": True, "closed": ["Settings"]})
    graph = graph_module.build_graph(MemorySaver())
    first = runner.start(graph, "close settings")
    assert first["status"] == "needs_approval" and first["approval"]["summary"] == "Close Settings"
    assert closed == []                                    # nothing happens before the OK
    state = runner.resume(graph, first["task_id"], True)["state"]
    assert closed == [("close_window", {"name": "settings", "what": "app"}, True)]
    assert state["outcome"] == "done"


TK = "import tkinter as t; r = t.Tk(); r.title('TobiCloseTest window'); r.after(30000, r.destroy); r.mainloop()"


def test_a_real_window_closes_like_clicking_x():
    child = subprocess.Popen([sys.executable, "-c", TK])
    try:
        deadline = time.monotonic() + 10
        while not windows.find("TobiCloseTest") and time.monotonic() < deadline:
            time.sleep(0.2)
        assert windows.find("TobiCloseTest"), "the test window did not appear"
        out = windows.close_window("TobiCloseTest")
        assert out["ok"] is True and out["closed"] == ["TobiCloseTest window"]
        assert child.wait(timeout=5) == 0                  # the app closed itself, nothing was killed
    finally:
        if child.poll() is None:
            child.kill()


def test_tobis_own_windows_are_never_listed():
    titles = {w["title"].lower() for w in windows.open_windows()}
    assert "tobi" not in titles and "tobi pet" not in titles
