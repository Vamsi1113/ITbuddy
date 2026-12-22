"""One offline, fictional TCS snapshot for chat, the Hub and Drive-ready exports."""
from __future__ import annotations

import csv
import io
import re
import zipfile
from datetime import date

from appconfig import ROOT

from .catalog import read_csv, validate

ROOT_DIR = ROOT / "demo" / "TOBI Enterprise Data"
SNAPSHOT = date(2026, 12, 17)
FOLDERS = {
    "Employee Records": ("Employees", "groups", "certify"),
    "Asset Inventory": ("Laptops", "Devices", "stock", "build", "custody"),
    "AV Equipment": ("print", "meeting"),
    "Network Reports": ("network_review", "network", "traffic"),
    "Server Reports": ("server_review", "runtime", "events"),
    "Procurement": ("budget", "spend"),
    "Software Licences": ("alerts", "licenses", "Microsoft access"),
    "Service Desk": ("ServiceNow", "Jira"),
    "Policies and SOPs": ("Role matrix",),
}
FILES = {k: ROOT_DIR / folder / (k + ".csv") for folder, names in FOLDERS.items() for k in names}
PERSON = {"groups": "employee", "build": "employee", "stock": "employee",
          "custody": "employee", "licenses": "user", "certify": "user"}


def available():
    """The optional local snapshot is not distributed with the application."""
    return FILES["Employees"].is_file() and all(path.is_file() for path in FILES.values())


def register(key):
    with FILES[key].open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def people(key):
    employees = register("Employees")
    if key == "stock":
        return [p for p in employees if p["status"] == "Preboarding"]
    names = {r[PERSON[key]] for r in register(key)}
    return [p for p in employees if p["name"] in names]


def named_employee(request):
    if not available():
        return None
    return next((p for p in register("Employees")
                 if re.search(r"\b" + re.escape(p["name"]) + r"\b", request, re.I)), None)


def access(person):
    """The plan, Teams and Copilot are separate fields, never inferred from each other."""
    row = next((r for r in register("Microsoft access") if r["employee_id"] == person["employee_id"]), None)
    return row or dict(plan="Microsoft 365", licence="Unknown", teams="Unknown", copilot="Unknown")


def access_summary(person):
    row = access(person)
    lines = [f"{row['plan']} · {row['licence']}",
             f"Teams · {row['teams']}",
             f"Microsoft 365 Copilot · {row['copilot']}"]
    if person["status"] not in ("Leaving", "On leave"):
        if row["teams"] == "Not enabled":
            lines[1] += ". Ask the Microsoft 365 team to check the licence and enable meetings and chat."
        if row["copilot"] == "Not assigned":
            lines[2] += f". If needed, give {person['manager']} a business reason for approval."
        if "Pending" in (row["teams"], row["copilot"]):
            lines.append("Check pending access with the service desk before requesting it again.")
    return "\n".join(lines)


def missing_access(person):
    if person["status"] in ("Leaving", "On leave"):
        return []
    row = access(person)
    return [name for name, key, missing in (("Teams", "teams", "Not enabled"),
                                           ("Copilot", "copilot", "Not assigned")) if row[key] == missing]


def access_draft(person, service):
    if service not in missing_access(person):
        return "I don’t see a new request to make for this service. Check the current access status first."
    reason = ("Please check the assigned licence and enable Teams for project chat and meetings."
              if service == "Teams" else
              "Please review eligibility for Microsoft 365 Copilot. Add the business reason and obtain "
              f"approval from {person['manager']} before assigning a licence.")
    return (f"{service} access for {person['name']} · {person['employee_id']}\n\n"
            f"{person['job_title']} · {person['project']} · {person['city']}\n"
            f"Start date · {person['start_date']}\n{reason} Please confirm when access is ready to test.")


def laptop_summary(person, findings):
    chosen = next((f for f in findings if f.status in ("Recorded", "Propose")), None)
    if not chosen:
        return f"No suitable laptop is available in {person['city']}. Ask the asset desk for a delivery date."
    tag = chosen.subject
    if chosen.status == "Recorded":
        return f"{person['entitlement_model']} · {tag} is already allocated. Confirm pickup with the asset desk."
    return (f"I recommend one {person['entitlement_model']} ({tag}) in {person['city']}. "
            "It’s available. The asset desk still needs to reserve it and confirm pickup.")


def profile(person):
    """Look up the employee's request and device only in the packaged offline registers."""
    service = "Jira" if person["request"].startswith("IT-") else "ServiceNow"
    ticket = next(t for t in register(service) if t["ref"] == person["request"])
    lines = [f"{person['name']} · {person['job_title']} · {person['status']}",
             f"{person['department']} · {person['business_unit']} · {person['city']} · {person['project']}",
             f"Manager · {person['manager']} · Start {person['start_date']}"]
    lines.append(access_summary(person))
    if person["last_day"]:
        lines.append(f"Last day · {person['last_day']}")
    lines.append(device_summary(person))
    lines.append(f"{service} · {ticket['ref']} · {ticket['title']} · {ticket['status']} · {ticket['assignment_group']}")
    return "\n\n".join(lines)


def device_summary(person):
    tag = person["asset_tag"]
    if not tag:
        return f"{person['entitlement_model']} requested · Awaiting allocation"
    laptop = next(a for a in register("Laptops") if a["asset_tag"] == tag)
    device = next(d for d in register("Devices") if d["asset_tag"] == tag)
    return f"{laptop['model']} · {tag} · {laptop['status']} · {device['compliance']}"


def availability():
    available = [a for a in register("Laptops") if a["status"] == "available" and a["custodian"] == "none"]
    lines = [f"{len(available)} laptops are available across the six offices."]
    for person in people("stock"):
        local = [a for a in available if a["office"] == person["office"] and a["model"] == person["entitlement_model"]]
        tags = ", ".join(a["asset_tag"] for a in local)
        lines.append(f"{person['city']} · {person['entitlement_model']} · {tags}")
    return "\n\n".join(lines)


def _stock(person):
    rows = []
    for asset in register("Laptops"):
        if asset["office"] != person["office"]:
            continue
        purchase = date.fromisoformat(asset["purchase_date"])
        age = (SNAPSHOT.year - purchase.year) * 12 + SNAPSHOT.month - purchase.month
        age -= SNAPSHOT.day < purchase.day
        rows.append(dict(employee=person["name"], entitlement=person["entitlement_model"],
                         asset=asset["asset_tag"], model=asset["model"], stock=asset["status"],
                         custodian=asset["custodian"], age=str(age)))
    validate("stock", rows)
    return rows


def records(key, name=None):
    if key == "stock":
        joiners = people(key)
        person = next((p for p in joiners if p["name"] == name), None) if name else joiners[0]
        return _stock(person) if person else []
    rows = read_csv(key, FILES[key].read_bytes())
    if name and key in PERSON:
        return [row for row in rows if row[PERSON[key]] == name]
    return rows


def archive():
    """Only export explicitly packaged fixtures. Never bundle added user files."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for path in [*FILES.values(), ROOT_DIR / "README.md", ROOT_DIR / "Policies and SOPs" / "Demo procedures.md"]:
            if path.is_file():
                bundle.write(path, path.relative_to(ROOT_DIR.parent))
    return buf.getvalue()
