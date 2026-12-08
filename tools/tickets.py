"""Ticket desk: Tobi's own record of every ticket (SQLite), forwarded to the organisation's ITSM platform.

The agent opens a ticket whenever it cannot or may not solve something itself, with a full context package so the
user never has to repeat themselves. When an ITSM connector is ready (ServiceNow, Jira Service Management; see
connectors/itsm.py) the same ticket is raised there and its number (INC0010023, IT-12) is what the user sees; status
and IT's replies are then read live from the platform. When the platform cannot be reached the ticket is kept here
and sent as soon as it answers (the watcher retries), so a ticket is never lost.
"""
from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import appconfig
from tools.registry import R0, R1, Param, tool

_lock = threading.Lock()
PRIORITIES = ("P1", "P2", "P3", "P4")
CATEGORIES = ("incident", "service_request", "access_request", "hardware_request", "software_request",
              "security", "question")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created TEXT NOT NULL,
    updated TEXT NOT NULL,
    task_id TEXT,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    priority TEXT NOT NULL,
    status TEXT NOT NULL,          -- open | in_progress | resolved | closed
    requester TEXT,
    summary TEXT,
    work_notes TEXT
);
"""
# added later: where the ticket also lives (ServiceNow, Jira ...), and what Tobi last saw there
_EXTERNAL = {"external_system": "TEXT", "external_ref": "TEXT", "external_url": "TEXT", "external_status": "TEXT",
             "last_comment": "TEXT", "sync_error": "TEXT"}


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(appconfig.data_path("audit_db"))
    conn.executescript(_SCHEMA)
    have = {r[1] for r in conn.execute("PRAGMA table_info(tickets)")}
    for col, kind in _EXTERNAL.items():
        if col not in have:
            conn.execute(f"ALTER TABLE tickets ADD COLUMN {col} {kind}")
    conn.row_factory = sqlite3.Row
    return conn


def ticket_ref(ticket_id: int) -> str:
    return f"ITB-{ticket_id:04d}"


def _provider(backend: str | None = None):
    from connectors import itsm
    if backend:
        return itsm.PROVIDERS.get(backend) if itsm.ready(backend) else None
    return itsm.active()


def _send(ticket_id: int, provider) -> dict:
    """Raise the ticket on the platform; remember its number there, or why it failed (retried later)."""
    from connectors import itsm
    with _lock, _connect() as conn:
        row = dict(conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone())
    try:
        out = provider.create(row["title"], row["summary"] or row["title"], row["priority"], row["category"],
                              itsm.requester_email(), row["work_notes"] or "")
    except Exception as e:                       # the platform is down or refused: keep it here, retry later
        msg = str(e)[:300]
        with _lock, _connect() as conn:
            conn.execute("UPDATE tickets SET external_system = ?, sync_error = ?, updated = ? WHERE id = ?",
                         (provider.id, msg, _now(), ticket_id))
        return {"sync_error": msg}
    with _lock, _connect() as conn:
        conn.execute("UPDATE tickets SET external_system = ?, external_ref = ?, external_url = ?, external_status = ?, "
                     "last_comment = '', sync_error = NULL, updated = ? WHERE id = ?",
                     (provider.id, out["ref"], out.get("url", ""), out.get("status", ""), _now(), ticket_id))
    return out


def create_ticket(title: str, summary: str, *, category: str = "incident", priority: str = "P3",
                  task_id: str | None = None, work_notes: str = "", backend: str | None = None) -> dict:
    """Record the ticket here and raise it on the ITSM platform when one is ready.

    Returns {"id", "ref", "local_ref", "priority", "category"} plus {"system", "external_ref", "url", "status"} when the
    platform took it, or {"sync_error"} when it could not (then it is sent automatically later)."""
    import getpass

    category = category if category in CATEGORIES else "incident"
    priority = priority if priority in PRIORITIES else "P3"
    with _lock, _connect() as conn:
        cur = conn.execute(
            "INSERT INTO tickets (created, updated, task_id, title, category, priority, status, requester, summary, work_notes)"
            " VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?)",
            (_now(), _now(), task_id, title[:120], category, priority, getpass.getuser(), summary[:3000], work_notes[:4000]),
        )
        ticket_id = cur.lastrowid
    out = {"id": ticket_id, "ref": ticket_ref(ticket_id), "local_ref": ticket_ref(ticket_id), "priority": priority,
           "category": category}
    provider = _provider(backend)
    if provider is not None:
        sent = _send(ticket_id, provider)
        out["system"] = provider.name
        if sent.get("ref"):
            out.update(ref=sent["ref"], external_ref=sent["ref"], url=sent.get("url", ""), status=sent.get("status", ""))
        else:
            out["sync_error"] = sent["sync_error"]
    return out


def sync_pending() -> int:
    """Send tickets that could not reach their platform yet. Returns how many went through."""
    with _lock, _connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT id, external_system FROM tickets WHERE external_system IS NOT NULL "
                                               "AND (external_ref IS NULL OR external_ref = '') AND status = 'open'")]
    done = 0
    for r in rows:
        p = _provider(r["external_system"])
        if p is not None and _send(r["id"], p).get("ref"):
            done += 1
    return done


def open_external() -> list[dict]:
    """Tickets that live on a platform and are not finished: the watcher checks these."""
    with _lock, _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM tickets WHERE external_ref IS NOT NULL AND external_ref != '' "
            "AND status NOT IN ('resolved', 'closed') ORDER BY id DESC LIMIT 30")]


def update_external(ticket_id: int, *, status: str, last_comment: str, resolved: bool = False) -> None:
    with _lock, _connect() as conn:
        conn.execute("UPDATE tickets SET external_status = ?, last_comment = ?, status = CASE WHEN ? THEN 'resolved' "
                     "ELSE status END, updated = ? WHERE id = ?", (status, last_comment, 1 if resolved else 0, _now(), ticket_id))


def add_work_note(ticket_id: int, note: str) -> None:
    with _lock, _connect() as conn:
        conn.execute("UPDATE tickets SET work_notes = COALESCE(work_notes, '') || ?, updated = ? WHERE id = ?",
                     (f"\n[{_now()}] {note[:1500]}", _now(), ticket_id))


def set_status(ticket_id: int, status: str) -> None:
    with _lock, _connect() as conn:
        conn.execute("UPDATE tickets SET status = ?, updated = ? WHERE id = ?", (status, _now(), ticket_id))


def all_tickets(limit: int = 200) -> list[dict]:
    with _lock, _connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM tickets ORDER BY id DESC LIMIT ?", (limit,))]


def _parse_ref(ticket: str) -> int | None:
    digits = "".join(ch for ch in str(ticket) if ch.isdigit())
    return int(digits) if digits else None


def _find(ticket: str) -> dict | None:
    """The local record for ITB-0003, or for the platform's own number (INC0010023, IT-12)."""
    text = str(ticket or "").strip()
    with _lock, _connect() as conn:
        row = conn.execute("SELECT * FROM tickets WHERE UPPER(external_ref) = ?", (text.upper(),)).fetchone()
        if row is None and text.upper().startswith("ITB") and _parse_ref(text) is not None:
            row = conn.execute("SELECT * FROM tickets WHERE id = ?", (_parse_ref(text),)).fetchone()
    return dict(row) if row else None


def _live(row: dict) -> dict | None:
    """The ticket as the platform has it now (status, who has it, IT's replies), or None when it cannot be read."""
    if not row.get("external_ref"):
        return None
    p = _provider(row["external_system"])
    if p is None:
        return None
    try:
        return p.get(row["external_ref"])
    except Exception:
        return None


def _shown(row: dict, live: dict | None) -> dict:
    status = (live or {}).get("status") or row.get("external_status") or row["status"]
    out = {"ref": row.get("external_ref") or ticket_ref(row["id"]), "title": row["title"][:60], "status": status,
           "priority": row["priority"], "created": row["created"][:16].replace("T", " ")}
    if row.get("external_ref"):
        from connectors import itsm
        p = itsm.PROVIDERS.get(row["external_system"])
        out.update(system=p.name if p else row["external_system"], url=row.get("external_url") or "",
                   local_ref=ticket_ref(row["id"]))
    elif row.get("sync_error"):
        out["note"] = "not on the IT platform yet (it will be sent automatically)"
    return out


@tool("it_request", R0, "List this user's most recent IT tickets and their live status.")
def list_my_tickets() -> dict:
    rows = all_tickets(8)
    with ThreadPoolExecutor(max_workers=4) as pool:          # each platform ticket is read live, side by side
        lives = list(pool.map(_live, rows))
    shown = [_shown(r, lv) for r, lv in zip(rows, lives)]
    known = {t["ref"].upper() for t in shown}
    p = _provider()
    if p is not None:                                        # tickets the user raised on the platform itself
        try:
            for t in p.list_open():
                if t.get("ref") and t["ref"].upper() not in known:
                    shown.append({"ref": t["ref"], "title": t["title"][:60], "status": t["status"], "priority": t.get("priority", ""),
                                  "created": "", "system": p.name, "url": t.get("url", "")})
        except Exception:
            pass
    return {"ok": True, "count": len(shown), "tickets": shown}


@tool("it_request", R0, "Status and details of one ticket: ITB-0003, a ServiceNow number such as INC0010023 or a Jira "
                        "key such as IT-12. Includes IT's latest replies.",
      params=(Param("ticket", "str", "ticket reference", max_len=20),))
def get_ticket(ticket: str) -> dict:
    row = _find(ticket)
    if row is None:
        from connectors import itsm
        p = itsm.owner_of(ticket)
        if p is not None:                                    # raised outside Tobi: read it straight from the platform
            try:
                live = p.get(ticket)
            except Exception as e:
                return {"ok": False, "error": str(e)[:250]}
            return {"ok": True, "ref": live["ref"], "title": live["title"], "status": live["status"],
                    "priority": live.get("priority", ""), "created": "", "system": p.name, "url": live.get("url", ""),
                    "comments": [c for c in live.get("comments") or [] if not c.get("mine")][-3:]}
        if _parse_ref(ticket) is None:
            return {"ok": False, "error": "Give a ticket reference such as ITB-0003, INC0010023 or IT-12"}
        return {"ok": False, "error": f"No ticket {str(ticket).strip().upper()}"}
    live = _live(row)
    out = {"ok": True, **_shown(row, live), "title": row["title"], "category": row["category"],
           "summary": (row["summary"] or "")[:500]}
    if live:
        out["comments"] = [c for c in live.get("comments") or [] if not c.get("mine")][-3:]
        if live.get("assigned_to"):
            out["assigned_to"] = live["assigned_to"]
        if live.get("resolution"):
            out["resolution"] = live["resolution"]
    return out


@tool("it_request", R1, "Raise a ticket for the IT team (for things IT staff must do, or when nothing else worked).",
      params=(Param("title", "str", "short title", max_len=120),
              Param("summary", "str", "what is needed and what was already tried", max_len=800),
              Param("priority", "str", "P1 team blocked or security emergency, P2 one person cannot work, "
                                       "P3 normal, P4 question", choices=PRIORITIES, required=False)),
      change_note="A ticket is created for the IT team (in your organisation's IT platform when it is connected), "
                  "with the text shown.",
      summary="Raise a ticket: {title}")
def raise_ticket(title: str, summary: str, priority: str = "P3") -> dict:
    t = create_ticket(title, summary, priority=priority or "P3")
    return {"ok": True, **{k: t[k] for k in ("ref", "priority", "system", "url", "sync_error") if t.get(k)}}


@tool("it_request", R1, "Add a comment to one of the user's tickets (more details, an answer to IT's question, "
                        "'it works now').",
      params=(Param("ticket", "str", "ticket reference", max_len=20),
              Param("comment", "str", "what to add, in the user's words", max_len=1500)),
      change_note="Your comment is added to the ticket, where the IT team sees it.",
      summary="Add a comment to {ticket}")
def add_ticket_comment(ticket: str, comment: str) -> dict:
    row = _find(ticket)
    from connectors import itsm
    p = None
    ref = str(ticket).strip().upper()
    if row is not None:
        add_work_note(row["id"], f"User: {comment}")
        if row.get("external_ref"):
            p, ref = _provider(row["external_system"]), row["external_ref"]
    else:
        p = itsm.owner_of(ticket)
        if p is None:
            return {"ok": False, "error": f"No ticket {ref}"}
    if p is None:
        return {"ok": True, "ref": ticket_ref(row["id"]), "note": "added to the ticket here"}
    try:
        p.comment(ref, comment)
    except Exception as e:
        return {"ok": False, "error": str(e)[:250]}
    return {"ok": True, "ref": ref, "system": p.name}
