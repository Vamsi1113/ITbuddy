"""Conversation memory: Tobi remembers the current chat, and understands each new message in its light.

Each chat (the desktop window, one Streamlit session) keeps the recent turns word for word. In the desktop app the
chat is also:
  - saved to disk (data/memory/chat.json) after every message, so it survives a restart of the app, and
  - compacted: when it grows past `memory.max_turns`, the oldest turns are summarised by the model into a short
    running summary ("CONVERSATION SO FAR"), and only the newest `memory.keep_after_compact` turns stay word for
    word. The summary is handed to the model with the recent turns, so the context is never simply dropped.
"New chat" forgets everything and deletes the saved file.

Before a new message is routed it is "understood" (see understand()): a follow-up such as "close the biggest one"
is rewritten into a standalone request ("close chrome.exe (PID 16024)"), typos, shorthand and roundabout wording
are turned into a clear request, and when the wording needed working out, a one-line restatement tells the user
what Tobi understood. User text is redacted before it is stored, exactly like the request itself.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from uuid import uuid4
from pathlib import Path

from appconfig import ROOT, cfg
from safety.redact import redact

MAX_TURNS = int(cfg("memory", "max_turns", default=30))             # user + assistant messages kept word for word
TURN_CHARS = int(cfg("memory", "turn_chars", default=1200))         # each message is shortened to this
KEEP_AFTER_COMPACT = int(cfg("memory", "keep_after_compact", default=12))   # newest turns kept when compacting
SUMMARY_CHARS = int(cfg("memory", "summary_chars", default=1800))   # the running summary is kept under this
PROMPT_CHARS = int(cfg("memory", "prompt_chars", default=6000))     # how much conversation a prompt is given
RESUME_HOURS = float(cfg("memory", "resume_hours", default=24))     # a saved chat older than this starts fresh
CHAT_FILE = ROOT / str(cfg("memory", "file", default="data/memory/chat.json"))

SUMMARY = "summary"          # the role of the compacted part of the conversation in turns()


class Conversation:
    """The turns of one chat, newest last. Thread-safe: the desktop app adds turns from worker threads.

    compact: summarise the oldest turns when there are more than max_turns (else they are simply dropped).
    path: save the chat there after every change and load it back on start (None = memory only).
    summarizer(previous_summary, turns) -> new summary text; defaults to the model (see summarize()).
    background: compact on a worker thread so a reply is never delayed by it (tests turn it off)."""

    def __init__(self, max_turns: int = MAX_TURNS, *, compact: bool = False, path: Path | None = None,
                 keep: int = KEEP_AFTER_COMPACT, summarizer=None, background: bool = True) -> None:
        self._turns: list[dict] = []
        self._summary = ""
        self._max = max(2, max_turns)
        self._keep = max(1, min(keep, self._max - 1))
        self._compact = compact
        self._path = Path(path) if path else None
        self._summarizer = summarizer or summarize
        self._background = background
        self._compacting = False
        self._lock = threading.Lock()
        self._load()

    # ------------------------------------------------------------------ public
    def add(self, role: str, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        text, _ = redact(text)
        # Keep external descriptions and replies out of later prompts and memory summaries.
        ticket = re.match(r'Ticket \*\*((?:INC|REQ|RITM)\d{5,10})\*\* in ServiceNow ', text)
        if role == "assistant" and ticket:
            text = f"I read ServiceNow ticket {ticket[1]}. Ask me to read it again for the latest details."
        with self._lock:
            self._turns.append({"role": role, "text": _shorten(text, TURN_CHARS), "at": round(time.time())})
            due = len(self._turns) > self._max
            if due and not self._compact:
                del self._turns[:-self._max]
            elif len(self._turns) > 2 * self._max:
                # compaction is far behind (the model is down): fold the oldest turns in without the model, now
                old = self._turns[:-self._max]
                self._summary = fallback_summary(self._summary, old)
                del self._turns[:len(old)]
            start = due and self._compact and not self._compacting
            if start:
                self._compacting = True
        self._save()
        if start:
            if self._background:
                threading.Thread(target=self._compact_now, daemon=True, name="tobi-memory-compact").start()
            else:
                self._compact_now()

    def turns(self) -> list[dict]:
        """The conversation for a prompt: the summary of the older part first (role "summary"), then the turns."""
        with self._lock:
            out = [{"role": t["role"], "text": t["text"]} for t in self._turns]
            return ([{"role": SUMMARY, "text": self._summary}] if self._summary else []) + out

    @property
    def summary(self) -> str:
        return self._summary

    def clear(self) -> None:
        with self._lock:
            self._turns.clear()
            self._summary = ""
            if self._path:
                self._file_operation(lambda: self._path.unlink(missing_ok=True))

    # ------------------------------------------------------------------ compaction
    def _compact_now(self) -> None:
        try:
            with self._lock:
                old = list(self._turns[:-self._keep])
                previous = self._summary
            if not old:
                return
            try:
                new = self._summarizer(previous, old)
            except Exception:
                new = ""
            new = (new or "").strip() or fallback_summary(previous, old)
            with self._lock:
                # only the turns that were summarised are removed (more may have been added meanwhile)
                n = 0
                while n < len(old) and n < len(self._turns) and self._turns[n] is old[n]:
                    n += 1
                if n != len(old):  # The chat was cleared while the summary was being prepared.
                    return
                del self._turns[:n]
                self._summary = _shorten(redact(new)[0], SUMMARY_CHARS)
        finally:
            with self._lock:
                self._compacting = False
            self._save()

    # ------------------------------------------------------------------ storage
    @staticmethod
    def _file_operation(operation):
        # A Windows indexer or virus scanner can briefly hold either file without delete sharing.
        for delay in (0, .025, .075, .15):
            if delay:
                time.sleep(delay)
            try:
                operation()
                return True
            except PermissionError:
                continue
            except OSError:
                break
        logging.getLogger(__name__).warning("Could not update the local conversation file")
        return False

    def _save(self) -> None:
        if not self._path:
            return
        # Keep the snapshot and replace together, including when background compaction finishes.
        with self._lock:
            if not self._turns and not self._summary:
                return
            data = {"saved_at": time.time(), "summary": self._summary, "turns": list(self._turns)}
            tmp = self._path.with_suffix(f".{uuid4().hex}.tmp")

            def write():
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

            if not self._file_operation(write) or not self._file_operation(lambda: os.replace(tmp, self._path)):
                self._file_operation(lambda: tmp.unlink(missing_ok=True))

    def _load(self) -> None:
        if not self._path or not self._path.is_file():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if time.time() - float(data.get("saved_at") or 0) > RESUME_HOURS * 3600:
                return                              # an old chat: start fresh (the file is replaced on the next save)
            self._summary = str(data.get("summary") or "")[:SUMMARY_CHARS]
            self._turns = [{"role": t["role"], "text": str(t["text"])[:TURN_CHARS], "at": t.get("at", 0)}
                           for t in data.get("turns") or [] if t.get("role") in ("user", "assistant") and t.get("text")]
            if len(self._turns) > 2 * self._max:
                self._turns = self._turns[-2 * self._max:]
        except (OSError, ValueError, KeyError, TypeError):
            self._turns, self._summary = [], ""


def _shorten(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _lines(turns: list[dict]) -> str:
    return "\n".join(f"{'User' if t['role'] == 'user' else 'Tobi'}: {t['text']}" for t in turns)


def summarize(previous: str, turns: list[dict]) -> str:
    """The model folds the oldest turns into the running summary. Raises ModelError when it cannot."""
    from agent import prompts
    from agent.llm import ask_json

    def validate(d: dict) -> dict:
        text = str(d.get("summary") or "").strip()
        if not text:
            raise ValueError('"summary" must be non-empty text')
        return {"summary": text}

    user = (f"SUMMARY SO FAR:\n{previous or '(none yet)'}\n\nOLDER MESSAGES TO FOLD IN:\n{_lines(turns)}\n\n"
            f"Write the new summary, at most {SUMMARY_CHARS // 6} words.")
    return ask_json(prompts.COMPACT_MEMORY, user, validate)["summary"]


def fallback_summary(previous: str, turns: list[dict]) -> str:
    """Without the model: what the user asked, one line each, newest last (so the topics are not lost)."""
    asked = [" ".join(t["text"].split())[:140] for t in turns if t["role"] == "user"]
    lines = ([previous.strip()] if previous.strip() else []) + [f"- The user asked: {a}" for a in asked]
    text = "\n".join(lines)
    return text[-SUMMARY_CHARS:]


def as_text(history: list[dict] | None, limit: int = PROMPT_CHARS) -> str:
    """The conversation as a transcript for a prompt. The summary of the older part always comes first; the newest
    turns get the rest of the room (the oldest of them are left out when it is too long)."""
    history = history or []
    summary = " ".join(t["text"] for t in history if t.get("role") == SUMMARY).strip()
    turns = [t for t in history if t.get("role") != SUMMARY]
    head = f"CONVERSATION SO FAR (summary of the older messages): {summary[:SUMMARY_CHARS]}\n" if summary else ""
    room = max(limit - len(head), 300)
    lines, used = [], 0
    for t in reversed(turns):
        line = f"{'User' if t['role'] == 'user' else 'Tobi'}: {t['text']}"
        if used + len(line) + 1 > room:
            if not lines:
                lines.append(line[-room:])
            break
        lines.append(line)
        used += len(line) + 1
    return head + "\n".join(reversed(lines))


# Words that point back at the earlier conversation. A long message without them is already standalone, so the
# rewrite call is skipped (saves a model call and keeps the user's own words).
_REFERS_BACK = re.compile(
    r"(?<!\w)(it|its|that|this|those|these|them|they|there|one|ones|same|again|also|too|another|other|others|instead|"
    r"more|else|first|second|third|last|biggest|largest|smallest|top|previous|above|earlier|before|what about|"
    r"how about|and|then|yes|yeah|yep|ok|okay|sure|no|nope|do it|go ahead|why|how come)(?!\w)", re.IGNORECASE)


# In a long message only these clearly point back (a long message with "this" or "and" is usually standalone).
_STRONG_REFERENCE = re.compile(
    r"(?<!\w)(it|them|those|that one|this one|the same|same one|again|instead|what about|how about|"
    r"the (?:biggest|largest|smallest|first|second|last|other|top) (?:one|app|process|file|item)s?|do it|go ahead)(?!\w)",
    re.IGNORECASE)


def needs_context(request: str, history: list[dict] | None) -> bool:
    if not history:
        return False
    words = len(request.split())
    if words <= 6:
        return True
    if words <= 12:
        return bool(_REFERS_BACK.search(request))
    return bool(_STRONG_REFERENCE.search(request))


# Messages that need no working out: greetings, thanks, a plain yes / no.
_PLAIN = re.compile(r"^\s*(?:hi+|hey+|hello+|hii+|yo|good\s+(?:morning|afternoon|evening|night)|gm|thanks?(?:\s+you)?|"
                    r"thank\s*u|thx|ty|ok(?:ay)?|cool|great|nice|bye|see\s+you|yes|no|yep|nope)"
                    r"(?:[\s,!.]+(?:tobi|buddy|man|bro|so\s+much|a\s+lot))*[\s!.?]*$", re.IGNORECASE)


def is_plain(request: str) -> bool:
    return bool(_PLAIN.match(request or ""))


def understand(request: str, history: list[dict] | None = None, force: bool = False) -> dict:
    """Work out what the user means. Returns {"request": a clear standalone request, "restated": one line for the
    user saying what Tobi understood (empty when the message was already clear), "ask": a short question when it is
    impossible to tell (empty otherwise)}. Never raises: when the model fails, the message is used as it is.
    force: the message is known to answer Tobi's last question, whatever its words."""
    same = {"request": request, "restated": "", "ask": ""}
    if not (request or "").strip():
        return same
    from agent import prompts
    from agent.llm import ModelError, ask_json

    def validate(d: dict) -> dict:
        text = str(d.get("request") or "").strip()
        if not text:
            raise ValueError('"request" must be non-empty text')
        restated = str(d.get("restated") or "").strip()
        ask = str(d.get("ask") or "").strip()
        return {"request": text[:600], "restated": restated[:240], "ask": ask[:500]}

    earlier = as_text(history) if history else "(this is the first message)"
    hint = "\nThe latest message answers Tobi's last question." if force else ""
    user = f"EARLIER CONVERSATION:\n{earlier}\n\nLATEST MESSAGE: {request.strip()[:500]}{hint}"
    try:
        out = ask_json(prompts.UNDERSTAND, user, validate)
    except ModelError:
        return same
    if _same_words(out["request"], request):
        out["restated"] = ""                        # nothing needed working out: no "I understood ..." line
    return out


def _same_words(a: str, b: str) -> bool:
    words = lambda s: re.findall(r"[a-z0-9]+", s.lower())   # noqa: E731
    return words(a) == words(b)


def standalone(request: str, history: list[dict] | None, force: bool = False) -> str:
    """Rewrite a follow-up into a request that makes sense on its own. Returns the request unchanged when it
    already does, when there is no history, or when the model fails (memory must never break a request)."""
    if not history or not (force or needs_context(request, history)):
        return request
    return understand(request, history, force)["request"]
