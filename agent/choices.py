"""Clickable options: when a reply suggests what can happen next, Tobi also returns it as buttons.

A choice is {"label": the text on the button, "hint": what it does (shown on hover), and ONE of
  "send": the message a click sends to Tobi,   with "followup": "exact" (complete as it is) or "choice" (an answer
          to Tobi's question, understood with the earlier conversation)
  "fill": text put in the message box for the user to finish, for example a reason}.

A click is only a message from the user: it goes through the same router, safety rules and approval card as typing it.
Built in Python from the outcome of the task, so a button never promises something Tobi cannot do.
"""
from __future__ import annotations

import re

MAX_CHOICES = 4


def send(label: str, message: str, hint: str = "", followup: str = "exact") -> dict:
    return {"label": label, "hint": hint, "send": message, "followup": followup}


def fill(label: str, text: str, hint: str = "") -> dict:
    return {"label": label, "hint": hint, "fill": text}


def _short(text: str, limit: int = 300) -> str:
    return " ".join((text or "").split())[:limit].rstrip(" .")


def ticket(request: str) -> dict:
    return send("Raise a ticket", f"Raise a ticket for IT about this: {_short(request)}",
                "IT gets your problem, so you do not have to explain it again")


def _try_again(request: str) -> dict:
    return send("Try again", _short(request, 480), "Run the same request once more")


# after "no thanks": other things Tobi can really do for the same problem. (tool = skip it when that was declined)
_INSTEAD = {
    "performance": [
        (None, send("See what uses memory", "Which apps are using the most memory right now?",
                    "A check only, nothing is changed")),
        (None, send("Open Task Manager", "open task manager", "So you can save your work and close apps yourself")),
    ],
    "storage": [
        ("empty_recycle_bin", send("Empty the Recycle Bin", "Empty the Recycle Bin", "I ask before anything is deleted")),
        (None, send("Find large files", "Which large files and temp folders are taking up space on my disk?",
                    "A check only, nothing is changed")),
        (None, send("Open storage settings", "open storage settings", "Windows shows what is using the space")),
    ],
    "network": [
        (None, send("Check my connection", "Check my network connection", "A check only, nothing is changed")),
        (None, send("Open Wi-Fi settings", "open wi-fi settings", "Turn Wi-Fi off and on yourself")),
    ],
    "devices": [
        (None, send("Open printer settings", "open printer settings", "See and manage your printers")),
    ],
}

_EXAMPLES = [send("Open YouTube", "open youtube.com", "Opens in your browser"),
             send("Install 7-Zip", "install 7-Zip", "From the approved software list"),
             send("Write a health note", "write a system health note in Notepad", "CPU, memory and disk, saved as a note"),
             send("Get the latest report", "download the latest report from the test portal", "Downloads it for you")]


def after_no(agent: str, proposal: dict, request: str) -> list[dict]:
    """Options after the user declined an approval card."""
    fix = proposal.get("fix")
    if fix in ("raise_ticket", "add_ticket_comment"):
        return [send("My tickets", "Show my tickets")]
    if agent == "computer_use":
        return [_try_again(request)]
    declined = {fix} | {s.get("tool") for s in proposal.get("steps") or []}
    out = [c for tool, c in _INSTEAD.get(agent, []) if tool is None or tool not in declined]
    if fix != "escalate":
        out = out[:MAX_CHOICES - 1] + [ticket(request)]
    return out


_OFFERS_TICKET = re.compile(r"(?<!\w)(ask me to|i can|want me to|shall i|i could|just ask me to)\s+(?:raise|open|create|log)\s+"
                            r"(?:a|an|the)?\s*(?:it\s+)?ticket", re.IGNORECASE)


# "if you'd like to close one of them, just let me know" -> a button for each app that may be closed
_OFFERS_CLOSE = re.compile(r"(?<!\w)(?:(?:if\s+you(?:'d|’d|\s+would)?\s+(?:like|want)(?:\s+me)?\s+to|want\s+me\s+to|shall\s+i|"
                           r"i\s+can)\s+(?:close|end|stop|quit)|let\s+me\s+know\s+which\s+(?:one|app|process))(?!\w)",
                           re.IGNORECASE)


def _close_buttons(diagnostics: dict) -> list[dict]:
    """The two biggest memory users that may be closed (the tool marks protected processes as not closable)."""
    rows = (diagnostics.get("get_running_processes") or {}).get("top_by_memory") or []
    out, seen = [], set()
    for r in rows:
        if r.get("closable") and r.get("name") not in seen and len(out) < 2:
            seen.add(r["name"])
            out.append(send(f"Close {r['name']}", f"Close {r['name']} (PID {r['pid']})",
                            f"Uses {r.get('memory_mb')} MB. I ask first; unsaved work in it would be lost"))
    return out


def for_outcome(state: dict, outcome: str, report: str) -> list[dict]:
    """Options that follow from how the task ended (no question in the text is needed)."""
    request = state.get("request") or ""
    found = state.get("ticket")
    if found and outcome in ("escalated", "not_fixed"):
        return [send("Check ticket status", f"What is the status of ticket {found['ref']}?",
                     f"Latest news on {found['ref']}"),
                send("Show my tickets", "Show my tickets", "Your most recent requests")]
    if outcome == "unsupported":
        return list(_EXAMPLES)
    if outcome in ("not_fixed", "error"):
        return [_try_again(request), ticket(request)]
    if outcome == "refused":
        return [ticket(request)]
    out = []
    if _OFFERS_CLOSE.search(report):
        out += _close_buttons(state.get("diagnostics") or {})
    if "If nothing comes out" in report:
        out.append(send("Nothing came out", "My printer did not print the test page", "I will look again"))
    if _OFFERS_TICKET.search(report):
        out.append(ticket(request))
    return out


# --- "Which one do you mean? 1. ... 2. ..." -------------------------------------------------------------------------
_ITEM = re.compile(r"^\s*(\d)[.)]\s+(.+?)\s*$")
_ASKING = re.compile(r"(?<!\w)(which|do you mean|would you like|do you want|want me to|shall i|should i|pick|choose|"
                     r"how can i help|what can i|what would|are you|or)(?!\w)", re.IGNORECASE)
_STEP = re.compile(r"^(click|press|select|right-click|double-click|go to|type|scroll|enter|then|sign in to)(?!\w)",
                   re.IGNORECASE)
_REPLY_WITH = re.compile(r"^\s*(?:just\s+)?(?:reply|answer|type|send)(?:\s+me)?\s+(?:with\s+)?(?:the\s+|a\s+)?number\b.*$",
                         re.IGNORECASE)

# Tobi's own questions: send complete messages, so no model is needed to understand the click.
_KNOWN = {
    "Your Windows sign-in password (the one you type to unlock this PC)":
        send("Windows sign-in password", "Reset my Windows domain sign-in password", "The one that unlocks this PC"),
    "Your PIN or picture password (Windows Hello)":
        send("PIN or picture password", "Change my Windows Hello PIN", "Windows Hello, changed in Settings"),
    "Your company or email account password":
        send("Company or email password", "Reset my company account password", "Your work account"),
}


def from_question(text: str) -> tuple[str, list[dict]]:
    """A reply that ends in a question with 2 to 4 numbered options -> (the text without the list, the options).
    Anything else (for example numbered how-to steps) -> (text, [])."""
    lines = (text or "").split("\n")
    numbered = [(i, m) for i, line in enumerate(lines) if (m := _ITEM.match(line))]
    if not 2 <= len(numbered) <= MAX_CHOICES:
        return text, []
    first, last = numbered[0][0], numbered[-1][0]
    if [int(m.group(1)) for _, m in numbered] != list(range(1, len(numbered) + 1)):
        return text, []
    if any(lines[i].strip() and not _ITEM.match(lines[i]) for i in range(first, last + 1)):
        return text, []
    before = next((line.strip() for line in reversed(lines[:first]) if line.strip()), "")
    if not before.rstrip("*_ ").endswith(("?", ":")) or not _ASKING.search(before):
        return text, []
    items = [m.group(2).replace("**", "").strip() for _, m in numbered]
    if any(len(item) > 100 or _STEP.match(item) for item in items):
        return text, []
    options = []
    for item in items:
        label = item.rstrip(" .?;,")
        options.append(dict(_KNOWN[item]) if item in _KNOWN else send(label, label, "", "choice"))
    rest = [line for line in lines[last + 1:] if not _REPLY_WITH.match(line)]
    shown = re.sub(r"\n{3,}", "\n\n", "\n".join(lines[:first] + rest)).strip()
    return shown, options


def build(state: dict, outcome: str, report: str) -> tuple[list[dict], str]:
    """The options for a finished task, and the text to show next to them (without a list the buttons repeat)."""
    proposal = state.get("proposal") or {}
    if proposal.get("choices"):
        return proposal["choices"][:MAX_CHOICES], report
    if outcome in ("chat", "no_action", "done", "fixed"):
        shown, options = from_question(report)
        if options:
            return options, shown
    return for_outcome(state, outcome, report)[:MAX_CHOICES], report
