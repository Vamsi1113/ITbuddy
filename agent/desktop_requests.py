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
