"""Closing what is open: an app window, a whole app, or one browser tab.

Closing works like the user clicking X (WM_CLOSE) or pressing Ctrl+W in the browser, so the app gets the chance to
ask "Save changes?" and nothing is ever force-killed here. Tobi's own window, the desktop and the taskbar are never
touched. Ending a background process that has no window is close_process (tools/performance.py).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import difflib
import re
import time

import psutil

from appconfig import cfg
from tools.registry import R1, Param, tool

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.GetForegroundWindow.restype = wt.HWND
_user32.GetWindow.restype = wt.HWND
_FOLDER_CLASSES = {"CabinetWClass", "ExploreWClass"}
_dwm = ctypes.windll.dwmapi
WM_CLOSE = 0x0010
_SKIP_TITLES = {"tobi", "tobi pet", "program manager", "windows input experience", "settings host", "microsoft text input application"}
_SKIP_PROCESSES = {"textinputhost.exe", "shellexperiencehost.exe", "startmenuexperiencehost.exe", "searchhost.exe",
                   "lockapp.exe", "widgets.exe", "systray.exe"}
# Names people use -> (process names, words in the window title)
_KNOWN = {
    "task manager": (("taskmgr.exe",), ("task manager",)),
    "settings": (("systemsettings.exe",), ("settings",)),
    "file explorer": (("explorer.exe",), ()),
    "explorer": (("explorer.exe",), ()),
    "control panel": ((), ("control panel",)),
    "chrome": (("chrome.exe",), ("google chrome",)),
    "edge": (("msedge.exe",), ("microsoft edge", "microsoft​ edge")),
    "teams": (("ms-teams.exe", "teams.exe"), ("microsoft teams",)),
    "outlook": (("outlook.exe", "olk.exe"), ("outlook",)),
    "calculator": (("calculatorapp.exe", "calculator.exe"), ("calculator",)),
    "camera": (("windowscamera.exe",), ("camera",)),
    "snipping tool": (("snippingtool.exe",), ("snipping tool",)),
    "vscode": (("code.exe",), ("visual studio code",)),
    "paint": (("paintstudio.view.exe", "mspaint.exe"), ("paint",)),
}
BROWSERS = {"chrome": "chrome.exe", "edge": "msedge.exe", "firefox": "firefox.exe"}


def _own_pids() -> set[int]:
    from tools.performance import _own_process_tree
    return _own_process_tree()


def _cloaked(hwnd: int) -> bool:
    """Store apps keep hidden ("cloaked") windows that report as visible: those are not really open."""
    value = ctypes.c_int(0)
    try:
        _dwm.DwmGetWindowAttribute(wt.HWND(hwnd), 14, ctypes.byref(value), ctypes.sizeof(value))
    except OSError:
        return False
    return bool(value.value)


def _folder_window(w: dict) -> bool:
    return w["process"].lower() == "explorer.exe" and w.get("class") in _FOLDER_CLASSES


def open_windows() -> list[dict]:
    """Every app window the user can see, topmost first: {"hwnd", "title", "pid", "process"}."""
    rows, own = [], _own_pids()

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def each(hwnd, _):
        if not _user32.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(300)
        _user32.GetClassNameW(hwnd, buf, 300)
        cls = buf.value
        if cls not in _FOLDER_CLASSES and _user32.GetWindow(hwnd, 4):  # GW_OWNER
            return True
        buf.value = ""
        _user32.GetWindowTextW(hwnd, buf, 300)
        title = buf.value.strip() or ("File Explorer" if cls in _FOLDER_CLASSES else "")
        if not title or (cls not in _FOLDER_CLASSES and title.lower() in _SKIP_TITLES) or _cloaked(int(hwnd)):
            return True
        pid = wt.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        rows.append({"hwnd": int(hwnd), "title": title, "pid": int(pid.value), "class": cls,
                     "minimized": bool(_user32.IsIconic(hwnd))})
        return True

    _user32.EnumWindows(each, 0)
    out = []
    for r in rows:
        try:
            r["process"] = psutil.Process(r["pid"]).name()
        except psutil.Error:
            r["process"] = ""
        # Explorer often starts Tobi. Only its folder frames are eligible, never the shell.
        if not _folder_window(r) and (r["pid"] in own or r["process"].lower() == "explorer.exe"
                                      or r["class"] in _FOLDER_CLASSES):
            continue
        if r["process"].lower() in _SKIP_PROCESSES:
            continue
        out.append(r)
    return out


def _app_key(name: str) -> str:
    from agent.specialists import ComputerUse
    key = ComputerUse.app_alias(" ".join((name or "").lower().split()))
    return re.sub(r"\s+(?:app|application|window|program|apps|windows)$", "", key).strip().removesuffix(".exe")


def _process_names(key: str) -> set[str]:
    names = {p.lower() for p in _KNOWN.get(key, ((), ()))[0]}
    exe = (cfg("desktop", "allowed_apps", default={}) or {}).get(key)
    if isinstance(exe, str) and exe.lower().endswith(".exe"):
        names.add(exe.lower())
    return names


def known_app(name: str) -> bool:
    key = _app_key(name)
    return key in _KNOWN or key in (cfg("desktop", "allowed_apps", default={}) or {})


def find(name: str) -> list[dict]:
    """The open windows that belong to the app or match the title the user named, topmost first.
    Typos are forgiven ("task magaer" -> Task Manager) when nothing matches exactly."""
    key = _app_key(name)
    if not key:
        return []
    wins = open_windows()
    procs = _process_names(key)
    if key in ("explorer", "file explorer"):
        return _unique([w for w in wins if _folder_window(w)])
    # A browser tab or document titled "Kiro" is not a Kiro window.
    if procs or key in _KNOWN:
        def belongs(w):
            process = w["process"].lower()
            if process in procs:
                return True
            if key == "control panel":
                return _folder_window(w) and w["title"].lower() == key
            return (process == "applicationframehost.exe" and key in {"calculator", "camera", "settings"}
                    and w["title"].lower() == key)
        return _unique([w for w in wins if belongs(w)])
    word = re.compile(r"(?<![\w])" + re.escape(key) + r"(?![\w])", re.IGNORECASE)
    found = [w for w in wins if word.search(w["title"])]
    if found:
        return _unique(found)
    # a typo or a loose name: compare with the app names and window titles that are open
    candidates = {}
    for w in wins:
        stem = re.sub(r"\.exe$", "", w["process"].lower())
        for label in {stem, w["title"].lower(), w["title"].lower().split(" - ")[-1]}:
            candidates.setdefault(label, []).append(w)
    for k, (_, ts) in _KNOWN.items():
        for t in ts:
            for w in wins:
                if t in w["title"].lower():
                    candidates.setdefault(k, []).append(w)
    close = difflib.get_close_matches(key, list(candidates), n=1, cutoff=0.75)
    return _unique(candidates[close[0]]) if close else []


def _unique(wins: list[dict]) -> list[dict]:
    seen, out = set(), []
    for w in wins:
        if w["hwnd"] not in seen:
            seen.add(w["hwnd"])
            out.append(w)
    return out


def _label(w: dict) -> str:
    title = w["title"]
    return title if len(title) <= 60 else title[:57] + "..."


def restore(w: dict) -> None:
    pid = wt.DWORD()
    _user32.GetWindowThreadProcessId(w["hwnd"], ctypes.byref(pid))
    if pid.value == w["pid"]:
        _user32.ShowWindowAsync(wt.HWND(w["hwnd"]), 9)  # SW_RESTORE


def _gone(hwnd: int, wait: float) -> bool:
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not _user32.IsWindow(hwnd) or not _user32.IsWindowVisible(hwnd):
            return True
        time.sleep(0.2)
    return False


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wt.HWND), ("lpVerb", wt.LPCWSTR),
                ("lpFile", wt.LPCWSTR), ("lpParameters", wt.LPCWSTR), ("lpDirectory", wt.LPCWSTR), ("nShow", ctypes.c_int),
                ("hInstApp", wt.HINSTANCE), ("lpIDList", ctypes.c_void_p), ("lpClass", wt.LPCWSTR), ("hkeyClass", wt.HKEY),
                ("dwHotKey", wt.DWORD), ("hIcon", wt.HANDLE), ("hProcess", wt.HANDLE)]


def _close_as_admin(w: dict) -> dict:
    """An app that runs as administrator (Task Manager does) ignores a normal app. Windows asks the user (UAC) to
    allow Tobi to close it; taskkill without /f closes it gracefully, like its X button."""
    info = _ShellExecuteInfo(cbSize=ctypes.sizeof(_ShellExecuteInfo), fMask=0x40, lpVerb="runas", lpFile="taskkill.exe",
                             lpParameters=f"/pid {int(w['pid'])}", nShow=0)
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        if ctypes.get_last_error() == 1223:
            return {"closed": False, "title": w["title"], "why": "declined",
                    "error": f"You chose No in the Windows prompt, so {w['title']} stays open."}
        return {"closed": False, "title": w["title"], "why": "admin",
                "error": f"{w['title']} runs as administrator and Windows did not let me close it. Click its X button."}
    if info.hProcess:
        ctypes.windll.kernel32.WaitForSingleObject(info.hProcess, 15000)
        ctypes.windll.kernel32.CloseHandle(info.hProcess)
    if _gone(w["hwnd"], 5):
        return {"closed": True, "title": w["title"], "as_admin": True}
    return {"closed": False, "title": w["title"], "error": f"{w['title']} did not close. Click its X button to close it."}


def _close_one(w: dict, wait: float = 6.0) -> dict:
    hwnd = w["hwnd"]
    if w["process"].lower() == "explorer.exe":
        cls, pid = ctypes.create_unicode_buffer(128), wt.DWORD()
        _user32.GetClassNameW(hwnd, cls, len(cls))
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not _folder_window(w) or cls.value != w["class"] or pid.value != w["pid"]:
            return {"closed": False, "title": w["title"], "error": "I couldn't confirm the File Explorer window."}
    if not _user32.PostMessageW(wt.HWND(hwnd), WM_CLOSE, 0, 0):
        if ctypes.get_last_error() == 5 and not _folder_window(w):
            if cfg("desktop", "close_admin_windows_with_uac", default=True):
                return _close_as_admin(w)
            return {"closed": False, "title": w["title"], "why": "admin",
                    "error": f"\"{w['title']}\" runs as administrator, so Windows does not let me close it. "
                             "Click its X button (top-right corner) to close it."}
        return {"closed": False, "title": w["title"], "error": f"Windows did not accept closing \"{w['title']}\""}
    if _gone(hwnd, wait):
        return {"closed": True, "title": w["title"]}
    # still there: usually the app is asking "Save your changes?" (a dialog on top of it)
    popup = _user32.GetWindow(wt.HWND(hwnd), 6)                       # 6 = GW_ENABLEDPOPUP
    if popup and int(popup) != hwnd:
        return {"closed": False, "title": w["title"], "why": "asking",
                "error": f"{w['title']} is asking you something before it closes (usually whether to save your "
                         "changes). Choose Save or Don't save in that window, and it will close."}
    return {"closed": False, "title": w["title"], "error": f"\"{w['title']}\" did not close. It may be busy; try again in a moment."}


def is_admin_window(w: dict) -> bool:
    """True when the window belongs to an app running as administrator (closing it needs the user's OK in UAC)."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32.OpenProcess.restype = wt.HANDLE
    proc = k32.OpenProcess(0x1000, False, int(w["pid"]))           # PROCESS_QUERY_LIMITED_INFORMATION
    if not proc:
        return ctypes.get_last_error() == 5
    try:
        token = wt.HANDLE()
        if not adv.OpenProcessToken(proc, 0x0008, ctypes.byref(token)):   # TOKEN_QUERY
            return ctypes.get_last_error() == 5                      # an elevated process hides its token from us
        try:
            elevated, size = wt.DWORD(), wt.DWORD()
            if adv.GetTokenInformation(token, 20, ctypes.byref(elevated), ctypes.sizeof(elevated), ctypes.byref(size)):
                return bool(elevated.value)
            return False
        finally:
            k32.CloseHandle(token)
    finally:
        k32.CloseHandle(proc)


@tool("computer_use", R1, "Close an open app window, the whole app, or one browser tab, the way its X button "
      "(or Ctrl+W) does. The app may ask to save first. Never closes Tobi itself.",
      params=(Param("name", "str", "the app or window, e.g. task manager, settings, chrome, word", max_len=80),
              Param("what", "str", "window (the front one), app (all its windows) or tab", choices=("window", "app", "tab"),
                    required=False),
              Param("tab", "str", "for a tab: words from the tab's title; empty = the tab that is showing",
                    required=False, max_len=80)),
      change_note="It closes like clicking its X. If something is not saved, the app asks you first.",
      summary="Close {name}")
def close_window(name: str, what: str = "app", tab: str = "") -> dict:
    what = (what or "app").lower()
    if what == "tab":
        return close_tab(name, tab)
    wins = find(name)
    if not wins:
        return {"ok": False, "error": f"I couldn't find a matching window for {name} in this Windows session.",
                "not_open": True}
    targets = wins[:1] if what == "window" else wins
    results = [_close_one(w) for w in targets]
    closed = [r["title"] for r in results if r["closed"]]
    left = [r for r in results if not r["closed"]]
    out = {"ok": not left, "closed": closed}
    if left:
        out["error"] = left[0]["error"]
        out["why"] = left[0].get("why", "")
    elif what == "app" and known_app(name):
        remaining = find(name)
        if remaining:
            label = "File Explorer" if _app_key(name) == "explorer" else name
            noun = "window" if len(remaining) == 1 else "windows"
            out.update(ok=False, remaining=len(remaining),
                       error=f"I still see {len(remaining)} open {label} {noun} in this session.")
    return out


TAB_HELP = ("I couldn’t confirm which tab to close. Click the × on the tab itself, "
            "or select it and press Ctrl+W. Your other tabs will stay open.")


def _browser_window(browser: str, tab: str) -> dict | None:
    wanted = {BROWSERS[b] for b in BROWSERS if browser and b in browser.lower()} or set(BROWSERS.values())
    wins = [w for w in open_windows() if w["process"].lower() in wanted]
    showing = [w for w in wins if tab and tab.casefold() in w["title"].casefold()]
    if len(showing) == 1:
        return showing[0]
    return wins[0] if len(wins) == 1 else None


def _matching_tab(items, tab):
    names = (tab.casefold(),)
    if tab.casefold() in ("password reset", "reset password", "reset my password", "reset your password"):
        names = ("password reset", "reset password", "reset your password", "reset my password")
    matches = [t for t in items if (any(name in t.window_text().casefold() for name in names)
                                   if tab else t.is_selected())]
    return matches[0] if len(matches) == 1 else None


def close_tab(browser: str, tab: str = "") -> dict:
    """Use only a unique browser tab. Never close a window or retry an uncertain keystroke."""
    failure = {"ok": False, "error": TAB_HELP}
    w = _browser_window(browser, tab)
    if w is None:
        return failure
    from pywinauto import Desktop, keyboard
    try:
        win = Desktop(backend="uia").window(handle=w["hwnd"])
        if win.is_minimized():
            win.restore()
        win.set_focus()
        items = win.descendants(control_type="TabItem")
        target = _matching_tab(items, tab)
        if target is None or not target.window_text().strip():
            return failure
        title = target.window_text()
        if not target.is_selected():
            target.select()
            time.sleep(.3)
        # Focus, tab selection and the native window title must agree immediately before Ctrl+W.
        if (not target.is_selected() or title != target.window_text()
                or title.casefold() not in win.window_text().casefold()
                or _user32.GetForegroundWindow() != w["hwnd"]):
            return failure
    except Exception:
        return failure
    try:
        keyboard.send_keys("^w")
        time.sleep(.6)
        if (not win.exists(timeout=.2) or len(win.descendants(control_type="TabItem")) < len(items)):
            return {"ok": True, "closed": ["one browser tab"]}
    except Exception:
        pass
    return {"ok": False, "error": "I couldn’t confirm the tab closed. Check for a save prompt. "
            "If the tab is still open, click its ×."}
