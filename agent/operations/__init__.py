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
    if re.search(r"\b(ticket|tickets|install|raise|download|send|delete|remove|disable|assign|grant|revoke|"
                 r"notepad|sharepoint|google drive|servicenow|jira|calendar|screenshot)\b", q):
        return None
    if re.search(r"\b(?:open|read|save|print|find|copy|write)\b.*\b(?:file|folder|document|email|pdf|csv|xlsx|report)\b", q):
        return None
    if q in ("operations", "tobi operations", "show operations", "show operations reviews", "operations reviews"):
        return "menu"
    for key, spec in REVIEWS.items():
        if spec.name.lower() in q or re.search(r"\b(?:" + spec.keywords + r")\b", q):
            return key
    for key, pattern in (
        ("groups", r"which groups? .*\b(?:joiner|starter|hire|role|employee)\b|groups? for (?:a |the )?new (?:starter|hire|joiner)"),
        ("stock", r"which (?:laptop|device|asset) .*\b(?:allocate|available|reserve)\b|available (?:laptops|assets)"),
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


def chat(key, request):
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
        findings = analyze(key, spec.sample())
        if key in ("budget", "licenses"):
            findings = [findings[-1], *findings[:-1]]
        lines = [f"**{spec.name} · synthetic example**"]
        for item in findings[:4]:
            lines.append(f"**{item.subject} · {item.status}** — {item.evidence} {item.action}")
        lines.append(f"Next check for {spec.owner} — {findings[0].check} No real changes were made.")
        options.append(choices.send("Review guidance", "Review guide for " + spec.name))
    else:
        lines = [f"**{spec.name}**", spec.instructions, source.note]
        options.append(choices.send("Try sample data", "Show example " + spec.name))
    lines.extend([f"In **Tobi Hub → Operations**, select **{spec.name}** to enter your records or import a CSV.",
                  f"Source — {source.citation(key)}"])
    options.append(choices.send("Other reviews", "Show operations reviews"))
    return "\n\n".join(lines), options
