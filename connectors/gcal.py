"""Read the primary calendar only. Keep event text out of model prompts, logs and checkpoints."""
from __future__ import annotations

import json
import re
import secrets
import threading
import time
from datetime import datetime, timezone, timedelta

import requests

from appconfig import ROOT
from connectors import gdrive
from connectors.base import ensure
from tools.registry import R0, R1, Param, tool

SCOPE = "https://www.googleapis.com/auth/calendar.events.owned.readonly"
URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
DIR = ROOT / "data" / "gcal"
_session = {}
_cache = {}
_lock = threading.RLock()


def _save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_bytes(gdrive._protect(json.dumps(data).encode()))
    temp.replace(path)


def _load(path):
    try:
        return json.loads(gdrive._unprotect(path.read_bytes()))
    except Exception:
        return None


def _store(tokens):
    if SCOPE not in tokens.get("scope", "").split() or not tokens.get("refresh_token"):
        raise gdrive.DriveError("Please allow read-only Calendar access and try again.")
    with _lock:
        try:
            key = secrets.token_hex(16)
            _save(DIR / "token.bin", dict(refresh=tokens["refresh_token"], key=key))
        except Exception:
            raise gdrive.DriveError("Windows couldn't save the Calendar sign-in securely.") from None
        _session.update(key=key, token=tokens["access_token"], until=time.time()+tokens.get("expires_in", 3600)-90)
        _cache.clear()


@tool("gcal", R1, "Connect your Google Calendar in your browser.",
      change_note="Choose your Google account and allow read-only events. Windows encrypts the saved sign-in.",
      summary="Connect Google Calendar")
def calendar_connect():
    if error := ensure("gcal"):
        return error
    with _lock:
        pending = _session.get("pending")
        if pending and not pending["done"]:
            pending["error"] = "Replaced by a new sign-in."
        pending = gdrive.start_sign_in(service="Google Calendar", scopes=SCOPE, store=_store, session=_session,
                                       client="GOOGLE_CALENDAR")
    if pending["error"]:
        return {"ok": False, "error": "I couldn't start Google sign-in. Please try again."}
    return {"ok": True, "pending": True}


def _access():
    with _lock:
        auth = _load(DIR / "token.bin")
        if not auth:
            return None
        if auth["key"] != _session.get("key") or time.time() >= _session.get("until", 0):
            data = gdrive._token_call({"grant_type": "refresh_token", "refresh_token": auth["refresh"]},
                                      client="GOOGLE_CALENDAR")
            if not data.get("access_token"):
                if data.get("error") == "invalid_grant":
                    return None
                raise gdrive.DriveError("Could not refresh Calendar sign-in")
            _session.update(key=auth["key"], token=data["access_token"], until=time.time()+data.get("expires_in", 3600)-90)
        return auth["key"], _session["token"]


def meet_url(value):
    # Only a canonical Meet code. Do not relay arbitrary URLs, redirects or tracking parameters.
    m = re.fullmatch(r"(https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3})/?(?:[?#]\S*)?", value or "")
    return m[1] if m else ""


def _event(row, key):
    if row.get("status") == "cancelled" or row.get("eventType", "default") != "default":
        return None
    if any(a.get("self") and a.get("responseStatus") == "declined" for a in row.get("attendees", [])):
        return None
    try:
        start, end = (datetime.fromisoformat(row[field]["dateTime"]) for field in ("start", "end"))
    except (KeyError, TypeError, ValueError):
        return None  # all day or untimed
    if not start.tzinfo or not end.tzinfo or end <= start or not row.get("id"):
        return None
    links = [row.get("hangoutLink"), *[p.get("uri") for p in row.get("conferenceData", {}).get("entryPoints", [])
                                      if p.get("entryPointType") == "video"], row.get("location")]
    link = next((url for val in links if (url := meet_url(val))), "")
    title = re.sub(r"[^\w ,.!?()&'’+\-/–—]", " ", row.get("summary") or "")
    title = " ".join(title.replace("//", " ").replace("_", " ").split())[:110] or "Untitled event"
    return dict(key=key, id=row["id"], title=title, start=start.timestamp(), end=end.timestamp(),
                link=link, tentative=row.get("status") == "tentative")


def _events():
    if error := ensure("gcal"):
        return error
    try:
        access = _access()
        if not access:
            return {"ok": False, "connect": True}
        key, token = access
        now = datetime.now(timezone.utc)
        params = dict(timeMin=now.isoformat(), timeMax=(now+timedelta(hours=48)).isoformat(),
                      singleEvents="true", orderBy="startTime", maxResults=100, showDeleted="false",
                      fields="nextPageToken,items(id,status,eventType,summary,start,end,attendees(self,responseStatus),"
                             "hangoutLink,conferenceData(entryPoints(entryPointType,uri)),location)")
        events = []
        for _ in range(3):
            r = requests.get(URL, headers={"Authorization": "Bearer "+token}, params=params,
                             timeout=6, allow_redirects=False)
            if r.status_code == 401:
                _session["until"] = 0
                return {"ok": False, "connect": True}
            if r.status_code == 403:
                return {"ok": False, "error": "Google refused access. Check that the Calendar API is enabled for "
                        "TOBI’s Google project and reconnect Calendar with read access.", "connect": True}
            if r.status_code != 200:
                break
            page = r.json()
            for row in page.get("items", []):
                item = _event(row, key)
                if item and item["end"] > time.time():
                    events.append(item)
            if not page.get("nextPageToken"):
                return {"ok": True, "events": sorted(events, key=lambda e: e["start"])}
            params["pageToken"] = page["nextPageToken"]
    except (requests.RequestException, gdrive.DriveError, ValueError, KeyError, AttributeError, TypeError):
        pass
    return {"ok": False, "error": "I couldn’t check Google Calendar right now. Please try again."}


def lookup(ref):
    with _lock:
        expiry, event = _cache.get(ref, (0, None))
        return event if expiry > time.time() else None


@tool("gcal", R0, "Check timed events on your primary Google Calendar for the next 48 hours.")
def calendar_events():
    result = _events()
    if not result["ok"]:
        return result
    with _lock:
        now = time.time()
        for ref in list(_cache):
            if _cache[ref][0] <= now:
                del _cache[ref]
        ref = secrets.token_hex(12)
        _cache[ref] = (now+900, result["events"])
        return {"ok": True, "ref": ref}


def selected(ref, index):
    events = lookup(ref)
    if events and 0 <= index < len(events):
        return events[index]
    return None


def _current(event):
    result = _events()
    if not result["ok"]:
        return "offline", None
    for item in result["events"]:
        if item["key"] == event["key"] and item["id"] == event["id"] and item["start"] == event["start"]:
            return "confirmed", item
    return "changed", None


@tool("gcal", R1, "Save one desktop reminder for a selected Calendar event.",
      params=(Param("ref"), Param("index", "int"), Param("minutes", "int", choices=(0, 5, 10, 15))),
      change_note="Save an encrypted reminder on this PC. Keep TOBI running. No calendar changes.",
      summary="Set a meeting reminder")
def calendar_remind(ref, index, minutes):
    from agent.meeting_reminders import schedule
    event = selected(ref, index)
    if not event or minutes not in (0, 5, 10, 15):
        return {"ok": False, "error": "Please check your calendar again before setting a reminder."}
    status, current = _current(event)
    if status != "confirmed" or current != event:
        return {"ok": False, "error": "I couldn’t confirm the same meeting and time. Please check your calendar again."}
    return schedule(event, minutes)
