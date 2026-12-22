"""Runs the graph until it finishes or pauses for approval. Shared by the CLI and Streamlit."""
from __future__ import annotations

import uuid
from typing import Callable

from langgraph.types import Command


def new_task_id() -> str:
    return uuid.uuid4().hex[:12]


def _drive(graph, payload, task_id: str, on_status: Callable[[dict], None] | None) -> dict:
    config = {"configurable": {"thread_id": task_id}, "recursion_limit": 120}
    for mode, chunk in graph.stream(payload, config, stream_mode=["custom", "updates"]):
        if mode == "custom" and on_status:
            on_status(chunk)
    snapshot = graph.get_state(config)
    pending = [i for task in snapshot.tasks for i in task.interrupts]
    state = dict(snapshot.values)
    if pending:
        card = dict(pending[0].value)
        plan = state.get("proposal") or {}
        if plan.get("fix") in ("recycle_reviewed_copy", "clean_personal_temp"):
            card["cleanup"] = plan["fix"]
        if plan.get("fix") == "recycle_reviewed_copy":
            from agent.cleanup import pair_text, review_data
            args = plan["steps"][0]["args"]
            data = review_data(args["review"])
            if data:
                card["diagnosis"] = pair_text(data, args["index"]) + "\n\n" + card["diagnosis"]
        if plan.get("fix") == "calendar_remind":
            from connectors import gcal
            args = plan["steps"][0]["args"]
            event = gcal.selected(args["ref"], args["index"])
            if event:
                card["say"] = f"Remind you about {event['title']}?"
                card["what_changes"] = event["title"] + "\n\n" + card["what_changes"]
        return {"status": "needs_approval", "task_id": task_id, "approval": card}
    journey = state.get("journey") or {}
    if journey.get("flow") == "folder_review" and not journey.get("completed"):
        from agent.cleanup import render
        state["report"] = state["chat_text"] = render(journey)
    if journey.get("flow") == "calendar" and journey.get("ref"):
        from agent.meetings import render
        state["report"] = state["chat_text"] = render(journey)
    return {"status": "done", "task_id": task_id, "state": state}


def start(graph, request: str, on_status=None, task_id: str | None = None, mode: str | None = None,
          history: list | None = None, followup: str | None = None, journey: dict | None = None) -> dict:
    """mode="autopilot" sends the request to the general agent instead of letting the router choose.
    history: the earlier turns of this chat ([{"role": "user"|"assistant", "text"}]), so follow-ups are understood.
    followup: set for a clicked option, "exact" (a complete request) or "choice" (an answer to Tobi's question)."""
    task_id = task_id or new_task_id()
    # LangGraph can persist the input before the first node runs.
    from safety.redact import redact
    request, found = redact(request)
    history = [{**turn, "text": redact(turn.get("text", ""))[0]} for turn in history or []]
    payload = {"task_id": task_id, "request": request, "secret_found": found, **({"mode": mode} if mode else {}),
               **({"history": list(history)} if history else {}), **({"followup": followup} if followup else {})}
    if journey:
        payload["previous_step"] = journey
    return _drive(graph, payload, task_id, on_status)


def resume(graph, task_id: str, approved: bool, on_status=None) -> dict:
    return _drive(graph, Command(resume={"approved": bool(approved)}), task_id, on_status)
