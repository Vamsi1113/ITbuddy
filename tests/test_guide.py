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
    monkeypatch.setattr(guide.screen, "window_title", lambda handle: last["s"].get("title", ""))
    monkeypatch.setattr(guide.screen, "foreground_handle", lambda: 42)        # no dialog pops up unless a test says so
    monkeypatch.setattr(guide.screen, "snapshot", lambda: {"fg": 42, "all": [42]})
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
    before = state["guide"].pop("before")             # the windows on screen before the page opened
    assert isinstance(before, dict) and "fg" in before and isinstance(before["all"], list)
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
    monkeypatch.setattr(guide, "model_step", lambda goal, p, said, **k: (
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
    monkeypatch.setattr(guide, "vision_step", lambda goal, image, said, **k: {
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


# --- any window Tobi opens is found and explained, whatever it is called ---
def test_the_window_that_opened_is_found_even_with_the_wrong_name(monkeypatch):
    # Windows Security is its own app, not "Settings": the window that came up is followed anyway
    monkeypatch.setattr(screen, "opened_since", lambda before, own: [(77, "Windows Security")])
    monkeypatch.setattr(screen, "foreground_handle", lambda: 0)
    from tools import desktop
    monkeypatch.setattr(desktop, "_top_windows", lambda: [])          # a real Settings window on this PC must not count
    monkeypatch.setattr(desktop, "_visible_windows", lambda: [])
    monkeypatch.setattr(guide, "time", types.SimpleNamespace(sleep=lambda s: None, monotonic=itertools.count(0, 1).__next__))
    assert guide.find_opened_window(r"^settings$", wait=8, before={"fg": 1, "all": [1]}) == 77


def test_a_matching_window_wins_over_another_new_one(monkeypatch):
    monkeypatch.setattr(screen, "opened_since", lambda before, own: [(5, "Downloads"), (9, "Settings")])
    assert guide.find_opened_window(r"^settings$", before={"fg": 1, "all": []}) == 9


def test_windows_security_opens_by_name():
    for text in ("open windows security", "please open the windows defender app", "show me security center"):
        assert COMPUTER_USE._settings_pick(text) == {"task": "open_settings", "page": "windows_security", "reason": ""}
    assert COMPUTER_USE.plan_open_settings("windows_security")["guide"]["window"] == "windows security"


def test_an_opened_settings_page_keeps_watching_after_done(monkeypatch):
    home = page("text: Security at a glance", "list item: Virus & threat protection", title="Windows Security")
    s, events = _session(monkeypatch, [home] * 400, flow="settings")
    monkeypatch.setattr(guide, "model_step", lambda *a, **k: {"say": "This is Windows Security.", "done": True,
                                                              "blocked": False, "target": None})
    s.start()
    _pause(0.4)
    assert s.active                                        # no fixed end: still watching
    s.command("stop")
    _wait(s)
    assert [e["status"] for e in events if e["type"] == "guide"][0] == "active"


def test_the_model_is_told_what_is_new_on_screen(monkeypatch):
    seen = {}

    def fake(system, user, validate, model=None):
        seen["user"] = user
        return validate({"say": "Here you can: - **Quick scan** runs a scan. - **Protection updates** checks updates.",
                         "target": 0, "done": False})
    monkeypatch.setattr("agent.llm.ask_json", fake)
    home = page("list item: Virus & threat protection", "list item: Firewall", title="Windows Security")
    virus = page("list item: Virus & threat protection", "list item: Firewall", "heading: Current threats",
                 "button: Quick scan", title="Windows Security")
    s = guide.GuideSession("t", "open windows security", "settings", "", lambda e: None)
    s._decide(home)
    assert "NEW ON SCREEN" not in seen["user"] and "FIRST LOOK" in seen["user"]
    step = s._decide(virus)
    new_part = seen["user"].split("NEW ON SCREEN", 1)[1].split("SCREEN NOW", 1)[0]
    assert "Quick scan" in new_part and "Firewall" not in new_part
    assert step["say"] == "Here you can:\n- **Quick scan** runs a scan.\n- **Protection updates** checks updates."


def test_another_antivirus_is_reported_when_defender_steps_back(monkeypatch):
    from tools import powershell, security
    answers = {"security_center": [{"displayName": "CrowdStrike Falcon Sensor", "productState": 266240}],
               "defender_status": None}
    monkeypatch.setattr(powershell, "run_powershell_json", lambda key, *a, **k: answers.get(key))
    out = security.get_antivirus_status()
    assert out["antivirus"] == "CrowdStrike Falcon Sensor" and out["antivirus_on"] and out["definitions_up_to_date"]
    answers["security_center"] = [{"displayName": "Old AV", "productState": 262160}]       # off, definitions out of date
    out = security.get_antivirus_status()
    assert out["antivirus_on"] is False and not out["healthy"]


# --- a guide that reads the room: silence when nothing changed, a check-in when idle, errors at once ---------------
HOME = page("text: Printers & scanners", "button: Add device", "list item: Microsoft Print to PDF", title="Settings")


def _fast(monkeypatch, **extra):
    fast = {"poll_seconds": 0.01, "min_seconds_between_steps": 0, "thin_page_items": 0, **extra}
    monkeypatch.setattr(guide, "cfg", lambda *a, default=None: fast.get(a[-1], default))


def test_nothing_new_on_the_same_page_means_silence(monkeypatch):
    answers = iter([{"say": "This is Printers & scanners. Try **Add device**.", "target": 0},
                    {"say": "", "same": True}])
    monkeypatch.setattr("agent.llm.ask_json", lambda system, user, validate, model=None: validate(next(answers)))
    s = guide.GuideSession("t", "my printer is not printing", "settings", "", lambda e: None)
    assert "Add device" in s._decide(HOME)["say"]
    gone = page("text: Printers & scanners", "button: Add device", title="Settings")
    assert s._decide(gone) == {"quiet": True}             # only something went away: no model call, nothing said
    more = page("text: Printers & scanners", "button: Add device", "link: Get help", title="Settings")
    assert s._decide(more).get("quiet")                    # the model saw nothing that matters


def test_an_idle_user_gets_one_plain_check_in(monkeypatch):
    s, events = _session(monkeypatch, [HOME] * 4000, flow="settings")
    _fast(monkeypatch, idle_seconds=0.3)
    monkeypatch.setattr(guide, "model_step", lambda *a, **k: {"say": "Start with **Add device** to find your printer.",
                                                              "done": False, "blocked": False, "target": None})
    s.start()
    _pause(1.2)
    s.command("stop")
    _wait(s)
    says = [e["say"] for e in events if e["type"] == "guide" and e["status"] == "active"]
    nudges = [x for x in says if x.startswith("Did you get to **Add device**?")]
    assert len(nudges) == 1 and says.count("Start with **Add device** to find your printer.") == 1
    assert all(e["choices"] == [] for e in events if e["type"] == "guide")      # a message, not buttons


def test_no_check_in_while_the_page_is_busy(monkeypatch):
    busy_page = page("text: Windows Update", "text: Downloading updates - 45%", "button: Pause updates", title="Settings")
    s, events = _session(monkeypatch, [busy_page] * 4000, flow="settings")
    _fast(monkeypatch, idle_seconds=0.2)
    monkeypatch.setattr(guide, "model_step", lambda *a, **k: {"say": "Updates are downloading.", "done": False,
                                                              "blocked": False, "target": None, "wait": 0})
    s.start()
    _pause(0.8)
    s.command("stop")
    _wait(s)
    assert not any(e["say"].startswith("Did you") for e in events if e["type"] == "guide")


def test_the_model_can_say_a_step_takes_longer(monkeypatch):
    s, events = _session(monkeypatch, [HOME] * 4000, flow="settings")
    _fast(monkeypatch, idle_seconds=0.2)
    monkeypatch.setattr(guide, "model_step", lambda *a, **k: {"say": "Watch the video to the end.", "done": False,
                                                              "blocked": False, "target": None, "wait": 600})
    s.start()
    _pause(0.8)
    s.command("stop")
    _wait(s)
    assert not any(e["say"].startswith("Did you") for e in events if e["type"] == "guide")


def test_an_error_is_told_at_once(monkeypatch):
    broken = page("text: Printers & scanners", "button: Add device", "list item: Microsoft Print to PDF",
                  "text: Couldn't connect to the printer", title="Settings")
    s, events = _session(monkeypatch, [HOME] * 5 + [broken] * 4000, flow="settings")
    _fast(monkeypatch, min_seconds_between_steps=100)      # normally no second step for 100 seconds
    prompts_seen = []

    def fake(system, user, validate, model=None):
        prompts_seen.append(user)
        return validate({"say": "It couldn't reach the printer." if "SOMETHING LOOKS WRONG" in user else "Printers page.",
                         "target": 0})
    monkeypatch.setattr("agent.llm.ask_json", fake)
    s.start()
    _pause(0.8)
    s.command("stop")
    _wait(s)
    says = [e["say"] for e in events if e["type"] == "guide"]
    assert "It couldn't reach the printer." in says
    assert "Couldn't connect to the printer" in prompts_seen[-1].split("SOMETHING LOOKS WRONG", 1)[1]


def test_a_dialog_that_pops_up_is_explained(monkeypatch):
    s, events = _session(monkeypatch, [HOME] * 4000, flow="settings")
    dialog = page("text: Printer installation failed. Access is denied.", "button: OK", title="Add Printer")
    front = {"h": 42}
    real_read = guide.screen.read_window
    monkeypatch.setattr(guide.screen, "read_window", lambda h: dialog if h == 99 else real_read(h))
    monkeypatch.setattr(guide.screen, "foreground_handle", lambda: front["h"])
    monkeypatch.setattr(guide.screen, "window_title", lambda h: "Add Printer" if h == 99 else "Settings")
    monkeypatch.setattr(guide.screen, "is_dialog", lambda h: h == 99)
    seen = []

    def fake(goal, p, said, popup=False, **k):
        seen.append(popup)
        return {"say": "Windows says access is denied, so IT needs to add it." if popup else "Printers page.",
                "done": False, "blocked": popup, "target": None}
    monkeypatch.setattr(guide, "model_step", fake)
    s.start()
    _pause(0.3)
    front["h"] = 99
    _pause(0.4)
    s.command("stop")
    _wait(s)
    blocked = [e for e in events if e["type"] == "guide" and e["status"] == "blocked"]
    assert seen.count(True) == 1 and "access is denied" in blocked[0]["say"]      # told once, with a ticket offer
    assert blocked[0]["choices"][0]["label"] == "Raise a ticket"


def test_what_the_user_writes_is_answered_from_the_screen(monkeypatch):
    s, events = _session(monkeypatch, [HOME] * 4000, flow="settings")
    told = []

    def fake(goal, p, said, told="", **k):
        if told:
            told_list.append(told)
            return {"say": "No printer is listed yet: click **Add device** and wait for it to search.", "done": False,
                    "blocked": False, "target": None}
        return {"say": "Printers page.", "done": False, "blocked": False, "target": None}
    told_list = told
    monkeypatch.setattr(guide, "model_step", fake)
    s.start()
    _pause(0.3)
    s.tell("I don't see my printer anywhere")
    _pause(0.3)
    s.command("stop")
    _wait(s)
    assert told == ["I don't see my printer anywhere"]
    assert any("click **Add device**" in e["say"] for e in events if e["type"] == "guide")


def test_a_new_request_typed_while_guiding_is_handed_back(monkeypatch):
    s, events = _session(monkeypatch, [HOME] * 4000, flow="settings")
    handed = []
    s.on_request = handed.append
    monkeypatch.setattr(guide, "model_step", lambda goal, p, said, told="", **k: (
        {"say": "", "other": True} if told else {"say": "Printers page.", "done": False, "blocked": False, "target": None}))
    s.start()
    _pause(0.3)
    s.tell("where is my wifi password")
    _wait(s)
    assert handed == ["where is my wifi password"] and not s.active
    assert not any(e.get("status") == "stopped" for e in events)       # no goodbye: the chat answers the new request


def test_the_check_in_names_the_suggested_step():
    assert guide.nudge("Here you can:\n- **A** x\nStart with **Firewall & network protection**.").startswith(
        "Did you get to **Firewall & network protection**?")
    assert guide.nudge("Make sure the printer is on.").startswith("Did you manage to do that step?")


def test_replies_about_the_screen_go_to_the_guide():
    from desktop import bridge
    for text in ("I can't find Add device", "it says access denied", "nothing happens when I click it", "what now?",
                 "I clicked it"):
        assert bridge._ABOUT_SCREEN.search(text), text
    for text in ("open msword", "check my disk space", "my wifi is slow"):
        assert not bridge._ABOUT_SCREEN.search(text), text


@pytest.mark.parametrize("text, app", [("open msword", "word"), ("open MS Word", "word"), ("launch microsoft excel", "excel"),
                                       ("open ms-outlook", "outlook"), ("open ppt", "powerpoint"), ("open winword", "word"),
                                       ("open file explorer", "explorer"), ("start microsoft teams", "teams")])
def test_other_names_for_an_app_open_the_app(text, app):
    assert COMPUTER_USE.quick_pick(text) == {"task": "open_app", "app": app, "reason": ""}


def test_a_search_with_no_matching_site_opens_a_search_page_not_a_random_site():
    results = [{"title": "YouTube", "url": "https://www.youtube.com/"},
               {"title": "Use a security key - Google Help", "url": "https://support.google.com/x"}]
    assert COMPUTER_USE.pick_site(results, "heygen") is None
    plan = COMPUTER_USE.plan_find_site({"query": "heygen"}, results)
    assert "google.com/search" in plan["steps"][0]["args"]["url"] and "none of the results" in plan["diagnosis"]
    assert COMPUTER_USE.pick_site([{"title": "HeyGen - AI video", "url": "https://app.heygen.com/"}], "heygen")
    assert COMPUTER_USE.pick_site([{"title": "Adobe Acrobat Reader", "url": "https://get.adobe.com/reader/"}], "adobe acrobat")


@pytest.mark.parametrize("text", ["I have opened print to pdf", "I opened Microsoft Print to PDF", "ok I've clicked add device",
                                  "i'm on the bluetooth page now", "it says the printer is offline", "I see two printers"])
def test_telling_tobi_what_you_did_is_never_taken_as_an_order(text):
    from desktop import bridge
    assert COMPUTER_USE.quick_pick(text) is None
    assert bridge.for_the_guide(text)


@pytest.mark.parametrize("text, guide_it", [("open msword", False), ("install zoom", False), ("where is my wifi password", True),
                                            ("why is it so slow", True), ("what is this one for?", True)])
def test_while_guiding_only_plain_new_requests_leave_the_guide(text, guide_it):
    from desktop import bridge
    assert bridge.for_the_guide(text) is guide_it


def test_a_message_is_answered_even_while_a_step_is_still_being_worked_out(monkeypatch):
    s, events = _session(monkeypatch, [HOME] * 4000, flow="settings")
    _fast(monkeypatch, step_seconds=30)
    slow = threading.Event()

    def fake(goal, p, said, told="", **k):
        if told:
            return {"say": "That's **Microsoft Print to PDF**: it saves a PDF file, it doesn't print on paper.",
                    "done": False, "blocked": False, "target": None}
        slow.wait(5)                                       # the first look takes the model a long time
        return {"say": "Printers page.", "done": False, "blocked": False, "target": None}
    monkeypatch.setattr(guide, "model_step", fake)
    s.start()
    _pause(0.3)
    started = time.monotonic()
    s.tell("I have opened print to pdf")
    while not any("Microsoft Print to PDF" in e.get("say", "") for e in events) and time.monotonic() - started < 3:
        _pause(0.05)
    assert time.monotonic() - started < 2                 # not stuck behind the slow first look
    slow.set()
    s.command("stop")
    _wait(s)
