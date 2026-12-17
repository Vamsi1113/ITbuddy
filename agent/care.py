"""Optional personal device reminders. No model, screenshots, pop-ups or automatic fixes."""
from __future__ import annotations

import getpass
import os
import sqlite3
import threading
from datetime import datetime

import appconfig
from safety.policy import ToolRunner

_SCHEMA = """CREATE TABLE IF NOT EXISTS personal_reminders (
    username TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0, snooze_until REAL DEFAULT 0,
    last_battery REAL DEFAULT 0, last_disk REAL DEFAULT 0, last_memory REAL DEFAULT 0)"""


def _connect():
    db = sqlite3.connect(appconfig.data_path("audit_db"))
    db.row_factory = sqlite3.Row
    db.execute(_SCHEMA)
    return db


def preferences():
    with _connect() as db:
        row = db.execute("SELECT * FROM personal_reminders WHERE username = ?", (getpass.getuser(),)).fetchone()
    return dict(row) if row else {"enabled": 0, "snooze_until": 0}


def configure(enabled, snooze_until=0):
    with _connect() as db:
        db.execute("INSERT INTO personal_reminders(username,enabled,snooze_until) VALUES (?,?,?) "
                   "ON CONFLICT(username) DO UPDATE SET enabled=excluded.enabled, snooze_until=excluded.snooze_until",
                   (getpass.getuser(), int(bool(enabled)), snooze_until))


class Reminders:
    def __init__(self, notify):
        self.notify = notify
        self.stop_event = threading.Event()
        self.memory_high = False

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="tobi-reminders").start()

    def stop(self):
        self.stop_event.set()

    def _loop(self):
        while not self.stop_event.wait(300):
            try:
                self.check(datetime.now())
            except Exception:
                self.memory_high = False  # Unavailable telemetry must never imply a problem.

    def check(self, now):
        settings = preferences()
        timestamp = now.timestamp()
        if not settings["enabled"] or timestamp < settings["snooze_until"] or not 8 <= now.hour < 20:
            self.memory_high = False
            return
        from tools.org_context import environment
        if environment()["kind"] in ("avd", "remote_desktop"):
            return
        runner = ToolRunner("reminders-" + now.strftime("%Y%m%d"), "performance")
        battery = runner.run("get_battery_status")
        health = runner.run("get_system_health")
        runner.agent = "storage"
        storage = runner.run("get_disk_usage")
        alerts = []
        if battery.get("ok") and battery.get("plugged_in") is False and battery.get("percent", 100) <= 15:
            alerts.append(("battery", f"Your battery is at {battery['percent']}%. Plug in and save your work when you can.",
                           "Check battery", "Check my battery status"))
        for disk in storage.get("drives", []) if storage.get("ok") else []:
            if (disk["drive"].upper() == os.environ.get("SystemDrive", "C:").upper()
                    and disk["free_gb"] < 5 and disk["used_percent"] >= 90):
                alerts.append(("disk", f"Your system drive has {disk['free_gb']} GB free. Want help finding large files?",
                               "Review space", "What is taking up space on my disk?"))
        high = health.get("ok") and health.get("ram_percent", 0) >= 92
        if self.memory_high and high:
            alerts.append(("memory", "Memory usage reached at least 92% in two checks. Want to see which apps are using it?",
                           "Check apps", "Which apps are using the most memory?"))
        self.memory_high = high
        for kind, text, label, prompt in alerts:
            column = "last_" + kind
            with _connect() as db:
                sent = db.execute(f"UPDATE personal_reminders SET {column}=? WHERE username=? AND enabled=1 "
                                  f"AND snooze_until<=? AND {column}<=?",
                                  (timestamp, getpass.getuser(), timestamp, timestamp - 6 * 3600)).rowcount
            if sent:
                self.notify(text, [{"label": label, "send": prompt, "followup": "exact"}])
                return
