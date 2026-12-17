"""Employee ticket history. Connected results and CSV imports stay in the current Hub session."""
from __future__ import annotations

import csv
import io
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from appconfig import cfg
from connectors import itsm, jira_sm, servicenow
from tools import tickets

NAMES = {"local": "Tobi", "jira": jira_sm.PROVIDER.name, "servicenow": servicenow.PROVIDER.name, "csv": "CSV"}
MAX_REMOTE = 250
MAX_CSV = 2 * 1024 * 1024


def sources():
    if str(cfg("tickets", "backend", default="auto")).strip().lower() == "local":
        return ()
    return tuple(pid for pid in ("jira", "servicenow") if itsm.ready(pid))


def _clean(row):
    fields = {"ref": 40, "title": 200, "status": 80, "priority": 40, "created": 48, "updated": 48,
              "resolution": 1500, "summary": 2000}
    out = {k: itsm.safe_text(str(row.get(k) or "").strip(), n) for k, n in fields.items()}
    out["ref"] = out["ref"].upper()
    out["status"] = out["status"] or "Unknown"
    out["resolved"] = bool(row.get("resolved"))
    return out


def _read(pid):
    provider = itsm.PROVIDERS[pid]
    missing = []
    rows = (provider.list_history(unavailable=missing) if pid == "servicenow"
            else provider.list_history(MAX_REMOTE))
    if any(not provider.owns(row.get("ref")) for row in rows):
        raise ValueError("Unexpected reference")
    return [_clean(r) for r in rows], missing


def refresh(previous=None, *, source=None):
    """Keep a failed source's last snapshot, labelled stale. Never reuse it for another source."""
    ids = [pid for pid in sources() if not source or pid == source]
    results = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        work = {pid: pool.submit(_read, pid) for pid in ids}
        for pid, future in work.items():
            try:
                rows, missing = future.result()
                results[pid] = {"rows": rows, "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                                "failed": False, "missing": missing,
                                "limited": pid != "servicenow" and len(rows) == MAX_REMOTE}
            except Exception:
                old = (previous or {}).get(pid, {})
                results[pid] = {**old, "rows": old.get("rows", []), "failed": True}
    return results


def bucket(row):
    status = row["status"].casefold().replace("_", " ").strip()
    if status in ("cancelled", "canceled", "declined", "rejected", "closed cancelled", "closed rejected",
                  "closed incomplete", "closed skipped"):
        return "Cancelled"
    if row.get("resolved") or status in ("resolved", "done", "closed", "complete", "completed", "fixed", "solved"):
        return "Resolved"
    if status in ("waiting for customer", "awaiting caller", "awaiting user info", "waiting for requester",
                  "awaiting customer", "awaiting user", "waiting on customer", "pending user", "needs your reply"):
        return "Needs reply"
    if status == "unknown":
        return "Unknown"
    return "Open"


def _when(row):
    for field in ("updated", "created"):
        try:
            stamp = datetime.fromisoformat(row[field])
            return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp()
        except (ValueError, OSError, OverflowError):
            continue
    return 0


def history(connected, imported=()):
    """One row per platform reference. Never confer action permissions through an imported record."""
    rows = {}
    for entry in imported:
        rows[entry["source"], entry["ref"]] = {**entry, "origin": "Imported"}
    for local in tickets.all_tickets(-1):
        pid = local.get("external_system") or "local"
        ref = local.get("external_ref") or tickets.ticket_ref(local["id"])
        row = _clean({**local, "ref": ref, "status": local.get("external_status") or local["status"]})
        origin = "Saved copy" if local.get("external_ref") else "Local"
        if local.get("sync_error"):
            origin = "Check delivery" if local.get("delivery_unknown") else "Delivery pending"
        rows[pid, row["ref"]] = {**row, "source": pid, "local_id": local["id"], "origin": origin,
                                 "reuse_fix": bool(local.get("reuse_fix")),
                                 "work_notes": itsm.safe_text(local["work_notes"], 4000)}
    for pid, batch in connected.items():
        for item in batch["rows"]:
            key = pid, item["ref"]
            old = rows.get(key, {})
            if old.get("origin") == "Imported":
                old = {}
            rows[key] = {**item, **old, **{k: v for k, v in item.items() if v or k in ("resolution", "resolved")},
                         "source": pid, "origin": "Last refresh" if batch["failed"] else "Connected"}
    for row in rows.values():
        row["group"] = bucket(row)
    return sorted(rows.values(), key=_when, reverse=True)


def parse_export(data: bytes, source: str) -> list[dict]:
    """Bounded UTF-8 CSV. Read only the display fields. Never load expressions, links or instructions."""
    if source not in ("jira", "servicenow", "csv") or len(data) > MAX_CSV:
        raise ValueError("Choose a CSV export of at most 2 MB.")
    try:
        contents = data.decode("utf-8-sig")
        delim = ";" if contents.partition("\n")[0].count(";") > contents.partition("\n")[0].count(",") else ","
        reader = csv.DictReader(io.StringIO(contents, newline=""), delimiter=delim, strict=True)
        names = {str(h).strip().lower().replace("_", " "): h for h in reader.fieldnames or ()}
        aliases = {"ref": ("ref", "number", "issue key", "key", "ticket", "id"),
                   "title": ("title", "short description", "summary", "subject"),
                   "status": ("status", "state"), "priority": ("priority",),
                   "created": ("created", "sys created on", "opened", "opened at"),
                   "updated": ("updated", "sys updated on", "last updated"),
                   "resolution": ("close notes", "resolution notes", "resolution", "solution")}
        columns = {k: next((names[n] for n in opts if n in names), "") for k, opts in aliases.items()}
        if not all(columns[k] for k in ("ref", "title", "status")):
            raise ValueError("Include a ticket reference, title and status. See the sample headings below.")
        rows = {}
        for i, line in enumerate(reader, start=2):
            if i > 2001:
                raise ValueError("Import at most 2,000 rows at a time.")
            row = _clean({k: line.get(col) for k, col in columns.items()})
            ref = row["ref"]
            if (not re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,39}", ref) or not row["title"]
                    or None in line or not (line.get(columns["status"]) or "").strip()
                    or len(line[columns["ref"]].strip()) > 40
                    or (source != "csv" and not itsm.PROVIDERS[source].owns(ref))):
                raise ValueError(f"Check reference, title and status in CSV row {i}.")
            if ref not in rows or _when(row) >= _when(rows[ref]):
                rows[ref] = {**row, "source": source}
        if not rows:
            raise ValueError("The export contains no tickets.")
        return list(rows.values())
    except (csv.Error, UnicodeError) as exc:
        raise ValueError("Use a valid UTF-8 CSV with commas or semicolons.") from exc


def recurring(rows):
    """Surface repeated symptoms from this person's history only, never imply a confirmed outage."""
    counts = {}
    for row in rows:
        if row["group"] == "Cancelled":
            continue
        for term, pattern in (("VPN", r"\bvpn\b"), ("Wi-Fi", r"\bwi[ -]?fi\b"), ("Teams", r"\bteams\b"),
                              ("printing", r"\bprint(?:er|ing)?\b"), ("Outlook", r"\boutlook\b")):
            if re.search(pattern, row["title"], re.I):
                counts[term] = counts.get(term, 0) + 1
    return [(key, n) for key, n in sorted(counts.items(), key=lambda x: -x[1]) if n >= 2]

def related(description, rows):
    """Find a matching current issue before creating duplicates, or a useful previously shared fix."""
    ignored = {"what", "this", "when", "with", "from", "have", "help", "does", "work", "working", "not",
               "the", "and", "error", "issue", "for", "need", "please", "unable", "still", "can", "cannot"}

    def words(text):
        return set(re.findall(r"[a-z0-9]{3,}", text.lower())) - ignored

    terms = words(description)
    candidates = []
    for row in rows:
        if row["origin"] == "Imported" or (row["group"] not in ("Needs reply", "Open") and not row.get("reuse_fix")):
            continue
        other = words(row["title"])
        matches = terms & other
        if matches and (len(matches) > 1 or len(other) == 1 or matches & {"vpn", "outlook", "teams", "printer", "wifi"}):
            candidates.append((len(matches) / len(terms | other), row))
    return [item for _, item in sorted(candidates, key=lambda pair: -pair[0])[:3]]
