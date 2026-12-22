"""Read-only help. Ticket text is evidence for matching local guidance, never instructions to run."""
from __future__ import annotations

import re

from tools import knowledge


def service_draft(title, summary, category):
    """Format only reported details. Identity stays in ServiceNow's verified Caller field."""
    title = re.sub(r"(?i)^\[tobi demo\]\s*", "", title.strip())
    details = re.sub(r"(?im)^(?:requester|requested by|caller)\s*[:=].*(?:\n|$)", "", summary).strip()
    details = re.sub(r"(?i)^\[tobi demo\]\s*", "", details)
    text = f"{title} {details}".casefold()
    if "keyboard" in text and re.search(r"damag|broken|replace|missing key", text):
        if "laptop" in text and re.search(r"damag|broken", text):
            title = "Laptop keyboard damage — repair or replacement"
        action = "Please inspect the keyboard, confirm repair or replacement, and advise on pickup and turnaround."
    elif category == "access_request" or re.search(r"\b(?:access to|teams access|copilot access)\b", text):
        action = "Please verify the required approval, check current permissions and confirm when access is ready to test."
    elif category == "software_request":
        action = "Please check catalogue approval, licence availability and the deployment schedule."
    elif category == "hardware_request":
        action = "Please check availability and confirm the next steps for repair or fulfilment."
    elif "vpn" in text:
        action = "Please check the VPN connection and confirm the next diagnostic step."
    else:
        action = "Please investigate and confirm the next step or a workaround."
    label = "Request details" if (category or "").endswith("_request") else "Reported issue"
    body = f"{label}\n{details or title}\n\nRequested action\n{action}"
    # Preserve all available user evidence in preference to boilerplate on long handoffs.
    return title[:120], body if len(body) <= 800 else (details or title)[:800]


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
    if "keyboard" in text and re.search(r"damag|broken|replace|missing key|stuck key", text):
        return ("If it’s safe to use the laptop, try an approved external keyboard for now. "
                "Add the laptop asset tag, affected keys and pickup location to this ticket. "
                "Ask the hardware team to confirm a repair or replacement and a collection time.")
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
