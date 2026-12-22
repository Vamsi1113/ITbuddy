"""One-shot local reminders shared by the desktop, CLI and Streamlit."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import hashlib
import json
import sqlite3
import threading
import time

from connectors import gcal, gdrive


def _database():
    gcal.DIR.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(gcal.DIR / "reminders.db", timeout=3)
    db.execute("CREATE TABLE IF NOT EXISTS alerts (id TEXT PRIMARY KEY, due REAL, payload BLOB)")
    return db


def schedule(event, minutes):
    due = event["start"] - minutes*60
    if due <= time.time():
        return {"ok": False, "error": "That reminder time has passed. Check the meeting again for its join link."}
    identity = [event["key"], event["id"], event["start"], minutes]
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    try:
        payload = gdrive._protect(json.dumps(event).encode())
        with closing(_database()) as db, db:
            created = db.execute("INSERT OR IGNORE INTO alerts VALUES (?,?,?)", (key, due, payload)).rowcount
    except Exception:
        return {"ok": False, "error": "Windows couldn’t save the reminder securely. Please use Google Calendar."}
    return {"ok": True, "already": not created}


def clock(stamp):
    dt = datetime.fromtimestamp(stamp).astimezone()
    return dt.strftime("%a, %d %b · %I:%M %p UTC%z")


def join(event):
    url = gcal.meet_url(event["link"])
    return f"[Join Google Meet]({url})" if url else "There’s no Google Meet link on this invitation."


def message(event, now):
    if event["end"] <= now or now - event["start"] > 300:
        return ""
    status, current = gcal._current(event)
    if status == "changed":
        return "This meeting changed or is no longer on your calendar. Please check Google Calendar."
    if status != "confirmed":
        return ("I couldn’t recheck your calendar. You saved a meeting reminder for " +
                clock(event["start"]) + ". Please check the invitation before joining.")
    when = "It’s time to join" if now >= current["start"] else "Coming up"
    return f"**{when} · {current['title']}**\n\n{clock(current['start'])}\n\n{join(current)}"


class MeetingReminders:
    def __init__(self, notify):
        self.notify = notify
        self.stop_event = threading.Event()

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="tobi-meetings").start()

    def stop(self):
        self.stop_event.set()

    def _loop(self):
        while not self.stop_event.wait(1):
            try:
                self.check(time.time())
            except Exception:
                # A transient desktop or storage failure must not stop later reminders.
                self.stop_event.wait(3)

    def check(self, now):
        if not (gcal.DIR / "reminders.db").is_file():
            return
        with closing(_database()) as db:
            rows = db.execute("SELECT id,payload FROM alerts WHERE due<=? ORDER BY due", (now,)).fetchall()
            for key, blob in rows:
                try:
                    event = json.loads(gdrive._unprotect(blob))
                except Exception:
                    continue
                with db:
                    if not db.execute("DELETE FROM alerts WHERE id=?", (key,)).rowcount:
                        continue
                text = message(event, now)
                if text:
                    self.notify(text)
