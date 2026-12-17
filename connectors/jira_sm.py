"""Jira Service Management connector: the free ServiceNow alternative (free plan: up to 3 agents, no time limit).

Raise requests in the IT service desk, read their status and the agents' public replies, and add comments, through
the Service Desk REST API (/rest/servicedeskapi). Credentials come from the .env file:
    JIRA_SITE             your site, for example yourcompany.atlassian.net
    JIRA_EMAIL            the Atlassian account e-mail the API token belongs to
    JIRA_API_TOKEN        an API token from id.atlassian.com -> Security -> API tokens
    JIRA_SERVICE_DESK_ID  optional: which service desk (default: the first one, or connectors.jira.service_desk)
    JIRA_REQUEST_TYPE_ID  optional: which request type (default: one named like "Get IT help" / "Report a system problem")

Creating a request or adding a comment is R1 (the user approves); reading is R0.
"""
from __future__ import annotations

import os
import re

from appconfig import cfg
from connectors import itsm
from connectors.base import ensure
from tools.registry import R0, Param, tool

_KEY = re.compile(r"[A-Z][A-Z0-9]{1,9}-\d{1,7}")
_PRIORITY = {"P1": "Highest", "P2": "High", "P3": "Medium", "P4": "Low"}
# request types tried in this order when none is configured (names of the free IT service management template)
_TYPE_NAMES = ("get it help", "report a system problem", "technical support", "it help", "report an incident",
               "get help", "general request", "ask a question")
_RESOLVED = ("resolved", "closed", "done", "canceled", "cancelled", "declined", "completed")


def _site() -> str:
    site = re.sub(r"^https?://", "", os.environ.get("JIRA_SITE", "").strip()).split("/")[0].lower()
    if not re.fullmatch(r"[a-z0-9-]+\.(atlassian\.net|jira\.com)", site):
        raise itsm.ItsmError("JIRA_SITE must look like yourcompany.atlassian.net")
    return site


def _api(method: str, path: str, **kw) -> dict:
    headers = {"Accept": "application/json", "X-ExperimentalApi": "opt-in", **kw.pop("headers", {})}
    r = itsm.call(method, f"https://{_site()}{path}", what="Jira Service Management", headers=headers,
                  auth=(os.environ.get("JIRA_EMAIL", ""), os.environ.get("JIRA_API_TOKEN", "")), **kw)
    return r.json() if r.content else {}


_found: dict = {}


def _desk_id() -> str:
    want = os.environ.get("JIRA_SERVICE_DESK_ID") or str(cfg("connectors", "jira", "service_desk", default="") or "")
    if "desk" in _found:
        return _found["desk"]
    desks = _api("GET", "/rest/servicedeskapi/servicedesk", params={"limit": 50}).get("values") or []
    if not desks:
        raise itsm.ItsmError("This Jira site has no service desk project yet. Create one (IT service management template).")
    pick = next((d for d in desks if want and want.lower() in (str(d.get("id")), str(d.get("projectKey", "")).lower(),
                                                                str(d.get("projectName", "")).lower())), None)
    _found["desk"] = str((pick or desks[0])["id"])
    return _found["desk"]


def _request_type_id() -> str:
    if os.environ.get("JIRA_REQUEST_TYPE_ID"):
        return os.environ["JIRA_REQUEST_TYPE_ID"]
    if "type" in _found:
        return _found["type"]
    types = _api("GET", f"/rest/servicedeskapi/servicedesk/{_desk_id()}/requesttype", params={"limit": 100}).get("values") or []
    if not types:
        raise itsm.ItsmError("The service desk has no request types")
    wanted = str(cfg("connectors", "jira", "request_type", default="") or "").lower()
    by_name = {str(t.get("name", "")).lower(): str(t["id"]) for t in types}
    pick = by_name.get(wanted) or next((by_name[n] for n in _TYPE_NAMES if n in by_name), None) or str(types[0]["id"])
    _found["type"] = pick
    return pick


def _account() -> str:
    if "me" not in _found:
        _found["me"] = str(_api("GET", "/rest/api/3/myself").get("accountId") or "")
    return _found["me"]


class JiraServiceManagement:
    id, name, connector = "jira", "Jira Service Management", "jira"

    @staticmethod
    def owns(ref: str) -> bool:
        return bool(_KEY.fullmatch(str(ref or "").strip().upper())) and not str(ref).upper().startswith("ITB-")

    def create(self, title: str, description: str, priority: str = "P3", category: str = "incident",
               requester: str = "", work_notes: str = "") -> dict:
        text = itsm.safe_text(description, 6000)
        if work_notes:
            text += "\n\n----\nRaised by the Tobi IT assistant. What it found:\n" + itsm.safe_text(work_notes, 4000)
        body = {"serviceDeskId": _desk_id(), "requestTypeId": _request_type_id(),
                "requestFieldValues": {"summary": itsm.safe_text(title, 250), "description": text}}
        self._personal_account(requester)
        j = _api("POST", "/rest/servicedeskapi/request", json=body)
        key = j.get("issueKey")
        if not key:
            raise itsm.DeliveryUnknown("Jira did not return a request key")
        try:                                                # priority is not on every request form: set it on the issue
            _api("PUT", f"/rest/api/3/issue/{key}", json={"fields": {"priority": {"name": _PRIORITY.get(priority, "Medium")}}})
        except itsm.ItsmError:
            pass
        return {"ref": key, "url": (j.get("_links") or {}).get("web") or f"https://{_site()}/browse/{key}",
                "status": ((j.get("currentStatus") or {}).get("status")) or "Open", "priority": _PRIORITY.get(priority, "")}

    def get(self, ref: str) -> dict:
        key, j = self._owned_request(ref)
        fields = {f.get("fieldId"): f.get("value") for f in j.get("requestFieldValues") or []}
        status = ((j.get("currentStatus") or {}).get("status")) or ""
        comments = _api("GET", f"/rest/servicedeskapi/request/{key}/comment",
                        params={"public": "true", "internal": "false", "limit": 50}).get("values") or []
        me = _account()
        return {"ref": key, "title": str(fields.get("summary") or ""), "status": status, "priority": "",
                "updated": ((j.get("currentStatus") or {}).get("statusDate") or {}).get("iso8601", ""),
                "url": (j.get("_links") or {}).get("web") or f"https://{_site()}/browse/{key}",
                "resolved": self._finished(j), "comments": [
                    {"by": (c.get("author") or {}).get("displayName") or "IT", "at": (c.get("created") or {}).get("iso8601", ""),
                     "text": str(c.get("body") or ""), "mine": (c.get("author") or {}).get("accountId") == me}
                    for c in comments if c.get("public", True)]}

    def comment(self, ref: str, text: str) -> dict:
        key, _ = self._owned_request(ref)
        _api("POST", f"/rest/servicedeskapi/request/{key}/comment",
             json={"body": itsm.safe_text(text, 3000), "public": True})
        return {"ok": True}

    @staticmethod
    def _personal_account(requester=""):
        email = (requester or itsm.requester_email()).strip().casefold()
        if email and email != os.environ.get("JIRA_EMAIL", "").strip().casefold():
            raise itsm.ItsmError("Jira requires the requester's own account. Check JIRA_EMAIL and TICKET_REQUESTER_EMAIL.")

    def _owned_request(self, ref):
        self._personal_account()
        if not self.owns(ref):
            raise itsm.ItsmError("Invalid Jira reference.")
        key = ref.strip().upper()
        row = _api("GET", f"/rest/servicedeskapi/request/{key}", params={"expand": "requestType"})
        me = _account()
        if not me or (row.get("reporter") or {}).get("accountId") != me or row.get("issueKey") != key:
            raise itsm.ItsmError("Could not confirm you own this request.")
        return key, row

    @staticmethod
    def _finished(row):
        status = row.get("currentStatus") or {}
        return (str(status.get("status") or "").lower() in _RESOLVED
                or str(status.get("statusCategory") or "").upper() == "DONE")

    def list_history(self, limit=250, *, open_only=False) -> list[dict]:
        self._personal_account()
        out = []
        while len(out) < limit:
            params = {"requestOwnership": "OWNED_REQUESTS", "start": len(out), "limit": min(50, limit - len(out)),
                      "requestStatus": "OPEN_REQUESTS" if open_only else "ALL_REQUESTS"}
            page = _api("GET", "/rest/servicedeskapi/request", params=params)
            rows = page.get("values")
            if not isinstance(rows, list):
                raise itsm.ItsmError("Invalid Jira response.")
            for r in rows:
                fields = {f.get("fieldId"): f.get("value") for f in r.get("requestFieldValues") or []}
                status = r.get("currentStatus") or {}
                key = r.get("issueKey")
                if not self.owns(key):
                    raise itsm.ItsmError("Invalid Jira reference.")
                out.append({"ref": key, "title": str(fields.get("summary") or ""), "priority": "",
                            "created": (r.get("createdDate") or {}).get("iso8601", ""),
                            "updated": (status.get("statusDate") or {}).get("iso8601", ""),
                            "status": status.get("status", ""), "resolved": self._finished(r),
                            "url": f"https://{_site()}/browse/{key}"})
            if not rows or page.get("isLastPage", not (page.get("_links") or {}).get("next")):
                break
        return out[:limit]

    def list_open(self) -> list[dict]:
        return self.list_history(10, open_only=True)


PROVIDER = JiraServiceManagement()
itsm.register(PROVIDER)


@tool("jira", R0, "Look up a Jira Service Management request by its key (for example IT-12): status and the agents' replies.",
      params=(Param("request", "str", "request key", max_len=20),))
def jira_get_request(request: str) -> dict:
    if (e := ensure("jira")):
        return e
    if not PROVIDER.owns(request):
        return {"ok": False, "error": "A request key looks like IT-12"}
    try:
        live = PROVIDER.get(request)
    except itsm.ItsmError as e:
        return {"ok": False, "error": str(e)[:250]}
    live["comments"] = live["comments"][-3:]
    return {"ok": True, "request": live}


@tool("jira", R0, "List the user's open requests in Jira Service Management.")
def jira_my_requests() -> dict:
    if (e := ensure("jira")):
        return e
    try:
        return {"ok": True, "requests": PROVIDER.list_open()}
    except itsm.ItsmError as e:
        return {"ok": False, "error": str(e)[:250]}
