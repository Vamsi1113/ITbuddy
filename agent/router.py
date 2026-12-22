"""Router: one short model call that picks a specialist."""
from __future__ import annotations

from agent import prompts
from agent.llm import ask_json
import re

from agent.specialists import COMPUTER_USE, DOMAINS, close_target
from tools import printing

AGENTS = tuple(DOMAINS)


def _validate(data: dict) -> dict:
    agent = str(data.get("agent", "")).strip().lower().replace(" ", "_").replace("-", "_")
    if agent not in AGENTS + ("none",):
        raise ValueError(f'"agent" must be one of {AGENTS + ("none",)}')
    return {"agent": agent, "question": str(data.get("question") or "").strip()}


def system_prompt() -> str:
    listing = "\n".join(f"{d.name}: {d.route_hint}" for d in DOMAINS.values())
    return prompts.ROUTER.replace("{domains}", listing)


_HOWTO_QUESTION = re.compile(r"^\s*(?:(?:hi|hey|hello|please|pls)[\s,]+)*how\s+(?:do|can|could|would|should|to)(?!\w)",
                            re.IGNORECASE)


_AUTOPILOT = re.compile(
    r"^\s*(?:(?:hi|hey|hello|please|pls|can you|could you|can u|would you)[\s,]+)*"
    r"(show|read|list|summari[sz]e|find|search|send|write|draft|compose|schedule|create|check|get|fetch|what'?s|what is|"
    r"do i have|any new|look up|google)(?!\w).{0,80}?(?<!\w)(e-?mails?|inbox|calendar|meetings?|appointments?|folders?|"
    r"files?|documents?|powershell|servicenow|incidents?|intune|web ?page|online)(?!\w)", re.IGNORECASE)


_WORKPLACE = re.compile(
    r"(?<!\w)((?:which|what)\s+(?:printers?|wi-?fi|wifi\s+network|networks?|vpn|ssid)|"
    r"(?:where|which\s+\w+)\s+(?:can|should|do)\s+i\s+print|where\s+(?:do|can|should)\s+i\s+(?:print|connect)|"
    r"(?:which|what)\s+(?:odc|floor|seat|office)\s+(?:am|is)|where\s+am\s+i\s+(?:sitting|located)|my\s+(?:odc|seat|floor)|"
    r"i\s+(?:am|m|sit|work)\s+(?:in|at|from)\s+(?:odc|the\s+\w+\s+odc)|are\s+we\s+on\s+(?:avd|a\s+virtual)|"
    r"(?:am\s+i|is\s+this)\s+(?:on|in)\s+(?:an?\s+)?(?:avd|virtual\s+desktop|physical)|"
    r"(?:print|send)\s+(?:this|that|the|my|a)?\s*[\w\-. ()]{1,60}\.(?:pdf|docx?|xlsx?|pptx?|txt|png|jpe?g)|"
    r"printers?\s+(?:available|near|on\s+my\s+floor|in\s+my))(?!\w)", re.IGNORECASE)
_ODC_MENTION = re.compile(r"(?<!\w)odc\s*['\"\u2018\u2019]?[\w-]+", re.IGNORECASE)
_OTHER_PLACE = re.compile(r"(?<!\w)(other|another|different|side|neighbou?ring|nearby|next|that|their)\s+(?:\w+\s+){0,2}"
                          r"(?:odc|block|office|floor|building|site|location|centre|center)s?(?!\w)", re.IGNORECASE)
_ACCESS_REQUEST = re.compile(
    r"(?<!\w)(raise|submit|create|file|make|apply\s+for|send|log)\s+(?:it|a|the|an|my)?\s*(?:printer\s+)?(?:access\s+)?(?:request|ticket)"
    r"(?:\s+(?:for|to)\s+[\w\s'\"-]{0,40}printers?)?|(?<!\w)(?:raise|submit)\s+it(?!\w)", re.IGNORECASE)
_FLOOR = re.compile(r"(?<!\w)(?:\d+(?:st|nd|rd|th)?|ground|first|second|third|fourth|fifth|top)\s+floor|floor\s+\d+", re.IGNORECASE)
_PRINT_WORD = re.compile(r"(?<!\w)(print\w*|scanners?|copiers?)(?!\w)", re.IGNORECASE)


def _printer_in_another_place(request: str) -> bool:
    """"use ODC B's printer", "the printer in the side block": access to a printer somewhere else, a rules question."""
    if not _PRINT_WORD.search(request):
        return False
    if _ODC_MENTION.search(request) or _OTHER_PLACE.search(request) or _FLOOR.search(request):
        return True
    from tools import org_rules                                  # "the hyderabad printers": an ODC named by its name
    return bool(org_rules.resolve_odc(request))


_SOP_QUESTION = re.compile(
    r"(?<!\w)(sops?|standard operating procedures?|(?:which|what) printers?\s+(?:can|may|am|should|do)|"
    r"am i allowed|are we allowed|allowed to|(?:rules?|polic(?:y|ies))\s+(?:for|on|about)|in my odc|my odc|"
    r"(?:is|are)\s+[\w\s-]{1,40}?\s+allowed|can\s+(?:i|we)\s+(?!not\b)(?:print|use|install|bring|plug|connect|copy|share))(?!\w)",
    re.IGNORECASE)
_SCREEN_TASK = re.compile(
    r"(?<!\w)(record(?:ing)?(?!\w).{0,30}(?<!\w)(?:screen|desktop|display)(?!\w)|"
    r"screen\s*record(?:ing)?|take\s+(?:a\s+|me\s+a\s+)?screen\s*shot|screen\s*shot\s+(?:of|my)|capture\s+(?:my\s+|the\s+)?screen)",
    re.IGNORECASE)
_HOW_ANYWHERE = re.compile(r"(?<!\w)how\s+(?:do|can|could|to|should|would)(?!\w)|(?<!\w)(?:explain|tell me about|what is)(?!\w)",
                           re.IGNORECASE)


# The ticket desk's own requests (also what the "Raise a ticket" and "Check ticket status" buttons send).
_LIST_REQUEST = re.compile(
    r"(?:(?:can|could|would) you )?(?:please )?(?:(?:list|show|check|find|fetch|get|pull|display|read)(?: me)? )?"
    r"(?P<filters>(?:(?:all|my|the|of|open|active|closed|resolved|completed|past|service ?now) )*)"
    r"(?P<kind>(?:incidents? (?:and|&) (?:service )?requests?|(?:service )?requests? (?:and|&) incidents?|"
    r"tickets|requested items|request items|ritms|(?:service )?requests|incidents|issues))"
    r"(?: history)?(?P<source> (?:in|on|from) (?:my )?service ?now)?(?: starting at (?P<start>\d{1,8}))?", re.I)
_SNOW_REF = r"(?:inc|req|ritm)\d{5,10}"
_TICKET_REF = rf"(?:[a-z][a-z0-9]{{1,9}}-\d{{1,12}}|{_SNOW_REF})"


def ticket_followup(request, history):
    """Use the last verified reference only for an explicit, read-only follow-up."""
    if not history or history[-1].get("role") != "assistant":
        return request
    last = re.match(rf"I read ServiceNow ticket ({_SNOW_REF})\.", history[-1].get("text", ""), re.I)
    if last and re.fullmatch(r"(?:(?:please|can you|could you) )?(?:help(?: me)? (?:to )?)?"
                             r"(?:resolve|troubleshoot|fix|solve) (?:it|this|that)(?: ticket| incident| request)?[.? !]*",
                             request.strip(), re.I):
        return "Help me resolve " + last[1]
    return request


def ticket_query(request: str) -> dict | None:
    """Route explicit desk actions without asking a model to rewrite references or replies."""
    draft = re.fullmatch(r"raise a ticket for IT(?: about this)?:\s*(.+)", request.strip(), re.I | re.S)
    if draft and draft.group(1).strip():
        description = draft.group(1).strip()
        return {"action": "create", "title": " ".join(description.split())[:120], "summary": description[:800],
                "category": "incident", "priority": "P3"}
    text = " ".join(request.lower().split()).strip("?.! ")
    if (re.search(r"\b(?:raise|create|open|log|submit)\b.{0,32}\bticket\b", text)
            and re.search(r"\bkeyboard\b", text) and re.search(r"\b(?:damaged|broken|replacement)\b", text)
            and not re.search(r"\b(?:don't|do not|never|cancel|jira)\b", text)):
        details = re.sub(r"(?i)\b(?:please )?(?:raise|create|open|log|submit) (?:an? )?(?:servicenow )?ticket"
                         r"(?: for it)?(?: in servicenow)?(?: for| about)?\s*", "", request).strip(" .")
        details = re.sub(r"(?i)\.\s*requesting a replacement$", ". A replacement is requested.", details)
        return {"action": "create", "title": "Keyboard repair or replacement",
                "summary": details[:800], "category": "hardware_request", "priority": "P3"}
    service = re.fullmatch(r"(?:please )?(?:raise|create|open|draft|submit) (?:an? )?(?:servicenow )?"
                           r"(?:access )?(?:ticket|request)(?: in servicenow)? for (?:my )?"
                           r"(?:microsoft (?:365 )?)?(teams|copilot)(?: access| licen[cs]e)?"
                           r"(?: (?:because|for|to) (.+))?", text)
    if service and not re.search(r"\b(?:demo|on behalf|someone|another user)\b", text):
        product = "Microsoft Teams" if service[1] == "teams" else "Microsoft 365 Copilot"
        reason = service[2]
        if reason:
            from agent.operations import demo
            if demo.named_employee(reason):
                return None
        if service[1] == "copilot" and not reason:
            return {"action": "need_reason"}
        details = f"Please review my access to {product}."
        if reason:
            details += f"\nBusiness need\n{reason[:500]}"
        return {"action": "create", "title": f"{product} access", "category": "access_request",
                "priority": "P3", "summary": details}
    match = _LIST_REQUEST.fullmatch(text)
    if match and (match["filters"] or match["source"] or text.startswith(("show ", "list ", "fetch ", "get "))):
        filters = match["filters"].replace("service now", "servicenow").split()
        status = ("open" if {"open", "active"}.intersection(filters) else
                  "resolved" if {"closed", "resolved", "completed", "past"}.intersection(filters) else "all")
        kind = match["kind"]
        scope = ("incidents" if kind == "incidents" else "items" if kind in ("requested items", "request items", "ritms")
                 else "requests" if kind in ("requests", "service requests") and
                 (match["source"] or "servicenow" in filters or kind == "service requests")
                 else "servicenow" if match["source"] or "servicenow" in filters or "incident" in kind else "all")
        return {"action": "list", "filter": status, "scope": scope, "offset": max(0, int(match["start"] or 1) - 1)}
    match = re.fullmatch(rf"(?:(?:what is the )?status of (?:ticket )?)?({_TICKET_REF})", text)
    if match:
        return {"action": "status", "ticket": match.group(1).upper()}
    refs = re.findall(rf"\b{_SNOW_REF}\b", text)
    if len(refs) == 1 and not re.search(r"\b(add|update|cancel|close|post|reply|comment|delete|assign|approve|reopen)\b", text):
        if re.search(r"\b(help|resolve|solve|fix|troubleshoot|diagnose|resolution|solution|next steps)\b", text):
            return {"action": "help", "ticket": refs[0].upper()}
        if re.search(r"\b(show|open|get|fetch|check|status|details|describe|description|read|explain|summarize|view|about)\b", text):
            return {"action": "status", "ticket": refs[0].upper()}
    match = re.fullmatch(rf"\s*add to ticket ({_TICKET_REF}):\s*(.+)", request, re.I | re.S)
    if match and match.group(2).strip():
        return {"action": "comment", "ticket": match.group(1).upper(), "summary": match.group(2).strip()[:1500]}
    return None


_TICKET_DESK = re.compile(r"^\s*(?:raise\s+a\s+ticket\s+for\s+it(?!\w)|show\s+(?:me\s+)?my\s+tickets(?!\w)|"
                          r"(?:what\s+is\s+the\s+)?status\s+of\s+(?:ticket\s+)?(?:[a-z][a-z0-9]{1,9}-\d+|inc\d{5,10}))|"
                          rf"(?<!\w)(?:{_SNOW_REF}|itb-\d+)(?!\w)|"
                          r"^\s*(?:please\s+)?(?:add|update|tell\s+it|reply)\b.{0,40}\b(?:my\s+)?ticket(?!\w)", re.IGNORECASE)


_DRIVE = re.compile(r"(?<!\w)(google\s*drive|g\s*drive|gdrive|g-drive|(?:on|in|from|to)\s+(?:my\s+)?drive)(?!\w)", re.IGNORECASE)


def fast_route(request: str) -> dict | None:
    """Obvious requests are routed in Python, so a small model cannot send "open YouTube" to the knowledge base."""
    if ticket_query(request) or _TICKET_DESK.match(request):                       # first: the ticket's description may mention anything
        return {"agent": "it_request", "question": ""}
    if close_target(request):
        return {"agent": "performance", "question": ""}
    if (re.search(r"(?<!\w)(jira|servicenow)(?!\w)", request, re.IGNORECASE)
            and re.search(r"(?<!\w)(tickets?|incidents?|requests?)(?!\w)", request, re.IGNORECASE)):
        return {"agent": "it_request", "question": ""}           # "raise a ServiceNow ticket for ..." : the ticket desk
    if (re.search(r"(?<!\w)(share ?point|jira|servicenow)(?!\w)", request, re.IGNORECASE)
            and not re.match(r"^\s*(?:please\s+)?(?:open|launch|go\s+to)\s+(?:the\s+|my\s+)?(?:share ?point|jira|servicenow)"
                             r"(?:\s+(?:site|website|portal|page))?\s*[.!]?\s*$", request, re.IGNORECASE)):
        return {"agent": "autopilot", "question": ""}           # SharePoint documents, ITSM records: the connector tools
    if (_DRIVE.search(request) and not re.match(
            r"^\s*(?:please\s+)?(?:open|launch|go\s+to)\s+(?:the\s+|my\s+)?(?:google\s*drive|g\s*drive|gdrive|my\s+drive)"
            r"(?:\s+(?:site|website|page|in\s+\w+))?\s*[.!]?\s*$", request, re.IGNORECASE)):
        return {"agent": "autopilot", "question": ""}           # Drive documents, uploads, sharing: the Drive tools
    if COMPUTER_USE.quick_pick(request):
        return {"agent": "computer_use", "question": ""}
    if re.search(r"(?<!\w)(power ?shell|servicenow|intune|share ?point|jira)(?!\w)", request, re.IGNORECASE):
        return {"agent": "autopilot", "question": ""}
    if _AUTOPILOT.match(request) and not _HOWTO_QUESTION.match(request):
        return {"agent": "autopilot", "question": ""}
    if _HOWTO_QUESTION.match(request):
        return {"agent": "howto", "question": ""}
    if _printer_in_another_place(request) or _ACCESS_REQUEST.search(request):
        return {"agent": "workplace", "question": ""}          # access to another ODC's printer: rules, request, email
    if _WORKPLACE.search(request) and not _HOW_ANYWHERE.search(request):
        return {"agent": "workplace", "question": ""}
    if _SOP_QUESTION.search(request):
        return {"agent": "howto", "question": ""}              # what the SOP says: before any troubleshooting
    if printing.is_print_problem(request) or printing.is_print_status(request):
        return {"agent": "devices", "question": ""}            # broken, or "is a printer connected": check this PC
    if printing.is_print_request(request):
        return {"agent": "workplace", "question": ""}          # a printer is only mentioned: it is a rules / options question
    if _SCREEN_TASK.search(request) and not _HOW_ANYWHERE.search(request):
        return {"agent": "autopilot", "question": ""}          # recordings and screenshots: the general agent's tools
    return None


def route(request: str) -> dict:
    """Return {"agent": ..., "question": ...}. Raises ModelError if the model fails."""
    fast = fast_route(request)
    if fast:
        return fast
    return ask_json(system_prompt(), f"Request: {request.strip()[:500]}", _validate)
