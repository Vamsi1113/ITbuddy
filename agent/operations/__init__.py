"""TOBI's existing chat and Hub share these reviews. This module never dispatches a tool."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from agent import choices
from appconfig import ROOT
from safety import policy

from .analysis import analyze
from .catalog import REVIEWS
from . import demo

DOCUMENT = "tobi_operations"


@dataclass(frozen=True)
class Guide:
    note: str
    questions: tuple
    reference: str
    indexed: bool

    def citation(self, key):
        return f"{DOCUMENT}.md § {REVIEWS[key].name}"


def guide(key):
    """Retrieve the exact public section, including during first-start background indexing."""
    from rag.ingest import parse_markdown_file
    from rag.index import get_document_chunks

    heading = REVIEWS[key].name
    path = ROOT / "kb" / (DOCUMENT + ".md")
    expected = next(c for c in parse_markdown_file(path) if c.section_path.endswith(" > " + heading))
    try:
        found = next((c for c in get_document_chunks(DOCUMENT) if c.chunk_id == expected.chunk_id
                      and c.source_system == "kb" and c.status == "approved" and not c.acl_groups
                      and c.text_original == expected.text_original), None)
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        found = None
    body = (found or expected).text_original
    return Guide(body.split("\n\n")[0], tuple(re.findall(r"^- (.+)$", body, re.M)),
                 re.search(r"\]\((https://[^)]+)\)", body)[1], found is not None)


def match(text):
    q = " ".join(text.lower().strip(" .!?").split())
    if not q or len(q) > 350 or policy.sensitive_reason(q):
        return None
    if (re.search(r"\b(?:draft|raise|prepare|request)\b", q) and re.search(r"\b(?:teams|copilot)\b", q)
            and re.search(r"\b(?:access|licen[cs]e|request)\b", q) and demo.named_employee(q)):
        return "access_draft"
    if re.fullmatch(r"draft demo (teams|copilot) access for [a-z .-]+", q):
        return "access_draft"
    if re.search(r"\b(ticket|tickets|install|raise|download|send|delete|remove|disable|assign|grant|revoke|"
                 r"notepad|sharepoint|google drive|servicenow|jira|calendar|screenshot)\b", q):
        return None
    if re.search(r"\b(?:open|read|save|print|find|copy|write)\b.*\b(?:file|folder|document|email|pdf|csv|xlsx|report)\b", q):
        return None
    if q in ("operations", "tobi operations", "show operations", "show operations reviews", "operations reviews"):
        return "menu"
    if re.fullmatch(r"(?:show |look up |find )?(?:the )?(?:tcs )?demo (?:profile|employee|journey)(?: for)? [a-z .-]+", q):
        return "profile"
    if re.search(r"\b(?:onboarding|teams|copilot|e3|microsoft 365 access)\b", q) and demo.named_employee(q):
        return "profile"
    if re.search(r"\bdemo\b", q) and re.search(r"\b(laptops? (?:are )?available|available laptops)\b", q):
        if not demo.named_employee(q):
            return "availability"
    for key, spec in REVIEWS.items():
        if spec.name.lower() in q or re.search(r"\b(?:" + spec.keywords + r")\b", q):
            return key
    for key, pattern in (
        ("groups", r"which groups? .*\b(?:joiner|starter|hire|role|employee)\b|groups? for (?:a |the )?new (?:starter|hire|joiner)"),
        ("stock", r"which (?:laptop|device|asset)s? .*\b(?:allocate|available|reserve)\b|available (?:laptops|assets)"),
        ("custody", r"(?:offboard\w*|leaver|return)\b.*\b(?:assets?|laptop|equipment)\b"),
        ("build", r"(?:laptop|device)\b.*\bready for (?:handover|delivery|a new joiner)"),
        ("budget", r"(?:budget|forecast)\b.*\b(?:next year|scenario|annual|yearly|consolidat\w*)"),
        ("spend", r"(?:unusual|abnormal|unexpected|anomalous) (?:costs?|spend\w*)|(?:reduce|cut) (?:procurement )?(?:costs?|spend\w*)"),
        ("licenses", r"(?:unused|inactive|reclaim|optimi[sz]e|downgrade)\b.*\blicen[cs]es?"),
        ("alerts", r"triage\b.*\b(?:defender|security|m365)"),
        ("certify", r"(?:certify|recertify|review)\b.*\b(?:entitlements|user access|group access)"),
        ("traffic", r"(?:analy[sz]e|review|compare)\b.*\b(?:bandwidth|traffic)"),
        ("runtime", r"(?:server|service)\b.{0,24}\b(?:running slow|slowed down|responding slowly)"),
        ("meeting", r"(?:prepare|set up|check)\b.*\b(?:meeting room|conference room)"),
    ):
        if re.search(r"\b(?:" + pattern + r")\b", q):
            return key
    return None


def _access_options(person):
    return [choices.send(f"Draft a {service} request", f"Draft demo {service} access for {person['name']}",
                         "Preview only · stays in the demo") for service in demo.missing_access(person)]


def chat(key, request):
    if key in ("profile", "access_draft", "availability") and not demo.available():
        return "The local demo directory isn’t installed. I can walk you through your own onboarding.", [
            choices.send("Guide me", "I just joined")]
    if key == "access_draft":
        person = demo.named_employee(request)
        if not person:
            return "Please check the employee’s full name in the demo directory.", []
        service = "Teams" if "teams" in request.lower() else "Copilot"
        return ("**Demo draft · Nothing sent**\n\n" + demo.access_draft(person, service),
                [choices.send("Check their access", "Show demo profile for " + person["name"])])
    if key == "availability":
        return ("**TCS synthetic example · Available laptops**\n\n" + demo.availability() +
                "\n\nSource — Laptops.csv · 17 Dec 2026. No devices were reserved.",
                [{"label": "Review an allocation in Tobi Hub", "review": "stock"}])
    if key == "profile":
        person = demo.named_employee(request)
        if not person:
            return "I couldn't find that full name in the TCS demo. Try “Show demo profile for Ananya Rao”.", []
        options = [choices.send(REVIEWS[k].name, f"Show demo {REVIEWS[k].name} for {person['name']}")
                   for k in demo.PERSON if person in demo.people(k)]
        return ("**TCS synthetic example · Employee profile**\n\n" + demo.profile(person),
                (_access_options(person) + options)[:choices.MAX_CHOICES])
    if key == "menu":
        return ("Open **Tobi Hub → Operations** to enter records or import a CSV. "
                "Try one of these examples here. I won't change any systems.",
                [choices.send(REVIEWS[k].name, "Show example " + REVIEWS[k].name)
                 for k in ("groups", "stock", "licenses", "spend")])
    spec = REVIEWS[key]
    source = guide(key)
    example = bool(re.search(r"\b(example|sample|demo|simulate|synthetic)\b", request, re.I))
    options = [{"label": "Open this review in Tobi Hub", "review": key}]
    if example:
        person = demo.named_employee(request) if key in demo.PERSON else None
        snapshot = demo.available()
        if snapshot and key in demo.PERSON and not person and re.search(r"\bfor (?!a |the |new |all |my )[A-Z][a-z]+ [A-Z][a-z]+[?.! ]*$", request):
            return "I couldn't match that name. Check the full name in the TCS demo directory.", options
        name = person["name"] if person else None
        rows = demo.records(key, name) if snapshot else spec.sample()
        if not rows:
            return (f"I have no fictional {spec.name.lower()} records for {name}. "
                    "Check the employee list in Tobi Hub → Operations.", options)
        findings = analyze(key, rows)
        if key in ("budget", "licenses"):
            findings = [findings[-1], *findings[:-1]]
        if snapshot and key == "stock":
            person = person or demo.people(key)[0]
            findings.sort(key=lambda f: f.status not in ("Propose", "Recorded", "Alternative"))
        if key in ("groups", "stock") and person:
            lines = [f"**{person['name']} · {person['job_title']}** · {person['city']} · TCS synthetic example"]
            if key == "stock":
                lines.append(demo.laptop_summary(person, findings))
                options.insert(0, choices.send("Check their access", "Show demo profile for " + person["name"]))
            else:
                lines.append(demo.access_summary(person).replace("\n", "\n\n"))
                reasons = {"Propose": "owner approval needed", "Recorded": "already a member",
                           "Hold": "check role and scope first"}
                lines.append("Directory groups\n" + "\n".join(
                    f"- {f.subject.split(' / ')[-1]} · {f.status} ({reasons[f.status]})" for f in findings))
                options = _access_options(person) + [choices.send("Walk me through access",
                          "Show onboarding for " + person["name"])] + options
            lines.append(f"Source — {source.citation(key)} · No changes made.")
            return "\n\n".join(lines), options
        label = "TCS synthetic example" if snapshot else "synthetic example"
        lines = [f"**{spec.name} · {label}**"]
        if person:
            lines.append(f"{person['name']} · {person['job_title']} · {person['department']} · "
                         f"{person['business_unit']} · {person['city']} · {person['request']}")
        if snapshot and key in ("budget", "licenses", "spend"):
            lines.append("Illustrative amounts in INR.")
        for item in findings[:4]:
            lines.append(f"**{item.subject} · {item.status}** — {item.evidence} {item.action}")
        if len(findings) > 4:
            lines.append(f"Showing 4 of {len(findings)} results. Open the Hub for the full review.")
        lines.append(f"Next check for {spec.owner} — {findings[0].check} No real changes were made.")
        options.append(choices.send("Review guidance", "Review guide for " + spec.name))
    else:
        lines = [f"**{spec.name}**", spec.instructions, source.note]
        options.append(choices.send("Try sample data", "Show example " + spec.name))
    lines.extend([f"In **Tobi Hub → Operations**, select **{spec.name}** to enter your records or import a CSV.",
                  f"Source — {source.citation(key)}"])
    options.append(choices.send("Other reviews", "Show operations reviews"))
    return "\n\n".join(lines), options
