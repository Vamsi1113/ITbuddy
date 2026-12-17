"""Read-only help. Ticket text is evidence for matching local guidance, never instructions to run."""
from __future__ import annotations

import re

from tools import knowledge


def _article(title, body):
    """Prefer a specific troubleshooting heading over incidental mentions in the article body."""
    title_words = set(knowledge._words(title))
    words = title_words | set(knowledge._words(body))
    best, score = None, 0
    for section in knowledge._sections():
        if not section["source"].startswith("troubleshooting_"):
            continue
        heading = set(knowledge._words(section["heading"]))
        hits = heading & words
        if len(hits) < 2 or len(hits) * 2 < len(heading):
            continue
        rank = (len(hits) + len(hits & title_words)) / len(heading) ** 0.5
        if rank > score:
            score, best = rank, section
    if best:
        steps = [line for line in best["body"].splitlines() if line.startswith(("Try this:", "Call IT when"))]
        if steps:
            return "\n\n".join(steps) + "\n\nSource — " + best["source"]
    return ""


def advice(ticket):
    if ticket.get("note"):
        return "I couldn’t verify the latest description. Refresh the ticket before trying a fix."
    if ticket.get("resolved"):
        return ("Check the recorded resolution against what happens now. If the issue is still there, "
                "tell IT what failed and mention this number." if ticket.get("resolution") else
                "This record is no longer active. Ask IT for the outcome before repeating any steps.")
    title, body = ticket.get("title", ""), ticket.get("description", "")
    text = (title + "\n" + body).casefold()
    request = ticket["ref"].startswith(("REQ", "RITM"))
    if re.search(r"\b(phishing|ransomware|malware|suspicious link|stolen laptop)\b", text):
        return ("Contact your security team through a known company channel. Leave links and attachments "
                "unopened. Share the ticket number and when you first noticed the issue.")
    if "vpn" in text and re.search(r"0x80070035|file share|shared (?:project )?folder|network drive", text):
        hint = ("0x80070035 means Windows couldn’t find the network path. " if "0x80070035" in text else "")
        return (hint + "With the VPN connected, open the approved folder path in File Explorer instead of using "
                "the saved drive shortcut. Compare it with another company share you normally use.\n\n"
                "If only this folder fails, ask the folder owner to verify the path and access. If both fail, "
                "give the VPN team the time and error so they can check remote access to the file server.")
    if "teams" in text and ("hdmi" in text or "meeting room" in text or "conference room" in text):
        return ("Allow 15 minutes. Join from the room and have one remote colleague join separately. "
                "Use only the room audio to avoid echo.\n\n"
                "Share a test slide over HDMI. Ask the remote colleague to read the slide and confirm they "
                "can hear someone at the far seat. Check that the room can hear them too. "
                "Record any failed check and ask room support to confirm a backup before the meeting.")
    if "teams" in text and "dock" in text and re.search(r"microphone|headset|\bmic\b", text):
        clue = ("The headset works in Sound Recorder, so check Teams’ device selection first. "
                if "works in windows sound recorder" in text else "")
        return (clue + "Reconnect the dock before joining. In Teams, open Settings → Devices and choose the USB "
                "headset for both microphone and speaker. Try a test call, then reconnect once and check the selection.\n\n"
                "If it switches again, plug the headset directly into the laptop for the call. "
                "Tell IT which device Teams picked after reconnecting.")
    if re.search(r"print(?:er|ing)?|laserjet", text) and re.search(r"queue|stuck|pending|spool", text):
        return ("Check whether this affects just your laptop. In Windows Settings → Bluetooth & devices → "
                "Printers & scanners, select the affected printer and open its queue. Check for Paused or Offline. "
                "Leave other people’s jobs alone.\n\nIf a test page is already stuck, avoid sending more copies. "
                "Ask IT to compare your installed driver with the approved version and include the queue name "
                "and update time. After repair, confirm one page prints and leaves the queue.")
    if request and "headset" in text:
        return ("Check the laptop’s USB port against the headset connector. For shared seating, ask for an "
                "approved wired headset with a boom microphone. Ask the equipment desk to confirm the model, "
                "local pickup point and any remaining approval. An approved request alone doesn’t confirm stock.\n\n"
                "At pickup, test both the microphone and speaker in Teams before confirming receipt.")
    if request and re.search(r"\b(access|membership|permissions?|shared mailbox|shared folder)\b", text):
        return ("Confirm the exact resource, the access level needed and the end date with its owner. "
                "Ask IT to check the owner’s approval and current permissions on this request. "
                "Once IT confirms the change, sign in again and test only the approved resource.")
    if request and re.search(r"\b(software|install|licen[cs]e)\b", text):
        return ("Check the app name, edition and target device against the approved software catalogue. "
                "Ask IT to confirm licence availability and deployment status on this request. "
                "After delivery, launch the app and check the feature you need.")
    if request and re.search(r"\b(laptop|monitor|keyboard|desktop|device|charger)\b", text):
        return ("Confirm the required device, location and date with the equipment desk. Ask for the allocation "
                "and pickup details on this request. At handover, check the accessories and test the device "
                "before confirming receipt.")
    if request:
        return ("Check the requested item, expected delivery date and any outstanding approval with the assigned team. "
                "If approved, ask for the fulfilment date. Verify delivery or test access before confirming completion.")
    return _article(title, body) or (
        "I couldn’t match a specific fix. Check whether another person sees the same issue, then note the exact "
        "error and the last step that worked. Share those details with IT on this ticket, without passwords or codes.")
