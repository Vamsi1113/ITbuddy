"""ServiceNow connector: read incidents, requests and requested items. Raise incidents and add approved replies.

Credentials come from the .env file, never from config.yaml or code:
    SERVICENOW_INSTANCE   the instance name, for example dev12345 (from dev12345.service-now.com)
    SERVICENOW_USER       a dedicated service account (on a free developer instance: admin works)
    SERVICENOW_PASSWORD   its password
    SERVICENOW_CLIENT_ID / SERVICENOW_CLIENT_SECRET   optional: use OAuth (Application Registry) instead of basic auth

Free: a Personal Developer Instance from developer.servicenow.com (it sleeps when unused; wake it on that site).
Creating an incident or adding a comment is R1 (the user approves); reading is R0.
The user's comment goes to the customer-visible "comments" journal; Tobi's diagnostics go to "work_notes" (IT only).
"""
from __future__ import annotations

import os
import re
import time

from connectors import itsm
from connectors.base import ensure, guard
from safety.redact import redact
from tools.registry import R0, R1, Param, tool

_INSTANCE = re.compile(r"[a-z0-9-]{3,40}")
_REF = re.compile(r"(?:INC|RITM|REQ)\d{5,10}", re.IGNORECASE)
# P1..P4 -> (impact, urgency): ServiceNow works the priority out of these two (1/1 = 1 Critical ... 2/3 = 4 Low)
_IMPACT_URGENCY = {"P1": ("1", "1"), "P2": ("1", "2"), "P3": ("2", "2"), "P4": ("2", "3")}
_CATEGORY = {"software_request": "software", "hardware_request": "hardware", "access_request": "inquiry",
             "question": "inquiry", "security": "inquiry", "service_request": "inquiry", "incident": ""}
_TABLES = {"INC": ("incident", "caller_id"), "REQ": ("sc_request", "requested_for"),
           "RITM": ("sc_req_item", "requested_for")}
_RESOLVED = {"resolved", "closed", "closed complete", "closed incomplete", "closed skipped", "canceled",
             "cancelled", "closed cancelled", "closed rejected", "rejected", "complete", "completed",
             "closed canceled", "declined", "denied", "fulfilled", "done"}


def _kind(ref):
    number = str(ref).strip().upper()
    if not _REF.fullmatch(number):
        raise itsm.ItsmError("Use an INC, REQ or RITM number.")
    return next(prefix for prefix in _TABLES if number.startswith(prefix))


def _instance() -> str:
    instance = os.environ.get("SERVICENOW_INSTANCE", "").strip().lower()
    instance = re.sub(r"^https?://", "", instance).split("/")[0].replace(".service-now.com", "")
    if not _INSTANCE.fullmatch(instance):
        raise itsm.ItsmError("SERVICENOW_INSTANCE must be just the instance name, for example dev12345")
    return instance


def _base() -> str:
    return f"https://{_instance()}.service-now.com"


_oauth: dict = {}


def _auth() -> dict:
    """requests keyword arguments that sign the call in: OAuth bearer token when a client id is set, else basic auth."""
    user, password = os.environ.get("SERVICENOW_USER", ""), os.environ.get("SERVICENOW_PASSWORD", "")
    cid, secret = os.environ.get("SERVICENOW_CLIENT_ID"), os.environ.get("SERVICENOW_CLIENT_SECRET")
    if not (cid and secret):
        return {"auth": (user, password)}
    if not _oauth.get("token") or time.time() > _oauth.get("until", 0):
        r = itsm.call("POST", f"{_base()}/oauth_token.do", what="ServiceNow sign-in",
                      data={"grant_type": "password", "client_id": cid, "client_secret": secret,
                            "username": user, "password": password})
        j = r.json()
        _oauth.update(token=j["access_token"], until=time.time() + int(j.get("expires_in", 1800)) - 60)
    return {"headers": {"Authorization": f"Bearer {_oauth['token']}"}}


def _api(method: str, path: str, **kw) -> dict:
    auth = _auth()
    headers = {"Accept": "application/json", **auth.pop("headers", {}), **kw.pop("headers", {})}
    r = itsm.call(method, f"{_base()}{path}", what="ServiceNow", headers=headers, **auth, **kw)
    return r.json() if r.content else {}


_users: dict = {}


def _caller_id(email: str = "") -> str:
    """Fail closed, including when a service account can read other callers' incidents."""
    email = (email or itsm.requester_email()).strip()
    if not re.fullmatch(r"[^@\s^=]+@[^@\s^=]+", email) or "javascript:" in email.lower():
        raise itsm.ItsmError("Set TICKET_REQUESTER_EMAIL to your ServiceNow email.")
    key = (_instance(), email.casefold())
    if key not in _users:
        rows = _api("GET", "/api/now/table/sys_user", params={"sysparm_query": f"email={email}",
                    "sysparm_fields": "sys_id,email", "sysparm_limit": 2}).get("result") or []
        if (len(rows) != 1 or not re.fullmatch(r"[\w-]+", rows[0].get("sys_id") or "")
                or (rows[0].get("email") or "").casefold() != email.casefold()):
            raise itsm.ItsmError("ServiceNow could not confirm your requester email.")
        _users[key] = rows[0]["sys_id"]
    return _users[key]


def _value(v) -> str:
    """A field as text: display_value=all returns {"value", "display_value"}; plain calls return the value itself."""
    if isinstance(v, dict):
        return str(v.get("display_value") or v.get("value") or "")
    return str(v or "")


def _raw(value):
    return str(value.get("value") or "") if isinstance(value, dict) else str(value or "")


class ServiceNow:
    id, name, connector = "servicenow", "ServiceNow", "servicenow"

    @staticmethod
    def owns(ref: str) -> bool:
        return bool(_REF.fullmatch(str(ref or "").strip()))

    def url(self, sys_id: str, kind="INC") -> str:
        return f"{_base()}/nav_to.do?uri={_TABLES[kind][0]}.do?sys_id={sys_id}"

    def create(self, title: str, description: str, priority: str = "P3", category: str = "incident",
               requester: str = "", work_notes: str = "") -> dict:
        impact, urgency = _IMPACT_URGENCY.get(priority, ("2", "2"))
        body = {"short_description": itsm.safe_text(title, 160), "description": itsm.safe_text(description, 4000),
                "impact": impact, "urgency": urgency, "contact_type": "self-service"}
        if _CATEGORY.get(category):
            body["category"] = _CATEGORY[category]
        caller = _caller_id(requester)
        body["caller_id"] = caller
        if work_notes:
            body["work_notes"] = itsm.safe_text(f"Diagnostic checks\n{work_notes}", 6000)
        rec = _api("POST", "/api/now/table/incident", params={"sysparm_display_value": "true"}, json=body).get("result") or {}
        number = _value(rec.get("number"))
        if not self.owns(number) or not number.startswith("INC"):
            raise itsm.DeliveryUnknown("ServiceNow did not return an incident number")
        sid = _value(rec.get("sys_id"))
        result = {"ref": number, "url": self.url(sid), "status": _value(rec.get("state")) or "New",
                  "priority": _value(rec.get("priority")), "description_verified": False}
        # The POST succeeded. A field ACL or a read failure must never trigger another incident.
        try:
            saved = self._record(number)
            if _raw(saved["sys_id"]) != sid:
                return result
            approved = body["description"]
            if approved and "description" in saved and not _raw(saved["description"]).strip():
                # Some instances ignore description at insert. Only complete our own newly created,
                # verified, blank record with exactly the approved text. Never replace existing content.
                _api("PATCH", f"/api/now/table/incident/{sid}", json={"description": approved})
                saved = self._record(number)
            result["description_verified"] = (_raw(saved["sys_id"]) == sid and
                                              _raw(saved.get("description")).split() == approved.split())
            result["priority"] = _value(saved.get("priority")) or result["priority"]
        except Exception:
            pass
        return result

    def _read(self, kind, caller, offset, limit, *, number="", active_only=False):
        table, owner = _TABLES[kind]
        fields = f"sys_id,{owner},number,short_description,state,active,priority,sys_created_on,sys_updated_on,close_notes,approval"
        if kind == "REQ":
            fields += ",request_state"
        if number:
            fields += ",description,assigned_to"
        scope = f"{owner}={caller}"
        condition = f"^number={number}" if number else ("^active=true" if active_only else "")
        query = scope + condition
        if kind == "RITM":
            # Only an explicitly empty item owner can inherit the parent request's requester.
            fields += ",request.requested_for,cat_item"
            query += f"^NQrequested_forISEMPTY^request.requested_for={caller}" + condition
        if not number:
            query += "^ORDERBYDESCsys_updated_on^ORDERBYsys_id"
        rows = _api("GET", "/api/now/table/" + table, params={
            "sysparm_query": query, "sysparm_fields": fields, "sysparm_display_value": "all",
            "sysparm_offset": offset, "sysparm_limit": limit}).get("result")
        if not isinstance(rows, list) or len(rows) > limit:
            raise itsm.ItsmError("Could not verify the ServiceNow response.")
        for row in rows:
            uid = _raw(row.get(owner))
            if kind == "RITM" and not uid and owner in row:
                direct = row[owner]
                if (direct.get("value") if isinstance(direct, dict) else direct) == "":
                    uid = _raw(row.get("request.requested_for"))
            ref = _raw(row.get("number")).upper()
            if uid != caller or _kind(ref) != kind or (number and ref != number):
                raise itsm.ItsmError("Could not verify the ServiceNow ticket for your account.")
        return rows

    def _record(self, ref: str) -> dict:
        kind = _kind(ref)
        number = ref.strip().upper()
        rows = self._read(kind, _caller_id(), 0, 1, number=number)
        if not rows or not re.fullmatch(r"[\w-]+", _raw(rows[0].get("sys_id"))):
            raise itsm.ItsmError(f"I couldn’t find {number} for your ServiceNow account.")
        return rows[0]

    def _comments(self, sys_id: str) -> list[dict]:
        """Customer-visible comments, oldest first. Needs read access to sys_journal_field (admin on a developer instance)."""
        try:
            rows = _api("GET", "/api/now/table/sys_journal_field", params={
                "sysparm_query": f"element_id={sys_id}^element=comments^ORDERBYDESCsys_created_on^ORDERBYDESCsys_id",
                "sysparm_fields": "value,sys_created_on,sys_created_by", "sysparm_limit": 50}).get("result") or []
        except itsm.ItsmError:
            return []
        me = os.environ.get("SERVICENOW_USER", "").lower()
        return [{"by": r.get("sys_created_by") or "IT", "at": r.get("sys_created_on", ""),
                 "text": redact(r.get("value") or "")[0],
                 "mine": (r.get("sys_created_by") or "").lower() == me} for r in reversed(rows)]

    def _summary(self, row, kind):
        state = (row.get("request_state") if kind == "REQ" else None) or row.get("state")
        # A request can retain its approval after the underlying task has closed.
        if _value(row.get("state")).casefold() in _RESOLVED:
            state = row["state"]
        status = _value(state)
        decision = _value(row.get("approval")).casefold()
        if status.casefold() in {"new", "open", "requested", "pending approval", "awaiting approval", "approved"}:
            if decision in {"approved", "rejected", "denied", "declined"}:
                status = decision.capitalize()
        closed = (status.casefold() in _RESOLVED or _raw(state).replace("_", " ").lower() in _RESOLVED
                  or _raw(row.get("active")).lower() in ("false", "0")
                  or (kind == "INC" and _raw(state) in ("6", "7")))
        return {"ref": _raw(row["number"]).upper(),
                "title": itsm.safe_text(_value(row.get("short_description")) or _value(row.get("cat_item")), 250),
                "status": status, "resolved": closed, "created": _raw(row.get("sys_created_on")),
                "updated": _raw(row.get("sys_updated_on")), "priority": _value(row.get("priority")),
                "resolution": itsm.safe_text(_value(row.get("close_notes")), 1500),
                "url": self.url(_raw(row.get("sys_id")), kind)}

    def get(self, ref: str) -> dict:
        rec = self._record(ref)
        body = _raw(rec.get("description"))
        return {**self._summary(rec, _kind(ref)), "assigned_to": _value(rec.get("assigned_to")),
                "description": redact(body)[0],
                "comments": self._comments(_raw(rec["sys_id"]))}

    def comment(self, ref: str, text: str) -> dict:
        sys_id = _raw(self._record(ref)["sys_id"])
        table = _TABLES[_kind(ref)][0]
        _api("PATCH", f"/api/now/table/{table}/{sys_id}", json={"comments": itsm.safe_text(text, 3000)})
        return {"ok": True}

    def list_open(self) -> list[dict]:
        return [self._summary(r, "INC") for r in self._read("INC", _caller_id(), 0, 10, active_only=True)]

    def _history(self, kind, caller, limit):
        records = {}
        offset = 0
        while limit is None or offset < limit:
            size = 100 if limit is None else min(100, limit - offset)
            page = self._read(kind, caller, offset, size)
            before = len(records)
            for rec in page:
                item = self._summary(rec, kind)
                records.setdefault(item["ref"], item)
            if len(page) < size:
                break
            if len(records) == before:
                raise itsm.ItsmError("ServiceNow repeated a page of results.")
            offset += size
        return list(records.values())

    def list_history(self, limit=None, *, unavailable=None) -> list[dict]:
        caller, rows = _caller_id(), []
        for kind in _TABLES:
            try:
                rows.extend(self._history(kind, caller, limit))
            except itsm.ItsmError:
                if unavailable is None:
                    raise
                unavailable.append(kind)
        if unavailable and len(unavailable) == len(_TABLES):
            raise itsm.ItsmError("I couldn’t refresh ServiceNow.")
        return sorted(rows, key=lambda r: (r["updated"], r["ref"]), reverse=True)[:limit]


PROVIDER = ServiceNow()
itsm.register(PROVIDER)


def _safe(fn):
    def run(*a, **k):
        try:
            return fn(*a, **k)
        except itsm.ItsmError as e:
            return {"ok": False, "error": str(e)[:250]}
    run.__name__ = fn.__name__
    run.__doc__ = fn.__doc__
    return run


# ---------------------------------------------------------------------------------------------------------------------
# Tools (Autopilot can use these directly; the ticket desk uses the provider through tools/tickets.py)
# ---------------------------------------------------------------------------------------------------------------------
@guard("servicenow_create_incident")
def _guard_create(args: dict) -> None:
    if not str(args.get("short_description", "")).strip() or len(str(args["short_description"])) > 160:
        raise ValueError("short_description must be 1 to 160 characters")
    if len(str(args.get("description", ""))) > 2000:
        raise ValueError("description is longer than 2000 characters")


@tool("servicenow", R1, "Create an incident in ServiceNow for the IT team.",
      params=(Param("short_description", "str", "one-line title", max_len=160),
              Param("description", "str", "details and what was already tried", max_len=2000, required=False),
              Param("urgency", "str", "1 high, 2 medium, 3 low", choices=("1", "2", "3"), required=False)),
      change_note="An incident is created in ServiceNow for you, with the text shown.",
      summary="Create a ServiceNow incident: {short_description}")
@_safe
def servicenow_create_incident(short_description: str, description: str = "", urgency: str = "3") -> dict:
    if (e := ensure("servicenow")):
        return e
    from tools import tickets
    priority = {"1": "P2", "2": "P3", "3": "P4"}.get(urgency or "3", "P3")
    t = tickets.create_ticket(short_description, description or short_description, priority=priority, backend="servicenow")
    return {"ok": True, "number": t.get("external_ref"), "url": t.get("url"), "state": t.get("status"),
            **({"error": t["sync_error"]} if t.get("sync_error") else {})}


@tool("servicenow", R0, "Look up a ServiceNow INC, REQ or RITM by number, including its description, "
                        "status, assignment and latest public comments.",
      params=(Param("incident", "str", "incident number", max_len=20),))
@_safe
def servicenow_get_incident(incident: str) -> dict:
    if (e := ensure("servicenow")):
        return e
    if not PROVIDER.owns(incident):
        return {"ok": False, "error": "An incident number looks like INC0010023"}
    live = PROVIDER.get(incident)
    live["comments"] = live["comments"][-3:]
    return {"ok": True, "incident": live}


@tool("servicenow", R0, "List the user's open ServiceNow incidents.")
@_safe
def servicenow_recent_incidents() -> dict:
    if (e := ensure("servicenow")):
        return e
    return {"ok": True, "incidents": PROVIDER.list_open()}
