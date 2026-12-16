"""Guided tasks: things the user does themselves on a page, with Tobi opening the page and guiding every step.

Each task names the page Tobi opens, how to recognise its window, and the company SOP (kb_sop/SOP-IT-GDE-*) that
the guide follows. While guiding, Tobi reads the real page as it changes (agent/guide.py); the SOP gives the company
rules and the expected steps. Pages without an SOP are guided from the knowledge base, or from a help page found on
the web when the knowledge base has nothing (guide_context below).
"""
from __future__ import annotations

import re
from pathlib import Path

from appconfig import ROOT
from safety import policy

SOP_DIR = ROOT / "kb_sop"

GUIDED = {
    "mfa": {
        "title": "Set up MFA",
        "match": r"\b(set ?up|setup|register|add|configure|enable|turn on|change|move|update)\b.{0,40}\b(mfa|multi.?factor|"
                 r"authenticator|security info|2fa|two.?(?:step|factor))\b|\bsecurity info\b",
        "open": ("open_website", {"url": "https://aka.ms/mysecurityinfo", "browser": "default"}),
        "label": "the Security info page",
        "window": r"security info|my sign-?ins|mysignins|sign in to your account|microsoft authenticator",
        "sop": "SOP-IT-GDE-002", "r3_ok": {policy.R3_PASSWORD},
        "intro": "You can add or move your MFA method yourself on the **Security info** page. Keep your phone with the "
                 "**Microsoft Authenticator** app next to you: you'll scan a QR code from the screen.",
    },
    "out_of_office": {
        "title": "Out of office",
        "match": r"\b(out.of.(?:the.)?office|automatic repl(?:y|ies)|auto.?repl(?:y|ies)|ooo)\b",
        "open": ("open_website", {"url": "https://outlook.office.com/mail/options/mail/automaticReplies", "browser": "default"}),
        "label": "Outlook's Automatic replies page",
        "window": r"outlook|automatic replies|mail -|sign in to your account",
        "sop": "SOP-IT-GDE-003", "r3_ok": set(),
        "intro": "Automatic replies are set in Outlook on the web and work on every device. Have your dates and a backup "
                 "contact ready.",
    },
    "windows_update": {
        "title": "Windows Update",
        "match": r"\bwindows\s+updates?\b|\bcheck\s+(?:for\s+)?(?:new\s+)?updates?\b|\bupdate\s+(?:my\s+)?(?:windows|pc|laptop|computer)\b",
        "open": ("open_settings_page", {"page": "windows_update"}),
        "label": "Windows Update in Settings",
        "window": r"^settings$",
        "sop": "SOP-IT-GDE-004", "r3_ok": {policy.R3_SOFTWARE},
        "intro": "Save your work first: updates may need a restart. On a virtual desktop IT installs them for you, and the "
                 "page will say so.",
    },
    "storage_sense": {
        "title": "Storage Sense",
        "match": r"\bstorage\s*sense\b|free\s+up\s+(?:disk\s+)?space\s+automatically|clean\s+(?:up\s+)?(?:my\s+)?(?:disk|drive)\s+automatically",
        "open": ("open_settings_page", {"page": "storage"}),
        "label": "Storage in Settings",
        "window": r"^settings$",
        "sop": "SOP-IT-GDE-005", "r3_ok": set(),
        "intro": "Storage Sense clears temporary files and old Recycle Bin items on its own. Restore anything you still "
                 "need from the Recycle Bin first.",
    },
    "default_apps": {
        "title": "Default apps",
        "match": r"\bdefault\s+(?:web\s+)?(?:browser|apps?|programs?|pdf\s+(?:reader|viewer|app)|e-?mail\s+app|mail\s+app)\b|"
                 r"\bmake\s+(?:\w+\s+){0,2}(?:my|the)\s+default\b|\bopen\s+(?:pdfs?|links)\s+(?:in|with)\b",
        "open": ("open_settings_page", {"page": "default_apps"}),
        "label": "Default apps in Settings",
        "window": r"^settings$",
        "sop": "SOP-IT-GDE-006", "r3_ok": set(),
        "intro": "You can choose your default browser, PDF reader and mail app yourself, from the approved list: "
                 "**Edge** or **Chrome** for links, **Edge** or **Adobe Acrobat Reader** for PDFs, **Outlook** for e-mail.",
    },
}


# A question ("how do I…", "what is my default browser?") is answered first; guiding is then offered with the answer.
_QUESTION = re.compile(r"^\s*(?:(?:hi|hey|hello|please|pls|so|ok|okay)[\s,]+)*(?:how|what|which|why|when|where|who|is|are|am|"
                       r"do|does|did|was|were|can\s+i|could\s+i|should|tell\s+me)\b", re.IGNORECASE)


_BROWSER_TITLE = r"(google chrome|edge|firefox|brave|opera)\s*$"
# Pages people are sent to while signing in: the guide follows the user there and back.
SIGN_IN_HOSTS = ("login.microsoftonline.com", "login.live.com", "login.microsoft.com", "account.microsoft.com",
                 "accounts.google.com", "mysignins.microsoft.com", "aka.ms")


def _host(url: str) -> str:
    from urllib.parse import urlparse
    host = (urlparse(url if "//" in url else f"https://{url}").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def settings_window(page: str | None) -> str:
    """The title of the window a Settings page opens in: most are in the Settings app, Windows Security is its own app."""
    return r"windows security" if page == "windows_security" else r"^settings$"


def auto_spec(proposal: dict) -> dict | None:
    """A guide for whatever the approved plan opened: a Settings page, a website, an app or a folder.
    Documents and notes are not guided: what they contain is never read."""
    import re as _re
    for step in reversed(proposal.get("steps") or []):
        tool, args = step.get("tool"), step.get("args") or {}
        title = re.sub(r"^(open|opened)\s+(the\s+)?", "", proposal.get("summary") or "", flags=re.IGNORECASE).strip() or "Your task"
        title = re.sub(r"\s+in\s+(?:your\s+default\s+browser|chrome|edge|firefox)$", "", title, flags=re.IGNORECASE)
        title = title[:1].upper() + title[1:60]
        if tool in ("open_settings_page", "start_password_reset"):
            if tool == "start_password_reset":
                return None
            return {"flow": "auto", "window": settings_window(args.get("page")), "title": title}
        if tool == "open_website":
            url = str(args.get("url") or "")
            host = _host(url)
            search = bool(_re.search(r"(bing\.com|google\.[a-z.]+|duckduckgo\.com)$", host)) and "search" in url.lower()
            # a search results page leads to other sites; a named site keeps the guide on that site (and sign-in pages)
            return {"flow": "auto", "window": _BROWSER_TITLE, "title": title,
                    "hosts": None if search else [host, *SIGN_IN_HOSTS]}
        if tool == "open_application":
            name = str(args.get("name") or "")
            if name.lower() in ("notepad", "notepad++", "kiro", "vs code", "vscode", "visual studio code"):
                return None                                   # a document: its text is never read
            from agent.specialists import ComputerUse
            label = ComputerUse._APP_NAMES.get(name.lower(), name.title())
            words = {"vs code": "visual studio code", "explorer": "file explorer", "control panel": "control panel"}
            return {"flow": "auto", "window": _re.escape(words.get(name.lower(), label)), "title": label}
        if tool == "open_folder":
            folder = str(args.get("path") or "")
            return {"flow": "auto", "window": _re.escape(folder.split("\\")[-1].split("/")[-1]) or r"file explorer",
                    "title": f"{folder} folder"}
        if tool in ("open_file", "open_in_notepad", "write_text_file", "delete_file", "save_as_pdf", "run_browser_task"):
            return None
    return None


def host_allowed(url: str, hosts: list | None) -> bool:
    """Is the browser still on the site Tobi opened (or a sign-in page)? Unknown address or no limit: yes."""
    if not hosts or not url:
        return True
    host = _host(url)
    return any(host == h or host.endswith("." + h) or h.endswith("." + host) for h in hosts if h)


def pick(text: str, questions: bool = False) -> str | None:
    """The guided task the words ask Tobi to help DO, or None. questions=True also matches questions about it."""
    if not questions and _QUESTION.match(text or ""):
        return None
    for key, item in GUIDED.items():
        if re.search(item["match"], text or "", re.IGNORECASE):
            return key
    return None


def sop_text(sop_id: str, limit: int = 2600) -> str:
    """The SOP's own text (front matter dropped), for the guide to follow."""
    for path in sorted(Path(SOP_DIR).glob(f"{sop_id}*.md")):
        text = path.read_text(encoding="utf-8")
        text = re.sub(r"^---.*?---\s*", "", text, flags=re.DOTALL)
        return f"[{sop_id}]\n{text.strip()}"[:limit]
    return ""


def guide_context(spec: dict) -> tuple[str, str]:
    """What the guide follows besides the screen: (kind, text). kind is "sop", "kb", "sharepoint", "web" or "" (nothing
    found). Company SOP first, then the knowledge base (which holds the SOPs synced from SharePoint), then a company
    document found on SharePoint, then one help page found on the web (read as untrusted text)."""
    if spec.get("sop"):
        text = sop_text(spec["sop"])
        if text:
            return "sop", text
    goal = (spec.get("goal") or "").strip()
    if not goal:
        return "", ""
    try:
        from tools.knowledge import search_knowledge_base
        found = search_knowledge_base(goal)
        rows = found.get("results") or []
        if found.get("ok") and rows and found.get("sufficiency") != "irrelevant":
            parts = []
            for r in rows[:3]:
                parts.append(f"[{r.get('source') or r.get('citation') or 'knowledge base'}] {str(r.get('text') or r.get('excerpt') or '')[:700]}")
            text = "\n\n".join(p for p in parts if p.strip())
            if text.strip():
                return "kb", text[:2600]
    except Exception:
        pass
    try:                                       # a company document on SharePoint (read live)
        from connectors.sharepoint import best_document
        text, url = best_document(goal)
        if text.strip():
            return "sharepoint", f"[{url}]\n{text[:2400]}"
    except Exception:
        pass
    try:                                       # or on Google Drive (the stand-in where SharePoint is not reachable)
        from connectors.gdrive import best_document as drive_document
        text, url = drive_document(goal)
        if text.strip():
            return "sharepoint", f"[{url}]\n{text[:2400]}"
    except Exception:
        pass
    try:
        from connectors.web import read_webpage, web_search
        hits = web_search(f"{goal} Windows 11 steps")
        for hit in (hits.get("results") or [])[:2]:
            page = read_webpage(hit["url"])
            if page.get("ok") and page.get("text"):
                more = read_webpage(hit["url"], page.get("next_offset") or 0) if page.get("next_offset") else {}
                text = (page["text"] + " " + (more.get("text") or ""))[:1800]
                return "web", f"[{hit['url']}]\n{text}"
    except Exception:
        pass
    return "", ""
