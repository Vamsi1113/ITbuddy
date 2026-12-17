"""Short, read-only support journeys and explicit follow-ups shared by chat and Hub."""
from __future__ import annotations

import json
import re
from agent.choices import send, ticket
from safety import audit
from safety.policy import ToolRunner


def intent(text):
    q = text.strip().lower().rstrip("?.! ")
    if re.fullmatch(r"(?:please )?(?:check (?:my )?|run (?:a )?)?(?:meeting|call) (?:readiness|check|setup)|am i ready for (?:my|a) (?:meeting|call)", q):
        return "meeting"
    if re.fullmatch(r"(?:show (?:me )?)?(?:what(?:'s| has)? changed|recent changes)(?: (?:on my (?:pc|computer)|since yesterday|recently|today))?", q):
        return "changes"
    if re.fullmatch(r"undo (?:my |the |that )?(?:last )?(?:preference|setting)(?: change)?", q):
        return "undo"
    if re.fullmatch(r"(?:it'?s |its |it is )?(?:still not working|same (?:issue|problem)(?: again)?|not working again|not fixed|still broken|not working)", q):
        return "again"
    if q in {"that fixed it", "it works now", "yes, it's fixed", "problem solved"}:
        return "resolved"
    if re.search(r"\b(?:meeting|call|interview)\b.{0,18}\b(?:soon|now|\d+ ?min(?:ute)?s?)\b", q):
        return "urgent"
    return ""


def recent_issue():
    areas = {"network", "storage", "performance", "settings", "devices", "logs", "software", "account", "security"}
    return next((r for r in audit.list_tasks(50) if r["agent"] in areas and r["outcome"] in
                 ("no_action", "fixed", "not_fixed", "done", "error")), None)


def reply(text, options):
    return {"agent": "none", "outcome": "chat", "question": text, "choices": options}


def followup(kind, history):
    if kind == "urgent":
        return reply("Let's get you ready for the call first. I can check your devices and connection without "
                     "closing any apps. What would help most?",
                     [send("Check call setup", "Check meeting readiness"),
                      send("Check slowness", "My computer is slow"),
                      send("Check network", "Check my network connection")])
    issue = recent_issue() if history else None
    if kind == "resolved":
        if issue:
            audit.log_event(issue["task_id"], "user_resolution", detail="resolved")
        return reply("Glad you're back up and running! I'll leave your settings and tickets as they are.",
                     [send("My tickets", "Show my tickets")])
    if not issue:
        return reply("Let's narrow it down. Which part is giving you trouble?",
                     [send("Internet", "Check my network connection"), send("Slow PC", "My PC is slow"),
                      send("Printer", "My printer isn't printing"), send("App crashes", "What changed since yesterday?")])
    topic = issue["request"][:140]
    return reply(f"Was it “{topic}”? We can look at what's changed or prepare a ticket with the last result.",
                 [send("What changed?", "What changed since yesterday?"),
                  ticket(topic + " — Last result: " + (issue["summary"] or "")[:140]),
                  send("Something else", "I need help with a different problem")])


def inspect(kind, task_id, emit):
    runner = ToolRunner(task_id, "devices")
    diagnostics = {}

    def check(domain, name, label, **args):
        emit(domain, label, name)
        runner.agent = domain
        result = runner.run(name, args)
        diagnostics[label] = result
        return result if result.get("ok") and not result.get("truncated") else {}

    if kind == "meeting":
        lines = ["Here's what Windows can see for your call."]
        for cls, label in (("Camera", "Camera"), ("AudioEndpoint", "Audio devices")):
            data = check("devices", "list_devices", f"Checking {label.lower()}", device_class=cls)
            devices = data.get("devices", [])
            good = [str(d.get("name")) for d in devices if str(d.get("status")).lower() == "ok"]
            detail = ", ".join(good[:3]) or ("No ready device detected" if data else "Check unavailable")
            lines.append(f"- **{label}** · {detail}")
        quality = check("network", "check_connection_quality", "Checking your connection")
        lines.extend([f"- **Network** · {quality.get('verdict', 'Check unavailable')}",
                      "\nI didn't activate your camera or microphone. Try a test call to confirm sound and video."])
        options = [send("Sound settings", "Open sound settings"), send("Camera settings", "Open camera settings"),
                   send("Check connection", "Check my network connection")]
    else:
        from tools.org_context import environment
        if environment()["kind"] in ("avd", "remote_desktop"):
            return reply("You're on a remote desktop. The host's event history may include other people. "
                         "I can help IT check your session.", [ticket("Review recent changes in my remote session")])
        updates = check("software", "get_recent_software_changes", "Checking recent installs", days=2)
        logs = check("logs", "get_app_crashes", "Looking for app crashes", days=2)
        reboot = check("performance", "check_pending_reboot", "Checking for a pending restart")
        lines = ["Here's what I found over the last two days."]
        if updates:
            installed = [f"{p['name']} ({p['date']})" for p in updates.get("programs_installed", [])[:4]]
            hotfixes = [str(p.get("HotFixID") or p.get("installed")) for p in updates.get("windows_updates_installed", [])[:4]]
            lines.append("- **Recent installs** · " + (", ".join(installed + hotfixes) or "None reported"))
        else:
            lines.append("- I couldn't read installation history.")
        crashes = [f"{c.get('app')} × {c.get('crashes')}" for c in logs.get("crashes", [])[:4]]
        lines.append("- **Crashes** · " + (", ".join(crashes) or ("None reported" if logs else "Check unavailable")))
        if reboot.get("restart_pending"):
            lines.append("- Windows is waiting for a restart. Save your work first.")
        lines.append("\nTiming alone doesn't prove the cause. Which app is affected?")
        options = [send("Check slowness", "My computer is slow"), send("Check updates", "Which Windows updates are installed?"),
                   ticket("Investigate recent changes. " + " ".join(lines[1:-1]))]
    return {**reply("\n".join(lines), options), "diagnostics": diagnostics, "tool_calls": runner.calls_made}


def undo_proposal():
    """Only reverse a known uniform on/off value, after checking it hasn't changed again."""
    from tools.settings import _PREFERENCES, HKCU, _reg
    for task in audit.list_tasks(40):
        if task["agent"] not in ("settings", "autopilot"):
            continue
        for event in reversed(audit.task_events(task["task_id"])):
            if event["event"] != "tool_call" or event["tool"] != "set_user_preference":
                continue
            try:
                detail = json.loads(event["detail"])
                setting = detail["setting"]
                path, names, on, off = _PREFERENCES[setting]
                values = {detail["previous_values"][name] for name in names}
                if not detail.get("ok") or len(values) != 1 or not values <= {on, off}:
                    return None
                previous = "on" if values == {on} else "off"
                if previous == detail["now"] or any(_reg(HKCU, path, n, None) !=
                                                   (on if detail["now"] == "on" else off) for n in names):
                    return None
            except (KeyError, TypeError, ValueError):
                return None
            label = f"Turn {setting.replace('_', ' ')} {previous}"
            return {"fix": "set_user_preference", "summary": label, "risk": 1, "expected": detail["now"],
                    "diagnosis": "I found your last saved preference change.",
                    "what_changes": f"I'll restore the previous value for your Windows account. {label}.",
                    "steps": [{"tool": "set_user_preference", "label": label,
                               "args": {"setting": setting, "value": previous}}]}
    return None
