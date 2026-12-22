"""User-scoped storage reviews. Only an expiring in-process review can select a file for removal."""
from __future__ import annotations

import hashlib
import os
import re
import stat
import threading
import time
import uuid
from collections import defaultdict
from pathlib import Path

from appconfig import cfg
from tools import fileops, pdfprint, storage
from tools.registry import Param, R0, R1, tool

_REVIEWS = {}
_LOCK = threading.Lock()
_MAX_ITEMS = 10000
_MAX_BYTES = 1024 ** 3
# Skip links, junctions, offline and cloud recall files, and hidden/system items.
_SKIP = 0x400 | 0x1000 | 0x40000 | 0x400000 | 0x2 | 0x4
_REF = Param("review", "str", "reference to the local review", max_len=32)
_STALE = "This review expired or the files changed. Please scan again. I haven’t removed anything."


def _save(**data):
    with _LOCK:
        now = time.monotonic()
        for key in list(_REVIEWS):
            if _REVIEWS[key]["until"] <= now:
                del _REVIEWS[key]
        while len(_REVIEWS) >= 12:
            _REVIEWS.pop(next(iter(_REVIEWS)))
        ref = uuid.uuid4().hex
        _REVIEWS[ref] = {**data, "until": now + 600}
        return ref


def review_data(ref, *, consume=False):
    with _LOCK:
        data = _REVIEWS.pop(ref, None) if consume else _REVIEWS.get(ref)
        return data if data and time.monotonic() < data["until"] else None


def _plain(path):
    info = path.lstat()
    return not (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & _SKIP)


def _stamp(path, root):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
            getattr(info, "st_file_attributes", 0) & _SKIP or
            not path.is_relative_to(root) or path.resolve(strict=True) != path):
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _temp_root():
    # On a shared host the general cleaner is blocked. This tool cannot accept a user-supplied path.
    expected = Path.home() / "AppData" / "Local" / "Temp"
    temp = Path(os.environ["TEMP"]).resolve(strict=True)
    if (temp in storage.allowed_temp_folders() and expected.resolve(strict=True) == expected
            and (temp == expected or (temp.parent == expected and temp.name.isdigit())) and _plain(temp)):
        return temp
    raise ValueError("I couldn’t verify a private temporary folder for this Windows account.")


def _age():
    return max(60, float(cfg("storage", "min_file_age_minutes", default=60)))


@tool("computer_use", R0, "Preview old temporary files in the signed-in user's private Temp directory.")
def preview_personal_temp() -> dict:
    try:
        root = _temp_root()
    except (OSError, ValueError, KeyError, RuntimeError):
        return {"ok": False, "error": "I couldn’t verify your private Temp folder. I left shared storage alone."}
    deadline = time.monotonic() + 12
    age = _age()
    cutoff = time.time() - age * 60
    entries = []
    for entry in storage._walk_files(root, deadline):
        if len(entries) >= _MAX_ITEMS or time.monotonic() >= deadline:
            break
        path = Path(entry.path)
        try:
            if entry.stat(follow_symlinks=False).st_mtime >= cutoff:
                continue
            stamp = _stamp(path, root)
            if stamp and stamp[3] / 1e9 < cutoff:
                entries.append((path, stamp))
        except (OSError, RuntimeError):
            continue
    return dict(ok=True, count=len(entries), size=sum(s[2] for _, s in entries), minutes=age,
                partial=len(entries) >= _MAX_ITEMS or time.monotonic() >= deadline,
                review=_save(kind="temp", root=root, entries=entries) if entries else "")


@tool("computer_use", R1, "Remove only the previously previewed files in the user's private Temp folder.",
      params=(_REF,), change_note="Permanently deletes the reviewed temporary files. Skips changed and busy files.")
def clean_personal_temp(review: str) -> dict:
    data = review_data(review, consume=True)
    try:
        if not data or data["kind"] != "temp" or data["root"] != _temp_root():
            return {"ok": False, "error": _STALE}
    except (OSError, ValueError, KeyError, RuntimeError):
        return {"ok": False, "error": _STALE}
    deadline = time.monotonic() + 18
    count = size = 0
    cutoff = time.time() - _age() * 60
    for path, stamp in data["entries"]:
        if time.monotonic() >= deadline:
            break
        try:
            if stamp[3] / 1e9 < cutoff and _stamp(path, data["root"]) == stamp:
                path.unlink()
                count += 1
                size += stamp[2]
        except (OSError, RuntimeError):
            continue
    return {"ok": True, "deleted": count, "size": size, "skipped": len(data["entries"]) - count,
            "drive": data["root"].drive}


def picked_folder(window):
    """A user-selected directory grants only this review access to its direct files for ten minutes."""
    from webview import FileDialog
    selected = window.create_file_dialog(FileDialog.FOLDER, allow_multiple=False)
    if not selected:
        return None
    return "picked:" + _save(kind="picked", root=Path(selected[0]))


def _picked_root(root):
    import win32file
    home = Path.home().resolve()
    parts = root.relative_to(home).parts if root.is_relative_to(home) else root.parts[1:]
    if (not root.is_absolute() or not root.name or str(root).startswith("\\\\")
            or win32file.GetDriveType(root.anchor) != win32file.DRIVE_FIXED
            or root == home or (root.is_relative_to(home.parent) and not root.is_relative_to(home))
            or any(part.startswith((".", "$")) or part.casefold() in pdfprint._SKIP_DIRS
                   for part in parts) or root.resolve(strict=True) != root
            or not root.is_dir() or not _plain(root)):
        raise ValueError("Select a personal local folder.")
    return root


def _folder(text):
    from connectors import files
    from connectors.base import ensure
    if ensure("files"):
        raise ValueError("The Files connector is switched off.")
    if text.startswith("picked:"):
        grant = review_data(text[7:])
        if not grant or grant["kind"] != "picked":
            raise ValueError("Select the folder again.")
        return _picked_root(grant["root"])
    text = text.strip().strip('"')
    raw = Path(os.path.expandvars(os.path.expanduser(text)))
    if (not text or ".." in raw.parts or str(raw).startswith("\\\\") or ":" in str(raw)[len(raw.drive):]
            or (raw.drive and not raw.is_absolute())):
        raise ValueError("Please use the path to a local personal folder.")
    if not raw.is_absolute():
        roots = files.allowed_folders()
        matches = [r.joinpath(*raw.parts[1:]) for r in roots if raw.parts and r.name.casefold() == raw.parts[0].casefold()]
        if not matches:
            matches = [r / raw for r in roots]
        existing = list(dict.fromkeys(p for p in matches if p.is_dir()))
        if len(existing) != 1:
            raise ValueError("I need one folder. Send its full path inside your allowed folders.")
        raw = existing[0]
    root = files.resolve_inside(str(raw))
    parent = next(f for f in files.allowed_folders() if root == f or f in root.parents)
    if (str(root).startswith("\\\\") or root != raw or not root.is_dir() or not _plain(root)
            or any(part.startswith((".", "$")) or part.casefold() in pdfprint._SKIP_DIRS
                   for part in root.relative_to(parent).parts)):
        raise ValueError("Please choose an ordinary local folder inside your allowed folders.")
    return root


def _family(path):
    name = re.sub(r"(?:\s*(?:\(\d+\)|- copy(?: \(\d+\))?))+$", "", path.stem, flags=re.I)
    return name.strip().casefold(), path.suffix.casefold()


def _digest(path, stamp, deadline):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 512):
            if time.monotonic() >= deadline or stream.tell() > stamp[2]:
                raise TimeoutError
            digest.update(chunk)
    if _stamp(path, path.parent) != stamp:
        raise OSError("The file changed during the check.")
    return digest.digest()


def _eligible(path):
    from connectors import files
    return (pdfprint._allowed(path, None) and path.suffix.lower() not in files._NEVER_WRITE
            and path.suffix.lower() not in {".part", ".crdownload", ".download", ".tmp"}
            and not files._secret_name(path))


@tool("computer_use", R0, "List names or compare local files in one allowed folder without uploading them.",
      params=(Param("folder", "str", "allowed folder", max_len=400),
              Param("mode", "str", "names or duplicates", choices=("names", "duplicates"))))
def review_folder_files(folder: str, mode: str) -> dict:
    from connectors import files
    try:
        root = _folder(folder)
    except (ValueError, OSError, RuntimeError):
        return {"ok": False, "error": "I can’t safely read that folder. Try Downloads, Documents, Desktop or a full path inside an allowed folder."}
    names, groups, families = [], defaultdict(list), defaultdict(list)
    deadline = time.monotonic() + 18
    partial = False
    skipped = 0
    for path in root.iterdir():
        if len(names) >= _MAX_ITEMS or time.monotonic() >= deadline:
            partial = True
            break
        try:
            if files._secret_name(path) or path.name.startswith((".", "~$")) or not _plain(path) or not path.is_file():
                continue
            names.append(path.name)
            if mode == "names" or not _eligible(path):
                continue
            stamp = _stamp(path, root)
            if stamp and stamp[2]:
                groups[stamp[2]].append((path, stamp))
                families[_family(path)].append(path.name)
        except (OSError, RuntimeError):
            skipped += 1
    pairs, exact_names = [], set()
    remaining = _MAX_BYTES
    for size in sorted(groups):
        if len(groups[size]) < 2:
            continue
        identical = {}
        for path, stamp in sorted(groups[size], key=lambda row: (len(row[0].name), row[0].name.casefold())):
            if size > remaining or time.monotonic() >= deadline:
                partial = True
                break
            remaining -= size
            try:
                digest = _digest(path, stamp, deadline)
            except (OSError, RuntimeError):
                skipped += 1
                continue
            if digest in identical:
                keep, original = identical[digest]
                pairs.append((keep, original, path, stamp, digest))
                exact_names.update((keep.name, path.name))
            else:
                identical[digest] = path, stamp
    # Show obvious numbered copies first, then identical files with unrelated names.
    pairs.sort(key=lambda pair: (_family(pair[0]) != _family(pair[2]), pair[2].name.casefold()))
    similar = sorted(n for family in families.values() if len(family) > 1 for n in family if n not in exact_names)
    ref = _save(kind=mode, root=root, folder=folder if folder.startswith("picked:") else str(root),
                names=sorted(names, key=str.casefold), pairs=pairs,
                similar=similar, partial=partial, skipped=skipped)
    return {"ok": True, "review": ref, "count": len(names), "duplicates": len(pairs)}


@tool("computer_use", R1, "Recycle one verified duplicate, leaving its matching file untouched.",
      params=(_REF, Param("index", "int", "position in the reviewed pairs")),
      change_note="Move one reviewed copy to the Recycle Bin after checking both files again.")
def recycle_reviewed_copy(review: str, index: int) -> dict:
    data = review_data(review)
    stale = {"ok": False, "error": _STALE}
    if not data or data["kind"] != "duplicates" or not 0 <= index < len(data["pairs"]):
        return stale
    keep, original, copy, stamp, digest = data["pairs"][index]
    deadline = time.monotonic() + 17
    try:
        root = _folder(data["folder"])
        for path, expected in ((keep, original), (copy, stamp)):
            if path.parent != root or not _eligible(path) or _stamp(path, root) != expected:
                return stale
            if _digest(path, expected, deadline) != digest:
                return stale
        if _stamp(keep, root) != original or _stamp(copy, root) != stamp:
            return stale
        fileops.recycle_copy(copy)
        if copy.exists() or _stamp(keep, root) != original:
            raise OSError
    except (OSError, RuntimeError, ValueError):
        return {"ok": False, "error": "I couldn’t confirm the move. Check the folder and Recycle Bin before trying again."}
    return {"ok": True, "recycled": 1}
