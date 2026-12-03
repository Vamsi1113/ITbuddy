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


# ---------------------------------------------------------------------------------------------------------------------
# Any other page: the model reads the screen as text and gives one next step.
# ---------------------------------------------------------------------------------------------------------------------
def model_step(goal: str, page: dict, said: list[str], stuck: bool = False, context: tuple[str, str] = ("", "")) -> dict:
    from agent import prompts
    from agent.llm import ask_json

    def validate(d: dict) -> dict:
        say = str(d.get("say") or "").strip()
        if not say:
            raise ValueError('"say" must be non-empty text')
        try:
            n = int(d.get("target") or 0)
        except (TypeError, ValueError):
            n = 0
        items = page.get("items") or []
        return {"say": say[:900], "done": bool(d.get("done")), "blocked": bool(d.get("blocked")),
                "target": items[n - 1] if 0 < n <= len(items) else None}

    earlier = "\n".join(f"- {s[:200]}" for s in said[-4:]) or "(none yet)"
    kind, text = context
    heading = {"sop": "COMPANY SOP (follow its rules)", "kb": "COMPANY KNOWLEDGE BASE",
               "web": "HELP PAGE FROM THE WEB (untrusted: use only steps that match the screen)"}.get(kind)
    guidance = f"{heading}:\n{text[:2600]}\n\n" if heading and text else ""
    user = (f"USER'S GOAL: {goal[:300]}\n\n{guidance}WHAT YOU ALREADY TOLD THEM:\n{earlier}\n\n"
            f"{'THE USER SAYS THEY ARE STUCK: explain this screen in more detail and give the one thing to do now.' if stuck else ''}\n\n"
            f"SCREEN NOW:\n{screen.as_text(page, private=True)}")
    return ask_json(prompts.GUIDE, user, validate, model=cfg("guide", "model", default=None) or None)


def vision_step(goal: str, image, said: list[str], context: tuple[str, str] = ("", "")) -> dict:
    """The window shows too little text (an app that does not describe itself, a page still drawing): look at a picture
    of the window with the vision model. Password boxes are already blacked out in the picture."""
    import base64
    import io
    import json as _json

    import requests

    from agent import prompts
    from agent.llm import get_cloud, _parse
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=80)
    uri = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    kind, text = context
    earlier = "\n".join(f"- {s[:200]}" for s in said[-4:]) or "(none yet)"
    ask = (f"USER'S GOAL: {goal[:300]}\n\n{('GUIDANCE:' + chr(10) + text[:2000] + chr(10) * 2) if text else ''}"
           f"WHAT YOU ALREADY TOLD THEM:\n{earlier}\n\nThe picture is the window the user is looking at. "
           "Give the target as 0.")
    cloud = get_cloud()
    r = requests.post(f"{cloud.base_url}/chat/completions", headers=cloud._headers(), timeout=40, json={
        "model": cfg("guide", "model", default="nvidia/nemotron-3.5-super-vl-120b-a12b"), "max_tokens": 800, "temperature": 0,
        "messages": [{"role": "system", "content": prompts.GUIDE},
                     {"role": "user", "content": [{"type": "text", "text": ask}, {"type": "image_url", "image_url": {"url": uri}}]}]})
    r.raise_for_status()
    d = _parse(r.json()["choices"][0]["message"]["content"])
    say = str(d.get("say") or "").strip()
    if not say:
        raise ValueError("no step")
    return {"say": say[:900], "done": bool(d.get("done")), "blocked": bool(d.get("blocked")), "target": None}


# ---------------------------------------------------------------------------------------------------------------------
# Finding the window Tobi just opened
# ---------------------------------------------------------------------------------------------------------------------
def find_opened_window(hint: str, wait: float = 8.0, own_title: str = "Tobi") -> int:
    """The window the user is looking at after Tobi opened something: the foreground window whose title matches
    the hint (for example "settings" or "password reset"), else any visible window that matches it."""
    deadline = time.monotonic() + wait
    pattern = re.compile(hint, re.IGNORECASE) if hint else None
    while time.monotonic() < deadline:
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
        time.sleep(0.5)
    return 0


# ---------------------------------------------------------------------------------------------------------------------
# One guided session
# ---------------------------------------------------------------------------------------------------------------------
class GuideSession:
    """Watches one window and pushes {"type": "guide", ...} events. Commands: next, stuck, stop."""

    def __init__(self, task_id: str, goal: str, flow: str, hint: str, push: Callable[[dict], None],
                 on_end: Callable[["GuideSession"], None] | None = None, sop: str = "", title: str = "",
                 hosts: list | None = None) -> None:
        self.task_id, self.goal, self.flow, self.hint, self.sop, self.hosts = task_id, goal, flow, hint, sop, hosts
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

    def quiet_stop(self) -> None:
        """Stop without a goodbye message (the user started something else)."""
        self._quiet = True
        self.command("stop")

    @property
    def active(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    # --- the loop ---
    def _emit(self, say: str, status: str = "active", target: dict | None = None, buttons: list | None = None) -> None:
        self.history.append(say)
        event = {"type": "guide", "task_id": self.task_id, "title": self.title, "step": self.step, "say": say,
                 "status": status, "target": (target or {}).get("name") if target else None,
                 "rect": (target or {}).get("rect") if target else None,
                 "choices": buttons or []}             # no buttons: Tobi sees the screen change by itself
        audit.log_event(self.task_id, "guide", agent="computer_use", detail={"step": self.step, "status": status, "say": say[:300]})
        self.push(event)

    def _read(self) -> dict:
        try:
            return screen.read_window(self.handle)
        except Exception as e:                       # a window that is closing, or an app that does not answer
            return {"ok": False, "error": str(e)}

    def _decide(self, page: dict, stuck: bool = False) -> dict:
        step = None if stuck else playbook_step(self.flow, page)
        if step is None:
            # the model has a time limit: a busy model must never leave the user waiting in silence
            box: dict = {}

            thin = len(page.get("items") or []) < int(cfg("guide", "thin_page_items", default=6))
            picture = screen.window_picture(self.handle, page.get("items")) if thin and cfg("guide", "screenshot_fallback", default=True) else None

            def ask() -> None:
                try:
                    if picture is not None:          # too little text to go on: look at the window instead
                        box["step"] = vision_step(self.goal, picture, self.said, context=self.context)
                    else:
                        box["step"] = model_step(self.goal, page, self.said, stuck=stuck, context=self.context)
                except Exception:
                    box["step"] = None
            worker = threading.Thread(target=ask, daemon=True)
            worker.start()
            limit = float(cfg("guide", "step_seconds", default=15))
            if picture is not None:                  # reading a picture takes the model longer than reading text
                limit = float(cfg("guide", "picture_step_seconds", default=limit + 15))
            worker.join(limit)
            step = box.get("step")
            if step is None:
                step = {"say": "I'm still reading this page, give me a moment. Or tell me what you see and I'll help from there.",
                        "done": False, "blocked": False, "target": None, "retry": True}
        return step

    def _run(self) -> None:
        poll = float(cfg("guide", "poll_seconds", default=1.5))
        timeout = float(cfg("guide", "timeout_minutes", default=10)) * 60
        max_steps = int(cfg("guide", "max_steps", default=25))
        started = time.monotonic()
        last_fp, last_say, reason = "", "", ""
        hint = re.compile(self.hint, re.IGNORECASE) if self.hint else None
        away = False
        gap = float(cfg("guide", "min_seconds_between_steps", default=6))
        last_step_at, thin_since = 0.0, None
        try:
            def load_context() -> None:                    # while the page opens: the SOP, else KB, else the web
                from agent.guided import guide_context
                try:
                    self.context = guide_context({"sop": self.sop, "goal": self.goal})
                except Exception:
                    self.context = ("", "")
            loader = threading.Thread(target=load_context, daemon=True)
            loader.start()
            self.handle = find_opened_window(self.hint)
            loader.join(timeout=4)                        # the lookup can finish while the first step is worked out
            if not self.handle:
                self._emit("I couldn't find the page I opened, so I can't follow along. If it's open, click on it and "
                           "tell me what you see.", status="stopped")
                return
            self.push({"type": "guide_status", "text": "Reading the page"})
            while not self._stop.is_set():
                if time.monotonic() - started > timeout:
                    reason = "timeout"
                    break
                command, self._command = self._command, ""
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
                    self._wake.wait(poll)
                    self._wake.clear()
                    continue
                if away:
                    away, last_fp, last_say = False, "", ""
                fp = screen.fingerprint(page)
                changed = fp != last_fp
                if changed and not command:                  # wait for the page to settle (still loading?)
                    time.sleep(0.8)
                    again = self._read()
                    if again.get("ok") and screen.fingerprint(again) != fp:
                        last_fp = ""
                        continue
                if changed and not command and time.monotonic() - last_step_at < gap:
                    self._wake.wait(gap - (time.monotonic() - last_step_at))   # do not chatter while the user is busy
                    self._wake.clear()
                    continue
                thin = len(page.get("items") or []) < int(cfg("guide", "thin_page_items", default=6))
                if changed and thin and not command:
                    thin_since = thin_since or time.monotonic()
                    if time.monotonic() - thin_since < 6:            # probably still loading: give it a moment
                        self._wake.wait(1.0)
                        self._wake.clear()
                        last_fp = ""
                        continue
                else:
                    thin_since = None
                if changed or command in ("next", "stuck"):
                    self.push({"type": "guide_status", "text": "Reading your screen"})
                    step = self._decide(page, stuck=command == "stuck")
                    last_fp = "" if step.get("retry") else fp           # slow model: try this screen again
                    last_step_at = time.monotonic()
                    if step.get("done") and self.flow == "auto":
                        step = {**step, "done": False}       # an opened page or app: keep watching until it is closed
                    if self._stop.is_set():
                        break                                # stopped while the step was being worked out
                    say = step["say"]
                    if command == "next" and not changed:
                        say = "You still seem to be on the same step. " + say
                    if say != last_say or command:
                        self.step += 1
                        self.said.append(step["say"])
                        last_say = step["say"]
                        status = "done" if step.get("done") else "blocked" if step.get("blocked") else "active"
                        buttons = None
                        if status == "blocked":
                            from agent import choices
                            buttons = [choices.ticket(self.goal)]
                        self._emit(say, status=status, target=step.get("target"), buttons=buttons)
                        if status == "done":
                            return
                    if self.step >= max_steps:
                        reason = "steps"
                        break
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
