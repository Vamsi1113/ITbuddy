"""Deterministic storage actions shared by chat and the Settings guide."""
from __future__ import annotations

import re

from agent.choices import fill, send
from safety import policy
from tools.cleanup import review_data

PAGE = 12
TEMP = "Review my temporary files"
COPIES = "Check duplicates in Downloads"
TEMP_BUTTON = send("Clean temporary files", TEMP, "Preview my personal Temp folder first")
COPY_BUTTON = send("Check Downloads for duplicates", COPIES)
PICK = {"Choose a folder to check for duplicates": "duplicates", "Choose a folder to list files": "names"}


def _picker(mode):
    return send("Choose a folder", next(s for s, m in PICK.items() if m == mode), "Select one local folder in Windows")


_SPACE = re.compile(r"(?:what(?:'s| is) (?:my )?(?:free |remaining )?(?:disk |drive )?(?:storage|space)(?: space)?(?: left| available)?|"
                    r"how much (?:free )?(?:disk |storage )?(?:space|storage)(?: is left| (?:do i|i) have(?: left)?| remains| left)|"
                    r"check (?:my )?(?:disk space|free space|storage(?: space)?))")
_TEMP = re.compile(r"(?:can (?:you|u) |please |could you |help me |i want (?:you )?to )*"
                   r"(?:clean(?: up)?|clear(?: out)?|remove|remive|delete|review|scan|check|purge|clean up|clear up) "
                   r"(?:(?:my|the|those|all|old|personal|safe|unused|these|some|windows) )*temp(?:orary)?"
                   r"(?: files?| folder| data)?(?: (?:please|pls|now|for me|on (?:my )?(?:pc|laptop|computer)))?")
_REMOVE = re.compile(r"(?:(?:please|pls|you|u|can you|can u|could you|yes) )*(?:remove|remive|delete|clean|clear|recycle|do) "
                     r"(?:(?:those|these|the|selected) )*(?:them|those|these|it|files?|copies|duplicates?)(?: please| now| for me)?")
_DUP = re.compile(r"\b(?:duplicat(?:e[sd]?|ions?)|dupes?|identical files|same files?|multiple copies|repeat(?:ed)? files?|extra copies|duplicate files?)\b|\(\d+\)")
_LIST = re.compile(r"\b(?:show|tell|list|read|see|what|which|display|check|scan)\b.*\b(?:file ?names?|files|contents|folders?|downloads|documents|desktop)\b")


def _normalize(text):
    return " ".join(text.casefold().replace("’", "'").strip(" .?!").split())


def guide_request(text, offered=False):
    q = _normalize(text)
    if offered and (_REMOVE.fullmatch(q) or q in {"yes", "yes please", "sure", "ok", "go ahead", "please do", "do it"}):
        return TEMP
    if _TEMP.fullmatch(q) or _SPACE.fullmatch(q) or _folder_intent(text):
        return text


def _folder_intent(text):
    q = _normalize(text)
    if re.search(r"\b(?:google drive|onedrive online|sharepoint|gdrive|tickets?|email|outlook|onboarding|calendar)\b", q):
        return
    dup = bool(_DUP.search(q))
    if not dup and (not _LIST.search(q) or re.search(r"\b(?:find|open|launch|save|download|delete|remove|print|large|largest|convert|pdf|ppt|excel|recent)\b", q)):
        return
    # Keep backslashes, case and spaces intact in a user-specified Windows path.
    raw = text.strip(" .?!")
    match = re.search(r'(?i)(?:^|[\s"])((?:[a-z]:[\\/]|(?:downloads|desktop|documents)[\\/])[^"]+)', raw)
    if match:
        path = match[1]
    else:
        named = re.search(r'(?i)\b(?:in|inside|from|under|of(?! (?:the )?(?:files|documents) in)|on)\s+'
                          r'(?:the |my )?(?:folder )?"?([^"]+)', raw)
        known = re.search(r"(?i)\b(downloads|documents|desktop)\b", raw)
        if named and (dup or known or "folder" in q or "files" in q):
            path = re.sub(r"(?i)\s+and (?:delete|remove|check|find|show|list)\b.*$", "", named[1])
            path = re.sub(r"(?i)(?:\s+(?:folder|directory|please|for duplicates|for duplicate files))+$", "", path).strip()
        elif known and (dup or "files" in q or "folder" in q or "what" in q or "list" in q or "names" in q):
            path = known[1]
        elif dup and re.search(r"\b(files?|copies|duplicates|dupes)\b", q):
            return "choose", ""
        else:
            return
    return ("duplicates" if dup else "names"), path


def intent(text, previous):
    q = _normalize(text)
    if text in PICK:
        if previous.get("flow") == "picked_folder":
            return PICK[text], previous["ref"]
        return "enter", PICK[text]
    if re.fullmatch(r"(?:list|read|show|show me) (?:all )?(?:my )?(?:files|file ?names)", q):
        return "choose_names", ""
    if _TEMP.fullmatch(q):
        return "temp", ""
    if _SPACE.fullmatch(q):
        return "space", ""
    flow = previous.get("flow")
    if flow == "storage" and (q in {"yes", "yes please", "ok", "go ahead"} or _REMOVE.fullmatch(q)):
        return "temp", ""
    if flow == "folder_review":
        if previous.get("completed") and q in {"yes", "yes please", "ok"}:
            return "next", ""
        if q in {"stop", "cancel", "leave them", "keep all", "leave all", "no thanks", "keep everything"}:
            return "stop", ""
        if q in {"check for duplicates", "find duplicates", "scan for duplicates", "check duplicates", "rescan this folder",
                 "are there duplicates", "are there any duplicates", "any duplicates", "check for duplicate files"}:
            return "rescan", ""
        if q in {"next", "next files", "show more", "more", "next copy", "skip", "keep both", "leave it", "no"}:
            return "next", ""
        if _REMOVE.fullmatch(q) or q in {"yes", "yes please", "recycle this copy", "delete this copy", "remove this copy"}:
            return "recycle", ""
    if flow == "choose_folder" and re.fullmatch(r"(?:downloads|desktop|documents|[a-z]:[\\/].+)", q):
        return previous.get("mode", "duplicates"), text
    return _folder_intent(text)


def _chat(text, choices=None, **journey):
    return dict(outcome="chat", question=text, choices=choices or [], journey=journey)


def _size(size):
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:,} bytes" if unit == "bytes" else f"{size:,.1f} {unit}"
        size /= 1024


def _plan(fix, args, ask, why, details):
    return {"proposal": dict(fix=fix, risk=policy.R1, summary=ask, ask=ask, diagnosis=why,
                             what_changes=details, steps=[dict(tool=fix, args=args, label=ask)])}


def _show(ref, index=0):
    data = review_data(ref)
    if not data:
        return _chat("This folder review expired. Ask me to check the folder again.")
    ctx = dict(flow="folder_review", ref=ref, index=index)
    if data["kind"] == "names":
        options = [send("Check for duplicates", "Check for duplicates")]
        if index and index >= len(data["names"]):
            return _chat("That’s the end of the list.", options, **ctx, completed=True)
        if index + PAGE < len(data["names"]):
            options.insert(0, send("Next files", "Next files"))
        return _chat("I checked the file names in this folder.", options, **ctx)
    if index >= len(data["pairs"]):
        return _chat("No more verified copies to review.", [send("Scan again", "Rescan this folder")], **ctx)
    options = [send("Keep both", "Keep both"), send("Leave all remaining files", "Keep all")]
    if not policy.is_read_only():
        options.insert(0, send("Recycle this copy", "Recycle this copy"))
    return _chat("I found matching files. Review one pair at a time.", options, **ctx)


def _literal(text):
    return "\x60\x60\x60\n" + str(text).replace("\x60", "ˋ") + "\n\x60\x60\x60"


def pair_text(data, index):
    keep, _, copy, stamp, _ = data["pairs"][index]
    return (f"Folder\n{_literal(data['root'])}\nKeep\n{_literal(keep.name)}\n"
            f"Copy to move to the Recycle Bin · {_size(stamp[2])}\n{_literal(copy.name)}")


def render(journey):
    """Display file names only at the UI boundary. Keep them out of model history and checkpoints."""
    data = review_data(journey["ref"])
    if not data:
        return "This review expired. Ask me to scan again."
    i = journey["index"]
    extra = "\n\nSome items couldn’t be checked. The results are partial." if data["partial"] or data["skipped"] else ""
    if data["kind"] == "names":
        names = data["names"]
        if not names:
            return "I didn’t find any visible files in this folder." + extra
        return (f"Files {i+1}–{min(i+PAGE,len(names))} of {len(names)} in {data['root'].name}\n" +
                _literal("\n".join(names[i:i+PAGE])) + extra)
    count = len(data["pairs"])
    if not count:
        message = "I didn’t find identical copies among the eligible files in this folder."
    elif i >= count:
        message = "That’s the last pair. I left every file you skipped in place."
    else:
        message = f"**Identical files · pair {i+1} of {count}**\n\n" + pair_text(data, i)
        message += ("\n\nRead-only mode is on." if policy.is_read_only() else "\n\nShould I recycle this copy or keep both?")
    if data["similar"] and i == 0:
        message += "\n\nThese similar names weren’t verified as identical. I’ll leave them alone.\n" + _literal("\n".join(data["similar"][:8]))
    return message + extra


def _disk(run, drive="C:"):
    result = run("get_disk_usage", {})
    row = next((d for d in result.get("drives", []) if d["drive"].casefold() == drive.casefold()), None)
    if row:
        return f"{drive} has **{row['free_gb']} GB free** out of {row['total_gb']} GB ({row['used_percent']}% used)."
    return "I couldn’t verify the free space on this drive."


def handle(action, previous, run):
    kind, path = action
    if kind == "space":
        return _chat(_disk(run) + "\n\nWould you like me to check what I can safely clean in your Temp folder?",
                     [TEMP_BUTTON, COPY_BUTTON, send("Open Storage settings", "Open storage settings")], flow="storage")
    if kind == "temp":
        result = run("preview_personal_temp", {})
        if not result.get("ok"):
            return _chat(result.get("error") or "I couldn’t check your private Temp folder.")
        n = result["count"]
        if not n and result["partial"]:
            return _chat("I couldn’t finish checking your Temp folder. I haven’t removed anything.", [TEMP_BUTTON])
        if not n:
            return _chat("I didn’t find any eligible files in your personal Temp folder. Nothing was removed.", [COPY_BUTTON])
        why = (f"I found {n:,} files ({_size(result['size'])}) in your personal Temp folder older than "
               f"{result['minutes']:g} minutes. Windows Settings may show a different total. "
               "I’ll leave Downloads, the Recycle Bin and shared Windows files alone.")
        if result["partial"]:
            why += " This is a partial scan."
        if policy.is_read_only():
            return _chat(why + " Read-only mode is on. Nothing was removed.")
        return _plan("clean_personal_temp", {"review": result["review"]}, "Permanently remove these temporary files?",
                     why, "I’ll skip files that changed or are in use. This cannot be undone.")
    if kind == "stop":
        return _chat("Okay, I’ll leave the remaining files alone.")
    if kind == "enter":
        return _chat("Please type the folder path.", flow="choose_folder", mode=path)
    if kind in ("choose", "choose_names"):
        mode = "names" if kind == "choose_names" else "duplicates"
        start = "List files in " if mode == "names" else "Find duplicates in "
        return _chat("Which folder should I check?", [send(name, start+name)
                     for name in ("Downloads", "Documents", "Desktop")] + [_picker(mode)],
                     flow="choose_folder", mode=mode)
    if kind in ("rescan", "next", "recycle"):
        ref, index = previous["ref"], previous["index"]
        data = review_data(ref)
        if not data:
            return _chat("This review expired. Please scan the folder again.")
        if kind == "next":
            return _show(ref, index + (PAGE if data["kind"] == "names" else 1))
        if kind == "recycle":
            if data["kind"] != "duplicates" or not 0 <= index < len(data["pairs"]):
                return _chat("Please check for matching files first.", [send("Check for duplicates", "Check for duplicates")], **previous)
            return _plan("recycle_reviewed_copy", {"review": ref, "index": index}, "Move just this copy to the Recycle Bin?",
                         "I’ll check both files again and keep the other one.",
                         "You can restore this file from the Recycle Bin. Space is reclaimed when the bin is emptied.")
        kind, path = "duplicates", data["folder"]
    if not path or len(path) > 400:
        return _chat("Choose the folder you’d like me to check.", [_picker(kind)])
    result = run("review_folder_files", {"mode": kind, "folder": path})
    return _show(result["review"]) if result.get("ok") else _chat(
        "I couldn’t open that folder directly. Choose a personal folder on a local drive or try Downloads.",
        [_picker(kind), fill("Enter a folder", "List files in " if kind == "names" else "Find duplicates in ")])


def finish(plan, result, run):
    if not result.get("ok"):
        return _chat(result.get("error") or "I couldn’t verify the cleanup.")
    if plan["fix"] == "clean_personal_temp":
        return _chat(f"I removed {result['deleted']:,} temporary files ({_size(result['size'])}). "
                     f"I skipped {result['skipped']:,}.\n\n" + _disk(run, result["drive"]), [COPY_BUTTON])
    args = plan["steps"][0]["args"]
    data = review_data(args["review"])
    message = "I moved the copy to the Recycle Bin and verified that the other file is still there."
    if data and args["index"] + 1 < len(data["pairs"]):
        return _chat(message + " Want to review the next pair?", [send("Next copy", "Next copy"), send("Stop", "Keep all")],
                     flow="folder_review", ref=args["review"], index=args["index"], completed=True)
    return _chat(message)
