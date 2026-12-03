"""Guide mode: after a page opens, Tobi reads it as text and tells the user each next step."""
import itertools
import types
import threading
import time

import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent import graph as graph_module
from agent import guide, runner
from agent.specialists import COMPUTER_USE
from tools import screen


def page(*lines, title="Microsoft Online Password Reset - Google Chrome"):
    items = []
    for n, line in enumerate(lines):
        kind, _, name = line.partition(": ")
        state = "empty" if kind in ("field", "password field") else ""
        items.append({"kind": kind, "name": name, "state": state, "focused": False, "rect": [10, 10 + 30 * n, 200, 24]})
    return {"ok": True, "title": title, "items": items, "truncated": False}


WHO = page("text: Get back into your account", "text: Who are you?", "field: Email or Username", "button: Next")
METHOD = page("text: verification step 1 > choose a new password", "option: Text my mobile phone", "option: Call my mobile phone")
CODE = page("text: We've sent you a text message containing a verification code", "field: Enter your verification code", "button: Next")
NEW = page("text: Choose a new password", "password field: Enter new password", "password field: Confirm new password", "button: Finish")
DONE = page("text: Your password has been reset")
NOPE = page("text: You can't reset your own password because it isn't enabled for your account. Contact your admin.")


@pytest.mark.parametrize("screen_, words", [(WHO, "Email or Username"), (CODE, "verification code"),
                                             (NEW, "new password"), (METHOD, "Text my mobile phone")])
def test_the_reset_page_steps_are_known(screen_, words):
    step = guide.playbook_step("password_reset", screen_)
    assert words in step["say"] and not step["done"]


def test_the_playbook_points_at_the_field_to_fill():
    assert guide.playbook_step("password_reset", WHO)["target"]["name"] == "Email or Username"
    assert guide.playbook_step("password_reset", NEW)["target"]["kind"] == "password field"


def test_success_and_dead_ends_are_recognised():
    assert guide.playbook_step("password_reset", DONE)["done"]
    assert guide.playbook_step("password_reset", NOPE)["blocked"]
    assert guide.playbook_step("password_reset", page("text: Something else entirely")) is None
    assert guide.playbook_step("settings", WHO) is None


def test_text_sent_to_the_model_hides_emails_and_never_has_field_values():
    s = page("text: Signed in as jane.doe@contoso.com", "password field: Password")
    s["items"][1]["state"] = "filled"
    text = screen.as_text(s, private=True)
    assert "jane.doe" not in text and "[email]" in text and "password field: Password [filled]" in text


def test_unknown_pages_ask_the_model(monkeypatch):
    seen = {}

    def fake(system, user, validate, model=None):
        seen["user"], seen["model"] = user, model
        return validate({"say": "Click **PIN (Windows Hello)**.", "target": 2, "done": False})
    monkeypatch.setattr("agent.llm.ask_json", fake)
    s = page("text: Ways to sign in", "list item: PIN (Windows Hello)", title="Settings")
    step = guide.model_step("change my PIN", s, [])
    assert step["target"]["name"] == "PIN (Windows Hello)" and "USER'S GOAL: change my PIN" in seen["user"]
    assert seen["model"]                                    # the fast model from config.yaml guide.model


def test_another_tab_is_never_read_out_or_sent(monkeypatch):
    other = page("text: My private search results", title="cats - Google Search - Google Chrome")
    s, events = _session(monkeypatch, [WHO, WHO, WHO] + [other] * 6 + [CODE] * 400)
    monkeypatch.setattr(guide, "model_step", lambda *a, **k: pytest.fail("other tabs must not go to the model"))
    s.start()
    _pause(0.6)
    s.command("stop")
    _wait(s)
    says = [e["say"] for e in events if e["type"] == "guide"]
    assert any("Switch back to **Password reset**" in x for x in says)
    assert not any("private search" in x for x in says) and any("verification code" in x for x in says)


def _session(monkeypatch, screens, flow="password_reset"):
    """A guide session over a list of screens (one per read); returns the events it pushed."""
    reads = iter(screens)
    last = {"s": screens[0]}

    def read(handle):
        try:
            last["s"] = next(reads)
        except StopIteration:
            pass
        return last["s"]
    monkeypatch.setattr(guide.screen, "read_window", read)
    monkeypatch.setattr(guide, "find_opened_window", lambda hint, **k: 42)
    monkeypatch.setattr(guide, "time", types.SimpleNamespace(sleep=lambda s: None, monotonic=time.monotonic))
    monkeypatch.setattr("agent.guided.guide_context", lambda spec: ("", ""))       # no real knowledge-base or web lookups
    monkeypatch.setattr(guide.audit, "log_event", lambda *a, **k: None)
    fast = {"poll_seconds": 0.01, "min_seconds_between_steps": 0, "thin_page_items": 0}
    monkeypatch.setattr(guide, "cfg", lambda *a, default=None: fast.get(a[-1], default))
    events = []
    s = guide.GuideSession("t1", "reset my password", flow, "password reset", events.append)
    return s, events


def _pause(seconds):
    threading.Event().wait(seconds)


def _wait(s, timeout=5):
    end = time.monotonic() + timeout
    while s._thread.is_alive() and time.monotonic() < end:
        _pause(0.02)


def test_a_session_follows_the_page_to_the_end(monkeypatch):
    s, events = _session(monkeypatch, [WHO, WHO, WHO, CODE, CODE, CODE, NEW, NEW, NEW, DONE, DONE])
    s.start()
    _wait(s)
    steps = [e for e in events if e["type"] == "guide"]
    assert [e["status"] for e in steps] == ["active", "active", "active", "done"]
    assert "Email or Username" in steps[0]["say"] and "verification code" in steps[1]["say"] and "has been reset" in steps[3]["say"]
    assert all(e["choices"] == [] for e in steps)          # no buttons: Tobi sees the page change by itself


def test_closing_the_window_ends_guiding(monkeypatch):
    s, events = _session(monkeypatch, [WHO, WHO, {"ok": False, "error": "That window is closed."}])
    s.start()
    _wait(s)
    assert events[-1]["status"] == "stopped" and "closed" in events[-1]["say"]


def test_stop_and_a_new_request_end_it(monkeypatch):
    s, events = _session(monkeypatch, [WHO] * 400)
    s.start()
    _pause(0.2)
    s.command("stop")
    _wait(s)
    assert events[-1]["say"].startswith("Okay, I've stopped guiding")
    s2, events2 = _session(monkeypatch, [WHO] * 400)
    s2.start()
    _pause(0.2)
    s2.quiet_stop()
    _wait(s2)
    assert not any(e.get("status") == "stopped" for e in events2)          # no goodbye when the user moved on


def test_a_dead_end_offers_a_ticket(monkeypatch):
    s, events = _session(monkeypatch, [NOPE] * 5)
    s.start()
    _wait(s, 1)
    s.command("stop")
    _wait(s)
    blocked = next(e for e in events if e.get("status") == "blocked")
    assert blocked["choices"][0]["label"] == "Raise a ticket"


def test_opening_a_page_hands_over_to_the_guide(monkeypatch):
    monkeypatch.setattr(graph_module.router, "route", lambda request: {"agent": "computer_use", "question": ""})
    monkeypatch.setattr(graph_module, "_run", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(graph_module.policy, "check_step", lambda domain, tool, args: args)
    graph = graph_module.build_graph(MemorySaver())
    first = runner.start(graph, "Change my Windows Hello PIN")
    state = runner.resume(graph, first["task_id"], True)["state"]
    assert state["guide"] == {"flow": "settings", "window": r"^settings$", "goal": "Change my Windows Hello PIN"}
    assert "tell you each next step" in state["report"] and 'Type "stop" any time' in state["report"]


def test_the_password_reset_plan_is_guided():
    try:
        plan = COMPUTER_USE.plan_password_reset()
    except Exception:
        pytest.skip("the account self-service connector is off here")
    assert plan["guide"]["flow"] == "password_reset"


def test_typed_answers_to_the_guide_are_commands():
    from desktop import bridge
    for text, cmd in (("next", "next"), ("I'm stuck", "stuck"), ("stop guiding", "stop")):
        m = bridge._GUIDE_WORDS.match(text)
        assert m and bridge._GUIDE_COMMAND.get(m.group(1).lower(), "next") == cmd
    assert not bridge._GUIDE_WORDS.match("open youtube")


# --- the guided tasks (agent/guided.py) ----------------------------------------------------------------------------
from agent import guided  # noqa: E402
from agent.router import fast_route  # noqa: E402


@pytest.mark.parametrize("text, key", [("set up MFA on my new phone", "mfa"), ("change my authenticator to a new phone", "mfa"),
                                       ("set my out of office", "out_of_office"), ("turn on automatic replies", "out_of_office"),
                                       ("check for windows updates", "windows_update"), ("install windows updates", "windows_update"),
                                       ("turn on storage sense", "storage_sense"), ("make chrome my default browser", "default_apps"),
                                       ("open PDFs with Adobe Reader", "default_apps")])
def test_guided_tasks_are_recognised(text, key):
    assert COMPUTER_USE.quick_pick(text) == {"task": "guided", "key": key, "reason": ""}
    assert fast_route(text)["agent"] == "computer_use"


@pytest.mark.parametrize("text", ["update chrome", "my disk is full", "install 7-Zip", "change my password",
                                  "What is my default browser?", "Which Windows updates were installed recently?",
                                  "How do I set an out-of-office reply?"])
def test_other_requests_are_not_guided_tasks(text):
    assert (COMPUTER_USE.quick_pick(text) or {}).get("task") != "guided"


@pytest.mark.parametrize("key", list(guided.GUIDED))
def test_every_guided_task_has_its_sop_and_a_safe_page(key):
    item = guided.GUIDED[key]
    text = guided.sop_text(item["sop"])
    assert text.startswith(f"[{item['sop']}]") and "## Steps" in text and "## Call IT when" in text
    plan = COMPUTER_USE.plan_guided(key)
    assert plan["offer"] and plan["guide"]["sop"] == item["sop"] and plan["steps"][0]["tool"] in ("open_website", "open_settings_page")
    from safety import policy
    step = plan["steps"][0]
    policy.check_step(step["domain"], step["tool"], dict(step["args"]))          # the policy gate accepts the page


def test_self_service_tasks_pass_the_it_only_gate(monkeypatch):
    monkeypatch.setattr(graph_module, "_run", lambda *a, **k: {"ok": True})
    graph = graph_module.build_graph(MemorySaver())
    first = runner.start(graph, "install windows updates")           # "install" alone would go to IT
    assert first["status"] == "needs_approval" and first["approval"]["say"].startswith("Shall I open Windows Update")
    state = runner.resume(graph, first["task_id"], True)["state"]
    assert state["guide"]["sop"] == "SOP-IT-GDE-004" and state["guide"]["flow"] == "windows_update"


def test_the_guide_follows_the_sop_first(monkeypatch):
    monkeypatch.setattr("tools.knowledge.search_knowledge_base", lambda q: pytest.fail("the SOP is enough"))
    kind, text = guided.guide_context({"sop": "SOP-IT-GDE-003", "goal": "out of office"})
    assert kind == "sop" and "Automatic replies" in text


def test_without_an_sop_the_web_is_used_when_the_kb_has_nothing(monkeypatch):
    monkeypatch.setattr("tools.knowledge.search_knowledge_base", lambda q: {"ok": True, "results": []})
    monkeypatch.setattr("connectors.web.web_search", lambda q: {"ok": True, "results": [{"title": "t", "url": "https://support.example.com/a"}]})
    monkeypatch.setattr("connectors.web.read_webpage", lambda url, offset=0: {"ok": True, "text": "Click Bluetooth, then Add device.", "next_offset": None})
    kind, text = guided.guide_context({"goal": "pair my headset"})
    assert kind == "web" and "Add device" in text and "support.example.com" in text


def test_the_model_sees_the_sop(monkeypatch):
    seen = {}
    monkeypatch.setattr("agent.llm.ask_json", lambda system, user, validate, model=None: seen.setdefault("u", user) and validate({"say": "Click **Save**."}))
    guide.model_step("out of office", page("text: Automatic replies", title="Outlook"), [], context=("sop", "[SOP-IT-GDE-003] steps"))
    assert "COMPANY SOP (follow its rules):" + chr(10) + "[SOP-IT-GDE-003]" in seen["u"]


def test_a_how_to_question_gets_the_answer_and_then_the_guide_offer(monkeypatch):
    monkeypatch.setattr(graph_module.router, "route", lambda request: {"agent": "howto", "question": ""})
    monkeypatch.setattr(graph_module.specialists, "kb_found_something", lambda d: True)
    monkeypatch.setattr(graph_module.specialists, "answer", lambda domain, request, diagnostics: {
        "diagnosis": "Open Outlook on the web, then Settings > Automatic replies. [SOP-IT-GDE-003 § Steps]", "fix": None, "reason": ""})
    graph = graph_module.build_graph(MemorySaver())
    first = runner.start(graph, "How do I set an out-of-office reply?")
    card = first["approval"]
    assert card["style"] == "offer" and "Automatic replies page and guide you" in card["say"] and "SOP-IT-GDE-003" in card["diagnosis"]


def test_a_slow_model_never_leaves_the_user_in_silence(monkeypatch):
    monkeypatch.setattr(guide, "model_step", lambda *a, **k: threading.Event().wait(5))
    monkeypatch.setattr(guide, "cfg", lambda *a, default=None: 0.2 if a[-1] == "step_seconds" else default)
    s = guide.GuideSession("t", "goal", "settings", "", lambda e: None)
    step = s._decide(page("text: Something", title="Settings"))
    assert step["retry"] and "still reading this page" in step["say"]


# --- every page, site, app or folder Tobi opens is guided ---------------------------------------------------------------
@pytest.mark.parametrize("plan, window, title", [
    (lambda: COMPUTER_USE.plan_open_settings("printers"), r"^settings$", "Printers settings"),
    (lambda: COMPUTER_USE.plan_open_app("task manager"), r"Task\ Manager", "Task Manager"),
    (lambda: COMPUTER_USE.plan_open_website({"url": "youtube.com", "browser": "default"}), guided._BROWSER_TITLE, "Youtube.com"),
])
def test_whatever_tobi_opens_is_guided(plan, window, title):
    spec = guided.auto_spec(plan())
    assert spec["window"] == window and spec["title"] == title


@pytest.mark.parametrize("plan", [lambda: COMPUTER_USE.plan_open_app("notepad"),
                                  lambda: {"steps": [{"tool": "open_file", "args": {"file": "C:/x/report.docx"}}], "summary": "Open report.docx"},
                                  lambda: {"steps": [{"tool": "delete_file", "args": {}}], "summary": "Delete x"}])
def test_documents_and_notes_are_never_read(plan):
    assert guided.auto_spec(plan()) is None


def test_a_site_keeps_the_guide_on_that_site():
    spec = guided.auto_spec(COMPUTER_USE.plan_open_website({"url": "https://www.youtube.com", "browser": "default"}))
    assert guided.host_allowed("https://www.youtube.com/watch?v=1", spec["hosts"])
    assert guided.host_allowed("https://login.microsoftonline.com/common", spec["hosts"])           # signing in is fine
    assert not guided.host_allowed("https://mail.google.com/inbox", spec["hosts"])
    assert guided.auto_spec(COMPUTER_USE.plan_search_web({"query": "heygen", "browser": "default"}))["hosts"] is None


def test_the_printer_offer_hands_over_to_the_guide(monkeypatch):
    monkeypatch.setattr(graph_module.router, "route", lambda request: {"agent": "devices", "question": ""})
    monkeypatch.setattr(graph_module, "_diagnose_printing", lambda state: {"diagnostics": {}, "proposal": {
        "diagnosis": "No printer is connected.", "fix": "printing_fix", "reason": "", "risk": 1, "summary": "Open the printer settings",
        "offer": True, "ask": "Want me to open the printer settings so you can add one?", "what_changes": "x",
        "steps": [{"tool": "open_settings_page", "args": {"page": "printers"}, "domain": "settings", "label": "x"}]}})
    monkeypatch.setattr(graph_module, "_run", lambda *a, **k: {"ok": True})
    graph = graph_module.build_graph(MemorySaver())
    first = runner.start(graph, "is a printer connected to my system")
    state = runner.resume(graph, first["task_id"], True)["state"]
    assert state["guide"]["window"] == r"^settings$" and state["guide"]["title"] == "Printer settings"
    assert "tell you each next step" in state["report"]


def test_leaving_the_site_pauses_the_guide(monkeypatch):
    yt = page("text: Recommended", "link: Video one", title="YouTube - Google Chrome")
    yt["url"] = "https://www.youtube.com/"
    mail = page("text: Inbox", "link: Private mail", title="Inbox - Google Chrome")
    mail["url"] = "https://mail.google.com/"
    s, events = _session(monkeypatch, [yt, yt, yt] + [mail] * 400, flow="auto")
    s.hint, s.hosts, s.title = guided._BROWSER_TITLE, ["youtube.com"], "YouTube"
    monkeypatch.setattr(guide, "model_step", lambda goal, p, said, stuck=False, context=("", ""): (
        pytest.fail("another site must not go to the model") if "Inbox" in p["title"] else {"say": "Search for a video.", "done": False, "blocked": False, "target": None}))
    s.start()
    _pause(0.6)
    s.command("stop")
    _wait(s)
    says = [e["say"] for e in events if e["type"] == "guide"]
    assert says[0] == "Search for a video." and any("Switch back to **YouTube**" in x for x in says)


def test_a_page_with_almost_no_text_is_given_time_then_looked_at(monkeypatch):
    s, events = _session(monkeypatch, [page("text: Settings", title="Settings")] * 400, flow="auto")
    s.hint = r"^settings$"
    fast = {"poll_seconds": 0.01, "min_seconds_between_steps": 0, "thin_page_items": 6, "step_seconds": 2}
    monkeypatch.setattr(guide, "cfg", lambda *a, default=None: fast.get(a[-1], default))
    monotonic = itertools.count(0, 3)
    monkeypatch.setattr(guide, "time", types.SimpleNamespace(sleep=lambda s: None, monotonic=lambda: next(monotonic)))
    monkeypatch.setattr(guide.screen, "window_picture", lambda handle, items: "picture")
    monkeypatch.setattr(guide, "model_step", lambda *a, **k: pytest.fail("too little text for the text model"))
    monkeypatch.setattr(guide, "vision_step", lambda goal, image, said, context=("", ""): {
        "say": "Click **Add device** to add a printer.", "done": True, "blocked": False, "target": None})
    s.start()
    _pause(2.5)                                    # it waits about a second for the page to load
    s.command("stop")
    _wait(s)
    steps = [e for e in events if e["type"] == "guide" and e["status"] != "stopped"]
    assert steps and steps[0]["say"].startswith("Click **Add device**") and steps[0]["status"] == "active"   # keeps watching


def test_a_ticking_clock_is_not_a_new_screen():
    a, b = page("text: Video 1:02 / 4:00", title="YouTube"), page("text: Video 1:03 / 4:00", title="YouTube")
    assert screen.fingerprint(a) == screen.fingerprint(b)
