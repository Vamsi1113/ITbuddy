"""Calendar conversations. Only opaque, short-lived references go through the graph."""
from __future__ import annotations

from datetime import datetime, timedelta
import math
import re
import time

from agent.choices import send
from agent.meeting_reminders import clock, join
from connectors import gcal
from safety import audit, policy

CONNECT = send("Connect Google Calendar", "Connect Google Calendar")
CHECK = send("Check my calendar", "Check my Google Calendar")
READY = send("Check call setup", "Check meeting readiness")


def intent(q):
    if re.fullmatch(r"(?:please )?(?:connect|reconnect|sign in to|link) (?:my )?google cal[ea]nd[ae]r", q):
        return "connect"
    if re.search(r"\b(?:readiness|setup|camera|mic|microphone|audio|sound|video|trouble|failed|"
                 r"can't|cannot|unable|won't|problem|not working|meeting room|schedule a|create|cancel|delete|"
                 r"move|reschedule|send|invite someone|how (?:can|do) i)\b", q):
        return ""
    if re.search(r"\b(?:calendar|calender|agenda)\b", q) and re.search(
            r"\b(?:on|check|look|read|show|meetings?|events?|today|tomorrow|next|upcoming|my)\b", q):
        return "check"
    if re.search(r"\b(?:meetings?|meet|google meet call)\b", q) and re.search(
            r"\b(?:i have|i've got|i got|do i|any|my next|my upcoming|when|what time|what's my|"
            r"today|tomorrow|soon|upcoming|now|in \d+ ?min\w*|remind me|join my|my meet(?:ing)? link|"
            r"show (?:me )?my meetings?|my meeting starts|my meeting about)\b", q):
        return "check"
    return ""


def _chat(text, options=(), **journey):
    return dict(outcome="chat", question=text, choices=list(options),
                journey={"flow": "calendar", **journey} if journey else {})


def _proposal(tool, summary, note, **args):
    return dict(proposal=dict(fix=tool, summary=summary, diagnosis=summary, what_changes=note,
                              steps=[dict(tool=tool, domain="gcal", args=args, label=summary)]))


def _remind(ref, index, minutes):
    item = gcal.selected(ref, index)
    if not item or item["start"] - minutes*60 <= time.time():
        return _chat("That reminder time has passed or the selection expired. Check the invitation again.", [CHECK])
    return _proposal("calendar_remind", "Set a reminder for " + clock(item["start"] - minutes*60),
                     "Meeting starts " + clock(item["start"]) + ". I’ll show a reminder in TOBI on this PC. "
                     "Keep TOBI running and your PC awake. I won’t join or change your calendar.",
                     ref=ref, index=index, minutes=minutes)


def _display(ref, indices, note=""):
    items = gcal.lookup(ref)
    if not items or not indices:
        return _chat("Please check your calendar again.", [CHECK])
    options = []
    if len(indices) > 1:
        options = [send(f"Meeting {n}", f"Show meeting {n}") for n in range(1, len(indices)+1)]
    else:
        seconds = items[indices[0]]["start"] - time.time()
        if seconds > 0:
            options.append(send("Remind me at the start", "Remind me when it starts"))
        if seconds > 300:
            options.append(send("5 minutes before", "Remind me 5 minutes before"))
        options.append(READY)
    return _chat("I checked your Google Calendar.", options, ref=ref, indices=indices, note=note)


def render(journey):
    """Expand the private meeting card only after the graph has finished."""
    items = gcal.lookup(journey["ref"])
    if not items:
        return "Please check your calendar again."
    indices = journey["indices"]
    lines = [journey.get("note", "")]
    for n, index in enumerate(indices, 1):
        event = items[index]
        seconds = event["start"] - time.time()
        when = "In progress" if seconds <= 0 else f"Starts in {math.ceil(seconds/60)} min"
        title = event["title"] + (" · Tentative" if event["tentative"] else "")
        prefix = f"{n}. " if len(indices) > 1 else ""
        start, end = (datetime.fromtimestamp(event[k]).astimezone() for k in ("start", "end"))
        finish = end.strftime("%I:%M %p" if start.date() == end.date() else "%d %b %I:%M %p")
        interval = start.strftime("%a, %d %b · %I:%M %p") + " to " + finish + end.strftime(" UTC%z")
        lines.append(f"**{prefix}{title}**\n\n{interval} · {when}\n\n{join(event)}")
    if len(indices) > 1:
        lines.append("Which meeting would you like help with?")
    elif seconds > 0:
        lines.append("Would you like me to remind you when it starts?")
    return "\n\n".join(filter(None, lines))


def _check(q, runner):
    result = runner.run("calendar_events")
    if not result.get("ok"):
        if result.get("connect"):
            return _chat(result.get("error") or "I need read-only access to Google Calendar to check the time "
                         "and find the Meet link. You can still check your camera and audio.", [READY, CONNECT], retry=True)
        return _chat(result.get("error", "I couldn’t read Google Calendar."), [CHECK, READY])
    ref = result.get("ref")
    items = gcal.lookup(ref)
    if items is None:
        return _chat("I couldn’t confirm your schedule. You can still check your call setup.", [READY, CHECK])
    now = time.time()
    today = datetime.fromtimestamp(now).date()
    day = today + timedelta(days=1) if "tomorrow" in q else today if "today" in q else None
    indices = [i for i,e in enumerate(items) if not day or datetime.fromtimestamp(e["start"]).date() == day]
    if not indices:
        period = "today" if day == today else "tomorrow" if day else "in the next 48 hours"
        return _chat(f"I found no current or upcoming timed events {period} on your primary Google Calendar. "
                     "If you expected a meeting, check the account or invitation.", [CHECK, READY])
    future = [i for i in indices if items[i]["start"] > now]
    note = ""
    target = re.search(r"\bin (\d{1,3}) ?min", q)
    if target:
        delta = int(target[1])
        near = [i for i in future if abs(items[i]["start"]-now-delta*60) <= 120]
        if near:
            indices = near
        else:
            note = f"I don’t see a meeting starting in about {delta} minutes. Here’s what I found instead."
    if ("next" in q or target) and not note and future:
        eligible = [i for i in indices if i in future]
        if eligible:
            indices = [i for i in eligible if items[i]["start"] == items[eligible[0]]["start"]]
    if len(indices) > 4:
        note += " Showing the first four events."
    return _display(ref, indices[:4], note.strip())


def route(state, request):
    q = " ".join(request.lower().replace("’", "'").strip(" .!?").split())
    prev = state.get("previous_step") or {}
    active = prev.get("flow") == "calendar"
    action = intent(q)
    if active and prev.get("retry") and q in ("done", "connected", "check again", "i signed in"):
        action = "check"
    reply = None
    if active and prev.get("indices"):
        ref, indices = prev["ref"], prev["indices"]
        pick = re.fullmatch(r"(?:show )?(?:meeting )?([1-4])", q)
        if pick and int(pick[1]) <= len(indices):
            reply = _display(ref, [indices[int(pick[1])-1]])
        elif re.fullmatch(r"(?:yes|ok|okay|sure|yes please|please|remind me(?: .*)?|set (?:a |the )?reminder(?: .*)?|"
                          r"\d+ ?min(?:ute)?s? (?:before|early|earlier))", q):
            offset = re.fullmatch(r"(?:remind me |set (?:a |the )?reminder )?(\d+) ?min(?:ute)?s? (?:before|early|earlier)", q)
            if len(indices) != 1:
                reply = _display(ref, indices, "Choose one meeting first.")
            elif offset and int(offset[1]) in (5, 10, 15):
                reply = _remind(ref, indices[0], int(offset[1]))
            elif re.fullmatch(r"(?:yes|ok|okay|sure|yes please|please|remind me|set (?:a |the )?reminder)"
                              r"(?: when it starts| at (?:the )?start| when the time reaches)?", q):
                reply = _remind(ref, indices[0], 0)
            else:
                reply = _display(ref, indices, "I can remind you at the start or 5, 10 or 15 minutes before.")
        elif q in ("no", "no thanks", "cancel", "never mind"):
            reply = _chat("Okay, I haven’t set a reminder.")
        elif q in ("join", "join the meeting", "joining the meeting", "show link", "what is it about"):
            reply = _display(ref, indices)
    if not (reply or action):
        return None
    audit.start_task(state["task_id"], request)
    runner = policy.ToolRunner(state["task_id"], "gcal")
    if not reply:
        if action == "connect":
            reply = _proposal("calendar_connect", "Connect Google Calendar",
                              "I’ll open Google in your browser. Choose your account and allow read-only access to events. "
                              "Windows will encrypt the saved sign-in. I won’t edit your calendar.")
        else:
            reply = _check(q, runner)
    audit.log_event(state["task_id"], "route", agent="howto", detail="Google Calendar")
    return dict(agent="howto", original_request=request, tool_calls=runner.calls_made, **reply)


def execute(state, runner):
    step = state["proposal"]["steps"][0]
    runner.agent = "gcal"
    result = runner.run(step["tool"], step["args"], approved=True)
    if not result.get("ok"):
        return _chat(result.get("error", "Please check your calendar again."), [CHECK])
    if step["tool"] == "calendar_connect":
        return _chat("Choose your account in the Google tab. After you allow access, tell me ‘done’ or check your calendar.",
                     [CHECK], retry=True)
    message = "I already have that reminder for " if result.get("already") else "Your reminder is set for "
    return _chat(message + step["label"].removeprefix("Set a reminder for ") + ". Keep TOBI running on this PC.", [CHECK])
