"""Fixed input contracts shared by chat, the Hub editor and the CSV importer."""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Review:
    name: str
    mode: str
    owner: str
    instructions: str
    schema: str
    examples: tuple[str, ...]
    keywords: str

    @property
    def fields(self):
        return dict(field.split(":") for field in self.schema.split())

    def sample(self):
        return [dict(zip(self.fields, line.split(), strict=True)) for line in self.examples]


# IDs are aliases, never credentials, addresses or arbitrary descriptions.
REVIEWS = {
    "groups": Review("Joiner group access", "AI", "Group owner",
        "One row per candidate directory group. Use an approved role mapping. Exclude apps and licences.",
        "employee:id verified:yn role:id policy_role:id group:id scope:standard/privileged member:yn",
        ("E17 yes analyst analyst BI-Readers standard no", "E17 yes analyst finance AP-Review standard no",
         "E17 yes analyst analyst Staff standard yes"),
        r"group membership|directory groups?|role.based access|joiner access|identity provisioning|access provisioning"),
    "build": Review("Device provisioning", "AI", "EUC lead",
        "Use an existing allocation. EUC is the end-user computing team. Enter recorded build and delivery checks.",
        "employee:id asset:id allocated:yn build:pending/failed/ready compliant:yn delivered:yn",
        ("E17 LT-17 yes ready yes no", "E19 LT-22 yes failed no no"),
        r"(?:laptop|desktop|device) provisioning|provision (?:a |the )?(?:new )?(?:device|laptop|desktop)|build readiness"),
    "print": Review("Printer and scanner diagnosis", "Assisted", "Print technician",
        "Record the results of technician checks. Use unknown when a check was unavailable.",
        "device:id kind:printer/scanner reachable:yn? driver:ok/error/unknown queue:clear/stuck/na/unknown test:pass/fail/unknown",
        ("PR-1 printer yes ok stuck fail", "SC-2 scanner yes error na fail"),
        r"scanner (?:diagnos\w*|driver|problem|offline|not working)|printer and scanner|print(?:er)? technician"),
    "stock": Review("Asset allocation", "AI", "Asset manager",
        "Compare candidate assets against ONE employee's approved entitlement. Custodian must be none for free stock. "
        "Age is in months. Use the same employee and entitlement on all rows.",
        "employee:id entitlement:id asset:id model:id stock:available/reserved/assigned/retired custodian:id age:months",
        ("E17 standard LT-17 standard available none 9", "E17 standard LT-12 standard available none 22",
         "E17 standard LT-14 standard assigned E29 8"),
        r"asset (?:allocation|lifecycle|inventory|planning)|allocate (?:a |an )?(?:laptop|asset)|allocation planning"),
    "custody": Review("Asset handover and recovery", "AI", "Manager and custodian",
        "Match each asset to the allocation or custody record. Use none for no receipt. Logistics handles physical movement.",
        "event:join/leave employee:id asset:id recorded_holder:id receipt_holder:id",
        ("leave E20 LT-20 E20 none", "join E17 LT-17 E17 E17", "leave E08 LT-08 E09 none"),
        r"asset (?:handover|recovery|matching|return|custody)|recover (?:a |the )?(?:laptop|asset)|leaver assets?"),
    "budget": Review("Annual budget scenarios", "Assisted", "Budget owner",
        "Use a single currency. Enter one complete year of recurring actual spend per category, approved fixed additions "
        "for next year and your low, base and high percentage assumptions.",
        "category:id annual:money additions:money low:rate base:rate high:rate",
        ("Hosting 120000 6000 -5 5 12", "Support 48000 0 0 3 8"),
        r"(?:yearly|annual|draft|prepare|plan|forecast|next year'?s?) (?:a |the )?(?:it )?budget|budget (?:planning|preparation|scenarios?|forecast)"),
    "spend": Review("Spend anomalies and savings", "AI", "Procurement owner",
        "Use one currency and equal periods. Compare actual cost to a normal period and a comparable supplier quote. "
        "Only a confirmed later invoice can support a realized difference.",
        "item:id typical:money actual:money quote:money confirmed:yn later_invoice:money",
        ("Storage 1000 1550 1150 no 0", "Support 950 970 920 yes 945"),
        r"spend (?:pattern|anomal|analys|spike|saving)\w*|savings? opportunit\w*|procurement savings"),
    "network_review": Review("Network review evidence", "Records only", "Network reviewer",
        "Record an existing review decision and evidence references only. No technical finding details.",
        "record:id owner:id decision:pending/assigned/closed evidence:id",
        ("NR-1 TeamA assigned none", "NR-2 TeamB closed DOC-21"),
        r"network review evidence|vapt (?:review|report|tracking|evidence)"),
    "network": Review("Network incident triage", "AI", "Network owner",
        "One window per site and service. Repeated site, service and window rows are correlated. "
        "Use latency in milliseconds and loss in percent.",
        "site:id service:id window:id usual_ms:positive now_ms:number loss:pct affected:count",
        ("HYD wifi AM 30 160 4 12", "HYD wifi AM 30 142 3 10", "PNQ vpn AM 35 37 0 0"),
        r"network (?:anomal\w*|incident triage|alert\w*|telemetry)|triage network"),
    "traffic": Review("Traffic and congestion", "AI", "Network change owner",
        "Enter non-overlapping app averages in Mbps for the same site and time window. Use one capacity per site.",
        "site:id app:id capacity:positive usual:number current:number",
        ("HYD Calls 100 28 35", "HYD Sync 100 10 55", "PNQ Web 200 15 19"),
        r"(?:network |bandwidth )?traffic (?:patterns?|analys\w*|trends?)|bandwidth (?:usage|analys\w*)|network congestion"),
    "licenses": Review("Microsoft 365 licence optimization", "Assisted", "Licence administrator",
        "Enter one seat per user and plan. Use monthly prices in one currency. Mark required or protected seats. "
        "For an alternative with no feature fit use the current price.",
        "user:id plan:id inactive_days:count protected:yn premium_needed:yn monthly:money alternative:money",
        ("U10 E5 100 no no 50 30", "U12 E5 8 no no 50 30", "U15 E5 120 yes yes 50 30"),
        r"(?:m365|microsoft 365|office 365) licen[cs]\w*|licen[cs]e (?:optim\w*|reclaim|sav\w*|downgrade|usage)|unused licen[cs]es"),
    "certify": Review("Access review and certification", "Assisted", "Access reviewer",
        "One record per user and resource. Confirm business need with the owner before a certification decision.",
        "user:id resource:id active:yn needed:yn? inactive_days:count elevated:yn",
        ("U01 Payroll no no 95 yes", "U02 BI yes yes 6 no", "U03 HR yes unknown 104 no"),
        r"access (?:reviews?|certification|recertification)|review (?:user |stale )?(?:permissions|access)|stale permissions"),
    "alerts": Review("M365 incident review", "Assisted", "Security analyst",
        "Use existing alert summaries. Use a shared case ID for related signals. No raw logs or personal details.",
        "case:id source:id severity:low/medium/high/critical impact:yn? resolved:yn",
        ("INC-11 Mail medium unknown no", "INC-11 Endpoint high yes no", "INC-14 Mail low no yes"),
        r"(?:defender|security|m365) (?:alert|incident)\w*|triage (?:security )?alerts"),
    "server_review": Review("Server review evidence", "Records only", "Server reviewer",
        "Track assigned decisions and administrator evidence references. Do not enter technical findings.",
        "record:id owner:id decision:pending/assigned/closed evidence:id",
        ("SR-1 TeamC closed none", "SR-2 TeamD assigned DOC-14"),
        r"server review evidence|server vulnerability (?:review|report|tracking|evidence)"),
    "runtime": Review("Server performance anomalies", "AI", "Service owner",
        "Use comparable service windows. Enter normal and current response times in milliseconds, error percent and "
        "consecutive slow windows. Excludes capacity and patching.",
        "server:id service:id normal_ms:positive response_ms:number errors:pct windows:count",
        ("S01 Orders 150 540 4 3", "S02 Reports 450 460 0 1"),
        r"server (?:performance|degradation|runtime|latency|anomal\w*)|service degradation|slow servers?"),
    "events": Review("Server log correlation", "AI", "Incident owner",
        "Group existing log summaries by server and window. Use one row per source with error counts. "
        "Do not upload raw event text.",
        "server:id window:id source:id normal:count errors:count impact:yn? security:yn",
        ("S01 AM System 2 24 yes no", "S01 AM Application 4 22 yes no", "S03 PM Audit 1 3 unknown yes"),
        r"server logs?|server (?:event|incident) (?:analysis|correlation|detection)|correlate (?:server )?logs"),
    "meeting": Review("Conference room setup", "Assisted", "AV technician",
        "Use pre-meeting checks for the actual room. Include the conferencing platform and presentation requirement.",
        "room:id platform:id camera:yn? audio:yn? network:yn? sharing:required/optional display:yn? test:pass/fail/unknown",
        ("Orchid Teams yes no yes required yes fail", "Cedar Zoom yes yes yes required no unknown"),
        r"(?:video conferenc\w*|conference room|meeting room|vc|av room) (?:setup|readiness|assistance|check|planning)|set up (?:a )?video conference"),
}


def convert(kind, value):
    text = str(value).strip() if value is not None else ""
    if kind == "id":
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,39}", text) or "  " in text:
            raise ValueError("Use a short alias with letters, digits, single spaces, dots, underscores or hyphens.")
        return text
    if kind in ("yn", "yn?") or "/" in kind:
        allowed = {"yn": "yes/no", "yn?": "yes/no/unknown"}.get(kind, kind)
        if text.lower() not in allowed.split("/"):
            raise ValueError(f"Choose {allowed}.")
        return text.lower()
    if not re.fullmatch(r"-?[0-9]{1,10}(?:\.[0-9]{1,2})?", text):
        raise ValueError("Enter a number with at most two decimal places.")
    n = Decimal(text)
    if kind in ("months", "count"):
        if n < 0 or n != int(n):
            raise ValueError("Enter a non-negative whole number.")
        return int(n)
    if ((kind == "rate" and not -100 <= n <= 1000) or (kind != "rate" and n < 0)
            or (kind == "pct" and n > 100) or (kind == "positive" and n == 0)):
        raise ValueError("Outside the allowed range.")
    return n


def validate(key, rows):
    fields = REVIEWS[key].fields
    if not 1 <= len(rows) <= 500:
        raise ValueError("Use between 1 and 500 rows.")
    result = []
    for i, row in enumerate(rows, 1):
        if set(row) != set(fields):
            raise ValueError("Use all and only the template columns.")
        clean = {}
        for field, kind in fields.items():
            try:
                clean[field] = convert(kind, row[field])
            except ValueError as error:
                raise ValueError(f"Row {i}, {field}. {error}") from None
        result.append(clean)
    return result


def read_csv(key, data):
    if not data or len(data) > 512 * 1024:
        raise ValueError("Choose a non-empty UTF-8 CSV up to 512 KB.")
    try:
        reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        headers = next(reader, [])
        if sorted(headers) != sorted(REVIEWS[key].fields):
            raise ValueError("Use the exact headers in the template, once each.")
        rows = []
        for line in reader:
            if len(line) != len(headers) or len(rows) >= 500:
                raise ValueError("Use up to 500 rows with the correct number of columns.")
            rows.append(dict(zip(headers, line)))
    except (csv.Error, UnicodeError):
        raise ValueError("Use a valid comma-separated UTF-8 file.") from None
    validate(key, rows)
    return rows


def write_csv(headers, rows):
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=list(headers))
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()
