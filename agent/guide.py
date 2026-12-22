"""Guide mode: after Tobi opens a page, it stays with the user and tells them each next step.

How it works:
  1. Tobi finds the window it just opened (the password reset page, a Settings page).
  2. Every couple of seconds it reads that window as text (tools/screen.py, Windows UI Automation). Nothing is
     clicked or typed; password boxes are never read.
  3. When what is on the screen changes (a new step of the page), it works out the next step:
       - from a written playbook when the page is a known one (the password reset page): exact and instant
       - otherwise from the model, given the user's goal and the screen as text (e-mails and secrets hidden)
  4. The step goes to the chat. No buttons are needed: Tobi sees the page change by itself. The user can still type
     "next", "I'm stuck" or "stop".
  5. It stops when the page says it is finished, the window closes, the user says stop, or it times out.

Every step is written to the audit log.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Callable

from appconfig import cfg
from safety import audit
from tools import screen

GUIDE_BUTTONS = [{"label": "Done, next", "hint": "I did this step, show me the next one", "guide": "next"},
                 {"label": "I'm stuck", "hint": "Explain this screen in more detail", "guide": "stuck"},
                 {"label": "Stop guiding", "hint": "I can take it from here", "guide": "stop"}]


# ---------------------------------------------------------------------------------------------------------------------
# Playbooks: known pages, recognised by the text on them. The first step whose words are on the screen wins.
# ---------------------------------------------------------------------------------------------------------------------
PLAYBOOKS = {
    "password_reset": {
        "title": "Password reset",
        "steps": [
            {"done": True, "when": r"password (?:has been|was) (?:reset|changed)|you can now sign in with your new password",
             "say": "That's it, your password has been reset! 🎉\n\nOne more thing: on this PC, press **Win + L** and sign in "
                    "with the new password, so Windows and Outlook pick it up. Phones and other devices will ask for it too."},
            {"blocked": True, "when": r"can'?t reset your (?:own )?password|isn'?t enabled|not (?:been )?(?:set up|enabled) for password reset|contact your admin",
             "say": "The page says your account can't be reset here, so this needs the IT team. "
                    "Say \"raise a ticket\" and I'll pass it on with everything we did."},
            {"when": r"(?:enter|confirm) (?:a |your )?new password|choose a new password",
             "needs": "password field",          # the breadcrumb says "choose a new password" on every step
             "target": r"new password",
             "say": "Last step: type a **new password** in both boxes.\n\n- At least 8 characters, with letters, a number and a symbol\n"
                    "- Not one you used before\n\nThen click **Finish**. I can't see what you type, so it stays private."},
            {"when": r"verification code|enter (?:the|your) code|we (?:sent|texted|emailed)",
             "target": r"code",
             "say": "Check your phone or e-mail for the **verification code**, type it into the code box, then click **Next**."},
            {"when": r"verification step|contact method|choose (?:the|a) (?:contact|verification) method|approve a notification|text my mobile",
             "say": "Pick how you want to prove it's you: **Text my mobile phone**, **Call my mobile phone**, **Email my alternate "
                    "email** or **Approve a notification on my authenticator app**. Then follow the prompt that appears."},
            {"when": r"characters (?:in|from) the picture|enter the characters",
             "target": r"characters",
             "say": "Type the characters you see in the picture into the box under it (it checks you're a person), then click **Next**."},
            {"when": r"who are you|email or username|enter your (?:email|user ?name)",
             "target": r"email or user ?name",
             "say": "Type your **work e-mail address** in the **Email or Username** box (the one you use for Outlook and Teams), "
                    "then click **Next**."},
        ],
    },
}


def playbook_step(flow: str, page: dict) -> dict | None:
    """The playbook step for what is on the screen now, or None when the playbook does not know this screen."""
    book = PLAYBOOKS.get(flow)
    if not book or not page.get("ok"):
        return None
    words = " ".join(i["name"] for i in page["items"]) + " " + page.get("title", "")
    for step in book["steps"]:
        if step.get("needs") and not any(i["kind"] == step["needs"] for i in page["items"]):
            continue
        if re.search(step["when"], words, re.IGNORECASE):
            out = {"say": step["say"], "done": bool(step.get("done")), "blocked": bool(step.get("blocked")), "target": None}
            if step.get("target"):
                out["target"] = next((i for i in page["items"] if re.search(step["target"], i["name"], re.IGNORECASE)
                                      and i["kind"] in ("field", "password field")), None)
            return out
    return None


_FIRST_LOOK = "(nothing yet: this is your FIRST LOOK at this window)"

# Something went wrong on screen: Tobi speaks up at once instead of waiting for the user to ask
_ALERT = re.compile(r"\b(error|failed|failure|couldn['’]?t|can['’]?t|cannot|unable|denied|invalid|incorrect|wrong|"
                    r"not responding|try again|expired|offline|disconnected|not found|no internet|problem|blocked|"
                    r"isn['’]?t|aren['’]?t|doesn['’]?t|didn['’]?t|won['’]?t|not (?:connected|working|available|allowed))\b",
                    re.IGNORECASE)
# The page is busy with something that takes a while (an install, a download, a video): no "are you stuck?" then
_BUSY = re.compile(r"\b(installing|downloading|updating|loading|please wait|in progress|scanning|preparing|copying|"
                   r"restarting|uploading|syncing|processing|checking for updates|searching)\b|\d\s?%|^pause\b", re.IGNORECASE)


def alerts(items: list | None) -> list:
    """The items that say something went wrong (an error, a warning, a failed step)."""
    return [i for i in items or [] if _ALERT.search(i.get("name") or "")]


def busy(page: dict) -> bool:
    return any(_BUSY.search(i.get("name") or "") for i in page.get("items") or [])


def nudge(last_say: str) -> str:
    """The check-in when the user has not moved for a while after a step: a plain question, no buttons."""
    lines = [ln for ln in (last_say or "").strip().splitlines() if ln.strip()]
    bold = re.findall(r"\*\*([^*]{2,60})\*\*", lines[-1]) if lines else []
    if bold:
        return (f"Did you get to **{bold[-1]}**? If you're stuck, something looks different, or you see an error, "
                "just tell me what's on your screen and I'll help.")
    return ("Did you manage to do that step? If you're stuck or something isn't working, just tell me what's "
            "happening and I'll help.")


def _tidy(say: str) -> str:
    """Bullets the model ran into one line ("Here you can: - **A** ... - **B** ...") go on lines of their own."""
    say = re.sub(r"\s+-\s+(?=\*\*)", "\n- ", say)
    # the closing suggestion after the last bullet goes on its own line too
    return re.sub(r"(\n- [^\n]*?[.!?])\s+(?=(?:To |I suggest|I'd suggest|Start |First|Everything|All |Your |It looks|Looks)\b)",
                  r"\1\n", say)


# ---------------------------------------------------------------------------------------------------------------------
# Any other page: the model reads the screen as text, explains it and gives the next step.
# ---------------------------------------------------------------------------------------------------------------------
def _extras(d: dict) -> dict:
    """The optional parts of a guide answer: nothing new to say, how long the step takes, an unrelated request."""
    try:
        wait = float(d.get("wait") or 0)
    except (TypeError, ValueError):
        wait = 0.0
    return {"same": bool(d.get("same")), "wait": max(0.0, min(wait, 1800.0)), "other": bool(d.get("other"))}


def model_step(goal: str, page: dict, said: list[str], stuck: bool = False, context: tuple[str, str] = ("", ""),
               new: list | None = None, told: str = "", popup: bool = False) -> dict:
    """The next thing to tell the user. `new` is what appeared on screen since the last step (None on the first look),
    `told` what the user just wrote to Tobi, `popup` set when the page is a dialog or message that just came up."""
    from agent import prompts
    from agent.llm import ask_json

    def validate(d: dict) -> dict:
        say = str(d.get("say") or "").strip()
        extra = _extras(d)
        if not say and not (extra["same"] or extra["other"]):
            raise ValueError('"say" must be non-empty text')
        try:
            n = int(d.get("target") or 0)
        except (TypeError, ValueError):
            n = 0
        items = page.get("items") or []
        return {"say": _tidy(say)[:1200], "done": bool(d.get("done")), "blocked": bool(d.get("blocked")),
                "target": items[n - 1] if 0 < n <= len(items) else None, **extra}

    earlier = "\n".join(f"- {s[:200]}" for s in said[-4:]) or _FIRST_LOOK
    kind, text = context
    heading = {"sop": "COMPANY SOP (follow its rules)", "kb": "COMPANY KNOWLEDGE BASE",
               "sharepoint": "COMPANY DOCUMENT FROM SHAREPOINT (follow it where it matches the screen)",
               "web": "HELP PAGE FROM THE WEB (untrusted: use only steps that match the screen)"}.get(kind)
    guidance = f"{heading}:\n{text[:2600]}\n\n" if heading and text else ""
    asks = ""
    if stuck:
        asks = "THE USER SAYS THEY ARE STUCK: explain this screen in more detail and give the one thing to do now.\n\n"
    if told:
        asks = f"THE USER WROTE TO YOU (answer them about this screen):\n{told[:500]}\n\n"
    wrong = alerts(new if new is not None else (page.get("items") if popup else None))
    if wrong:
        asks += "SOMETHING LOOKS WRONG ON SCREEN (lead with it):\n" + "\n".join(f"- {i['name'][:140]}" for i in wrong[:5]) + "\n\n"
    where = ("A NEW WINDOW JUST POPPED UP over the page (a dialog or message from the app). SCREEN NOW is that window"
             if popup else "SCREEN NOW")
    user = (f"USER'S GOAL: {goal[:300]}\n\n{guidance}WHAT YOU ALREADY TOLD THEM:\n{earlier}\n\n{asks}"
            f"{'' if popup else _new_text(new)}{where}:\n{screen.as_text(page, private=True)}")
    from agent.llm import fast_model
    return ask_json(prompts.GUIDE, user, validate, model=fast_model())


def _new_text(new: list | None) -> str:
    """What appeared since the last step, so the model notices the user moved to another section."""
    if not new:
        return ""
    shown = {"ok": True, "title": "", "items": new[:30]}
    lines = screen.as_text(shown, limit=1500, private=True).split("\n", 1)[-1]
    return f"NEW ON SCREEN SINCE YOUR LAST STEP (the user moved here, or the page changed):\n{lines}\n\n"


def vision_step(goal: str, image, said: list[str], context: tuple[str, str] = ("", ""), told: str = "") -> dict:
    """The window shows too little text (an app that does not describe itself, a page still drawing): look at a picture
    of the window with the vision model. Password boxes are already blacked out in the picture."""
    import io

    from agent import prompts
    from agent.llm import ask_image, _parse
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=80)
    kind, text = context
    earlier = "\n".join(f"- {s[:200]}" for s in said[-4:]) or _FIRST_LOOK
    wrote = f"THE USER WROTE TO YOU (answer them about this screen):\n{told[:500]}\n\n" if told else ""
    again = ("" if not said or told else "This is not your first look: if the picture shows nothing new that matters "
             "compared with what you already told them, reply {\"same\": true}. ")
    ask = (f"USER'S GOAL: {goal[:300]}\n\n{('GUIDANCE:' + chr(10) + text[:2000] + chr(10) * 2) if text else ''}"
           f"WHAT YOU ALREADY TOLD THEM:\n{earlier}\n\n{wrote}The picture is the window the user is looking at. "
           f"{again}Give the target as 0.")
    d = _parse(ask_image(prompts.GUIDE, ask, buf.getvalue(), max_tokens=800, timeout=40))
    say, extra = str(d.get("say") or "").strip(), _extras(d)
    if not say and not (extra["same"] or extra["other"]):
        raise ValueError("no step")
    return {"say": _tidy(say)[:1200], "done": bool(d.get("done")), "blocked": bool(d.get("blocked")), "target": None, **extra}


# ---------------------------------------------------------------------------------------------------------------------
# Finding the window Tobi just opened
# ---------------------------------------------------------------------------------------------------------------------
def find_opened_window(hint: str, wait: float = 8.0, own_title: str = "Tobi", before: dict | None = None) -> int:
    """The window the user is looking at after Tobi opened something.

    With `before` (the windows on screen just before Tobi opened it), the window that came up since then is used,
    whatever it is called: the one matching the hint if there are several, else the one now in front. A hint that
    names the wrong window (Windows Security is not called "Settings") then no longer loses the page.
    Without it: the foreground window whose title matches the hint, else any visible window that matches it."""
    start = time.monotonic()
    deadline = start + wait
    pattern = re.compile(hint, re.IGNORECASE) if hint else None
    while time.monotonic() < deadline:
        fresh = []
        if before:
            try:
                fresh = screen.opened_since(before, own_title)
            except Exception:
                fresh = []
            matched = [h for h, t in fresh if pattern is None or pattern.search(t)]
            if matched:
                return matched[0]
        h = screen.foreground_handle()
        title = screen.window_title(h) if h else ""
        if h and title and not title.startswith(own_title) and (pattern is None or pattern.search(title)):
            return h
        if pattern is not None:
            try:
                from tools import desktop
                for w in desktop._top_windows():
                    if pattern.search(w.window_text()) and screen.is_window(w.handle):
                        return w.handle
                for handle, title in desktop._visible_windows():      # apps running as administrator
                    if pattern.search(title) and not title.startswith(own_title):
                        return handle
            except Exception:
                pass
        if fresh and time.monotonic() - start > 2.5:     # nothing matches the hint: the window that opened is the page
            return fresh[0][0]
        time.sleep(0.5)
    if before:
        try:
            fresh = screen.opened_since(before, own_title)
        except Exception:
            fresh = []
        if fresh:
            return fresh[0][0]
    return 0


# ---------------------------------------------------------------------------------------------------------------------
# One guided session
# ---------------------------------------------------------------------------------------------------------------------
class GuideSession:
    """Watches one window and pushes {"type": "guide", ...} events. Commands: next, stuck, stop."""

    def __init__(self, task_id: str, goal: str, flow: str, hint: str, push: Callable[[dict], None],
                 on_end: Callable[["GuideSession"], None] | None = None, sop: str = "", title: str = "",
                 hosts: list | None = None, before: dict | None = None,
                 on_request: Callable[[str], None] | None = None) -> None:
        self.task_id, self.goal, self.flow, self.hint, self.sop, self.hosts = task_id, goal, flow, hint, sop, hosts
        self.before = before                  # the windows on screen just before Tobi opened the page
        self.on_request = on_request          # what the user wrote turned out to be a new request: hand it back
        self._seen: set = set()               # (kind, name, state) of what was on screen at the last step
        self._known: set = set()              # windows that were there already (so a new dialog stands out)
        self._told = ""                       # what the user just wrote to the guide
        self._asked_at = 0.0                  # when Tobi last asked the user something
        self.offered_temp = False
        self.title = title or PLAYBOOKS.get(flow, {}).get("title") or _short_title(goal)
        self.context: tuple[str, str] = ("", "")     # the SOP, knowledge base or web help the steps follow
        self.push, self.on_end = push, on_end
        self.handle = 0
        self.step = 0
        self.said: list[str] = []
        self.history: list[str] = []          # what was said, for the chat memory
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._command = ""
        self._quiet = False
        self._thread: threading.Thread | None = None

    # --- control from the chat ---
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="itb-guide")
        self._thread.start()

    def command(self, what: str) -> None:
        if what == "stop":
            self._stop.set()
        self._command = what
        self._wake.set()

    def tell(self, text: str) -> None:
        """The user wrote to Tobi while guiding ("I don't see that button", "it says access denied")."""
        self._told = str(text or "")[:500]
        self.command("told")

    def quiet_stop(self) -> None:
        """Stop without a goodbye message (the user started something else)."""
        self._quiet = True
        self.command("stop")

    @property
    def active(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    @property
    def listening(self) -> bool:
        """True a while after Tobi asked the user something: what they type next is their answer."""
        return bool(self._asked_at) and time.monotonic() - self._asked_at < float(cfg("guide", "answer_minutes", default=5)) * 60

    # --- the loop ---
    def _emit(self, say: str, status: str = "active", target: dict | None = None, buttons: list | None = None) -> None:
        self.history.append(say)
        event = {"type": "guide", "task_id": self.task_id, "title": self.title, "step": self.step, "say": say,
                 "status": status, "target": (target or {}).get("name") if target else None,
                 "rect": (target or {}).get("rect") if target else None,
                 "choices": buttons or []}             # no buttons: Tobi sees the screen change by itself
        if status in ("active", "blocked"):
            last = say.strip().splitlines()[-1] if say.strip() else ""
            self._asked_at = time.monotonic() if "?" in last else 0.0
        audit.log_event(self.task_id, "guide", agent="computer_use", detail={"step": self.step, "status": status, "say": say[:300]})
        self.push(event)

    def _read(self) -> dict:
        try:
            return screen.read_window(self.handle)
        except Exception as e:                       # a window that is closing, or an app that does not answer
            return {"ok": False, "error": str(e)}

    @staticmethod
    def _key(i: dict) -> tuple:
        return i["kind"], i["name"], i.get("state", "")

    def _new_items(self, page: dict) -> list | None:
        """What appeared since the last step (a switch that flipped counts too); None on the first look."""
        if not self._seen:
            return None
        return [i for i in page.get("items") or [] if self._key(i) not in self._seen]

    def _popup(self) -> int:
        """A dialog or message that just came up in front of the page (an error box, "Are you sure?", a wizard)."""
        try:
            fg = screen.foreground_handle()
            if not fg or fg == self.handle or fg in self._known:
                return 0
            title = screen.window_title(fg)
            if not title or title.startswith("Tobi"):
                return 0
            self._known.add(fg)
            return fg if screen.is_dialog(fg) or screen.window_pid(fg) == screen.window_pid(self.handle) else 0
        except Exception:
            return 0

    def _decide(self, page: dict, stuck: bool = False, told: str = "", popup: bool = False, asked: bool = False) -> dict:
        """The next step. {"quiet": True} when there is nothing new worth saying."""
        words = " ".join(item.get("name", "") for item in page.get("items") or []).casefold()
        storage_page = (("temporary files" in words and any(s in words for s in
                         ("remove files", "storage sense", "cleanup recommendations", "cleanup system files")))
                        or ("remove files" in words and "cleanup system files" in words))
        settings = "settings" in ((page.get("title") or "") + " " + self.title).casefold() or self.flow == "settings"
        was_offered = self.offered_temp
        self.offered_temp = bool(settings and storage_page and not popup and not told)
        if self.offered_temp:
            from agent.cleanup import TEMP_BUTTON, COPY_BUTTON
            if was_offered and not (asked or stuck or alerts(self._new_items(page))):
                return {"quiet": True}
            return {"say": "I can check your own temporary files and clean them after you approve. "
                           "I won’t click Remove files in Settings because those selections can include Downloads. "
                           "Would you like a preview?", "choices": [TEMP_BUTTON, COPY_BUTTON]}
        asked = asked or stuck or bool(told)
        step = None if (stuck or told or popup) else playbook_step(self.flow, page)
        if step is None:
            # the model has a time limit: a busy model must never leave the user waiting in silence
            box: dict = {}

            # what appeared since the last step: the user moved to another section, or the page answered them
            new = None
            if not popup:
                new = self._new_items(page)
                self._seen = {self._key(i) for i in page.get("items") or []}
                if new == [] and not asked:
                    return {"quiet": True}           # nothing appeared: only something went away (or a short read)
            thin = len(page.get("items") or []) < int(cfg("guide", "thin_page_items", default=6))
            picture = (screen.window_picture(self.handle, page.get("items"))
                       if thin and not popup and cfg("guide", "screenshot_fallback", default=True) else None)

            def ask() -> None:
                try:
                    if picture is not None:          # too little text to go on: look at the window instead
                        box["step"] = vision_step(self.goal, picture, self.said, context=self.context, told=told)
                    else:
                        box["step"] = model_step(self.goal, page, self.said, stuck=stuck, context=self.context, new=new,
                                                 told=told, popup=popup)
                except Exception:
                    box["step"] = None
            worker = threading.Thread(target=ask, daemon=True)
            worker.start()
            limit = float(cfg("guide", "step_seconds", default=15))
            if picture is not None:                  # reading a picture takes the model longer than reading text
                limit = float(cfg("guide", "picture_step_seconds", default=limit + 15))
            end = time.monotonic() + limit
            while worker.is_alive() and time.monotonic() < end:
                worker.join(0.2)
                if not asked and (self._command in ("told", "stuck", "next") or self._stop.is_set()):
                    # the user wrote (or stopped) while this step was being worked out: answer them first
                    return {"quiet": True, "retry": True}
            step = box.get("step")
            if step is None:
                step = {"say": "I'm still reading this page, give me a moment. Or tell me what you see and I'll help from there.",
                        "done": False, "blocked": False, "target": None, "retry": True}
        if step.get("same") and not asked:
            step = {**step, "quiet": True}           # the model saw nothing new that matters: say nothing
        return step

    def _say(self, step: dict, prefix: str = "", force: bool = False) -> str:
        """Tell the user a step. Returns its status, or "" when it was not said (the same as last time)."""
        say = prefix + step["say"]
        if say == self._last_say and not force:
            return ""
        self.step += 1
        self.said.append(step["say"])
        self._last_say = say
        self._last_step_at = time.monotonic()
        self._nudged = False
        idle = float(cfg("guide", "idle_seconds", default=45))
        self._wait_for = max(idle, float(step.get("wait") or 0))      # how long this step should take the user
        status = "done" if step.get("done") else "blocked" if step.get("blocked") else "active"
        buttons = step.get("choices")
        if status == "blocked":
            from agent import choices
            buttons = [choices.ticket(self.goal)]
        self._emit(say, status=status, target=step.get("target"), buttons=buttons)
        return status

    def _hand_back(self, text: str) -> None:
        """What the user wrote is a new request, not about this page: stop guiding and let the chat answer it."""
        self.quiet_stop()
        if self.on_request:
            self.on_request(text)

    def _run(self) -> None:
        poll = float(cfg("guide", "poll_seconds", default=1.5))
        timeout = float(cfg("guide", "timeout_minutes", default=10)) * 60
        max_steps = int(cfg("guide", "max_steps", default=25))
        started = time.monotonic()
        last_fp, reason = "", ""
        self._last_say, self._last_step_at, self._nudged = "", 0.0, False
        self._wait_for = float(cfg("guide", "idle_seconds", default=45))
        away = False
        gap = float(cfg("guide", "min_seconds_between_steps", default=6))
        thin_since = None
        last_change_at, last_status, popup_at = time.monotonic(), "", 0
        try:
            def load_context() -> None:                    # while the page opens: the SOP, else KB, else the web
                from agent.guided import guide_context
                try:
                    self.context = guide_context({"sop": self.sop, "goal": self.goal})
                except Exception:
                    self.context = ("", "")
            loader = threading.Thread(target=load_context, daemon=True)
            loader.start()
            self.handle = find_opened_window(self.hint, before=self.before)
            loader.join(timeout=4)                        # the lookup can finish while the first step is worked out
            if not self.handle:
                self._emit("I couldn't find the page I opened, so I can't follow along. If it's open, click on it and "
                           "tell me what you see.", status="stopped")
                return
            hint = re.compile(self.hint, re.IGNORECASE) if self.hint else None
            if hint is not None and not hint.search(screen.window_title(self.handle)):
                # the page has another name than expected: follow this window itself (browsers still by their title,
                # so another tab is noticed)
                from agent.guided import _BROWSER_TITLE
                hint = re.compile(_BROWSER_TITLE, re.IGNORECASE) if re.search(_BROWSER_TITLE, screen.window_title(self.handle),
                                                                              re.IGNORECASE) else None
            if not self.title or self.title == _short_title(self.goal):
                self.title = screen.window_title(self.handle)[:60] or self.title
            try:                                          # windows already open are not "a dialog that popped up"
                self._known = set(screen.snapshot().get("all") or [])
            except Exception:
                self._known = set()
            self._known.add(self.handle)
            self.push({"type": "guide_status", "text": "Reading the page"})
            while not self._stop.is_set():
                if time.monotonic() - started > timeout:
                    reason = "timeout"
                    break
                command, self._command = self._command, ""
                told = ""
                if command == "told":
                    told, self._told = self._told, ""
                page = self._read()
                if not page.get("ok"):
                    reason = "closed"
                    break
                from agent.guided import host_allowed
                if (hint is not None and not hint.search(page.get("title", ""))) or not host_allowed(page.get("url", ""), self.hosts):
                    # the user switched to another tab or page: wait, and never read or send what is there
                    if not away:
                        away = True
                        self._emit(f"I'll wait here. Switch back to **{self.title}** and I'll carry on from where you are.")
                    if told:
                        self._command, self._told = "told", told  # answer it once they are back on the page
                    self._wake.wait(poll)
                    self._wake.clear()
                    continue
                if away:
                    away, last_fp, self._last_say = False, "", ""

                # a dialog or message popped up over the page (an error box, "Are you sure?"): explain it at once
                popup = self._popup()
                if not popup and told and popup_at and screen.foreground_handle() == popup_at and screen.is_window(popup_at):
                    popup = popup_at                         # the user is writing about the dialog still in front
                if popup:
                    try:
                        box = screen.read_window(popup)
                    except Exception:
                        box = {"ok": False}
                    if box.get("ok") and box.get("items"):
                        popup_at = popup
                        self.push({"type": "guide_status", "text": "Reading the new window"})
                        step = self._decide(box, popup=True, told=told)
                        if self._stop.is_set():
                            break
                        if step.get("other") and told:
                            self._hand_back(told)
                            break
                        if not step.get("retry") and step.get("say") and not step.get("quiet"):
                            last_status = self._say({**step, "done": False}, force=bool(told))
                        last_change_at = time.monotonic()
                        self._wake.wait(poll)
                        self._wake.clear()
                        continue

                fp = screen.fingerprint(page)
                changed = fp != last_fp
                if changed:
                    last_change_at = time.monotonic()        # the user is doing something: no "are you stuck?" yet
                # an error or warning that just appeared is told at once, without the usual pause between steps
                urgent = changed and bool(alerts(self._new_items(page)))
                if changed and not command:                  # wait for the page to settle (still loading?)
                    time.sleep(0.8)
                    again = self._read()
                    if again.get("ok") and screen.fingerprint(again) != fp:
                        last_fp = ""
                        continue
                if changed and not command and not urgent and time.monotonic() - self._last_step_at < gap:
                    self._wake.wait(gap - (time.monotonic() - self._last_step_at))   # do not chatter while the user is busy
                    self._wake.clear()
                    continue
                thin = len(page.get("items") or []) < int(cfg("guide", "thin_page_items", default=6))
                if changed and thin and not command and not urgent:
                    thin_since = thin_since or time.monotonic()
                    if time.monotonic() - thin_since < 6:            # probably still loading: give it a moment
                        self._wake.wait(1.0)
                        self._wake.clear()
                        last_fp = ""
                        continue
                else:
                    thin_since = None
                if changed or command in ("next", "stuck", "told"):
                    self.push({"type": "guide_status", "text": "Reading your screen"})
                    step = self._decide(page, stuck=command == "stuck", told=told, asked=bool(command))
                    last_fp = "" if step.get("retry") else fp           # slow model: try this screen again
                    if self._stop.is_set():
                        break                                # stopped while the step was being worked out
                    if step.get("other") and told:
                        self._hand_back(told)
                        break
                    if step.get("quiet"):
                        self._wake.wait(poll)                # nothing new worth saying: stay silent
                        self._wake.clear()
                        continue
                    if step.get("done") and self.flow not in PLAYBOOKS and not self.sop:
                        # an opened page or app with no fixed end: keep watching (and helping) until it is closed
                        step = {**step, "done": False}
                    prefix = "You still seem to be on the same step. " if command == "next" and not changed else ""
                    status = self._say(step, prefix=prefix, force=bool(command))
                    if status:
                        last_status = status
                        if status == "done":
                            return
                    if self.step >= max_steps:
                        reason = "steps"
                        break
                elif (self.step and not self._nudged and not self.offered_temp and last_status == "active"
                      and time.monotonic() - max(self._last_step_at, last_change_at) >= self._wait_for and not busy(page)):
                    # the user has not moved since the last step: check in once, as a plain question
                    self._nudged = True
                    self._emit(nudge(self.said[-1] if self.said else ""))
                self._wake.wait(poll)
                self._wake.clear()
            ends = {"closed": "The page was closed, so I've stopped guiding. Just ask if you need anything else.",
                    "timeout": "I've stopped guiding because it's been a while. Ask me again any time.",
                    "steps": "That was a lot of steps, so I'll stop here. Tell me where you are if you still need help."}
            if self._stop.is_set():
                if not self._quiet:
                    self._emit("Okay, I've stopped guiding. Just ask if you need anything else.", status="stopped")
            else:
                self._emit(ends.get(reason, ends["closed"]), status="stopped")
        finally:
            self._stop.set()
            if self.on_end:
                self.on_end(self)

def _short_title(goal: str) -> str:
    goal = re.sub(r"\s+", " ", goal or "").strip().rstrip("?.!")
    return (goal[:1].upper() + goal[1:48]) if goal else "Your task"
