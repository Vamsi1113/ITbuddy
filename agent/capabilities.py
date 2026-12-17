"""Answer questions about Tobi itself without turning them into requests for changes."""
from __future__ import annotations

import getpass
import re

from safety import policy


def _first_name(history: list[dict]) -> str:
    # Prefer a name the person supplied in this chat. Never echo an account ID or email.
    for turn in reversed(history):
        if turn.get("role") == "user":
            match = re.fullmatch(r"(?:please )?(?:call me|my name is) ([a-z]{2,24})[.! ]*",
                                 turn.get("text", "").strip(), re.I)
            if match:
                return match[1].capitalize()
    try:
        account = getpass.getuser()
    except (OSError, KeyError):
        return ""
    # Recognize personal Windows names like MrFirstLast or First.Last. Skip ambiguous handles.
    account = re.sub(r"^(?:Mr|Mrs|Ms|Dr)(?=[A-Z])", "", account)
    match = re.fullmatch(r"([A-Z][a-z]{1,23})(?:[._ -]?[A-Z][a-z]{1,30})+", account)
    return match[1] if match else ""


def _normalize(text: str) -> str:
    text = " ".join(text.lower().replace("’", "'").split()).strip(" .!?")
    text = re.sub(r"\bu\b", "you", text)
    return re.sub(r"^(?:(?:hi|hey|hello|tobi|please|pls)[, !]+)+", "", text)


# A question about Windows speech settings or a broken headset needs troubleshooting.
_OTHER_TASK = re.compile(
    r"\b(?:tickets?|incidents?|service requests?|help ?desk|it support|human|agent|technician|person|"
    r"teams|zoom|discord|skype|whatsapp|outlook|windows|narrator|dictation|game|convert|trouble|broken|"
    r"troubleshoot|fix|driver|test|meeting|headset|speakers?|not working|stopped working|can't hear me)\b|"
    r"\b(?:talk|speak) to (?:it|support)\b")
_VOICE_FEATURE = re.compile(
    r"\b(?:voice (?:chat|mode|calls?|conversations?|input|output|support|messages?|feature|assistant|commands?)|"
    r"text[ -]to[ -]speech|speech[ -]to[ -]text|tts|stt|speech recognition|"
    r"(?:speak|talk|chat|interact|communicate) (?:with |to )?(?:you |me |tobi )?(?:by|via|using|through|in|over) (?:my |a )?voice)\b")
_VOICE_DIALOGUE = re.compile(
    r"\b(?:talk|tak|speak|listen|respond|reply)(?: back)? (?:to |with )?(?:me|you|tobi)\b|"
    r"\b(?:hear|listen to|understand|recognize|recognise) (?:me|my voice|your voice|what i say)\b|"
    r"\b(?:talk|speak|use (?:my )?voice) (?:instead of typing|out loud|aloud)\b|"
    r"\b(?:read|say|speak|reply|respond)\b.{0,45}\b(?:aloud|out loud)\b|"
    r"\b(?:you|tobi) (?:talk|tak|speak|listen|have a voice)(?: or not| now| yet)?$|"
    r"\b(?:can i call you|can you call me|can we (?:have a )?call)(?: now)?$|"
    r"\b(?:ability|able) to (?:speak|talk|tak|listen)$")

_SHORT_CHOICE = re.compile(r"(?:both|both of them|both please|the (?:first|second|third) one|[123]|enable it|turn it on|why not)")


def _voice_question(text: str, history: list[dict]) -> bool:
    if _SHORT_CHOICE.fullmatch(text):
        # A bare "both" only means voice when that was the immediately preceding topic.
        last = history[-1] if history else {}
        previous = _normalize(last.get("text", ""))
        return (last.get("role") == "assistant" and
                ("voice chat" in previous or "voice conversation" in previous or
                 "speak out loud" in previous or "speak aloud" in previous or
                 ("text-to-speech" in previous and "speech-to-text" in previous)))
    if (_OTHER_TASK.search(text) or re.search(r"\b(?:talk|speak) (?:to me |me |you )?(?:through(?! (?:my )?voice)|about)\b", text)
            or re.match(r"(?:what (?:is|are|does)|explain|tell me about)\b", text)):
        return False
    if re.fullmatch(r"(?:can|could) we (?:talk|speak)(?: now)?", text):
        return True
    if re.fullmatch(r"(?:(?:can|could) (?:you|we|i)|do you|are you able to) (?:talk|speak|chat) "
                    r"(?:in|using|with|by|over) (?:a |my )?(?:voice|audio|mic|microphone)(?: or not)?", text):
        return True
    if re.search(r"\b(?:instead of typing|read (?:it|this) (?:aloud|out loud))\b", text) and _VOICE_DIALOGUE.search(text):
        return True
    if re.search(r"\b(?:can|could) you (?:help|show|teach|guide) me\b", text):
        return False
    if re.fullmatch(r"reads? (?:responses|replies) aloud(?: \(text-to-speech\))?", text):
        return True
    if _VOICE_FEATURE.search(text):
        return bool(re.search(r"\b(?:you|tobi|we|here|available|possible|enable|activate|turn on|switch to|both)\b", text)
                    or re.match(r"(?:can i|could i|i want|i prefer|how (?:do|can) i)\b", text)
                    or _VOICE_FEATURE.fullmatch(text))
    if re.search(r"\b(?:you|tobi) (?:support|have|use|accept|recogni[sz]e) (?:a |my )?(?:voice|speech|audio)\b", text):
        return True
    return bool(_VOICE_DIALOGUE.search(text) and
                (re.search(r"\b(?:you|tobi|we|can i|could i|may i|ability|able)\b", text)
                 or re.fullmatch(r"(?:talk|speak|listen)(?: back)? to me(?: please)?", text)))


def reply(request: str, history: list[dict] | None = None) -> str:
    """Return only a conversational answer. An empty string leaves the normal task path intact."""
    history = history or []
    text = _normalize(request)
    if not text or len(text) > 300 or policy.sensitive_reason(request):
        return ""
    if _voice_question(text, history):
        name = _first_name(history)
        address = f", {name}" if name else ""
        if re.fullmatch(r"(?:can|could) we (?:talk|speak)(?: now)?", text):
            return f"Of course{address}. I'm here by text. I can't use voice chat yet. What's on your mind?"
        if text == "why not":
            return "This version of Tobi only handles text. There's no voice setting I can turn on."
        if text.startswith("both") and history and "speech-to-text" in _normalize(history[-1].get("text", "")):
            return (f"Sorry{address}, I shouldn't have offered that. I can't listen or speak aloud yet. "
                    "We can keep chatting here by text.")
        return (f"Not yet{address}. I can't hear you or speak out loud right now. "
                "You can type to me here, and I'll reply in text.")
    if re.fullmatch(r"(?:what can (?:you|tobi) (?:do|help (?:me )?with)|what are your (?:features|capabilities)|"
                    r"what are you capable of|how can you help me)(?: for me)?", text):
        return ("I can check your connection, troubleshoot apps and help you track IT tickets. "
                "You can ask me in plain English, like “Why is my laptop slow?”")
    if re.fullmatch(r"(?:can you|do you have the ability to|are you able to) (?:open|launch|close|open and close) "
                    r"(?:desktop |installed )?(?:apps|applications|programs)(?: on my (?:pc|computer|laptop))?", text):
        if policy.is_read_only():
            return "I can check for open apps, but I can't open or close them while read-only mode is on."
        return "Yes. I can open approved apps and close app windows in this Windows session. I'll ask you first."
    if re.fullmatch(r"(?:can you|are you able to|do you have the ability to) (?:raise|create|track|manage) "
                    r"(?:it |support )?tickets(?: for me)?", text):
        if policy.is_read_only():
            return "I can check ticket status, but I can't create a ticket while read-only mode is on."
        return ("Yes. I can help you draft and track tickets. Before you approve one, I'll tell you "
                "whether it goes to IT or stays in Tobi Hub.")
    return ""


def asks_about_features(request: str) -> bool:
    """Explicit capability questions only. 'Can you open Kiro?' is still a request."""
    text = _normalize(request)
    return bool(not policy.sensitive_reason(request) and re.match(
        r"^(?:(?:do you|does tobi) (?:support|have (?:an? |the )?(?:ability|capability|option|feature) to)|"
        r"(?:are you|is tobi) capable of|what (?:features|integrations) do you (?:have|support))\b", text))


def describe(request: str) -> str:
    """Only a text answer can leave this path. A model can cite a tool but cannot run one."""
    from agent import autopilot, llm, prompts
    available = {tool.name: tool for tool in autopilot.eligible_specs()}
    catalogue = "\n".join(f"{t.name}: {t.description[:100]}" for t in available.values())
    unknown = "I don't see that feature here. What would you like to do? I may know another way."

    def validate(data):
        name = data.get("tool")
        answer = data.get("answer")
        if not isinstance(name, str) or name not in available:
            return unknown
        if (not isinstance(answer, str) or not answer.strip() or "\n" in answer.strip()
                or re.search(r"\b(?:shall i|would you like|want me to|i can (?:raise|create|submit) (?:a )?ticket)\b",
                             answer, re.I)):
            return unknown
        return answer.strip()[:350]

    try:
        return llm.ask_json(prompts.CAPABILITY + catalogue, request[:500], validate)
    except llm.ModelError:
        return "I couldn't check that feature right now. What would you like help with?"
