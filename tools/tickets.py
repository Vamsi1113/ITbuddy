"""Ticket desk: Tobi's own record of every ticket (SQLite), forwarded to the organisation's ITSM platform.

After approval, Tobi saves a ticket with the reviewed context so the
user never has to repeat themselves. When an ITSM connector is ready (ServiceNow, Jira Service Management; see
connectors/itsm.py) the same ticket is raised there and its number (INC0010023, IT-12) is what the user sees; status
and IT's replies are then read live from the platform. When the platform cannot be reached the ticket is kept here
and retried by the desktop watcher unless a write may have already reached the platform.
"""
from __future__ import annotations

import getpass
import json
import re
import sqlite3
import threading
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
             "last_comment": "TEXT", "sync_error": "TEXT", "resolution": "TEXT", "reuse_fix": "INTEGER DEFAULT 0",
             "delivery_unknown": "INTEGER DEFAULT 0"}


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
    if backend == "local" or str(appconfig.cfg("tickets", "backend", default="auto")).strip().lower() == "local":
        return None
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
        unknown = isinstance(e, itsm.DeliveryUnknown) or not isinstance(e, itsm.ItsmError)
        msg = ("Delivery unconfirmed. Check the portal before trying again." if unknown
               else "The platform is unavailable or did not accept the request.")
        with _lock, _connect() as conn:
            conn.execute("UPDATE tickets SET external_system = ?, sync_error = ?, delivery_unknown = ?, "
                         "updated = ? WHERE id = ?", (provider.id, msg, int(unknown), _now(), ticket_id))
        return {"sync_error": msg, "delivery_unknown": unknown}
    with _lock, _connect() as conn:
        conn.execute("UPDATE tickets SET external_system = ?, external_ref = ?, external_url = ?, external_status = ?, "
                     "last_comment = '', sync_error = NULL, delivery_unknown = 0, updated = ? WHERE id = ?",
                     (provider.id, out["ref"], out.get("url", ""), out.get("status", ""), _now(), ticket_id))
    return out


def create_ticket(title: str, summary: str, *, category: str = "incident", priority: str = "P3",
                  task_id: str | None = None, work_notes: str = "", backend: str | None = None) -> dict:
    """Record the ticket here and raise it on the ITSM platform when one is ready.

    Returns {"id", "ref", "local_ref", "priority", "category"} plus {"system", "external_ref", "url", "status"} when the
    platform took it, or {"sync_error"} when it could not (then it is sent automatically later)."""
    from connectors.itsm import safe_text
    title, summary, work_notes = safe_text(title, 120), safe_text(summary, 3000), safe_text(work_notes, 4000)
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
            if "description_verified" in sent:
                out["description_verified"] = sent["description_verified"]
                out["priority"] = sent.get("priority") or priority
        else:
            out.update(sync_error=sent["sync_error"], delivery_unknown=sent["delivery_unknown"])
    return out


def sync_pending() -> int:
    """Send tickets that could not reach their platform yet. Returns how many went through."""
    with _lock, _connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT id, external_system FROM tickets WHERE external_system IS NOT NULL "
                                               "AND (external_ref IS NULL OR external_ref = '') AND status = 'open' AND delivery_unknown = 0 AND requester = ?", (getpass.getuser(),))]
    from safety.policy import is_read_only
    if is_read_only():
        return 0
    done = 0
    for r in rows:
        p = _provider(r["external_system"])
        if p is not None and _send(r["id"], p).get("ref"):
            done += 1
    return done


def open_followup(ref: str) -> str | None:
    """Include queued and unconfirmed submissions in the duplicate check."""
    prefix = f"Follow-up to {ref} — "
    with _lock, _connect() as conn:
        row = conn.execute("SELECT id,external_ref FROM tickets WHERE requester=? AND external_system='servicenow' "
                           "AND status NOT IN ('resolved','closed') AND substr(title,1,?)=? ORDER BY id DESC LIMIT 1",
                           (getpass.getuser(), len(prefix), prefix)).fetchone()
    return (row["external_ref"] or ticket_ref(row["id"])) if row else None


def open_external() -> list[dict]:
    """Tickets that live on a platform and are not finished: the watcher checks these."""
    with _lock, _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM tickets WHERE external_ref IS NOT NULL AND external_ref != '' "
            "AND status NOT IN ('resolved', 'closed') AND requester = ? ORDER BY id DESC LIMIT 30",
            (getpass.getuser(),))]


def update_external(ticket_id: int, *, status: str, last_comment: str, resolved: bool = False) -> None:
    with _lock, _connect() as conn:
        conn.execute("UPDATE tickets SET external_status = ?, last_comment = ?, status = CASE WHEN ? THEN 'resolved' "
                     "ELSE status END, updated = ? WHERE id = ?", (status, last_comment, 1 if resolved else 0, _now(), ticket_id))


def add_work_note(ticket_id: int, note: str) -> None:
    with _lock, _connect() as conn:
        conn.execute("UPDATE tickets SET work_notes = COALESCE(work_notes, '') || ?, updated = ? WHERE id = ?",
                     (f"\n[{_now()}] {note[:1500]}", _now(), ticket_id))


def set_status(ticket_id: int, status: str, resolution: str = "", *, reuse_fix=False) -> bool:
    """A user-confirmed status edit on their own local ticket only."""
    from connectors.itsm import safe_text
    from safety.policy import is_read_only
    if is_read_only() or status not in ("open", "in_progress", "resolved", "closed"):
        return False
    note = safe_text(resolution.strip(), 1500) if status in ("resolved", "closed") else ""
    with _lock, _connect() as conn:
        return bool(conn.execute("UPDATE tickets SET status = ?, resolution = ?, reuse_fix = ?, updated = ? "
                                 "WHERE id = ? AND requester = ? AND external_system IS NULL",
                                 (status, note, int(bool(reuse_fix and note)), _now(), ticket_id, getpass.getuser())).rowcount)


def all_tickets(limit: int = 200) -> list[dict]:
    with _lock, _connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM tickets WHERE requester = ? ORDER BY id DESC LIMIT ?",
                                             (getpass.getuser(), limit))]


def _parse_ref(ticket: str) -> int | None:
    match = re.fullmatch(r"ITB-(\d{1,14})", str(ticket).strip(), re.I)
    return int(match.group(1)) if match else None


def _find(ticket: str) -> dict | None:
    text = str(ticket or "").strip()
    local_id = _parse_ref(text)
    if not text:
        return None
    with _lock, _connect() as conn:
        if local_id is None:
            row = conn.execute("SELECT * FROM tickets WHERE UPPER(external_ref) = ? AND requester = ?",
                               (text.upper(), getpass.getuser())).fetchone()
        else:
            row = conn.execute("SELECT * FROM tickets WHERE id = ? AND requester = ?",
                               (local_id, getpass.getuser())).fetchone()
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
    elif row.get("delivery_unknown"):
        out["note"] = "Delivery unconfirmed. Check the portal before trying again."
    elif row.get("sync_error"):
        out["note"] = "not on the IT platform yet (it will be sent automatically)"
    return out


@tool("it_request", R0, "List this user's recent local and connected tickets, including resolutions.",
      params=(Param("status", "str", "filter by status", choices=("all", "open", "resolved"), required=False),
              Param("scope", "str", "ticket source or record type",
                    choices=("all", "servicenow", "incidents", "requests", "items"), required=False),
              Param("offset", "int", "number of matches to skip", required=False)))
def list_my_tickets(status: str = "all", scope: str = "all", offset: int = 0) -> dict:
    import hub
    live = hub.refresh() if scope == "all" else hub.refresh(source="servicenow")
    rows = hub.history(live)
    if scope != "all":
        prefixes = {"incidents": ("INC",), "requests": ("REQ", "RITM"), "items": ("RITM",)}
        rows = [r for r in rows if r["source"] == "servicenow" and
                r["ref"].startswith(prefixes.get(scope, ("INC", "REQ", "RITM")))]
    if status == "open":
        rows = [r for r in rows if r["group"] in ("Open", "Needs reply")]
    elif status == "resolved":
        rows = [r for r in rows if r["group"] == "Resolved"]
    out = {"ok": True, "count": len(rows), "tickets": [],
           "unavailable": [hub.NAMES[k] for k, v in live.items() if v["failed"]]}
    if scope != "all" and "servicenow" not in live:
        out["unavailable"].append("ServiceNow")
    for batch in live.values():
        out["unavailable"].extend("ServiceNow " + name for name in batch.get("missing", []))
    offset = max(0, offset)
    for row in rows[offset:offset + 8]:
        item = {k: row[k] for k in ("ref", "status", "priority")}
        item.update(title=row["title"][:110], created=row["created"][:16].replace("T", " "),
                    system=hub.NAMES[row["source"]])
        if row["origin"] in ("Saved copy", "Delivery pending", "Check delivery"):
            item["status"] += " (" + row["origin"] + ")"
        out["tickets"].append(item)
        if len(json.dumps(out)) > 1450:
            out["tickets"].pop()
            break
    return out


@tool("it_request", R0, "Status, description and details of one ITB ticket, ServiceNow INC, REQ, RITM or a Jira "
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
                    "priority": live.get("priority", ""), "created": live.get("created", ""), "system": p.name,
                    "url": live.get("url", ""), "description": live.get("description", ""),
                    "assigned_to": live.get("assigned_to", ""), "resolved": live.get("resolved", False),
                    "resolution": live.get("resolution", ""), "comments": [c for c in live.get("comments") or [] if not c.get("mine")][-3:]}
        if _parse_ref(ticket) is None:
            return {"ok": False, "error": "Give a ticket reference such as ITB-0003, INC0010023 or IT-12"}
        return {"ok": False, "error": f"No ticket {str(ticket).strip().upper()}"}
    live = _live(row)
    out = {"ok": True, **_shown(row, live), "title": row["title"], "category": row["category"],
           "summary": (row["summary"] or "")[:500]}
    if row.get("resolution"):
        out["resolution"] = row["resolution"]
    if not live and row.get("external_ref"):
        out["note"] = "Showing a saved copy. I couldn't check the latest status."
    if live:
        if row.get("external_system") == "servicenow":
            out.update({key: live[key] for key in ("title", "description", "resolved", "priority", "url", "resolution")
                        if key in live})
        out["comments"] = [c for c in live.get("comments") or [] if not c.get("mine")][-3:]
        if live.get("assigned_to"):
            out["assigned_to"] = live["assigned_to"]
        if live.get("resolution"):
            out["resolution"] = live["resolution"]
    if row.get("external_system") == "servicenow" and not out.get("description") and row.get("summary"):
        from safety.redact import redact
        out["description"] = redact(row["summary"])[0]
        out["local_description"] = True
    return out


@tool("it_request", R1, "Raise a ticket for the IT team (for things IT staff must do, or when nothing else worked).",
      params=(Param("title", "str", "short title", max_len=120),
              Param("summary", "str", "what is needed and what was already tried", max_len=800),
              Param("category", "str", "request type", choices=CATEGORIES, required=False),
              Param("backend", "str", "destination", choices=("local", "servicenow", "jira"), required=False),
              Param("work_notes", "str", "checks and findings", max_len=1200, required=False),
              Param("priority", "str", "P1 team blocked or security emergency, P2 one person cannot work, "
                                       "P3 normal, P4 question", choices=PRIORITIES, required=False)),
      change_note="A ticket is created for the IT team (in your organisation's IT platform when it is connected), "
                  "with the text shown.",
      summary="Raise a ticket: {title}")
def raise_ticket(title: str, summary: str, priority: str = "P3", category: str = "incident",
                 backend: str = "", work_notes: str = "", *, task_id: str | None = None) -> dict:
    if backend and backend != getattr(_provider(), "id", "local"):
        return {"ok": False, "error": "The ticket destination changed. Please review the ticket again."}
    t = create_ticket(title, summary, priority=priority or "P3", category=category, backend=backend,
                      work_notes=work_notes, task_id=task_id)
    return {"ok": True, **{k: t[k] for k in ("ref", "local_ref", "priority", "system", "url", "sync_error",
                                            "delivery_unknown", "description_verified") if k in t}}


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
        if row.get("external_ref"):
            p, ref = _provider(row["external_system"]), row["external_ref"]
            if p is None:
                return {"ok": False, "error": "The ticket service is disconnected. Your comment was not sent."}
        elif row.get("external_system"):
            return {"ok": False, "error": "Wait for delivery before commenting."}
    else:
        p = itsm.owner_of(ticket)
        if p is None:
            return {"ok": False, "error": f"No ticket {ref}"}
    comment = itsm.safe_text(comment, 1500)
    if p is None:
        add_work_note(row["id"], f"User: {comment}")
        return {"ok": True, "ref": ticket_ref(row["id"]), "note": "added to the ticket here"}
    try:
        p.comment(ref, comment)
    except Exception as e:
        return {"ok": False, "error": str(e)[:250]}
    if row:
        add_work_note(row["id"], f"User: {comment}")
    return {"ok": True, "ref": ref, "system": p.name}
