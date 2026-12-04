"""Read one window as text, the way a screen reader does (Windows UI Automation). Read-only.

Used by guide mode: after Tobi opens a page, it reads that window again and again to see which step the user is on.
What comes back is short and safe to show a model:
  - headings, text, links, buttons, check boxes, tabs and list items, with where they are on the screen
  - input fields by name only ("Email or username: filled"), never what was typed, and password boxes are marked
    as such and never read
A window is read within a time budget, so a huge web page cannot freeze Tobi.
"""
from __future__ import annotations

import ctypes
import hashlib
import re
import time

from appconfig import cfg
from tools.registry import R0, Param, tool

# UI Automation control types worth telling the user about, and how to say them
_KINDS = {"Button": "button", "SplitButton": "button", "MenuItem": "menu item", "TabItem": "tab", "CheckBox": "check box",
          "RadioButton": "option", "Hyperlink": "link", "ListItem": "list item", "ComboBox": "drop-down", "Edit": "field",
          "Text": "text", "Header": "heading", "HeaderItem": "heading", "ToggleSwitch": "switch", "Document": None,
          "Group": None, "Pane": None, "Custom": None, "Image": None, "List": None, "Window": None}
_NOISE = re.compile(r"^(minimize|maximize|restore|close|back|system|settings)$", re.IGNORECASE)
_BROWSER_CHROME = re.compile(r"(address and search bar|tab search|new tab|favorites|extensions|reload|refresh|"
                             r"browser essentials|collections|settings and more|copilot|split screen)", re.IGNORECASE)
_BROWSER = re.compile(r"(google chrome|microsoft​? edge|edge|firefox|brave|opera)\s*$", re.IGNORECASE)
_DIGITS = re.compile(r"\d+")
_ADDRESS = re.compile(r"address and search bar|address bar|search or enter (?:web )?address|search with google or enter address",
                      re.IGNORECASE)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
MAX_ITEMS = 120


def _budget() -> float:
    return float(cfg("guide", "read_seconds", default=4.0))


def foreground_handle() -> int:
    return int(ctypes.windll.user32.GetForegroundWindow() or 0)


def window_title(handle: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    ctypes.windll.user32.GetWindowTextW(handle, buf, 512)
    return buf.value


def is_window(handle: int) -> bool:
    return bool(handle) and bool(ctypes.windll.user32.IsWindow(handle)) and bool(ctypes.windll.user32.IsWindowVisible(handle))


def window_pid(handle: int) -> int:
    import ctypes.wintypes as wt
    pid = wt.DWORD(0)
    ctypes.windll.user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
    return int(pid.value)


def is_dialog(handle: int) -> bool:
    """A standard Windows dialog or message box (class #32770): errors, warnings and questions pop up as these."""
    buf = ctypes.create_unicode_buffer(64)
    ctypes.windll.user32.GetClassNameW(handle, buf, 64)
    return buf.value == "#32770"


def _big_enough(handle: int) -> bool:
    import ctypes.wintypes as wt
    if ctypes.windll.user32.IsIconic(handle):
        return False
    rect = wt.RECT()
    ctypes.windll.user32.GetWindowRect(handle, ctypes.byref(rect))
    return rect.right - rect.left >= 200 and rect.bottom - rect.top >= 120


_NOT_A_PAGE = re.compile(r"^(program manager|taskbar|start|search|notification center|action center)$", re.IGNORECASE)


def snapshot() -> dict:
    """The windows on screen right now, taken just before Tobi opens something, so the window that opens can be found
    afterwards whatever it is called."""
    from tools.desktop import _visible_windows
    try:
        return {"fg": foreground_handle(), "all": [h for h, _ in _visible_windows()]}
    except Exception:
        return {"fg": 0, "all": []}


def opened_since(before: dict, own_title: str = "Tobi") -> list[tuple[int, str]]:
    """(handle, title) of windows that came up since the snapshot: the window now in front first (if it changed),
    then windows that did not exist before. Tobi's own windows and the taskbar are never counted."""
    from tools.desktop import _visible_windows
    known, out = set(before.get("all") or []), []

    def fits(h: int, t: str) -> bool:
        return bool(h and t) and not t.startswith(own_title) and not _NOT_A_PAGE.match(t.strip()) and _big_enough(h)
    fg = foreground_handle()
    title = window_title(fg) if fg else ""
    if fg and fg != before.get("fg") and fits(fg, title):
        out.append((fg, title))
    for h, t in _visible_windows():
        if h not in known and h != fg and fits(h, t):
            out.append((h, t))
    return out


def _wrapper(handle: int):
    from pywinauto import Desktop
    return Desktop(backend="uia").window(handle=handle).wrapper_object()


def _is_password(info) -> bool:
    try:
        return bool(info.element.CurrentIsPassword)
    except Exception:
        return False


def _toggle_state(ctrl) -> str:
    try:
        state = ctrl.get_toggle_state()
        return {0: "off", 1: "on", 2: "mixed"}.get(state, "")
    except Exception:
        return ""


def _field_state(ctrl) -> str:
    try:
        value = ctrl.get_value() if hasattr(ctrl, "get_value") else ctrl.window_text()
    except Exception:
        value = ""
    return "filled" if str(value or "").strip() else "empty"


def read_window(handle: int) -> dict:
    """The window as a list of items: {"kind", "name", "state", "rect": [x, y, w, h], "focused"}. Never field values."""
    if not is_window(handle):
        return {"ok": False, "error": "That window is closed."}
    win = _wrapper(handle)
    title = win.window_text()
    deadline = time.monotonic() + _budget()
    root = win
    # in a browser, read only the web page, not the toolbar
    try:
        docs = [c for c in win.descendants(control_type="Document")]
        if docs:
            root = max(docs, key=lambda d: d.rectangle().width() * d.rectangle().height())
    except Exception:
        pass
    items, seen, truncated, url = [], set(), False, ""
    stack = [root]
    while stack:
        if time.monotonic() > deadline or len(items) >= MAX_ITEMS:
            truncated = True
            break
        node = stack.pop(0)
        try:
            children = node.children()
        except Exception:
            children = []
        for c in children:
            try:
                info = c.element_info
                kind = _KINDS.get(info.control_type, None if info.control_type in _KINDS else "")
                name = " ".join((info.name or "").split())[:140]
                if not c.is_visible():
                    continue
                r = c.rectangle()
            except Exception:
                continue
            stack.append(c)
            if not kind or r.width() <= 1 or r.height() <= 1:
                continue
            if kind == "field" and _is_password(info):
                kind, state = "password field", "filled" if _field_state(c) == "filled" else "empty"
            elif kind == "field":
                state = _field_state(c)
                if not url and _ADDRESS.search(name):              # the browser's address bar: which site this is
                    try:
                        url = str(c.get_value() or "")[:300]
                    except Exception:
                        pass
            elif kind in ("check box", "switch", "option"):
                state = _toggle_state(c)
            else:
                state = ""
            if kind not in ("field", "password field") and (not name or _NOISE.match(name) or _BROWSER_CHROME.search(name)):
                continue
            key = (kind, name, state)
            if key in seen:
                continue
            seen.add(key)
            try:
                focused = bool(c.has_keyboard_focus())
            except Exception:
                focused = False
            items.append({"kind": kind, "name": name, "state": state, "focused": focused,
                          "rect": [r.left, r.top, r.width(), r.height()]})
    if root is win and _BROWSER.search(title):
        # the page could not be told apart from the browser: drop the toolbar band at the top of the window
        top = win.rectangle().top + int(cfg("guide", "browser_toolbar_px", default=110))
        items = [i for i in items if i["rect"][1] >= top]
    items.sort(key=lambda i: (i["rect"][1] // 12, i["rect"][0]))       # reading order: top to bottom, left to right
    return {"ok": True, "title": title, "items": items, "truncated": truncated, "url": url}


def as_text(screen: dict, limit: int = 3500, private: bool = False) -> str:
    """The screen for a prompt or the chat: one line per item, numbered so a step can point at one.
    private=True hides e-mail addresses (and any secret the redactor knows), for text that leaves the computer."""
    if not screen.get("ok"):
        return screen.get("error", "")
    lines = [f"Window: {screen['title']}"]
    for n, i in enumerate(screen["items"], 1):
        extra = f" [{i['state']}]" if i["state"] else ""
        here = " <- cursor is here" if i["focused"] else ""
        lines.append(f"{n}. {i['kind']}: {i['name'] or '(no label)'}{extra}{here}")
    text = "\n".join(lines)[:limit]
    if private:
        from safety.redact import redact
        text = redact(_EMAIL.sub("[email]", text))[0]
    return text


def fingerprint(screen: dict) -> str:
    """Changes when what the user sees changes (a new step, a new message), not when the mouse moves."""
    if not screen.get("ok"):
        return "closed"
    # digits are left out, so a ticking clock, a video timer or a progress percentage is not a new screen
    key = "|".join(f"{i['kind']}:{_DIGITS.sub('', i['name'])}:{i['state']}" for i in screen["items"])
    return hashlib.sha1(f"{_DIGITS.sub('', screen['title'])}|{key}".encode("utf-8")).hexdigest()[:16]


def window_picture(handle: int, items: list | None = None):
    """A picture of this one window (never the rest of the screen), with every password box blacked out.
    Used only when a window shows too little text to guide from. Returns a PIL image or None."""
    try:
        from PIL import ImageDraw, ImageGrab
        import ctypes.wintypes as wt
        rect = wt.RECT()
        ctypes.windll.user32.GetWindowRect(handle, ctypes.byref(rect))
        if rect.right - rect.left < 50 or rect.bottom - rect.top < 50:
            return None
        image = ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom), all_screens=True).convert("RGB")
        draw = ImageDraw.Draw(image)
        for i in items or []:
            if i["kind"] == "password field":
                x, y, w, h = i["rect"]
                draw.rectangle((x - rect.left - 4, y - rect.top - 4, x - rect.left + w + 4, y - rect.top + h + 4), fill="black")
        image.thumbnail((1280, 1280))
        return image
    except Exception:
        return None


@tool("computer_use", R0, "Read the foreground window as text (headings, text, buttons, fields by name only), "
      "the way a screen reader does. Never reads what is typed in fields or passwords.",
      params=(Param("window", "str", "part of the window title; empty for the window in front", required=False, max_len=80),))
def read_screen(window: str = "") -> dict:
    handle = foreground_handle()
    if window:
        from tools import desktop
        found = desktop._find_window(window, timeout=3)
        if found is None:
            return {"ok": False, "error": f"No open window with '{window}' in its title"}
        handle = found.handle
    screen = read_window(handle)
    if screen.get("ok"):
        screen["text"] = as_text(screen, private=True)
        screen.pop("items", None)
    return screen
