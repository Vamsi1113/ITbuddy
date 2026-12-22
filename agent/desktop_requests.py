"""Resolve short desktop requests from the user's words, never from a page or window title."""
from __future__ import annotations

import re

from appconfig import cfg

_OPEN = r"(?:open|opne|oenp|launch|start|run)"
_PREFIX = r"(?:(?:ok(?:ay)?|please|pls|hey|tobi|just|can (?:you|u)|could (?:you|u)|will you|why don'?t you|y dont u)[, ]+)*"
_APP = r"(?:(?:my|the|an?|installed|desktop|local) )*(?:(?:app|application|program)(?: called| named)? )?"
_SUFFIX = (r"(?: (?:desktop )?(?:app|application|program|shortcut|ide))?"
           r"(?: (?:on|from|in) (?:my |the )?(?:desktop|computer|device|pc|system|laptop))?"
           r"(?: for me| please| pls| now| yourself| urself)*")
_REFER = re.compile(_PREFIX + _OPEN + r" (?:it|this|that|(?:the |my |that )?(?:installed |desktop |local )*(?:app|application|program))"
                    r"(?: (?:which |that )?i (?:already )?(?:had|have|installed)(?: installed)?(?: (?:in|on) my (?:system|pc|device|laptop))?)?"
                    r"(?: for me| please| pls| now| yourself| urself)*")
_DO_IT = re.compile(r"(?:(?:can|could) )?(?:you|u) (?:only )?do it(?: for me| yourself| urself| please)?")
_STATUS = re.compile(_PREFIX + r"(?:(?:check|see)(?: if| whether)? )?(?:is |i )?" + _APP +
                     r"(.+?)(?: app)? (?:is )?(?:still )?(?:open|opening|running|launching|installed)(?: or not)?")
_STILL = re.compile(r"(.+?) (?:is )?still (?:open|running)")
_NAME = re.compile(_PREFIX + _OPEN + r" " + _APP + r"(.+?)" + _SUFFIX)


def _text(text):
    return " ".join(text.lower().split()).strip(" .?!,")


def _key(text):
    from agent.specialists import ComputerUse
    return ComputerUse.app_alias(text.strip("\"'")).removesuffix(".exe")


def _last_command(history):
    # Only follow a short, uninterrupted chain about one app. Ignore guide output.
    for turn in reversed((history or [])[-12:]):
        if turn.get("role") != "user":
            continue
        text = _text(turn.get("text", ""))
        if _REFER.fullmatch(text) or _DO_IT.fullmatch(text) or text in {"ok", "okay", "yes", "approved"}:
            continue
        return text
    return ""


def _recent(history):
    text = _last_command(history)
    match = _NAME.fullmatch(text) or _STATUS.fullmatch(text) or re.fullmatch(r"(?:an? )?app called (.+)", text)
    return _key(match[1]) if match else None


def _retry_close(history, key):
    from agent.specialists import ComputerUse
    last = ComputerUse._CLOSE.match(_last_command(history))
    if not last:
        return False
    parts = re.split(r"\s*(?:,|&|\band\b|\bplus\b)\s*", last[2])
    return any(_key(part.removeprefix("the ").removeprefix("my ")) == key for part in parts)


def tab_request(request):
    """Treat a tab title only as a lookup string. Never turn it into an account action."""
    from agent.specialists import COMPUTER_USE
    from safety import policy
    text = _text(request)
    if len(text) > 160 or re.search(r"\b(?:and|then|also|all|ticket|incident)\b|[;&]", text):
        return None
    if not re.fullmatch(_PREFIX + r"(?:close|exit|shut) (?:.* )?tab"
                        r"(?: (?:in|on|from|of) (?:my |the )?(?:google )?(?:chrome|edge|firefox|browser))?"
                        r"(?: for me| please| now)?", text):
        return None
    picked = COMPUTER_USE._close_pick(text)
    if not picked or picked.get("what") != "tab" or len(picked["tab"]) > 80:
        return None
    if policy.sensitive_reason(text) and not re.fullmatch(
            r"(?:(?:windows|work|account) )?(?:password reset|reset (?:my |your )?password)(?: page)?", picked["tab"]):
        return None
    return picked


def navigation_only(request):
    """Decline IT escalation for a routine local command, even when an app isn't supported."""
    text = _text(request)
    return (bool(re.match(_PREFIX + r"(?:open|close|quit|dismiss|switch|refresh|reload|scroll|expand|"
                          r"minimi[sz]e|maximi[sz]e|pin|unpin|go back|zoom in|zoom out)\b", text))
            and not re.search(r"\b(?:ticket|incident|servicenow|jira|support|request|install|broken|failed|error|"
                              r"permission|access|denied|password|security|account)\b", text))


def manual_help(request):
    """Handle navigation before interpreting a page title as an account or security action."""
    text = _text(request)
    if len(text) > 180 or re.search(r"\b(?:ticket|incident|servicenow|jira)\b", text):
        return ""
    command = re.fullmatch(_PREFIX + r"(?:how (?:can|do) i |how to )?(.+)", text)
    if not command:
        return ""
    action = command[1]
    if re.search(r"\b(?:then|and|also)\b|[;&]", action):
        return ""
    if re.fullmatch(r"(?:close|dismiss|exit|shut|x out of) (?:.{0,100} )?(?:tabs?|web ?page|page)"
                    r"(?: (?:in|on|from|of) (?:my |the )?(?:google )?(?:chrome|edge|firefox|browser))?"
                    r"(?: for me| please| now)?", action):
        return ("I can’t close just that tab from here. Click the × on the tab itself, or select it and "
                "press Ctrl+W. That leaves your other tabs open.")
    if re.fullmatch(r"(?:reopen|restore|bring back) (?:.* )?tab", action):
        return "In your browser, press Ctrl+Shift+T to reopen the last tab you closed."
    if re.fullmatch(r"(?:open|create) (?:a )?new (?:chrome |browser |edge )?tab(?: in (?:chrome|edge))?", action):
        return "In your browser, click the + beside the tabs or press Ctrl+T."
    if re.fullmatch(r"(?:reload|refresh) (?:.* )?(?:tab|page)", action):
        return "Select the tab and press Ctrl+R to refresh it. Save any unfinished entries first."
    if re.fullmatch(r"(?:minimi[sz]e|maximi[sz]e) (?:this|the|my|current) (?:window|app|browser)", action):
        return ("Click the dash at the top right of that window to minimize it." if action.startswith("minimi")
                else "Double-click the window’s title bar to maximize it.")
    if re.fullmatch(r"(?:dismiss|close) (?:this|that|the) (?:dialog|popup|pop-up|menu)", action):
        return "Click inside that window and press Esc. If the dialog stays open, choose Cancel."
    if re.fullmatch(r"switch (?:to )?(?:the )?(?:next|previous) (?:chrome |browser )?tab", action):
        shortcut = "Ctrl+Shift+Tab" if "previous" in action else "Ctrl+Tab"
        return f"Click inside your browser and press {shortcut}."
    if action in ("scroll up", "scroll down", "scroll to the top", "scroll to the bottom"):
        key = {"scroll up": "Page Up", "scroll down": "Page Down",
               "scroll to the top": "Ctrl+Home", "scroll to the bottom": "Ctrl+End"}[action]
        return f"Click inside the page and press {key}."
    return ""


def pick(request: str, history=None) -> dict | None:
    from tools import windows
    text = _text(request)
    if not text or len(text) > 180:
        return None
    apps = cfg("desktop", "allowed_apps", default={}) or {}
    if re.fullmatch(_PREFIX + r"(?:close|quit) (?:it|that app|the app)(?: for me| please)?", text):
        key = _recent(history)
        if key in apps:
            return {"task": "close_app", "name": key, "what": "app", "reason": ""}
        return None
    if _REFER.fullmatch(text) or _DO_IT.fullmatch(text):
        key = _recent(history)
        if key in apps:
            return {"task": "open_app", "app": key, "reason": ""}
        if "desktop app" in text or "installed app" in text:
            return {"task": "clarify", "question": "Which desktop app should I open?"}
        return None

    status = _STATUS.fullmatch(text) or re.fullmatch(r"(?:an? )?app called (.+)", text)
    if status:
        key = _key(status[1])
        if windows.known_app(key):
            return {"task": "app_status", "app": key,
                    "retry": bool(_STILL.fullmatch(text)) and _retry_close(history, key)}

    match = _NAME.fullmatch(text)
    if match:
        key = _key(match[1])
        if key in apps:
            return {"task": "open_app", "app": key, "reason": ""}
        if (re.search(r"\b(?:app|application|program|shortcut)\b", text) and len(key) <= 60 and
                re.fullmatch(r"[\w+-]+(?: [\w+-]+){0,3}", key) and key not in {"settings", "windows security", "windows defender"}):
            return {"task": "lookup_app", "app": key}
    return None
