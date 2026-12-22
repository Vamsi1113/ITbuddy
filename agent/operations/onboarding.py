"""Walk through one entitlement per turn. All personal examples and drafts stay in the demo."""
from __future__ import annotations

from dataclasses import dataclass
import re

from agent.choices import send
from . import demo
from .analysis import analyze


@dataclass(frozen=True)
class Step:
    title: str
    status: str
    help: str
    draft: str = ""


def steps(person):
    if not person:
        return [
            Step("Laptop", "Do you have your assigned laptop?", "Check your pickup email. If it hasn’t arrived, ask the asset desk for a collection date."),
            Step("Microsoft 365", "Can you sign in to Microsoft 365?", "Use your work email on your company sign-in page. Ask IT to confirm your licence if apps are missing."),
            Step("Teams", "Can you open Teams with your work account?", "Try a test call. If Teams is missing, I can prepare an access ticket for you to review."),
            Step("Copilot", "Do you see Copilot in your work apps?", "If you need it, tell your manager how you’ll use it. A Microsoft 365 licence alone doesn’t confirm Copilot access."),
            Step("Directory groups", "Can you open your team’s shared resources?", "Ask your manager which group you need. The group owner must approve membership."),
        ]
    service = "Jira" if person["request"].startswith("IT-") else "ServiceNow"
    ticket = next(t for t in demo.register(service) if t["ref"] == person["request"])
    access = demo.access(person)
    missing = demo.missing_access(person)
    result = [
        Step("Laptop", demo.device_summary(person) + f"\n{ticket['ref']} · {ticket['assignment_group']} · {ticket['status']}",
             "Confirm pickup with the asset desk, then sign in with the work account." if person["asset_tag"] else
             "Ask the asset desk for the allocation date using this reference. There’s no need for a second request."),
        Step("Microsoft 365", f"{access['plan']} · {access['licence']}",
             {"Assigned": "Sign in with the work account. I’ll check Teams and Copilot separately.",
              "Scheduled": "The licence isn’t active yet. Check the start date with IT before requesting another one."
              }.get(access["licence"], "Ask IT to confirm the assigned plan.")),
    ]
    for name, key in (("Teams", "teams"), ("Copilot", "copilot")):
        value = access[key]
        if value == "Enabled":
            tip = ("Open Teams with the work account and make a test call." if key == "teams" else
                   "Open Microsoft 365 with the work account and look for Copilot.")
        elif value == "Pending":
            tip = "Check the existing request with the service desk. Avoid a duplicate request."
        elif name in missing:
            tip = ("I can draft a request for the Microsoft 365 team to enable chat and meetings." if key == "teams" else
                   f"Add a business reason for {person['manager']} to review. I can start a draft.")
        else:
            tip = "Check with the manager before requesting any change."
        result.append(Step(name, value, tip, name if name in missing else ""))
    groups = demo.records("groups", person["name"])
    if not groups:
        result.append(Step("Directory groups", "No group record available",
                           "Ask the manager to confirm required groups with their owners."))
        return result
    for item in analyze("groups", groups):
        group = item.subject.split(" / ")[-1]
        result.append(Step(group, {"Recorded": "Already a member", "Hold": "Needs review",
                                  "Propose": "Owner approval needed"}[item.status], item.action))
    return result


def _index(q, items):
    for pattern, i in ((r"\b(?:teams|ms teams)\b", 2), (r"\b(?:copilot|co-pilot)\b", 3),
                       (r"\b(?:e3|e5|m365|microsoft 365|licen[cs]e)\b", 1), (r"\b(?:device|laptop)\b", 0),
                       (r"\b(?:groups?|directory)\b", 4)):
        if re.search(pattern, q):
            return i
    return next((i for i, s in enumerate(items[4:], 4) if s.title.lower() in q), None)


def handle(request, previous):
    q = " ".join(request.lower().replace("’", "'").strip(" .!?").split())
    active = previous.get("flow") == "onboarding"
    start = bool(re.search(r"\b(?:on[- ]?boarding|onboard|new (?:joiner|employee|starter|hire)|"
                           r"just joined|joined today|my first day|i'?m new|i am new|what (?:all )?can i access|"
                           r"what (?:all )?(?:access|permissions) do i have|what do i have access to)\b", q))
    named = bool(re.search(r"\b(?:teams|copilot|e3|e5|microsoft 365|demo (?:profile|employee|journey)|"
                           r"what (?:all )?can .+ access|what (?:all )?(?:access )?does .+ have)\b", q))
    if not (active or start or named):
        return None
    if re.search(r"\b(?:groups? should|groups? for|allocate|available|checklist policy|offboarding|who joined|"
                 r"asset allocation|device provisioning|joiner group access|operations reviews?)\b", q):
        return None
    if active and q in ("cancel", "stop", "done", "finish", "no thanks", "exit"):
        return dict(question="I’ve stopped the walkthrough. I haven’t changed any access.")
    person = demo.named_employee(q)
    resume = active and not person and not start and not previous.get("choose")
    demo_request = bool((person or (resume and previous.get("employee"))) and
                        re.search(r"\b(?:raise|draft|request|prepare|submit)\b", q) and
                        re.search(r"\b(?:teams|copilot|access|it|ticket|request)\b", q) and
                        not re.search(r"\b(?:my own|for me|my teams|my copilot|printer|hardware)\b", q))
    if not demo_request and re.search(r"\b(?:tickets?|servicenow|reset|open|launch|install|close|"
                                      r"wi-?fi|printer|outlook|email|troubleshoot|settings|not working)\b", q):
        return None
    if active and previous.get("choose") and not start and not person and (
            not re.fullmatch(r"[a-z. '-]{2,55}", q) or re.match(r"^(?:show|what|check|find|why|how|my|help)\b", q)):
        return None
    directory = demo.available()
    if not directory and (previous.get("employee") or previous.get("choose") or
                          re.search(r"\b(?:demo (?:profile|employee|journey)|onboarding (?:for|of)|onboard)\b", q)):
        return dict(question="The local demo directory isn’t installed. I can guide you through your own checks.",
                    choices=[send("Guide me", "I just joined")])
    if not person and directory and ((previous.get("choose") and not start) or
                       (start and re.search(r"\b(?:for|onboard|onboarding of|employee onboarding)\b", q))):
        return dict(question="Who are we onboarding? Enter the full name from the demo directory, or pick an example.",
                    journey={"flow": "onboarding", "choose": True},
                    choices=[send("Ananya Rao", "Show onboarding for Ananya Rao"),
                             send("Ishaan Mehta", "Show onboarding for Ishaan Mehta"),
                             send("Guide me instead", "Guide me through my first day"), send("Cancel", "Cancel")])
    if not person and not start and not resume:
        return None
    if resume and previous.get("employee"):
        person = next((p for p in demo.register("Employees") if p["employee_id"] == previous["employee"]), None)
        if not person:
            return dict(question="I can’t find that demo record anymore. Please choose the employee again.")
    if person and "full demo profile" in q:
        return dict(question="**Demo profile**\n\n" + demo.profile(person))
    if person and person["status"] in ("Leaving", "On leave") and (start or "profile" in q):
        return dict(question=f"**{person['name']} · Demo**\n\n{person['status']}. Check with the manager before changing access.",
                    choices=[send("View full profile", "Full demo profile for " + person["name"])])
    items = steps(person)
    i = previous.get("index", 0) if resume else 0
    target = _index(q, items)
    help_now = False
    draft = demo_request
    if resume and q in ("next", "next step", "continue", "yes", "ok", "okay", "skip", "go on", "what's next"):
        i += 1
    elif resume and q in ("back", "previous", "go back"):
        i = max(0, i-1)
    elif resume and q in ("help", "help me", "guide me", "how", "how do i do that", "no", "i need help"):
        help_now = True
    elif demo_request:
        i = target if target is not None else i
    elif target is not None and (not resume or len(q) < 70):
        i = target
    elif resume:
        return None
    if i >= len(items):
        return dict(question="That’s the end of this walkthrough. I haven’t changed any access.",
                    choices=[send("Start again", "Show onboarding for " + person["name"] if person else "Start onboarding")])
    item = items[i]
    who = person["name"] + " · Demo" if person else "Onboarding guide"
    heading = f"**{who} · {i+1} of {len(items)}**"
    body = f"**{item.title}** · {item.status}"
    if person and i == 1:
        body = f"**{item.status}**"
    choices = []
    if draft and item.draft:
        body = "**Demo draft · Nothing sent**\n\n" + demo.access_draft(person, item.draft)
    else:
        if draft:
            body += "\n\n" + item.help + " I haven’t sent a request."
        elif help_now or item.draft or i > 0 and person:
            body += "\n\n" + item.help
        elif not person and i == 0:
            body += "\n\nI can guide you through the checks. I can’t see your live access."
        if item.draft:
            choices.append(send(f"Draft a {item.title} request", f"Draft demo {item.title} access for {person['name']}"))
        elif not person and i in (2, 3):
            choices.append(send("Help me request access", "Draft a ticket for my " + item.title + " access"))
        elif not help_now and (not person or i == 0):
            choices.append(send("Help with this step", "Guide me"))
        if person and i == 0:
            choices.append(send("Full profile", "Full demo profile for " + person["name"]))
    if i+1 < len(items):
        choices.insert(1 if item.draft and not draft else 0, send("Next · " + items[i+1].title, "Next"))
    if i:
        choices.append(send("Back", "Back"))
    if not person and not i and directory:
        choices.append(send("Try a demo employee", "Show onboarding for Ananya Rao"))
    choices.append(send("Finish", "Finish"))
    return dict(question=heading + "\n\n" + body, choices=choices[:4],
                journey={"flow": "onboarding", "employee": person["employee_id"] if person else "", "index": i})
