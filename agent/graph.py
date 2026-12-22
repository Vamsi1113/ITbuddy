"""LangGraph workflow: route -> diagnose -> policy gate -> approval -> execute -> verify -> report.

The approval node only calls interrupt(), so nothing is re-run when the graph resumes.
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from agent import capabilities, desktop_requests, support, autopilot, basis, choices, live, memory, router, specialists, voice
from agent.llm import ModelError
from agent.specialists import COMPUTER_USE, DOMAINS, LABELS
from appconfig import cfg, data_path
from safety import audit, policy
from safety.policy import PolicyError, ToolRunner
from safety.redact import redact
from tools import printing, tickets


class State(TypedDict, total=False):
    task_id: str
    request: str
    agent: str             # a domain name, or "none"
    question: str
    plan: list             # [{"tool", "args"}] read-only checks chosen for this request
    diagnostics: dict      # tool name -> tool output (the "before" measurements)
    proposal: dict         # diagnosis, fix, summary, what_changes, steps
    decision: str          # approved | rejected
    fix_results: list
    comparison: list       # [{"metric", "before", "after"}]
    verify_note: str
    ticket: dict           # {"ref", "priority", "category"} when a ticket was opened
    secret_found: bool
    outcome: str           # fixed | not_fixed | rejected | refused | no_action | escalated | unsupported | chat | error
    cu_choice: dict        # Computer Use: the task already picked while routing
    history: list          # earlier turns of this chat [{"role": "user"|"assistant", "text"}]
    original_request: str  # what the user typed, before a follow-up was made standalone
    understood: str        # one line telling the user what Tobi understood (only when the message needed working out)
    followup: str          # a clicked option: "exact" (use as is) | "choice" (an answer to Tobi's question)
    previous_step: dict    # last structured prompt in this UI session, never parsed from model text
    ticket_action: tuple   # user-selected follow-up, always scoped to one Ticket ID
    journey: dict          # only the next turn may continue this conversation
    choices: list          # the clickable options under the reply (see agent/choices.py)
    chat_text: str         # the reply as shown next to those options (without a list the buttons repeat)
    window_before: dict    # the windows on screen just before the plan opened something
    guide: dict            # after a page was opened: {"flow", "window", "goal"} so the app can guide the user through it
    report: str
    error: str
    basis: list            # the short "Steps taken" lines: the rules, sources and checks behind the answer
    tool_calls: int
    mode: str              # "autopilot" forces the general agent
    auto_history: list     # Autopilot: what it did and saw so far
    auto_pending: dict     # Autopilot: the step waiting to run or to be approved
    auto_next: str         # run | approve | final
    auto_approved: bool
    auto_steps: int
    auto_actions: list     # changes Autopilot made, for the report
    auto_ui_windows: list  # app windows the user already approved for hands-on work in this task


def _emit(agent: str | None, text: str, tool: str | None = None, image: str | None = None) -> None:
    """Live status line for the interface (optionally with a screenshot of what just happened)."""
    try:
        get_stream_writer()({"agent": LABELS.get(agent or "", "Tobi"), "tool": tool, "text": text, "image": image})
    except Exception:
        pass  # not running inside a stream


def _runner(state: State, agent: str | None = None) -> ToolRunner:
    return ToolRunner(state["task_id"], agent or state["agent"], calls_made=state.get("tool_calls", 0))


def _run(runner: ToolRunner, tool: str, args: dict | None = None, approved: bool = False, label: str = "") -> dict:
    _emit(runner.agent, label or f"Running {tool}", tool)
    result = runner.run(tool, args, approved=approved)
    if result.get("ok") is False:
        _emit(runner.agent, f"{tool} failed: {result.get('error') or result.get('output')}", tool)
    elif approved:      # a change was made: show what the screen looks like now
        _emit(runner.agent, f"Done: {label or tool}", tool, image=live.capture(runner.task_id, tool))
    return result


def _ticket_proposal(state, title, summary, category="incident", priority="P3",
                     diagnosis="I've prepared a draft for you to review."):
    from connectors import itsm
    provider = itsm.active()
    where = provider.name if provider else "Tobi Hub on this computer"
    if provider and provider.id == "servicenow" and not state.get("ticket_action"):
        from agent.ticket_help import service_draft
        title, summary = service_draft(title, summary, category)
    notes = [f"{name}: {json.dumps(out, default=str, ensure_ascii=False)[:240]}"
             for name, out in (state.get("diagnostics") or {}).items()]
    args = {"title": redact(title)[0][:120], "summary": redact(summary)[0][:800],
            "priority": priority, "category": category, "backend": provider.id if provider else "local",
            "work_notes": redact("\n".join(notes))[0][:1200]}
    label = f"Create a {priority} ticket in {where}"
    preview = f"{args['title']}\n\n{args['summary']}"
    if args["work_notes"]:
        preview += "\n\nChecks I will include\n" + args["work_notes"]
    if not provider:
        preview += "\n\nOnly saved here. This won't reach your IT team."
    elif provider.id == "servicenow":
        preview += ("\n\nI’ll check the description after creation and fill it once if it’s blank. "
                    "ServiceNow sets the final priority.")
    return {"fix": "raise_ticket", "summary": label, "risk": policy.R1, "diagnosis": diagnosis,
            "what_changes": preview, "steps": [{"domain": "it_request", "tool": "raise_ticket",
                                                "args": args, "label": label}]}


def _open_ticket(state, runner):
    step = state["proposal"]["steps"][0]
    runner.agent = "it_request"
    result = _run(runner, step["tool"], step["args"], approved=state.get("decision") == "approved")
    if not result.get("ok") or not result.get("ref"):
        return {"outcome": "error", "error": "I couldn’t confirm the ticket. Check Tobi Hub before trying again."}
    audit.log_event(state["task_id"], "ticket", agent=state.get("agent"), detail=result)
    return {"ticket": result, "outcome": "escalated", "tool_calls": runner.calls_made}


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------
def _guide_spec(proposal: dict) -> dict | None:
    """How to guide the user after the plan ran: the plan's own guide, else one for whatever it opened."""
    if not cfg("guide", "enabled", default=True):
        return None
    from agent import guided
    return proposal.get("guide") or guided.auto_spec(proposal)


_OPENERS = {"open_settings_page", "open_website", "open_application", "open_folder", "start_password_reset"}


def _guided_r3_ok(key: str) -> set:
    """IT-only reasons a self-service guided task may still go ahead with (the user does it on the official page)."""
    from agent.guided import GUIDED
    return set(GUIDED.get(key, {}).get("r3_ok") or ())


def _worth_understanding(request: str) -> bool:
    """A message the fixed rules do not recognise is worth one short model call to understand it. Clear commands
    ("open youtube", "show my tickets") and greetings skip it, so they stay instant."""
    import os
    if not cfg("memory", "understand", default=True) or os.environ.get("IT_BUDDY_NO_UNDERSTAND"):
        return False
    if memory.is_plain(request):
        return False
    try:
        return router.fast_route(request) is None
    except Exception:
        return True


def _walkthrough(state, request):
    from agent import wifi
    from agent.operations import onboarding
    previous = state.get("previous_step") or {}
    runner = None

    def check(tool):
        nonlocal runner
        if runner is None:
            audit.start_task(state["task_id"], request)
            runner = _runner(state, "network")
        try:
            return _run(runner, tool)
        except PolicyError:
            return {"ok": False}

    reply = wifi.handle(request, previous, check)
    agent = "network"
    if not reply:
        agent = "howto"
        reply = onboarding.handle(request, previous)
    if not reply:
        return None
    if runner is None:
        audit.start_task(state["task_id"], request)
    if "ticket_spec" in reply:
        proposal = _ticket_proposal(state, *reply["ticket_spec"], diagnosis="This asks IT to review Wi-Fi access. "
                                    "Submitting it won’t grant access automatically.")
        reply = {"proposal": proposal}
        agent = "it_request"
    else:
        reply["outcome"] = "chat"
    audit.log_event(state["task_id"], "route", agent=agent, detail="guided support")
    return {**reply, "agent": agent, "original_request": request, "tool_calls": runner.calls_made if runner else 0}


def route_node(state: State) -> dict:
    task_id = state["task_id"]
    request, secret_found = redact(state["request"])
    secret_found = secret_found or state.get("secret_found", False)
    original = request
    history = state.get("history") or []
    followup = state.get("followup")
    if not secret_found:
        from agent import cleanup
        previous = state.get("previous_step") or {}
        action = cleanup.intent(request, previous)
        # "Delete my temporary files" and "delete all duplicate files" can resemble a bulk delete.
        # Only the scoped preview can take this route. A file change still requires a reviewed plan.
        if action and (not policy.sensitive_reason(request) or
                       (action[0] in ("temp", "duplicates", "choose") and policy.sensitive_reasons(request) ==
                        {"Deleting user files is never done by the agent"})):
            audit.start_task(task_id, request)
            runner = _runner(state, "computer_use")

            def run(name, args):
                runner.agent = "storage" if name == "get_disk_usage" else "computer_use"
                return _run(runner, name, args)

            try:
                reply = cleanup.handle(action, previous, run)
            except PolicyError as exc:
                reply = {"outcome": "refused", "error": str(exc)}
            return {**reply, "agent": "computer_use", "original_request": request, "tool_calls": runner.calls_made}
    if not secret_found and not policy.sensitive_reason(request):
        from agent import ticket_followup
        if ticket_followup.licence_question(request):
            audit.start_task(task_id, request)
            return {"agent": "howto", "outcome": "chat",
                    "question": "I can’t see your live company licence assignments. " +
                                ticket_followup.guidance({"title": "My software licences"}),
                    "choices": [choices.send("Check my requests", "Show my ServiceNow tickets"),
                                choices.send("Ask IT for my licence list", "Raise a ticket for IT about this: "
                                             "Please confirm which software licences are assigned to my work account "
                                             "and where I can view them.")]}
        if (state.get("previous_step") or {}).get("flow") == "ticket_picker" and re.fullmatch(
                r"(?:still not working|no progress|it works now|yes|no|not fixed|still stuck)[.! ]*", request, re.I):
            audit.start_task(task_id, request)
            return {"agent": "it_request", "outcome": "chat", "question":
                    "Which ticket do you mean? Send its number so I can check the right one.",
                    "choices": [choices.send("Show my tickets", "Show my ServiceNow tickets")]}
        action = ticket_followup.parse(request, state.get("previous_step") or {})
        if action:
            audit.start_task(task_id, request)
            audit.log_event(task_id, "route", agent="it_request", detail="ticket follow-up")
            return {"agent": "it_request", "original_request": request, "ticket_action": action}
        from agent import meetings
        if meeting := meetings.route(state, request):
            return meeting
        reply = _walkthrough(state, request)
        if reply:
            return reply
    tab = desktop_requests.tab_request(request)
    if tab and not policy.is_read_only():
        audit.start_task(task_id, request)
        audit.log_event(task_id, "route", agent="computer_use", detail="close one browser tab")
        return {"agent": "computer_use", "cu_choice": tab, "original_request": original,
                "secret_found": secret_found, "tool_calls": 0}
    manual = desktop_requests.manual_help(request)
    if manual:
        audit.start_task(task_id, request)
        audit.log_event(task_id, "route", agent="support", detail="manual navigation")
        return {"agent": "support", "outcome": "chat", "question": manual, "original_request": original,
                "secret_found": secret_found, "tool_calls": 0, "choices": []}
    request = router.ticket_followup(request, history)
    # Answer capability questions before a rewrite or Autopilot can propose an action.
    reply = capabilities.reply(request, history)
    from agent import operations
    review = operations.match(request) if not (reply or secret_found) else None
    if not reply and not review and capabilities.asks_about_features(request):
        reply = capabilities.describe(request)
    if reply:
        audit.start_task(task_id, request)
        audit.log_event(task_id, "route", agent="none", detail="Tobi capabilities")
        return {"agent": "none", "outcome": "chat", "question": reply, "choices": [],
                "original_request": original, "secret_found": secret_found, "tool_calls": 0}
    desk_query = router.ticket_query(request)
    if review and not desk_query:
        audit.start_task(task_id, request)
        audit.log_event(task_id, "route", agent="howto", detail={"operations": review})
        message, options = operations.chat(review, request)
        return {"agent": "howto", "outcome": "chat", "question": message, "choices": options,
                "original_request": original, "tool_calls": 0}
    quick_help = support.intent(request) if not (desk_query or policy.sensitive_reason(request)) else ""
    if quick_help == "again" and not history and request.lower().strip() in ("its not working", "it's not working", "it is not working"):
        quick_help = ""
    if quick_help:
        audit.start_task(task_id, request)
        audit.log_event(task_id, "route", agent="support", detail=quick_help)
        base = {"tool_calls": 0, "original_request": request, "secret_found": secret_found}
        if quick_help == "undo":
            proposal = support.undo_proposal()
            if proposal:
                return {**base, "agent": "settings", "proposal": proposal}
            return {**base, **support.reply("I couldn't confirm a recent setting I can safely restore.", [])}
        if quick_help in ("meeting", "changes"):
            return {**base, **support.inspect(quick_help, task_id, _emit)}
        return {**base, **support.followup(quick_help, history)}
    # Keep a concrete app target through follow-ups, even when Autopilot is enabled.
    app_task = None
    if not desk_query and not policy.sensitive_reason(original):
        app_task = desktop_requests.pick(request, history)
        if not app_task and followup != "choice" and (COMPUTER_USE._CLOSE.match(request) or COMPUTER_USE._OPEN.match(request)):
            picked = COMPUTER_USE.quick_pick(request)
            if picked and picked["task"] in {"open_app", "lookup_app", "close_app", "close_apps"}:
                app_task = picked
    answers_tobi = followup == "choice" and bool(history)                 # a clicked answer to Tobi's own question
    understood, ask = "", ""
    if (not app_task and not desk_query and not policy.sensitive_reason(original) and followup != "exact"
            and (answers_tobi or memory.needs_context(request, history) or _worth_understanding(request))):
        # a follow-up ("close the biggest one"), or a message that needs working out ("pc v slow wen teams open"):
        # make it one clear, complete request, using the earlier conversation
        _emit(None, "Reading the earlier conversation" if history else "I’m reading your message")
        got = memory.understand(request, history, force=answers_tobi)
        request, more_secrets = redact(got["request"])
        secret_found = secret_found or more_secrets
        understood, ask = got.get("restated", ""), got.get("ask", "")
        if request != original:
            _emit(None, f"Understood as: {request[:120]}")
    audit.start_task(task_id, request)
    if request != original:
        audit.log_event(task_id, "context", detail={"typed": original, "understood_as": request})
    base = {"request": request, "original_request": original, "secret_found": secret_found, "tool_calls": 0,
            **({"understood": understood} if understood else {})}
    if ask and not policy.sensitive_reason(request):
        # impossible to tell what they need: one short question instead of a guess
        audit.log_event(task_id, "route", agent="none", detail={"ask": ask})
        return {**base, "agent": "none", "outcome": "chat", "question": ask, "understood": ""}
    sensitive = policy.sensitive_reason(request)
    if sensitive:
        reasons = policy.sensitive_reasons(request)
        quick = COMPUTER_USE.quick_pick(request)
        # Only when it is the ONLY sensitive part of the request:
        #  - an approved-catalogue install (user approves first)
        #  - a password reset/unlock, which is answered by opening the official self-service page
        if quick and ((quick["task"] == "install_software" and reasons == {policy.R3_SOFTWARE})
                      or (quick["task"] in ("password_reset", "clarify", "hello_sign_in") and reasons == {policy.R3_PASSWORD})
                      or (quick["task"] == "guided" and reasons <= _guided_r3_ok(quick["key"]))):
            sensitive = None
    if sensitive:
        category, why = sensitive
        audit.log_event(task_id, "route", agent="it_request", detail=f"R3 request, not executed: {why}")
        proposal = _ticket_proposal(base, request[:100], f"{request}\n\nI didn't perform this change. {why}.",
                                    category, diagnosis=f"I can't do that myself. {why}.")
        return {**base, "agent": "it_request", "proposal": proposal}
    if router.ticket_query(request):
        audit.log_event(task_id, "route", agent="it_request", detail="ticket desk")
        return {**base, "agent": "it_request"}
    if app_task:
        audit.log_event(task_id, "route", agent="computer_use", detail=app_task)
        return {**base, "agent": "computer_use", "cu_choice": app_task}
    if state.get("mode") == "autopilot":
        _emit("autopilot", "Autopilot mode: working it out step by step")
        return {**base, "agent": "autopilot"}
    _emit(None, "I’m checking where to start")
    try:
        choice = router.route(request)
    except ModelError as e:
        return {**base, "agent": "none", "outcome": "error", "error": str(e)}
    if (choice["agent"] == "devices" and printing.is_print_request(request) and not printing.is_print_problem(request)
            and not printing.is_print_status(request)):
        choice = {"agent": "workplace", "question": ""}         # nothing is broken: do not troubleshoot, answer from the rules
    audit.log_event(task_id, "route", agent=choice["agent"], detail=choice)
    if choice["agent"] == "none":
        # greetings, thanks, small talk, general or vague messages: a natural reply, not a list of features
        _emit(None, "Writing a reply")
        try:
            return {**base, "agent": "none", "outcome": "chat",
                    "question": specialists.chat_reply(original, history)}
        except ModelError as e:
            return {**base, "agent": "none", "outcome": "error", "error": str(e)}
    if choice["agent"] == "computer_use" and not COMPUTER_USE.quick_pick(request):
        # not one of the fixed computer tasks: the general agent can still work it out with its tools
        try:
            picked = COMPUTER_USE.pick_task(request)
        except ModelError:
            picked = {"task": "none"}
        if picked["task"] == "none":
            _emit("autopilot", "This needs a few steps: Autopilot is working it out")
            return {**base, "agent": "autopilot"}
        _emit("computer_use", f"Routed to the {LABELS['computer_use']} agent")
        return {**base, "agent": "computer_use", "cu_choice": picked}
    _emit(choice["agent"], f"I’ll check {LABELS[choice['agent']].lower()} first")
    return {**base, "agent": choice["agent"]}


def diagnose_node(state: State) -> dict:
    agent = state["agent"]
    try:
        if agent == "computer_use":
            return _diagnose_computer_use(state)
        if agent == "it_request":
            return _service_desk(state)
        if agent == "devices" and (printing.is_print_problem(state["request"]) or printing.is_print_status(state["request"])):
            return _diagnose_printing(state)
        if agent == "performance" and specialists.close_target(state["request"]):
            return _close_one(state, *specialists.close_target(state["request"]))
        if agent in ("performance", "storage") and specialists.memory_is_unclear(state["request"]):
            return _memory_overview(state)
        if agent == "performance" and specialists.is_slowness(state["request"]):
            return _explain_slowness(state)
        return _diagnose(state, DOMAINS[agent])
    except (ModelError, PolicyError) as e:
        return {"outcome": "error", "error": str(e)}


def _close_one(state: State, name: str, pid: int) -> dict:
    runner = _runner(state, "performance")
    health = _run(runner, "get_system_health", {})                      # the "before" numbers for the re-check
    proposal = specialists.close_proposal(name, pid)
    audit.log_event(state["task_id"], "proposal", agent="performance", tool=proposal.get("fix"),
                    detail={"diagnosis": proposal["diagnosis"]})
    return {"diagnostics": {"get_system_health": health}, "proposal": proposal, "tool_calls": runner.calls_made,
            **({} if proposal["fix"] else {"outcome": "no_action"})}


def _memory_overview(state: State) -> dict:
    """ "How much memory is left?": people mean storage as often as RAM, so measure both and say both."""
    _emit(state["agent"], "Checking your storage and memory")
    perf, disk = _runner(state, "performance"), _runner(state, "storage")
    health = _run(perf, "get_system_health", {})
    drives = _run(disk, "get_disk_usage", {})
    text = specialists.memory_overview_text(health, drives)
    return {"diagnostics": {"get_system_health": health, "get_disk_usage": drives},
            "tool_calls": perf.calls_made + disk.calls_made, "outcome": "no_action",
            "proposal": {"diagnosis": text, "fix": None, "reason": ""}}


def _explain_slowness(state: State) -> dict:
    """ "My laptop is so slow": measure (read-only), explain why in plain words, and let the user pick what to do.
    Nothing is changed here: a pick is a new message that goes through the approval card as usual."""
    _emit("performance", "Looking at what is using your processor, memory and disk")
    perf, disk = _runner(state, "performance"), _runner(state, "storage")
    health = _run(perf, "get_system_health", {}, label="Measuring processor and memory")
    procs = _run(perf, "get_running_processes", {}, label="Finding the heaviest apps")
    reboot = _run(perf, "check_pending_reboot", {}, label="Checking when it was last restarted")
    drives = _run(disk, "get_disk_usage", {}, label="Checking free disk space")
    diagnostics = {"get_system_health": health, "get_running_processes": procs,
                   "check_pending_reboot": reboot, "get_disk_usage": drives}
    calls = perf.calls_made + disk.calls_made
    if health.get("ok") is False and procs.get("ok") is False:
        return {"diagnostics": diagnostics, "tool_calls": calls, "outcome": "error",
                "error": f"I couldn't read how busy your computer is: {health.get('error')}"}
    ok = lambda d: d if d.get("ok") is not False else {}   # noqa: E731
    findings = specialists.slowness_findings(ok(health), ok(procs), ok(reboot), ok(drives))
    _emit("performance", "Working out why it is slow")
    text = specialists.explain_slowness(state["request"], findings, state.get("history"))
    audit.log_event(state["task_id"], "proposal", agent="performance", detail={"diagnosis": text[:300], "findings": findings})
    return {"diagnostics": diagnostics, "tool_calls": calls, "outcome": "no_action",
            "proposal": {"diagnosis": text, "fix": None, "reason": "", "choices": specialists.slowness_choices(findings)}}


def _diagnose(state: State, domain) -> dict:
    agent = domain.name
    runner = _runner(state)
    _emit(agent, "I’m choosing the checks that fit this problem")
    steps = specialists.plan(domain, state["request"])
    audit.log_event(state["task_id"], "plan", agent=agent, detail=steps)
    diagnostics = {}
    for key, step in zip(specialists.diag_keys(steps), steps):
        diagnostics[key] = _run(runner, step["tool"], step["args"])
    failed = [f"{t}: {o.get('error')}" for t, o in diagnostics.items() if o.get("ok") is False]
    if diagnostics and len(failed) == len(diagnostics):
        return {"plan": steps, "diagnostics": diagnostics, "tool_calls": runner.calls_made, "outcome": "error",
                "error": "The checks failed: " + "; ".join(failed)}
    general = agent == "howto" and bool(cfg("rag", "general_knowledge_fallback", default=True))
    access = diagnostics.get("get_printer_access_rules")
    if agent == "workplace" and access and access.get("ok") and not specialists.wants_access_action(state["request"]):
        # another ODC's printer: the answer comes straight from the organisation's rules, not from the model
        proposal = specialists.access_proposal(access)
        audit.log_event(state["task_id"], "proposal", agent=agent, tool=None,
                        detail={"diagnosis": proposal["diagnosis"][:200]})
        return {"plan": steps, "diagnostics": diagnostics, "proposal": proposal, "tool_calls": runner.calls_made,
                "outcome": "no_action"}
    try:
        if general and not specialists.kb_found_something(diagnostics):
            proposal = None                       # nothing in the knowledge base: skip straight to general knowledge
        else:
            _emit(agent, "I’m putting the findings together")
            proposal = specialists.answer(domain, state["request"], diagnostics)
            if general and not proposal.get("fix") and specialists.kb_missed(proposal["diagnosis"]):
                proposal = None                   # the articles found do not answer this question
        if proposal is None:
            _emit(agent, "Nothing in the knowledge base: answering from general knowledge")
            proposal = specialists.general_answer(state["request"], state.get("history"))
    except ModelError as e:
        return {"plan": steps, "diagnostics": diagnostics, "tool_calls": runner.calls_made,
                "outcome": "error", "error": str(e)}
    from agent import guided
    key = guided.pick(state["request"], questions=True) if agent == "howto" and proposal.get("fix") in (None, "computer_use_task") else None
    if key and not policy.is_read_only():
        # "How do I set up out of office?": the answer, then the offer to open the page and guide them through it
        offer = COMPUTER_USE.plan_guided(key)
        offer["diagnosis"] = proposal["diagnosis"]
        proposal = {**proposal, **offer}
    audit.log_event(state["task_id"], "proposal", agent=agent, tool=proposal.get("fix"),
                    detail={k: proposal.get(k) for k in ("diagnosis", "summary", "reason")})
    out = {"plan": steps, "diagnostics": diagnostics, "proposal": proposal, "tool_calls": runner.calls_made}
    if not proposal["fix"]:
        out["outcome"] = "no_action"
    return out


def _diagnose_printing(state: State) -> dict:
    """Printing: one read-only pass over every layer, then fixes for the computer side and steps for the rest."""
    runner = _runner(state, "devices")
    file_name = printing.extract_file_name(state["request"])
    _emit("devices", "Checking the print service, printers, queue and connection")
    found = _run(runner, "diagnose_printing", {"file": file_name} if file_name else {}, label="Troubleshooting printing")
    if found.get("ok") is False:
        return {"diagnostics": {"diagnose_printing": found}, "tool_calls": runner.calls_made, "outcome": "error",
                "error": f"The printing checks failed: {found.get('error')}"}
    proposal = specialists.print_proposal(printing.last())
    audit.log_event(state["task_id"], "proposal", agent="devices", tool=proposal.get("fix"),
                    detail={k: proposal.get(k) for k in ("diagnosis", "summary")})
    out = {"diagnostics": {"diagnose_printing": found}, "proposal": proposal, "tool_calls": runner.calls_made}
    if not proposal["fix"]:
        out["outcome"] = "no_action"
    return out


def _service_desk(state: State) -> dict:
    _emit("it_request", "Reading the request")
    from agent import ticket_followup as follow
    if state.get("ticket_action"):
        runner = _runner(state)
        result = follow.respond(state, runner, _run, _ticket_proposal)
        return {**result, "tool_calls": runner.calls_made}
    choice = router.ticket_query(state["request"]) or specialists.intake(state["request"])
    audit.log_event(state["task_id"], "proposal", agent="it_request", detail=choice)
    runner = _runner(state)
    if choice["action"] == "need_reason":
        return {"outcome": "chat", "question": "What would you use Copilot for? Include the business reason in "
                "your request so the approver can review it.", "choices": [
                    choices.fill("Add my business reason", "Draft a ticket for my Copilot access because ")]}
    if choice["action"] == "create":
        return {"proposal": _ticket_proposal(state, choice["title"], choice["summary"],
                                             choice["category"], choice["priority"])}
    if choice["action"] == "comment":
        ref = choice["ticket"].upper()
        comment = redact(choice["summary"])[0]
        label = f"Add a comment to {ref}"
        return {"proposal": {"fix": "add_ticket_comment", "risk": policy.R1, "summary": label,
                "diagnosis": f"Here's my draft for {ref}.", "what_changes": comment,
                "steps": [{"tool": "add_ticket_comment", "args": {"ticket": ref, "comment": comment},
                           "label": label}]}}
    options = []
    if choice["action"] in ("status", "help"):
        out = _run(runner, "get_ticket", {"ticket": choice["ticket"]})
        detail = runner.ticket_detail or out
        text = _status_text(detail)
        if detail.get("system") == "ServiceNow" and detail.get("ok"):
            text, options = follow.present(detail, text, choice["action"])
            return {"diagnostics": {"tickets": out}, "tool_calls": runner.calls_made,
                    "outcome": "no_action", "journey": follow.context(detail),
                    "proposal": {"diagnosis": text, "fix": None, "choices": options}}
    else:
        status = choice.get("filter", "all")
        scope = choice.get("scope", "all")
        offset = choice.get("offset", 0)
        out = _run(runner, "list_my_tickets", {"status": status, "scope": scope, "offset": offset})
        rows = out.get("tickets", [])
        total = out.get("count", 0)
        end = offset + len(rows)
        text = ("I didn’t find any matching tickets in the available sources." if not rows else
                f"Showing **{offset + 1}–{end} of {total}** tickets, most recent first.\n\n" + "\n".join(
            f"- **{t['ref']}** {t['title']} — {t['status']}" + (f", {t['priority']}" if t.get("priority") else "")
            + (f", opened {t['created']}" if t.get("created") else "") + (f" · {t['system']}" if t.get("system") else "")
            for t in rows))
        if rows and total > end:
            label = {"servicenow": "ServiceNow tickets", "requests": "ServiceNow requests", "items": "requested items",
                     "incidents": "incidents"}.get(scope, "tickets")
            options.append(choices.send("Next tickets", f"Show my {status} {label} starting at {end + 1}"))
        for row in rows:
            if row["system"] == "ServiceNow":
                ref = row["ref"]
                options.append(choices.send(ref, f"Show details of {ref}", row["title"]))
        if any(r["system"] == "ServiceNow" for r in rows):
            text += "\n\nSend a number to read its description, or ask me to help resolve it."
        if out.get("unavailable"):
            text += "\n\nI couldn’t refresh " + ", ".join(out["unavailable"]) + ". Saved copies may be outdated."
        if not out.get("ok") or out.get("truncated"):
            text = "I couldn’t load your tickets. Try refreshing Tobi Hub."
    return {"diagnostics": {"tickets": out}, "tool_calls": runner.calls_made, "outcome": "no_action",
            "proposal": {"diagnosis": text, "fix": None, "choices": options}}


def _status_text(out: dict) -> str:
    if not out.get("ok"):
        return out.get("error", "I could not find that ticket.")
    if out.get("truncated"):
        return "That ticket has a long history. Open Tobi Hub to see the details."
    where = f" in {out['system']}" if out.get("system") else ""
    opened = f", opened {out['created']}" if out.get("created") else ""
    text = f"Ticket **{out['ref']}**{where} \"{out['title']}\" is **{out['status']}** (priority {out['priority'] or 'not set'}{opened})."
    if out.get("assigned_to"):
        text += f" Assigned to {out['assigned_to']}."
    if out.get("system") == "ServiceNow":
        body = out.get("description")
        if body:
            # Display external text literally. No Markdown links, images or actions from a ticket.
            heading = ("Saved description on this PC · unavailable in ServiceNow" if out.get("local_description")
                       else "ServiceNow description")
            text += f"\n\n**{heading}**\n\n```\n" + body.replace("```", "ˋˋˋ") + "\n```"
        elif not out.get("note"):
            text += "\n\nNo description was available to this account."
    from agent.ticket_followup import literal
    if out.get("resolution"):
        text += "\n\nResolution from IT\n\n" + literal(out["resolution"])
    for c in out.get("comments") or []:
        text += "\n\nReply from IT\n\n" + literal(f"{c.get('by') or 'IT'} · {str(c.get('at') or '')[:16]}\n{str(c.get('text') or '')[:400]}")
    if out.get("url"):
        text += f"\n\n[Open it in {out.get('system') or 'the IT portal'}]({out['url']})"
    if out.get("note"):
        text += f"\n\n({out['note']})"
    return text


def _desktop_app(state: State, choice: dict) -> dict:
    key = choice["app"]
    label = COMPUTER_USE._APP_NAMES.get(key, key.title())
    lookup = choice["task"] == "lookup_app"
    runner = _runner(state, "software" if lookup else "computer_use")
    tool = "find_installed_software" if lookup else "check_desktop_app"
    args = {"search": key} if lookup else {"name": key}
    result = _run(runner, tool, args, label=f"Checking for {label} on this computer")
    base = {"diagnostics": {tool: result}, "tool_calls": runner.calls_made}

    def answer(text, options=None):
        return {**base, "outcome": "chat", "question": text, "choices": options or []}

    if not result.get("ok"):
        return answer(f"I couldn't check {label} in this Windows session. Please try again.")
    if lookup:
        if result.get("matches"):
            return answer(f"I found a program matching {label}. I can’t start it directly. "
                          "Press the Windows key, type its name and choose the matching app.")
        return answer(f"I couldn't find {label} in the installed programs I can check. "
                      "Is it listed under another name, or did you mean a website?",
                      [choices.send("Search the web", f"Search the web for {key}")])

    count = result["windows"]
    available = result.get("available")
    if choice["task"] == "app_status":
        if count:
            minimized = result.get("minimized", 0)
            detail = f" {minimized} of them are minimized." if minimized else ""
            if minimized == 1:
                detail = " It's minimized." if count == 1 else " One is minimized."
            message = f"I found {count} open {label} window{'s' if count != 1 else ''} in this session.{detail}"
            if choice.get("retry") and not policy.is_read_only():
                plan = COMPUTER_USE.plan_close_app({"name": key, "what": "app"})
                if plan["fix"]:
                    plan["diagnosis"] = message + " I can try closing it again."
                    return {**base, "proposal": plan}
            return answer(message, [] if policy.is_read_only() else [choices.send(f"Close {label}", f"Close {label}")])
        if choice.get("retry"):
            return answer(f"I checked again, including minimized windows. I can't see a {label} window in this "
                          "Windows session. Is it on your local desktop or inside the remote desktop?",
                          [choices.send("Check again", f"Is {label} open?")])
        if available is not False:
            found = f"{label} is installed. " if available else ""
            return answer(found + f"I don't see an open {label} window in this session. I haven't tried starting it.",
                          [choices.send(f"Open {label}", f"Open {label}")] if available and not policy.is_read_only() else [])
    if available is False:
        detail = f"I can see {label} open, but " if count else ""
        return answer(detail + f"I couldn't locate the approved {label} program on this computer.",
                      [choices.ticket(f"Help me locate {label}")])
    return {**base, "proposal": COMPUTER_USE.plan_open_app(key)}


def _diagnose_computer_use(state: State) -> dict:
    _emit("computer_use", "Working out which task this is")
    choice = state.get("cu_choice") or COMPUTER_USE.pick_task(state["request"])
    audit.log_event(state["task_id"], "proposal", agent="computer_use", detail=choice)
    if choice["task"] == "none":
        return {"outcome": "unsupported", "question":
                "I can open websites, apps and folders, search the web and open a result, install approved software, "
                "write text you put in quotes into Notepad and save it, write a system health note in Notepad, "
                "or download the latest report from the test portal. Tell me which one you want, for example "
                "\"open youtube.com in Chrome\" or \"install 7-Zip\". For anything else, tell me what the problem is."}
    if choice["task"] in ("app_status", "lookup_app"):
        return _desktop_app(state, choice)
    if policy.is_read_only():
        return {"outcome": "refused", "error": "Read-only mode is on, so no changes can be made."}
    try:
        if choice["task"] == "open_website":
            return {"diagnostics": {}, "proposal": COMPUTER_USE.plan_open_website(choice)}
        if choice["task"] == "open_app":
            return _desktop_app(state, choice)
        if choice["task"] in ("close_app", "close_apps"):
            proposal = (COMPUTER_USE.plan_close_apps(choice["names"]) if choice["task"] == "close_apps"
                        else COMPUTER_USE.plan_close_app(choice))
            return {"diagnostics": {}, "proposal": proposal, **({} if proposal["fix"] else {"outcome": "no_action"})}
        if choice["task"] == "write_note":
            if choice.get("compose"):            # the user described the content: write it first, show it, then save
                _emit("computer_use", "Writing the note for you")
                try:
                    wrote = specialists.compose_note(state["request"], state.get("history"))
                except ModelError as e:
                    return {"outcome": "error", "error": f"I could not write the note: {e}"}
                choice = {**choice, "text": wrote["text"], "intro": wrote["intro"],
                          "filename": choice.get("filename") or wrote["title"]}
            return {"diagnostics": {}, "proposal": COMPUTER_USE.plan_write_note(choice)}
        if choice["task"] == "guided":
            return {"diagnostics": {}, "proposal": COMPUTER_USE.plan_guided(choice["key"])}
        if choice["task"] == "open_settings":
            return {"diagnostics": {}, "proposal": COMPUTER_USE.plan_open_settings(choice["page"])}
        if choice["task"] == "open_folder":
            return {"diagnostics": {}, "proposal": COMPUTER_USE.plan_open_folder(choice["folder"])}
        if choice["task"] == "open_file":
            proposal = COMPUTER_USE.plan_open_file(choice)
            return {"diagnostics": {}, "proposal": proposal, **({} if proposal["fix"] else {"outcome": "no_action"})}
        if choice["task"] == "delete_file":
            proposal = COMPUTER_USE.plan_delete_file(choice)
            return {"diagnostics": {}, "proposal": proposal, **({} if proposal["fix"] else {"outcome": "no_action"})}
        if choice["task"] == "save_as_pdf":
            proposal = COMPUTER_USE.plan_save_as_pdf(choice)
            return {"diagnostics": {}, "proposal": proposal, **({} if proposal["fix"] else {"outcome": "no_action"})}
        if choice["task"] == "search_web":
            return {"diagnostics": {}, "proposal": COMPUTER_USE.plan_search_web(choice)}
        if choice["task"] == "find_site":
            # Search agent: look the site up on the web first (read-only), then propose opening the best match.
            wr = _runner(state, "web")
            found = _run(wr, "web_search", {"query": f"{choice['query']} official website"},
                         label=f"Searching the web for {choice['query']}")
            return {"diagnostics": {"web_search": found}, "tool_calls": wr.calls_made,
                    "proposal": COMPUTER_USE.plan_find_site(choice, found.get("results") or [], found.get("error", ""))}
        if choice["task"] == "install_software":
            proposal = COMPUTER_USE.plan_install(choice["package"])
            return {"diagnostics": {}, "proposal": proposal, **({} if proposal["fix"] else {"outcome": "no_action"})}
    except (ValueError, PolicyError) as e:
        return {"outcome": "refused", "error": f"{e}."}
    if choice["task"] == "clarify":           # the request could mean different things: ask first, do nothing yet
        return {"outcome": "chat", "question": choice["question"]}
    if choice["task"] == "hello_sign_in":
        return {"diagnostics": {}, "proposal": COMPUTER_USE.plan_hello_sign_in()}
    if choice["task"] == "password_reset":
        try:
            return {"diagnostics": {}, "proposal": COMPUTER_USE.plan_password_reset()}
        except PolicyError as e:
            return {"outcome": "refused", "error": f"{e}."}
    if choice["task"] == "browser_task":
        return {"diagnostics": {}, "proposal": COMPUTER_USE.plan_browser_task(choice["task_id"])}
    # The health numbers come from the Performance and Storage agents' read-only tools.
    perf = _runner(state, "performance")
    health = _run(perf, "get_system_health", label="Collecting system health")
    stor = ToolRunner(state["task_id"], "storage", calls_made=perf.calls_made)
    disks = _run(stor, "get_disk_usage", label="Collecting disk usage")
    if health.get("ok") is False:
        return {"tool_calls": stor.calls_made, "outcome": "error",
                "error": f"Could not read the system health: {health.get('error')}"}
    return {"diagnostics": {"get_system_health": health, "get_disk_usage": disks},
            "proposal": COMPUTER_USE.plan_health_note(health, disks), "tool_calls": stor.calls_made}


def gate_node(state: State) -> dict:
    """Policy gate: Python checks tier, allow-lists, read-only mode and the tool budget before anything pauses or runs."""
    proposal = state["proposal"]
    if proposal["fix"] in ("escalate", "raise_ticket") and desktop_requests.navigation_only(
            state.get("original_request") or state["request"]):
        return {"outcome": "chat", "proposal": {}, "question":
                "I can’t do that directly. Which app and control are you looking at? I can walk you through it."}
    if proposal["fix"] == "escalate":
        proposal = _ticket_proposal(state, state["request"][:100],
                                    f"{state['request']}\n\n{proposal['diagnosis']}",
                                    "security" if state["agent"] == "security" else "incident",
                                    diagnosis=proposal["diagnosis"])
    steps = proposal["steps"]
    try:
        for step in steps:
            step["args"] = policy.check_step(step.get("domain") or state["agent"], step["tool"], step["args"])
        limit = int(cfg("limits", "max_tool_calls_per_request", default=10))
        if state.get("tool_calls", 0) + len(steps) > limit:
            raise PolicyError(f"This plan needs more than the {limit} tool calls allowed per request")
    except PolicyError as e:
        audit.log_event(state["task_id"], "blocked", agent=state["agent"], detail=str(e))
        return {"outcome": "refused", "error": str(e)}
    _emit(state["agent"], "Please review this before I continue")
    return {"proposal": proposal}


def approval_node(state: State) -> dict:
    proposal = state["proposal"]
    answer = interrupt({
        "agent": LABELS[state["agent"]],
        "say": proposal.get("ask") or voice.offer(proposal["summary"]),
        "style": "offer" if proposal.get("offer") else "action",
        "diagnosis": _with_understood(state, proposal["diagnosis"]),
        "summary": proposal["summary"],
        "what_changes": proposal["what_changes"],
        "risk": proposal.get("risk", policy.R1),
        "steps": [s["label"] for s in proposal["steps"]],
    })
    approved = bool(answer.get("approved")) if isinstance(answer, dict) else bool(answer)
    decision = "approved" if approved else "rejected"
    audit.log_event(state["task_id"], "approval", agent=state["agent"], tool=proposal["fix"],
                    args=[s["args"] for s in proposal["steps"]], risk_level=proposal.get("risk", policy.R1),
                    detail=decision)
    return {"decision": decision, **({} if approved else {"outcome": "rejected"})}


def execute_node(state: State) -> dict:
    runner = _runner(state)
    if state["proposal"].get("expected") and support.undo_proposal() != state["proposal"]:
        return {"outcome": "refused", "error": "The saved preference has changed. Please check it again."}
    if state.get("decision") != "approved":
        return {"outcome": "refused", "error": "I need your approval."}
    try:
        if state["proposal"].get("source_ticket"):
            from agent import ticket_followup
            blocked = ticket_followup.recheck(state["proposal"], runner, _run)
            if blocked:
                return {**blocked, "tool_calls": runner.calls_made}
            state = {**state, "tool_calls": runner.calls_made}
        if state["proposal"]["fix"] in ("calendar_connect", "calendar_remind"):
            from agent import meetings
            return meetings.execute(state, runner)
        if state["proposal"]["fix"] == "raise_ticket":
            return _open_ticket(state, runner)
        if state["proposal"]["fix"] == "add_ticket_comment":
            step = state["proposal"]["steps"][0]
            out = _run(runner, step["tool"], step["args"], approved=True)
            if not out.get("ok"):
                if state["proposal"].get("source_ticket"):
                    ref = step["args"]["ticket"]
                    return {"outcome": "chat", "question": f"I couldn’t confirm the comment on {ref}. "
                            "Check the latest replies before trying again. I haven’t opened another ticket.",
                            "choices": [choices.send("Check replies", "Status of "+ref)]}
                return {"outcome": "error", "error": out.get("error", "I couldn't add that comment.")}
            where = out.get("system") or "Tobi Hub on this computer"
            if state["proposal"].get("source_ticket"):
                return {"outcome": "chat", "tool_calls": runner.calls_made,
                        "question": f"I sent your follow-up to {out['ref']} in {where}. "
                                    "The comment doesn’t automatically reopen the ticket.",
                        "choices": [choices.send("Check replies", "Status of "+out["ref"])]}
            return {"outcome": "done", "tool_calls": runner.calls_made,
                    "proposal": {"fix": None, "summary": f"Add your comment to {out['ref']} in {where}"}}
    except PolicyError as exc:
        return {"outcome": "refused", "error": str(exc)}
    results = []
    before = None
    if _guide_spec(state["proposal"]) and any(s.get("tool") in _OPENERS for s in state["proposal"]["steps"]):
        from tools import screen
        before = screen.snapshot()         # so the guide finds the window that opens, whatever it is called
    for step in state["proposal"]["steps"]:
        try:
            if step.get("domain"):      # a step may use a tool from another domain (for example the directory connector)
                runner.agent = step["domain"]
            result = _run(runner, step["tool"], step["args"], approved=True, label=step["label"])
        except PolicyError as e:
            result = {"ok": False, "error": str(e)}
        results.append(result)
        if result.get("ok") is False and not state["proposal"].get("independent_closes"):
            break  # dependent steps must stop at the first failure
    return {"fix_results": results, "tool_calls": runner.calls_made, **({"window_before": before} if before else {})}


def verify_node(state: State) -> dict:
    agent = state["agent"]
    proposal = state.get("proposal") or {}
    if proposal.get("fix") in ("clean_personal_temp", "recycle_reviewed_copy"):
        from agent import cleanup
        runner = _runner(state, "storage")
        reply = cleanup.finish(proposal, state["fix_results"][0], lambda name, args: _run(runner, name, args))
        return {**reply, "tool_calls": runner.calls_made}
    if proposal.get("offer") and not proposal.get("recheck"):   # a small extra the user said yes to: nothing to re-check
        ok = all(r.get("ok") is not False for r in state.get("fix_results", []))
        # "done", not "fixed": opening a page is not a verified fix, so no "Done and verified" badge
        return {"comparison": [], "verify_note": "", "outcome": "done" if ok else "not_fixed"}
    _emit(agent, "Checking the result: running the checks again")
    runner = _runner(state)
    try:
        v = specialists.verify(runner, state)
    except PolicyError as e:
        v = {"comparison": [], "fixed": False, "note": f"Could not verify: {e}"}
    # A fix whose step failed is never reported as fixed, whatever the re-check shows.
    if proposal.get("independent_closes") and proposal.get("missing"):
        v["fixed"] = False
        v["note"] = "I couldn't verify every requested app."
    if any(r.get("ok") is False for r in state.get("fix_results", [])):
        v["fixed"] = False
        v["note"] = "The fix did not complete, so the problem is not confirmed as solved."
    audit.log_event(state["task_id"], "result", agent=agent, detail=v)
    if v["fixed"] and agent == "computer_use":
        v["comparison"] = []          # a simple task that worked: a one-line "Done!", no Before/After table
    simple = v["fixed"] and (proposal.get("verify") == "steps_ok" or v.get("action_only"))     # "opened X": done, but nothing to verify
    out = {"comparison": v["comparison"], "verify_note": v["note"],
           "outcome": "done" if simple else "fixed" if v["fixed"] else "not_fixed", "tool_calls": runner.calls_made}
    # A failed fix is not permission to submit a second action. Offer a reviewed handoff.
    return out


def _ticket_line(ticket: dict | None) -> str:
    if not ticket:
        return ""
    if not ticket.get("system"):
        return (f"I saved **{ticket['ref']}** in Tobi Hub on this computer. "
                "Your IT team hasn't received it because no ticket service is connected.")
    if ticket.get("delivery_unknown"):
        return (f"I saved **{ticket['ref']}** here. I couldn’t confirm delivery to {ticket['system']}. "
                "Check the portal before trying again. I won’t automatically send another copy.")
    if ticket.get("sync_error"):
        return (f"I saved **{ticket['ref']}** here. {ticket['system']} isn’t accepting the request yet. "
                "I’ll send it there automatically when the desktop watcher can reach the service.")
    where = f" in {ticket['system']}" if ticket.get("system") and not ticket.get("sync_error") else ""
    link = f" ([open it]({ticket['url']}))" if ticket.get("url") else ""
    line = f"I opened ticket **{ticket['ref']}**{where} (priority {ticket['priority']}){link}."
    if ticket.get("description_verified") is False:
        line += " I saved your description here, but couldn’t verify it in ServiceNow. Check the ticket before adding a reply."
    elif ticket.get("description_verified"):
        line += " I verified the description in ServiceNow."
    line += f" Ask me \"status of {ticket['ref']}\" any time"
    if ticket.get("system") and not ticket.get("sync_error"):
        line += ", and I'll tell you here when IT updates it or replies"
    line += "."
    return line


def _with_understood(state: State, text: str) -> str:
    """Put the line that says what Tobi understood before the answer, unless the answer already says it."""
    said = (state.get("understood") or "").strip()
    if not said or said.lower()[:40] in (text or "").lower():
        return text
    return f"{said}\n\n{text}".strip()


def report_node(state: State) -> dict:
    outcome = state.get("outcome", "error")
    agent = state.get("agent")
    proposal = state.get("proposal") or {}
    ticket = state.get("ticket")
    parts = []
    options, shown = state.get("choices") or [], ""
    if outcome == "rejected" and proposal.get("fix") in ("clean_personal_temp", "recycle_reviewed_copy"):
        parts.append("Okay, I left the files in place.")
    elif outcome == "rejected" and proposal.get("fix") in ("calendar_connect", "calendar_remind"):
        parts.append("Okay, I haven’t set a reminder." if proposal["fix"] == "calendar_remind" else
                     "Okay, I haven’t connected Calendar.")
        options = [choices.send("Check call setup", "Check meeting readiness")]
    elif outcome == "escalated" and not proposal:
        parts.append(f"I can't do this myself. {state.get('error')}.")
        parts.append(_ticket_line(ticket))
    elif outcome == "escalated":
        if proposal.get("fix") != "raise_ticket":
            parts.append(proposal.get("diagnosis", ""))
        parts.append(_ticket_line(ticket))
    elif outcome == "refused":
        parts.append(f"The safety policy blocked this action: {state.get('error')} Nothing was changed.")
    elif outcome == "chat":
        parts.append(state.get("question") or "Hi! What can I help you with today?")
    elif outcome == "unsupported":
        parts.append(state.get("question") or
                     "I did not understand that as an IT request. Tell me what is wrong with your computer, "
                     "account, network, printer or software, or ask me how to do something.")
    elif outcome == "error":
        parts.append(f"I had to stop: {state.get('error')}")
    else:
        if outcome == "rejected" and proposal.get("offer"):
            parts.append("No problem! Just ask if you need anything else.")
            outcome = "chat"                          # a "no thanks" to a small offer: a plain reply, no status badge
        elif outcome == "rejected":
            options = choices.after_no(agent, proposal, state.get("request", ""))
            lead = voice.declined() + (" Here's what I can do instead:" if options else " Just ask if you need anything else.")
            shown = lead
            # the full text lists them too: for the chat history, the audit log and screens without buttons
            parts.append("\n".join([lead] + [f"- {c['label']}" for c in options]))
        elif outcome in ("fixed", "done", "not_fixed"):
            # the diagnosis was already on the approval card: now just say what happened, like a person would
            failed = [r for r in state.get("fix_results", []) if r.get("ok") is False]
            if proposal.get("independent_closes"):
                for step, result in zip(proposal["steps"], state.get("fix_results", [])):
                    label = step["label"][6:]
                    parts.append(f"Closed {label}." if result.get("ok") else
                                 f"{label} — {result.get('error') or 'I could not confirm it closed.'}")
                parts.extend(proposal["missing"])
                options = [choices.send(step["label"] + " again", step["label"])
                           for step, result in zip(proposal["steps"], state.get("fix_results", []))
                           if not result.get("ok")]
                options.extend(choices.send(f"Check {label}", f"Is {label} open?") for label in proposal["unseen"])
                options = options[:4]
            elif outcome in ("fixed", "done"):
                parts.append(voice.done(proposal.get("summary", ""), state.get("verify_note", "")))
                if _guide_spec(proposal):
                    parts.append("I'll stay with you on this page and tell you each next step as you go. "
                                 "Type \"stop\" any time.")
            else:
                why = (failed[0].get("error") or failed[0].get("output")) if failed else state.get("verify_note")
                if any(s.get("tool") == "close_window" and s["args"].get("what") == "tab"
                       for s in proposal.get("steps", [])):
                    from tools.windows import TAB_HELP
                    parts.append(why if why and "×" in why else TAB_HELP)
                else:
                    parts.append(voice.failed(proposal.get("summary", ""), str(why or "")))
                if ticket:
                    parts.append(_ticket_line(ticket))
        else:
            parts.append(proposal.get("diagnosis", ""))
    if outcome in ("no_action", "escalated", "unsupported") and parts:
        parts[0] = _with_understood(state, parts[0])     # "So your laptop freezes when Teams is open ..." first
    report = "\n\n".join(p.strip() for p in parts if p and p.strip())
    try:
        if not options:
            options, shown = choices.build(state, outcome, report)
    except Exception:                  # the buttons are an extra: they must never break an answer
        options, shown = [], ""
    if outcome in ("fixed", "done") and agent in ("devices", "performance", "network", "storage", "settings") and not _guide_spec(proposal):
        options = [choices.send("That fixed it", "That fixed it"), choices.send("Still stuck", "Still not working")]
        if proposal.get("fix") == "set_user_preference":
            options.append(choices.send("Undo setting", "Undo last setting"))
    if outcome == "not_fixed" and agent != "computer_use":
        options = [choices.ticket(state["request"][:130] + " — " + (proposal.get("summary") or "")[:65] +
                                  ". " + (state.get("verify_note") or "")[:95]), choices.send("What changed?", "What changed?")]
    if desktop_requests.navigation_only(state.get("original_request") or state.get("request") or ""):
        options = [c for c in options if not c.get("send", "").lower().startswith("raise a ticket")]
    shown = shown or report
    if state.get("secret_found"):
        warning = ("⚠️ Your message contained what looks like a password or key. I removed it before reading "
                   "or logging the message. Never share passwords in chat; if it was real, change it now.")
        report, shown = f"{report}\n\n{warning}".strip(), f"{shown}\n\n{warning}".strip()
    audit.log_event(state["task_id"], "report", agent=agent, detail={"outcome": outcome, "report": report})
    audit.finish_task(state["task_id"], agent, outcome, report)
    try:
        lines = basis.build({**state, "outcome": outcome})
    except Exception:                  # the explanation must never break an answer
        lines = []
    spec = _guide_spec(proposal) if outcome in ("fixed", "done") else None
    guide = {**spec, "goal": state.get("original_request") or state.get("request", ""),
             "before": state.get("window_before")} if spec else None
    return {"report": report, "outcome": outcome, "basis": lines, "choices": options, "chat_text": shown,
            **({"guide": guide} if guide else {})}


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------
def _next_or_report(next_node: str):
    return lambda state: "report" if state.get("outcome") else next_node


def _after_route(state: State) -> str:
    if state.get("outcome"):
        return "report"
    if state.get("proposal"):
        return "gate"
    return "auto_think" if state.get("agent") == "autopilot" else "diagnose"


def _after_think(state: State) -> str:
    if state.get("outcome") or state.get("auto_next") == "final":
        return "report"
    return "auto_run" if state.get("auto_next") == "run" else "auto_approval"


def build_graph(checkpointer=None):
    g = StateGraph(State)
    g.add_node("route", route_node)
    g.add_node("diagnose", diagnose_node)
    g.add_node("gate", gate_node)
    g.add_node("approval", approval_node)
    g.add_node("execute", execute_node)
    g.add_node("verify", verify_node)
    g.add_node("report", report_node)
    g.add_node("auto_think", autopilot.think_node)
    g.add_node("auto_approval", autopilot.approval_node)
    g.add_node("auto_run", autopilot.run_node)
    g.add_edge(START, "route")
    g.add_conditional_edges("route", _after_route, ["diagnose", "auto_think", "gate", "report"])
    g.add_conditional_edges("auto_think", _after_think, ["auto_run", "auto_approval", "report"])
    g.add_conditional_edges("auto_approval", lambda s: "auto_run" if s.get("auto_approved") else "auto_think",
                            ["auto_run", "auto_think"])
    g.add_edge("auto_run", "auto_think")
    g.add_conditional_edges("diagnose", _next_or_report("gate"), ["gate", "report"])
    g.add_conditional_edges("gate", _next_or_report("approval"), ["approval", "report"])
    g.add_conditional_edges("approval", _next_or_report("execute"), ["execute", "report"])
    g.add_conditional_edges("execute", _next_or_report("verify"), ["verify", "report"])
    g.add_edge("verify", "report")
    g.add_edge("report", END)
    if checkpointer is None:
        conn = sqlite3.connect(data_path("checkpoint_db"), check_same_thread=False)
        checkpointer = SqliteSaver(conn)
    return g.compile(checkpointer=checkpointer)
