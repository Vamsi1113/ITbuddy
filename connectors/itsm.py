"""Where tickets go: the IT service management (ITSM) platform the organisation uses.

Tobi always keeps its own record of a ticket (tools/tickets.py, so nothing is lost when a platform is down) and, when
an ITSM connector is ready, raises the same ticket there:

    ServiceNow                    connectors/servicenow.py   (free Personal Developer Instance works)
    Jira Service Management       connectors/jira_sm.py      (free plan: up to 3 agents, no time limit)

config.yaml `tickets.backend` picks one ("auto" = the first ready one in `tickets.order`, else only the built-in desk).
Every provider answers the same six calls, so the agents never care which platform is behind a ticket:

    create(title, description, priority, category, requester, work_notes) -> {"ref", "url", "status"}
    get(ref)          -> {"ref", "title", "status", "priority", "updated", "url", "resolved", "comments": [...]}
    comment(ref, text) -> {"ok": True}
    list_history(limit) -> recent requests owned by this user, including closed tickets
    list_open()       -> [{"ref", "title", "status", "priority", "url"}]
    owns(ref)         -> True when the reference looks like one of this platform's tickets

The Watcher polls the open tickets every few minutes and tells the user in the chat when IT changes the status or
writes a comment, so they never have to ask "any news on my ticket?".
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
import time
from typing import Callable

import requests

from appconfig import cfg
from connectors.base import CONNECTORS

log = logging.getLogger("itsm")


class ItsmError(Exception):
    """The platform answered with an error, or could not be reached. The message is safe to show the user."""


class DeliveryUnknown(ItsmError):
    """A write may have reached the provider. Do not replay it automatically."""


PROVIDERS: dict = {}


def register(provider) -> None:
    PROVIDERS[provider.id] = provider


def ready(provider_id: str) -> bool:
    p = PROVIDERS.get(provider_id)
    return bool(p) and CONNECTORS[p.connector].status() == "ready"


def active():
    """The provider new tickets go to, or None (then only the built-in ticket desk is used)."""
    want = str(cfg("tickets", "backend", default="auto") or "auto").strip().lower()
    if want == "local":
        return None
    order = [want] if want != "auto" else list(cfg("tickets", "order", default=["servicenow", "jira"]) or [])
    for pid in order:
        if ready(pid):
            return PROVIDERS[pid]
    return None


def owner_of(ref: str):
    """The ready provider whose ticket numbers look like `ref` (INC0010023 is ServiceNow, IT-12 is Jira)."""
    if str(cfg("tickets", "backend", default="auto")).strip().lower() == "local":
        return None
    for p in PROVIDERS.values():
        if ready(p.id) and p.owns(ref):
            return p
    return None


def call(method: str, url: str, *, what: str, **kw) -> requests.Response:
    """Only retry safe reads. Retrying a timed-out POST can duplicate a request or reply."""
    retry = method.upper() == "GET"
    timeout = kw.pop("timeout", 9)
    for attempt in range(2):
        try:
            r = requests.request(method, url, timeout=timeout, **kw)
        except requests.RequestException as e:
            if retry and attempt == 0:
                time.sleep(1.5)
                continue
            if not retry and not isinstance(e, requests.ConnectTimeout):
                raise DeliveryUnknown(f"Could not confirm delivery to {what}. Check the portal before retrying.") from e
            raise ItsmError(f"Could not reach {what} ({type(e).__name__})") from e
        if retry and r.status_code in (429, 502, 503, 504) and attempt == 0:
            time.sleep(min(float(r.headers.get("Retry-After") or 2), 10))
            continue
        if r.status_code in (401, 403):
            raise ItsmError(f"{what} refused the sign-in ({r.status_code}). Check the account and password/token in .env.")
        if not retry and (r.status_code >= 500 or r.status_code == 408):
            raise DeliveryUnknown(f"Could not confirm delivery to {what}. Check the portal before retrying.")
        if r.status_code >= 400:
            raise ItsmError(f"{what} said {r.status_code}: {_short_error(r)}")
        return r
    raise ItsmError(f"{what} did not answer")


def _short_error(r: requests.Response) -> str:
    try:
        j = r.json()
    except ValueError:
        return r.text[:160]
    err = j.get("error") if isinstance(j, dict) else None
    if isinstance(err, dict):
        return str(err.get("message") or err.get("detail") or err)[:160]
    if isinstance(j, dict) and j.get("errorMessage"):
        return str(j["errorMessage"])[:160]
    if isinstance(j, dict) and j.get("errorMessages"):
        return "; ".join(map(str, j["errorMessages"]))[:160]
    return str(j)[:160]


def safe_text(text: str, limit: int) -> str:
    """Secrets (passwords, keys, tokens) are removed before anything leaves the computer."""
    from safety.redact import redact
    return redact(str(text or ""))[0][:limit]


_upn_cache: dict = {}


def requester_email() -> str:
    """Who the ticket is for: TICKET_REQUESTER_EMAIL, config tickets.requester_email, else the Windows sign-in (UPN)."""
    configured = os.environ.get("TICKET_REQUESTER_EMAIL") or cfg("tickets", "requester_email", default="") or ""
    if configured:
        return str(configured).strip()
    if "upn" not in _upn_cache:
        try:
            out = subprocess.run(["whoami", "/upn"], capture_output=True, text=True, timeout=5,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        except Exception:
            out = ""
        _upn_cache["upn"] = out if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", out) else ""
    return _upn_cache["upn"]


# ---------------------------------------------------------------------------------------------------------------------
# Live updates: tell the user when IT moves their ticket or writes to them
# ---------------------------------------------------------------------------------------------------------------------
def comment_key(c: dict) -> str:
    import hashlib
    # Use a fingerprint instead of storing excerpts of customer comments in chat state.
    data = str(c.get("text") or "").encode("utf-8")
    return f"{c.get('at')}|{hashlib.sha256(data).hexdigest()[:20]}"


def describe_change(ref: str, system: str, old_status: str, live: dict, new_comments: list) -> str:
    parts = [f"🔔 Update on your ticket **{ref}** ({system})"]
    from agent.ticket_followup import explain, literal
    if live.get("title"):
        parts.append(re.sub(r"[^\w .,'’()&+-]", " ", safe_text(live["title"], 110)))
    if live.get("status") and live["status"] != old_status:
        parts.append(f"Status is now **{live['status']}**" + (f" (was {old_status})" if old_status else "") + ".")
    for c in new_comments[-2:]:
        who = c.get("by") or "IT"
        parts.append(literal(f"{who} wrote: {str(c.get('text') or '').strip()[:300]}"))
    if live.get("resolution"):
        parts.append("IT’s note\n" + literal(live["resolution"]))
    if system == "ServiceNow":
        parts.append(explain(live))
    elif live.get("resolved"):
        parts.append("Could you try the original task again and let me know if it works?")
    elif new_comments:
        parts.append("Want to answer? Just tell me and I'll add it to the ticket.")
    return "\n".join(parts)


class Watcher:
    """Checks the open tickets every `tickets.watch_seconds` and calls notify(text) for each change."""

    def __init__(self, notify: Callable[[str], None], *, on_ticket=None) -> None:
        self.notify = notify
        self.on_ticket = on_ticket
        self._viewed = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def track(self, ref, status, last_comment=None):
        """Also follow up to ten open ServiceNow records viewed in this desktop session."""
        if not re.fullmatch(r"(?:INC|RITM|REQ)\d{5,10}", ref) or not status:
            return
        with self._lock:
            self._viewed.setdefault(ref, dict(external_ref=ref, external_system="servicenow", external_status=status,
                                              last_comment=last_comment))
            if len(self._viewed) > 10:
                del self._viewed[next(iter(self._viewed))]

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, daemon=True, name="itb-ticket-watch")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        self._stop.wait(20)                       # let the app start first
        while not self._stop.is_set():
            try:
                for text in self.check():
                    self.notify(text)
            except Exception:
                log.exception("ticket watch failed")
            self._stop.wait(max(30.0, float(cfg("tickets", "watch_seconds", default=120))))

    def check(self) -> list[str]:
        """One round: send tickets that could not reach the platform yet, then look for news on the open ones."""
        from tools import tickets
        out = []
        if str(cfg("tickets", "backend", default="auto")).strip().lower() == "local":
            return []
        tickets.sync_pending()
        rows = tickets.open_external()
        with self._lock:
            for row in rows:
                self._viewed.pop(row["external_ref"], None)
            rows.extend(list(self._viewed.values()))
        for row in rows:
            if self._stop.is_set():
                break
            p = PROVIDERS.get(row["external_system"])
            if p is None or not ready(p.id):
                continue
            try:
                live = p.get(row["external_ref"])
            except ItsmError as e:
                log.info("could not check %s: %s", row["external_ref"], e)
                continue
            seen = row.get("last_comment")             # None: never looked at (do not replay its history)
            theirs = [c for c in live.get("comments") or [] if not c.get("mine")]
            new = []
            if theirs:
                keys = [comment_key(c) for c in theirs]
                legacy = [f"{c.get('at')}|{str(c.get('text') or '')[:40]}" for c in theirs]
                if seen is None:
                    new = []
                elif seen in keys:
                    new = theirs[keys.index(seen) + 1:]
                elif seen in legacy:
                    new = theirs[legacy.index(seen) + 1:]
                else:
                    new = theirs
                last_key = keys[-1]
            else:
                last_key = seen or ""
            changed = live.get("status") and live["status"] != (row.get("external_status") or "")
            ref = row["external_ref"]
            if not live.get("title"):
                live["title"] = row.get("title", "")
            old = row.get("external_status") or ""
            closed = bool(live.get("resolved"))
            if "id" in row:
                tickets.update_external(row["id"], status=live.get("status") or old,
                                        last_comment=last_key, resolved=closed)
            else:
                with self._lock:
                    if closed:
                        self._viewed.pop(ref, None)
                    else:
                        row.update(external_status=live.get("status") or old, last_comment=last_key)
            if (changed and old) or new:
                message = describe_change(ref, p.name, old, live, new)
                if self.on_ticket and p.id == "servicenow":
                    self.on_ticket(message, {**live, "ref": ref})
                else:
                    out.append(message)
        return out
