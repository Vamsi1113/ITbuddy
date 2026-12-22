"""Ticket-specific checks. External text may select a help topic, never a command or tool argument."""
from __future__ import annotations

import re

from agent.choices import send
from agent.ticket_help import advice

REF = r"(?:INC|REQ|RITM)\d{5,10}"
DONE = {"resolved", "closed", "complete", "completed", "closed complete", "fulfilled", "done"}
APPS = {
    "Cursor": r"\bcursor(?: ide| editor)?\b",
    "Power BI Desktop": r"\bpower\s?bi(?: desktop)?\b",
    "Visual Studio Code": r"\b(?:visual studio code|vs ?code)\b",
    "Zoom": r"\bzoom\b",
    "Teams": r"\b(?:microsoft )?teams\b",
    "Google Chrome": r"\b(?:google )?chrome\b",
    "Adobe Acrobat": r"\bacrobat\b",
}
COMMANDS = {
    "verify": "Check delivery for", "failed": "Still not working for",
    "works": "It works now for", "later": "I will check later for",
    "comment": "Draft an update for", "new": "Draft a follow-up ticket for",
    "help": "Troubleshoot ticket", "reason": "Explain the decision for",
}


def licence_question(request):
    q = " ".join(request.lower().split())
    return bool(re.search(r"\b(?:where|which|what|show|list|how)\b", q)
                and re.search(r"\blicen[cs]es?\b", q) and re.search(r"\b(?:i|my|me)\b", q)
                and not re.search(r"\b(?:inc\d+|req\d+|ritm\d+|tickets?|request|install|buy|assign|remove|"
                                  r"copilot|teams|renew|cost|activate|key|need|demo|onboarding)\b", q)
                and not re.search(r"\b(?:for|of) [a-z]+ [a-z]+", q))


def parse(text, previous):
    q = " ".join(text.casefold().replace("’", "'").strip(" .!?").split())
    for action, prefix in COMMANDS.items():
        found = re.fullmatch(re.escape(prefix.lower()) + rf" ({REF})", q, re.I)
        if found:
            return action, found[1].upper()
    found = re.fullmatch(rf"(?:ticket )?({REF}) (?:is |was )?(?:marked )?(?:approved |resolved |closed )?(?:but )?"
                         r"(?:it(?:'s| is)? )?(?:still not working|no progress|not fixed|still not resolved|still unavailable)", q, re.I)
    if found:
        return "failed", found[1].upper()
    if previous.get("flow") != "ticket" or not re.fullmatch(REF, previous.get("ref", "")):
        return None
    ref = previous["ref"]
    q = re.sub(r"^(?:i tried(?: it)?|i checked|i tried again)[, ]+(?:but )?", "", q)
    q = re.sub(r"^its ", "it's ", q)
    for action, pattern in (
        ("later", r"(?:i'll |i will )?(?:check |try )?later|not now|stop|cancel"),
        ("works", r"(?:(?:yes|yeah)[ ,]+)?(?:it(?:'s| is)? )?(?:works|working|fixed|resolved|available|installed)(?: now)?|that fixed it|i got it"),
        ("failed", r"(?:(?:no|nope)[ ,]+)?(?:(?:it|this|that)(?:'s| is)? )?(?:still )?(?:not (?:working|available|installed|resolved|fixed|done)|"
                   r"doesn't work|unavailable|no (?:progress|access|change)|same (?:issue|problem)|i (?:still )?can'?t (?:access it|sign in|log in|see it)|"
                   r"i (?:still )?(?:don't|do not) have access|access denied|not showing up)"),
        ("verify", r"(?:please )?(?:check|verify|test|recheck)(?: it| that| installation| delivery| again| now)*"),
        ("help", r"(?:help me(?: (?:resolve|fix) (?:it|this))?|guide me|help me sign in|troubleshoot(?: it)?|what should i do|how do i check)"),
        ("comment", r"(?:please )?(?:follow up|add a comment|reply to it|update the ticket|ask it for an update)"),
        ("new", r"(?:please )?(?:raise|create|open|draft) (?:a )?(?:new |another |linked |follow-up )ticket(?: for (?:it|this))?"),
    ):
        if re.fullmatch(pattern, q):
            return action, ref
    if previous.get("question") == "worked" and q in {"yes", "no", "nope", "yeah"}:
        return ("works" if q in ("yes", "yeah") else "failed"), ref
    return None


def stage(ticket):
    status = (ticket.get("status") or "").casefold().replace("_", " ").strip()
    if ticket.get("note") or not status:
        return "unknown"
    if re.search(r"\b(rejected|denied|declined|cancelled|canceled|skipped|incomplete|not approved)\b", status):
        return "declined"
    if status in DONE:
        return "finished"
    if ticket.get("resolved"):
        return "inactive"
    if status in ("approved", "approved for fulfillment", "approved for fulfilment"):
        return "approved"
    if status in ("new", "open", "submitted"):
        return "new"
    return "pending"


def subject(ticket):
    title = (ticket.get("title") or "").casefold()
    body = (ticket.get("description") or ticket.get("summary") or "").casefold()
    if re.search(r"\b(phishing|malware|ransomware|suspicious (?:link|email|attachment)|stolen laptop|compromised)\b", title+" "+body):
        return "security", ""
    # Match the actual request before incidental wording such as “publishing permissions outside scope”.
    for text in (title, body):
        if re.search(r"\b(?:offboarding|deprovision\w*|(?:disable|remove|revoke)\b.{0,40}\b(?:account|access|membership|permissions?)|access removal)\b", text):
            return "removal", ""
        if re.search(r"\b(?:uninstall\w*|software removal)\b", text):
            return "uninstall", ""
        if re.search(r"\b(install\w*|deploy\w*|software distribution|company portal)\b", text):
            from tools.software import find_installable
            app = ""
            for source in (title, body):
                app = next((name for name, pattern in APPS.items() if re.search(pattern, source)), "")
                app = app or (find_installable(source) or {}).get("name", "")
                if app:
                    break
            return "install", app
        for topic, pattern in (
            ("licences", r"licen[cs]es? (?:details|list|assigned)|my (?:software )?licen[cs]es?\b"),
            ("print", r"\b(?:print\w*|scanner|toner|cartridge)\b"),
            ("network", r"\b(?:wi-?fi|wireless|internet|connection drops|vpn disconnect\w*)\b"),
            ("audio", r"\b(?:microphone|mic|audio|calls? drop|sound)\b"),
            ("disk", r"\b(?:local disk|disk space|c: drive|drive c|low disk|disk full)\b"),
            ("restore", r"\b(?:restore|recovery|recover|previous version)\b"),
            ("mailbox", r"\b(?:shared mailbox|mailbox access)\b"),
            ("copilot", r"\bcopilot\b"),
            ("teams", r"\bteams (?:access|licen[cs]e)\b"),
            ("folder", r"\b(?:folder|network drive|file share)\b"),
            ("hardware", r"\b(?:laptop|headset|monitor|charger|dock(?:ing station)?|keyboard|mouse|desktop replacement)\b"),
            ("storage", r"\b(?:storage|quota|capacity)\b"),
            ("access", r"\b(?:access|log ?in|sign ?in|credentials?|password|permissions?|licen[cs]e|membership|account)\b"),
        ):
            if re.search(pattern, text):
                return topic, ""
    return "general", ""


def guidance(ticket):
    topic, app = subject(ticket)
    checks = {
        "install": f"Search Start for {app or 'the requested app'} on the requested PC. If it’s missing, check Company Portal for an installation status.",
        "licences": "For Microsoft 365, sign in with your work account and check My Account → Subscriptions. Other software may appear in your company’s software portal. Can you see the licence you need?",
        "access": "Try the approved app or service with your work account. If IT issued new credentials, use them only on the official sign-in page. Don’t share passwords or codes here.",
        "copilot": "Reopen your Microsoft 365 work app with the assigned account and check for Copilot. Can you start a new chat?",
        "teams": "Sign in to Teams with your work account and try a meeting or chat. Can you use it now?",
        "mailbox": "In Outlook, try opening the shared mailbox with your own work account. You shouldn't need a shared password.",
        "folder": "Connect to the company network or VPN and open the approved folder. Try opening one file you’re allowed to read.",
        "hardware": "Check the delivery or pickup notice. If you’ve received the equipment, connect it and test the feature you requested.",
        "network": "On your work laptop, connect to the approved network and try opening the work site you need.",
        "audio": "Select the correct microphone and speaker in your meeting app, then make a test call.",
        "disk": "Check free space on the affected drive and retry the task that ran out of space.",
        "print": "Check the assigned printer or scanner is online. Try one test page or scan if the queue is clear.",
        "restore": "Open the restored copy and check its contents and date before replacing any current file.",
        "storage": "Check the quota in the affected library or service. Can you save a small test file now?",
        "security": "Leave suspicious links and files unopened. Use your company’s trusted security reporting channel.",
        "removal": "Check the confirmation from the access owner. Don’t try to sign in as someone else or use revoked access.",
        "uninstall": "On the requested PC, check Settings → Apps → Installed apps. Is the unwanted app gone?",
        "general": "Try the original task again if it’s safe. Did you get the result you asked for?",
    }
    hint = checks[topic]
    if app == "Power BI Desktop":
        hint += " Open a local .pbix file in Power BI Desktop to check editing."
    elif app == "Cursor":
        hint += " If Cursor opens, try opening a project."
    return hint


def explain(ticket):
    state = stage(ticket)
    if state == "unknown":
        return "I couldn’t verify the current status. Please refresh before following up."
    if state == "declined":
        return ("This didn’t go through. Check the decision notes before requesting a review." if ticket.get("resolution")
                else "I can’t see a reason for this decision. I can help you ask IT for one.")
    if state == "inactive":
        return "This record is inactive. I can’t confirm delivery. Check the outcome with IT before requesting another change."
    if subject(ticket)[0] == "security":
        return guidance(ticket)
    if state in ("approved", "finished"):
        note = ("IT approved this request. Delivery may still be pending." if state == "approved" else
                "IT marked this ticket complete. Let’s check it on your side.")
        tip = guidance(ticket)
        return note + "\n\n" + tip + ("" if tip.endswith("?") else " Did it work for you?")
    if state == "new":
        return "This is still open. I can help you check the issue or ask IT for an update."
    status = ticket["status"].lower()
    if "approv" in status:
        return "Approval is still pending. Keep this request open. I can help you ask who needs to approve it."
    if re.search(r"awaiting|waiting|hold|pending", status):
        return "This is waiting on another step. Check IT’s latest message for anything you need to provide."
    if "progress" in status or "fulfil" in status:
        return "Work is underway. I can help you test what’s available or ask for an expected completion time."
    return "I can’t confirm completion yet. I can ask for an update on this ticket."


def button(action, ref, label):
    return send(label, COMMANDS[action]+" "+ref)


def options(ticket, *, details=False, tested=False):
    ref = ticket["ref"]
    state = stage(ticket)
    refresh = send("Refresh status", "Status of "+ref)
    if state == "unknown":
        return [refresh]
    if state in ("declined", "inactive"):
        return [button("reason", ref, "Review the decision"), button("new", ref, "Ask for a review"), refresh]
    if subject(ticket)[0] == "security":
        return [refresh, button("comment", ref, "Ask IT for an update")]
    topic, app = subject(ticket)
    check_label = {"install": "Check installation" if app else "Guide me through installation checks",
                   "disk": "Check free space", "network": "Check connectivity",
                   "print": "Check installed printers", "audio": "Check audio devices",
                   "licences": "Help me find my licences", "access": "Help me sign in",
                   "teams": "Help me test Teams", "copilot": "Help me check Copilot"}
    check = button("verify", ref, check_label.get(topic, "Help me check"))
    if state in ("approved", "finished") or tested:
        first = send("Help me resolve this", "Help me resolve "+ref) if details else check
        if details and topic in check_label:
            return [first, check, button("works", ref, "It works now"), button("failed", ref, "Still not working")]
        items = [first, button("works", ref, "It works now"), button("failed", ref, "Still not working"),
                 button("later", ref, "I’ll check later")]
        if tested:
            items = items[1:3] + [button("help", ref, "Try another check"), items[-1]]
        return items
    return [send("Help me resolve this", "Help me resolve "+ref), check,
            button("comment", ref, "Ask IT for an update"), refresh]


def walkthrough(ticket):
    topic, app = subject(ticket)
    steps = {
        "removal": "Check the affected account, resource and effective date against the approved removal. Ask the owner for confirmation if anything is unclear.",
        "uninstall": "Search Installed apps for the exact product and version. If it’s still listed, tell IT which version remains.",
        "hardware": "Compare the equipment you received with the request. If it’s missing, check the pickup or delivery message. If it arrived, test the affected feature.",
        "install": f"Open Company Portal on the requested device and look up {app or 'the app'}. "
                   "If it says Installed, search Start and try opening it. If it says Pending or Failed, note that status for IT.",
        "licences": "Sign in to [Microsoft My Account](https://myaccount.microsoft.com/) with your work account. "
                    "Open Subscriptions and expand the plan to see included services. If the app is missing, "
                    "check your company’s software portal too. Is the licence listed?",
        "access": "Open the company sign-in page in a private browser window. Choose your work account, "
                  "then try the requested resource once. Use any credentials IT gave you only there. "
                  "If access is denied, note the error without sharing passwords or codes. Did it open?",
        "teams": "Open [Teams on the web](https://teams.microsoft.com/) with your work account. "
                 "Check that you’re in the correct organization and try opening a chat. Did that work?",
        "copilot": "Check the work account shown in your Microsoft 365 app, then reopen it and look for Copilot. "
                   "If the button is missing, check whether the assigned plan includes the feature you requested.",
        "mailbox": "In Outlook on the web, use the account menu to open another mailbox. Enter the shared address. "
                   "Can you read its inbox with your own work account?",
        "folder": "Connect to the corporate network, then open the approved path in File Explorer. "
                  "If another company folder works, note the error on this one for the folder owner.",
        "storage": "Check the storage report for the affected service. Compare remaining space with the file size, "
                   "then try saving a small copy without overwriting the original.",
        "restore": "Compare the recovered version with the date and size you requested. Is the missing content back?",
    }
    if topic in steps:
        return steps[topic]
    return advice({**ticket, "resolved": False})


def verify(ticket, run):
    from tools.org_context import environment
    topic, app = subject(ticket)
    tip = guidance(ticket)
    if topic == "security":
        return tip
    if topic not in {"install", "audio", "print", "disk", "network"} or (topic == "install" and not app):
        return walkthrough(ticket)
    remote = environment().get("kind") in {"avd", "remote_desktop"}
    if remote and topic != "install":
        return "I’m in a remote session. Check the physical computer directly.\n\n" + tip
    evidence = ""
    if topic == "install" and app:
        data = run("software", "find_installed_software", {"search": app})
        if data.get("ok") and data.get("total_installed"):
            found = any(re.match(r"^(?:microsoft )?" + re.escape(app) +
                                 r"(?:\s*\(|\s+\d|$|\s+(?:workplace|media player|pro|dc|reader)\b)",
                                 p.get("name", ""), re.I) for p in data.get("programs", []))
            where = "this remote desktop" if remote else "this PC"
            if found:
                evidence = f"I found {app} in the installed apps on {where}. Can you open it and use it?"
            elif data.get("matches"):
                evidence = f"I found a similar app name on {where}, but couldn’t verify {app} itself."
            else:
                evidence = f"I couldn’t find {app} in the installed apps on {where}. The inventory can miss some apps."
            if remote:
                evidence += " I can’t see your physical laptop from here."
    elif topic == "audio":
        data = run("devices", "list_devices", {"device_class": "AudioEndpoint"})
        if data.get("ok"):
            evidence = f"Windows lists {len(data.get('devices', []))} audio devices. That doesn’t confirm call quality."
    elif topic == "print":
        data = run("devices", "list_printers", {})
        if data.get("ok") and "count" in data:
            evidence = f"Windows lists {data['count']} printers. I haven’t sent a print job."
    elif topic == "disk":
        data = run("storage", "get_disk_usage", {})
        drives = data.get("drives", [])
        if drives:
            evidence = "Free space · " + ", ".join(f"{d['drive']} {d['free_gb']} GB" for d in drives[:5])
    elif topic == "network":
        data = run("network", "check_network_connection", {})
        if data.get("ok") and "internet_connected" in data:
            evidence = ("The internet check passed. This doesn’t verify access to your company network."
                        if data["internet_connected"] else "I couldn’t confirm internet connectivity.")
    return (evidence or "I can’t verify this automatically here.") + "\n\n" + tip


def reply(ticket, action, run):
    ref = ticket["ref"]
    state = stage(ticket)
    header = f"Ticket **{ref}** in ServiceNow · **{ticket['status']}**"
    follow = send("Refresh status", "Status of "+ref)
    if subject(ticket)[0] == "security" and state not in ("declined", "inactive"):
        return header + "\n\n" + guidance(ticket), options(ticket)
    if action in ("reason", "help"):
        if state in ("declined", "inactive"):
            return explain(ticket), [button("new", ref, "Ask for a review"), follow]
        return header + "\n\n" + walkthrough(ticket), [
            button("works", ref, "It works now"), button("failed", ref, "Still not working"), follow]
    if action == "verify":
        items = options(ticket, tested=True)
        if subject(ticket)[0] not in {"install", "audio", "print", "disk", "network"}:
            items = [item for item in items if item["label"] != "Try another check"]
        return header + "\n\n" + verify(ticket, run), items
    if action == "failed":
        choices = []
        if state != "finished" or ticket["status"].casefold() == "resolved":
            choices.append(button("comment", ref, "Follow up on this ticket"))
        if state == "finished":
            choices.append(button("new", ref, "Draft a new ticket"))
        choices += [button("help", ref, "Try troubleshooting"), follow]
        if state != "finished":
            next_step = "This ticket is still active. I can ask IT for a progress update here."
        elif ticket["status"].casefold() == "resolved":
            next_step = "I can add what’s still wrong to the original ticket or draft a new incident referencing it."
        else:
            next_step = "This ticket is closed. I can draft a new incident referencing the original number."
        return header + "\n\n" + next_step + " You’ll see the draft before I send anything.", choices
    return explain(ticket), options(ticket)


def context(ticket, *, tested=False, failed=False):
    phase = stage(ticket)
    ctx = dict(flow="ticket", ref=ticket["ref"], status=ticket["status"],
               watch=phase in {"approved", "new", "pending"},
               question="worked" if not failed and (tested or phase in ("approved", "finished")) else "",
               failed=failed)
    if ctx["watch"]:
        from connectors.itsm import comment_key
        comments = [c for c in ticket.get("comments", []) if not c.get("mine")]
        ctx["last_comment"] = comment_key(comments[-1]) if comments else ""
    return ctx


def present(ticket, full, action):
    ref = ticket["ref"]
    state = stage(ticket)
    header = full.split("\n\n", 1)[0]
    if action == "status":
        return full + "\n\n" + explain(ticket), options(ticket, details=True)
    if state in ("declined", "inactive"):
        reason = "\n\nIT’s note\n\n" + literal(ticket["resolution"]) if ticket.get("resolution") else ""
        return header + "\n\n" + explain(ticket) + reason, options(ticket)
    if state in ("approved", "finished", "unknown"):
        return header + "\n\n" + explain(ticket), options(ticket)
    if subject(ticket)[0] in ("install", "licences", "copilot", "teams", "mailbox"):
        return header + "\n\n" + guidance(ticket), options(ticket)
    return full + "\n\n**What I suggest**\n\n" + advice(ticket), [
        button("verify", ref, "Help me check"), button("failed", ref, "Still not working"),
        button("comment", ref, "Ask for an update"), send("My ServiceNow tickets", "Show my ServiceNow tickets")]


def _chat(text, choices, journey=None):
    return {"question": text, "outcome": "chat", "choices": choices, "journey": journey or {}}


def _read(ref, runner, run):
    runner.agent = "it_request"
    out = run(runner, "get_ticket", {"ticket": ref})
    record = runner.ticket_detail or out
    if (not out.get("ok") or record.get("ref") != ref or record.get("system") != "ServiceNow"
            or stage(record) == "unknown"):
        return None
    return record


def _refresh(ref):
    return _chat(f"I couldn’t verify the latest details for {ref}. I haven’t sent anything.",
                 [send("Refresh status", "Status of "+ref)])


def _existing(ref):
    from tools.tickets import open_followup
    previous = open_followup(ref)
    if previous:
        return _chat(f"There’s already a follow-up for {ref} · {previous}. Let’s check it before creating another.",
                     [send("Check the follow-up", "Status of "+previous)])


def _source(ticket):
    from hashlib import sha256
    from connectors.itsm import comment_key
    source = {k: ticket.get(k) for k in ("ref", "status", "url", "resolved")}
    # A new IT reply or a revised resolution can make even a same-status draft obsolete.
    details = [ticket.get(k) or "" for k in ("title", "description", "resolution")]
    details.extend(comment_key(c) for c in ticket.get("comments") or [] if not c.get("mine"))
    source["revision"] = sha256("\0".join(details).encode("utf-8")).hexdigest()
    return source


def recheck(proposal, runner, run):
    """Do not send a stale or duplicate draft when approval comes in later."""
    source = proposal["source_ticket"]
    ref = source["ref"]
    ticket = _read(ref, runner, run)
    if not ticket:
        return _refresh(ref)
    if _source(ticket) != source:
        return _chat(f"{ref} changed while you were reviewing the draft. I haven’t sent anything.",
                     [send("Read the latest update", "Status of "+ref)])
    if proposal["fix"] == "raise_ticket":
        return _existing(ref)


def respond(state, runner, run, make_ticket):
    from connectors import itsm
    from safety.policy import R1, is_read_only
    action, ref = state["ticket_action"]
    refresh = send("Check ticket status", "Status of "+ref)
    if action == "works":
        return _chat(f"Glad it’s working now. I’ll leave {ref} unchanged.", [refresh])
    if action == "later":
        return _chat(f"Sure. Ask me to check {ref} whenever you’re ready.", [refresh])
    ticket = _read(ref, runner, run)
    if not ticket:
        return _refresh(ref)
    phase = stage(ticket)
    previous = state.get("previous_step") or {}
    failed = previous.get("ref") == ref and previous.get("failed")
    if phase in ("declined", "inactive") and action != "new":
        action = "reason"
    if action not in ("comment", "new"):
        def check(domain, tool, args):
            runner.agent = domain
            return run(runner, tool, args)

        text, choices = reply(ticket, action, check)
        if action == "reason" and ticket.get("resolution"):
            text += "\n\nIT’s note\n\n" + literal(ticket["resolution"])
        return _chat(text, choices, context(ticket, tested=action in ("verify", "help"), failed=action == "failed"))
    if is_read_only():
        return _chat("Read-only mode is on. I haven’t sent anything.", [refresh])
    if action == "new" and phase not in ("finished", "declined", "inactive"):
        return _chat(f"{ref} is still active. I recommend asking for an update on that ticket first.",
                     [button("comment", ref, "Draft an update"), refresh], context(ticket, failed=failed))
    if action == "comment" and phase == "finished" and ticket["status"].casefold() != "resolved":
        return _chat(f"{ref} is closed. I can prepare a new ticket referencing it instead.",
                     [button("new", ref, "Draft a new ticket"), refresh], context(ticket, failed=failed))
    topic, app = subject(ticket)
    subject_line = {
        "install": f"installation of {app}" if app else "software installation",
        "licences": "software licence details", "copilot": "Copilot access", "teams": "Teams access",
        "mailbox": "shared mailbox access", "folder": "folder access", "hardware": "equipment delivery or repair",
        "network": "network connectivity", "disk": "disk space", "print": "printing or scanning",
        "audio": "meeting audio", "restore": "file recovery", "storage": "storage quota",
        "access": "account access", "security": "security review",
        "removal": "access removal", "uninstall": "software removal",
    }.get(topic, "the reported issue")
    status = ticket["status"]
    if phase in ("declined", "inactive"):
        body = "Please clarify the outcome and what is needed for a review or an approved alternative."
    else:
        body = ("The issue still persists on my side. Please review the outcome and confirm the next step."
                if failed else "Please confirm the current outcome and any remaining steps I need to take.")
        if topic == "install":
            body += " Please check deployment on the assigned device and confirm when I can test it."
        elif topic in ("licences", "copilot", "access", "teams", "mailbox", "folder"):
            body += " Please verify the assigned permissions or licence and share the official access instructions."
    summary = f"Following up on {ref} ({status}) about {subject_line}.\n\n{body}"
    if action == "comment":
        label = f"Send a comment on {ref} in ServiceNow"
        plan = dict(fix="add_ticket_comment", risk=R1, summary=label,
                    diagnosis="This adds a comment to the existing ticket. It won’t change its status.",
                    what_changes=summary, steps=[dict(domain="it_request", tool="add_ticket_comment",
                    args=dict(ticket=ref, comment=summary), label=label)])
    else:
        existing = _existing(ref)
        if existing:
            return existing
        if getattr(itsm.active(), "id", None) != "servicenow":
            return _chat("ServiceNow isn’t the active desk. I won’t send this to another system.", [refresh])
        plan = make_ticket(state, f"Follow-up to {ref} — {subject_line}", summary,
                           diagnosis=f"This creates a new ServiceNow incident that references {ref}. "
                                     "The original record stays unchanged.")
    plan["source_ticket"] = _source(ticket)
    return {"proposal": plan}


def literal(text):
    """Display provider notes as text, never as clickable instructions."""
    from safety.redact import redact
    return "```\n" + redact(str(text))[0][:1500].replace("```", "ˋˋˋ") + "\n```"
