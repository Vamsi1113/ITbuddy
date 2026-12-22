"""Short, local Wi-Fi conversations. A visit never changes the employee's saved desk or grants access."""
from __future__ import annotations

import re

from agent.choices import send
from tools import org_context

WIFI = re.compile(r"\b(?:wi[\s\u2010-\u2015-]*fi|wireless(?: network)?)\b", re.I)
ISSUE = re.compile(r"\b(?:not (?:get\w*|work\w*|con+ec\w*|available|show\w*|join\w*)|can'?t|cannot|unable|"
                   r"won'?t|doesn'?t|isn'?t|no (?:wi|internet)|down|disconnect\w*|drop\w*|fail\w*|"
                   r"trouble|problem\w*|issue\w*|denied|not able|access|troubleshoot|broken|keeps cutting out|"
                   r"no internet|no signal|weak signal|not available|not visible|not coming|not detected)\b")
CHANGE = send("Different location", "I'm at a different location")
HOME = send("At home", "I'm working from home")
RECHECK = send("Check again", "Recheck my connection")
CANCEL = send("Cancel", "Cancel")
OTHER = re.compile(r"\b(?:different|elsewhere|another|not (?:at|in|my)|moved)\b")
OFFSITE = re.compile(r"\b(?:home|wfh|offsite|off-site|outside the office)\b")
PERSONAL = re.compile(r"\b(?:personal|phone|mobile|iphone|android|guest)\b")


def starts(text):
    q = text.lower().replace("’", "'")
    return bool(WIFI.search(q) and ISSUE.search(q) and not re.search(
        r"\b(?:password|key|settings|vpn|policy|sop|printer|tickets?|inc\d+|ritm\d+|req\d+|turn off)\b", q))


def _site(q, sites):
    """Reject ambiguous names and explicit city/ODC mismatches, even if a city alias matches."""
    norm = lambda s: re.sub(r"[^a-z0-9]+", " ", str(s).lower()).strip()
    text = norm(q)
    matches = set()
    for key, info in sites.items():
        names = {norm(n) for n in (key, key.split("-")[0], info.get("name", ""), *info.get("aliases", []))}
        if any(re.search(rf"\b{re.escape(n)}\b", text) for n in names if n):
            matches.add(key)
    if len(matches) != 1:
        return ""
    key = matches.pop()
    numbers = re.findall(r"\bodc\s*(\d+)\b", text)
    return key if all(re.search(rf"\bodc\s*{n}\b", norm(key)) for n in numbers) else ""


def _ask(step, text, *options, **data):
    return dict(question=text, choices=list(options)[:4], journey=dict(flow="wifi", step=step, **data))


def _where(sites, home, personal=False, retry=False):
    names = [send(v.get("name", k), k) for k, v in sites.items()]
    msg = ("I couldn't match that to one office. Please confirm the ODC. "
           "If it isn’t listed, check with the local IT desk before joining a network.\n\n" if retry else "")
    return _ask("where", msg + "Which city and ODC are you in now? I’ll use it just for this check.",
                *names[:2], HOME, CANCEL, home=home, personal=personal)


def _manual(site, info, home, reason, answer=""):
    """Follow the physical laptop instead of testing a remote host or guessing the adapter state."""
    target = " or ".join(info.get("wifi", {}).get("corporate", []))
    network = f"**{target}**" if target else "your usual network"
    visit = {"site": site, "home": home}
    visible = send("I see it", "I can see the network")
    missing = send("Network missing", "The network is missing")
    denied = send("Can't connect", "It won't connect")
    done = send("It works now", "It works now")
    if answer == "visible":
        note = info.get("wifi", {}).get("notes", "")
        return _ask("join", f"Select {network} on the laptop and choose Connect. {note}\n\nDid that work?",
                    done, denied, CHANGE, CANCEL, **visit)
    if answer == "missing":
        return _ask("scan", "On your laptop, turn on Wi-Fi and turn off airplane mode. "
                    f"Reopen the network list. Can you see {network} now?",
                    visible, send("Still missing", "Still missing"), CHANGE, CANCEL, **visit)
    if answer == "failed":
        msg = ("Please ask the local IT desk to check the network and your device registration. "
               "I can prepare a ticket for you to review." if site else
               "Check whether another device can connect at home. If none can, contact your internet provider. "
               "If only your laptop fails, I can prepare an IT ticket for review.")
        return _ask("help", msg, send("Review a ticket", "Prepare a Wi-Fi support ticket"), CHANGE, CANCEL, **visit)
    return _ask("visible", f"{reason}\n\nOn your laptop, press Windows + A and open the network list. "
                f"Can you see {network}?", visible, missing, CHANGE, CANCEL, **visit)


def _diagnose(site, info, check, personal=False, home=""):
    wifi = info.get("wifi", {})
    names = wifi.get("guest" if personal else "corporate") or []
    expected = " or ".join(names)
    location = info.get("name", site)
    source = info.get("network_sop", "")
    ref = f"\n\nOffice guide · {source}" if source else ""
    if personal:
        if not names:
            return _ask("guest", f"{location} has no guest Wi-Fi. Please keep personal devices off the company network."
                        + ref, send("Using a work laptop", "I'm using a company laptop"), CHANGE, site=site, home=home)
        return _ask("guest", f"On a personal device, use **{expected}** at {location}. "
                    "Guest Wi-Fi is for internet access only. It can't reach work systems or printers." + ref,
                    send("Using a work laptop", "I'm using a company laptop"), CHANGE, site=site, home=home)
    target = f"On your company laptop at {location}, use **{expected}**. " if names else ""
    remote = org_context.environment()["kind"] in ("avd", "remote_desktop")
    if remote:
        return _manual(site, info, home, target + "I can’t see the laptop’s Wi-Fi from this remote desktop. "
                       "Minimize the remote session first." + ref)
    else:
        status = check("get_wifi_info")
        ssid = status.get("ssid")
        state = str(status.get("state", "")).lower()
        if not status.get("ok") or (not ssid and state != "disconnected"):
            return _manual(site, info, home, target + "I couldn’t read the Wi-Fi adapter." + ref)
        elif not ssid or state == "disconnected":
            message = ("Windows says Wi-Fi is disconnected. Select the work network and choose Connect."
                       if names else "Windows says Wi-Fi is disconnected. Select your usual network and choose Connect.")
        elif names and ssid not in names:
            message = ("This PC is on guest Wi-Fi. Switch to the work network to reach internal services."
                       if ssid in wifi.get("guest", []) else "This PC is on a different network. Select the work network.")
        else:
            net = check("check_network_connection")
            message = "Wi-Fi is connected. "
            if net.get("website", {}).get("opens"):
                message += "The test website opened. Which app or site is still failing?"
            elif net.get("ok"):
                message += "I couldn’t reach the test website. Check whether another site opens."
            else:
                message += "I couldn’t verify internet access. Try opening a website."
    if names and wifi.get("notes"):
        message += "\n\n" + wifi["notes"]
    return _ask("check", target + message + ref, RECHECK, send("Open Wi-Fi settings", "Open Wi-Fi settings"),
                CHANGE, send("It works now", "It works now"),
                site=site, home=home)


def _visit(site, home, sites, personal, check):
    info = sites[site]
    wifi = info.get("wifi", {})
    if personal or home == site:
        return _diagnose(site, info, check, personal, home)
    if not home:
        return _ask("base", f"Is {info.get('name', site)} your assigned office, or are you visiting?",
                    send("Assigned office", "My assigned office"), send("Visiting", "I'm visiting"), CHANGE, site=site)
    mode = wifi.get("visiting_staff")
    name = info.get("name", site)
    if mode == "allowed":
        result = _diagnose(site, info, check, home=home)
        result["question"] = ("The local rule allows visiting staff with a managed work laptop. "
                              "I can’t verify your individual permissions.\n\n" + result["question"])
        return result
    if mode != "request" or not wifi.get("corporate"):
        why = ("doesn’t allow visiting staff on its work Wi-Fi" if mode == "blocked"
               else "has no confirmed Wi-Fi access rule for your visit")
        return _ask("where", f"{name} {why}. Please check with the local IT desk before connecting.",
                    CHANGE, HOME, CANCEL, home=home)
    target = " or ".join(wifi["corporate"])
    return _ask("duration", f"At **{name}**, **{target}** is restricted to approved company devices. "
                "The local rule requires visiting staff to request access. I can help you draft it.\n\n"
                "Do you need temporary or permanent access?",
                send("Temporary access", "Temporary"), send("Permanent access", "Permanent"),
                send("Already approved", "I already have approval"), CANCEL, site=site, home=home)


def handle(request, previous, check):
    q = " ".join(request.lower().replace("’", "'").strip(" .!?").split())
    step = previous.get("step") if previous.get("flow") == "wifi" else None
    if not step and not starts(q):
        return None
    sites = org_context.odc_catalogue()
    if step and q in ("cancel", "stop", "never mind", "nevermind", "no thanks", "not now", "forget it"):
        return dict(question="Okay, I’ve stopped the Wi-Fi check. Nothing was submitted.")
    if step in ("visible", "scan", "join", "help"):
        site, home = previous.get("site", ""), previous.get("home", "")
        info = sites.get(site, {})
        yes = q in ("yes", "yes i can", "i can see it", "i can see the network", "i see it", "visible", "yep")
        no = q in ("no", "nope", "i can't see it", "not visible", "missing", "the network is missing")
        if step == "help" and (yes or q == "prepare a wi-fi support ticket"):
            name = info.get("name", "Home")
            network = " or ".join(info.get("wifi", {}).get("corporate", []))
            return dict(ticket_spec=(f"Wi-Fi connection problem at {name}",
                         f"I can’t connect my laptop to {network or 'my home Wi-Fi'} at {name}. "
                         "Please help me check the wireless connection and device configuration.", "incident", "P3"))
        if step == "help" and no:
            return dict(question="Okay. I haven’t sent anything to IT.")
        if step == "join" and yes:
            return dict(question="Glad you’re connected. I haven’t changed any settings.")
        if yes:
            return _manual(site, info, home, "", "visible")
        if no and step == "visible":
            return _manual(site, info, home, "", "missing")
        if no or q in ("still missing", "it won't connect", "access denied", "can't connect", "still not working"):
            return _manual(site, info, home, "", "failed")
    if OFFSITE.search(q) and (starts(q) or re.fullmatch(
            r"(?:no[ ,]+)?(?:(?:i'm|i am|im) )?(?:working )?(?:from |at )?(?:home|wfh|offsite|off-site|outside the office)(?: today)?", q)):
        return _diagnose("", {}, check)
    if starts(q) and not (step in ("duration", "days") and re.search(r"temporar|permanent|\d+ days?|already", q)):
        seat = org_context.assigned_seat()
        home = seat.get("odc", "")
        if not home or home not in sites:
            return _where(sites, "", bool(PERSONAL.search(q)))
        loc = sites[home].get("name", home)
        if seat.get("seat"):
            loc += ", seat " + seat["seat"]
        return _ask("seat", f"I found **{loc}** in the {seat['source']} record. Are you sitting there now?",
                    send("Yes, check here", "Yes, I'm at my assigned seat"), CHANGE, HOME,
                    send("Personal device", "I'm using a personal phone"),
                    home=home, personal=bool(PERSONAL.search(q)))
    home, site = previous.get("home", ""), previous.get("site", "")
    personal = previous.get("personal", False)
    if q in ("it works now", "that fixed it", "connected", "fixed"):
        return dict(question="Glad you're connected. I’ll leave your settings as they are.")
    if re.search(r"\b(?:printer|calendar|email|onboard\w*|profile|tickets?|teams|copilot|vpn|password|"
                 r"settings|install|open|check my|show my|disk|slow|restart|chrome|demo|new joiner|"
                 r"help me with|close|applications?|battery|delete|files?|meeting|recent changes|undo|"
                 r"what changed|just joined|can you do|laptop is)\b", q):
        return None
    if len(q) > 100:
        return None
    named = _site(q, sites)
    if named:
        return _visit(named, home, sites, personal or bool(PERSONAL.search(q)), check)
    if PERSONAL.search(q) and not personal:
        return _where(sites, home, True)
    if OTHER.search(q) or re.match(r"^(?:no|nope|nah|n)\b", q) or q in ("change location", "somewhere else"):
        if step in ("duration", "days") and q in ("no", "nope", "n"):
            return dict(question="I’ll stop here. I haven’t sent a request.")
        return _where(sites, home, personal)
    if step in ("seat", "base"):
        if re.fullmatch(r"(?:yes|yep|yeah|y|sure|ok|okay|correct|here|same|go ahead|my assigned office|"
                        r"(?:(?:i'?m|i am) )?(?:sitting )?(?:at|in) my (?:allocated |assigned )?seat)\b.*", q):
            target = home if step == "seat" else site
            if target in sites:
                return _diagnose(target, sites[target], check, personal, target)
        if step == "base" and "visit" in q and site in sites:
            return _visit(site, "visitor", sites, personal, check)
        return _where(sites, home, personal, True)
    if step == "where":
        return _where(sites, home, personal, True)
    if step == "check" and q in ("recheck my connection", "check again", "try again", "still not working"):
        return _diagnose(site, sites.get(site, {}), check, home=home)
    if step == "guest" and "laptop" in q and site in sites:
        return _visit(site, home, sites, False, check)
    if step not in ("duration", "days") or site not in sites:
        return None
    info = sites[site]
    wifi = info.get("wifi", {})
    if wifi.get("visiting_staff") != "request" or not wifi.get("corporate"):
        return _where(sites, home)
    if "already" in q and ("approv" in q or "access" in q):
        return _diagnose(site, info, check, home=home)
    q = re.sub(r"^(?:i (?:need|want|would like) (?:it )?|please )", "", q)
    q = re.sub(r"\bwi[- ]?fi ", "", q)
    q = re.sub(r"(?: please| only| thanks)$", "", q).rstrip(",")
    duration = re.fullmatch(r"(?:temporary )?(?:access )?(?:for )?(\d{1,4})(?:\s*(days?|d|weeks?))?(?: of access)?", q)
    days = int(duration[1]) * (7 if duration[2] in ("week", "weeks") else 1) if duration else 0
    if re.fullmatch(r"(?:permanent|permanently|ongoing|perm)(?: access)?", q):
        period = "Permanent"
    elif q in ("one day", "today", "just today"):
        period = "Temporary for today only" if "today" in q else "Temporary for 1 day from activation"
    elif days:
        period = f"Temporary for {days} day{'s' if days != 1 else ''} from activation"
    else:
        msg = ("How many days do you need access?" if q in ("temporary", "temporary access", "temp")
               else "How many days do you need? Enter a positive whole number, like 5, or choose permanent access.")
        return _ask("days", msg, send("1 day", "1 day"), send("3 days", "3 days"),
                    send("7 days", "7 days"), CANCEL, site=site, home=home)
    name = info.get("name", site)
    network = " or ".join(wifi["corporate"])
    return dict(ticket_spec=(f"Wi-Fi access at {name}", f"Work location: {name} ({site}).\n"
                             f"Company Wi-Fi: {network}.\nDuration: {period}.\n"
                             "I need to connect my company laptop at this location. Please verify eligibility "
                             "and confirm when I can connect.", "access_request", "P3"))
