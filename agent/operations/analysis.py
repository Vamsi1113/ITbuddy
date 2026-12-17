"""Local evidence calculations. No model, remote calls, ticket creation or system writes."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from .catalog import validate


@dataclass(frozen=True)
class Finding:
    subject: str
    status: str
    evidence: str
    action: str
    check: str
    change: tuple = ()   # (input index, replacement fields) for isolated example replay only


def _money(n):
    return f"{Decimal(n).quantize(Decimal('.01'), rounding=ROUND_HALF_UP):,.2f}"


def _group(rows, *fields):
    batches = defaultdict(list)
    for i, row in enumerate(rows):
        batches[tuple(row[f] for f in fields)].append((i, row))
    return batches


def _unique(rows, *keys):
    if len({tuple(r[k].casefold() for k in keys) for r in rows}) != len(rows):
        raise ValueError("Repeated " + " / ".join(keys) + ". Reconcile duplicates before reviewing.")


def _single(batch, field):
    values = {row[field] for _, row in batch}
    if len(values) != 1:
        raise ValueError(f"Conflicting {field} values. Reconcile the records first.")
    return values.pop()


def _groups(rows):
    _unique(rows, "employee", "group")
    for (employee,), batch in _group(rows, "employee").items():
        role = _single(batch, "role")
        verified = _single(batch, "verified")
        for i, r in batch:
            eligible = verified == "yes" and role == r["policy_role"] and r["scope"] == "standard"
            current = r["member"] == "yes"
            if not eligible:
                status, action = "Hold", "Check identity, role mapping and scope with the owner. Leave membership unchanged."
            elif current:
                status, action = "Recorded", "Already listed. Confirm the entitlement is still needed."
            else:
                status, action = "Propose", "Ask the group owner to approve this standard directory membership."
            yield Finding(employee + " / " + r["group"], status,
                          f"Verified {verified}, role {role}, mapped role {r['policy_role']}, {r['scope']}, member {r['member']}.",
                          action, "Compare the approved group and employee with a fresh membership export.",
                          ((i, {"member": "yes"}),) if eligible and not current else ())


def _build(rows):
    _unique(rows, "asset")
    for i, r in enumerate(rows):
        if r["allocated"] != "yes":
            status, action = "Hold", "Wait for Asset Management to confirm the assignment."
        elif r["build"] != "ready":
            status, action = "Hold", "Ask EUC to review the failed build." if r["build"] == "failed" else "Wait for EUC build evidence."
        elif r["compliant"] != "yes":
            status, action = "Hold", "Have EUC resolve the compliance exception before release."
        elif r["delivered"] != "yes":
            status, action = "Propose", "Send the ready device reference to EUC for delivery coordination."
        else:
            status, action = "Recorded", "Reconcile the delivery receipt with the approved allocation before closing."
        yield Finding(r["employee"] + " / " + r["asset"], status,
                      f"Allocated {r['allocated']}, build {r['build']}, compliant {r['compliant']}, delivered {r['delivered']}.",
                      action, "Check allocation, build, compliance and receipt for this asset.",
                      ((i, {"delivered": "yes"}),) if status == "Propose" else ())


def _stock(rows):
    _unique(rows, "asset")
    batch = list(enumerate(rows))
    employee = _single(batch, "employee")
    model = _single(batch, "entitlement")
    if employee.lower() == "none":
        raise ValueError("Enter an employee alias.")
    existing = [r["asset"] for r in rows if r["custodian"].casefold() == employee.casefold() and r["model"] == model
                and r["stock"] in ("assigned", "reserved")]
    available = sorted((r["age"], r["asset"], i) for i, r in batch if r["model"] == model
                       and r["stock"] == "available" and r["custodian"] == "none")
    for i, r in batch:
        if (r["stock"] == "available" and r["custodian"] != "none") or (
                r["stock"] in ("assigned", "reserved") and r["custodian"] == "none"):
            status, action = "Hold", "Reconcile this custody conflict before allocating the asset."
        elif r["asset"] in existing:
            status, action = "Recorded", "An allocation already exists. Check EUC handover status."
        elif existing:
            status, action = "Hold", "Avoid duplicate allocation. Check " + ", ".join(existing) + "."
        elif r["model"] != model or r["stock"] != "available":
            status, action = "Hold", "Exclude from this allocation. Check stock and entitlement."
        elif available and available[0][2] == i:
            status, action = "Propose", "Reserve the newest eligible unit for " + employee + " and pass its reference to EUC."
        else:
            status, action = "Alternative", "Keep available as an alternative. Reserve only one unit."
        yield Finding(r["asset"], status,
                      f"{r['model']} vs {model} requested, {r['age']} months, {r['stock']}, custodian {r['custodian']}.",
                      action, "Confirm the reservation against stock, then obtain a handover receipt.",
                      ((i, {"stock": "reserved", "custodian": employee}),) if status == "Propose" else ())


def _custody(rows):
    _unique(rows, "asset")
    for i, r in enumerate(rows):
        join = r["event"] == "join"
        expected = r["employee"] if join else "stores"
        receipt = r["receipt_holder"]
        if r["employee"].lower() in ("none", "stores") or r["employee"] != r["recorded_holder"]:
            status, action = "Hold", "Resolve the assignment mismatch with the custodian."
        elif receipt == expected:
            status, action = "Recorded", "Match the signed receipt to the asset ID before updating custody."
        elif receipt != "none":
            status, action = "Hold", "Investigate the unexpected recipient with logistics."
        else:
            status, action = "Propose", "Arrange delivery with logistics." if join else "Arrange collection and a stores receipt."
        yield Finding(r["asset"], status, f"{r['event']} {r['employee']}, record {r['recorded_holder']}, receipt {receipt}.",
                      action, f"Verify receipt by {expected}. Identity access is a separate workflow.",
                      ((i, {"receipt_holder": expected}),) if status == "Propose" else ())


def _print(rows):
    _unique(rows, "device")
    for r in rows:
        scan = r["kind"] == "scanner"
        if scan and r["queue"] != "na":
            raise ValueError("Use na for a scanner queue.")
        checks = []
        if r["reachable"] != "yes":
            checks.append("Check device availability and the assigned connection")
        if r["driver"] != "ok":
            checks.append("compare the driver with the approved model")
        if r["queue"] in ("stuck", "unknown"):
            checks.append("inspect the print queue and service status")
        if not checks and r["test"] != "pass":
            checks.append("compare a simple local test with the affected application")
        yield Finding(r["device"], "Review" if checks else "Recorded",
                      f"{r['kind']}, reachable {r['reachable']}, driver {r['driver']}, queue {r['queue']}, test {r['test']}.",
                      ". Then ".join(checks).capitalize() + "." if checks else "Confirm the output with the user.",
                      "Technician should verify a readable test scan." if scan else "Technician should verify the printed test page.")


def _meeting(rows):
    _unique(rows, "room")
    for r in rows:
        parts = ["network", "audio", "camera"] + (["display"] if r["sharing"] == "required" else [])
        issues = [f"{p} ({r[p]})" for p in parts if r[p] != "yes"]
        good = not issues and r["test"] == "pass"
        yield Finding(r["room"], "Recorded" if good else "Review",
                      f"{r['platform']}, sharing {r['sharing']}, test {r['test']}. " + (", ".join(issues) or "Required devices reported ready."),
                      ("Check " + ", ".join(issues) + " first. " if issues else "") +
                      f"Select the room devices in {r['platform']}" + (" and verify shared content." if "display" in parts else "."),
                      "AV technician should run a two-way test call and confirm sound and video with the far end.")


def _budget(rows):
    _unique(rows, "category")
    totals = [Decimal(0)] * 3
    for r in rows:
        if not r["low"] <= r["base"] <= r["high"]:
            raise ValueError("Use low ≤ base ≤ high for each category.")
        scenarios = [(r["annual"] * (1 + r[k] / 100) + r["additions"]).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
                     for k in ("low", "base", "high")]
        totals = [a + b for a, b in zip(totals, scenarios)]
        yield Finding(r["category"], "Draft",
                      f"Prior {_money(r['annual'])}, additions {_money(r['additions'])}, rates {r['low']} / {r['base']} / {r['high']}%.",
                      "Low / base / high " + " / ".join(map(_money, scenarios)), "Confirm recurring costs and one-time additions.")
    yield Finding("Annual total", "Draft", f"{len(rows)} categories. Range width {_money(totals[2] - totals[0])}.",
                  "Low / base / high " + " / ".join(map(_money, totals)), "Owner adjusts assumptions, approves and consolidates.")


def _spend(rows):
    _unique(rows, "item")
    for i, r in enumerate(rows):
        base, actual = r["typical"], r["actual"]
        delta = actual - base
        change = f"{delta / base:+.1%}" if base else "no prior baseline"
        spike = not base or abs(delta) >= base / 5
        saving = max(0, actual - r["quote"])
        paid = r["confirmed"] == "yes"
        result = (f"Later invoice difference {_money(actual - r['later_invoice'])}." if paid else
                  f"Potential saving {_money(saving)} per period.")
        action = "Validate equivalent volume, service and terms before attributing savings." if paid else (
            "Ask procurement to validate the quote and open a savings review." if saving else "Confirm the cost driver with the owner.")
        yield Finding(r["item"], "Recorded" if paid else "Propose" if saving else "Review" if spike else "Monitor",
                      f"{_money(base)} → {_money(actual)} ({change}). " + ("Check variance. " if spike else "") + result,
                      action, "Compare a later invoice for the same period length and volume.",
                      ((i, {"confirmed": "yes", "later_invoice": r["quote"]}),) if saving and not paid else ())


def _licenses(rows):
    _unique(rows, "user", "plan")
    total = 0
    for r in rows:
        reclaim = r["inactive_days"] >= 90 and r["protected"] == "no" and r["premium_needed"] == "no"
        downgrade = r["premium_needed"] == "no" and r["protected"] == "no" and r["alternative"] < r["monthly"]
        saving = r["monthly"] if reclaim else r["monthly"] - r["alternative"] if downgrade else 0
        total += saving
        yield Finding(r["user"] + " / " + r["plan"], "Review" if saving else "Keep",
                      f"{r['inactive_days']} inactive days, protected {r['protected']}, premium needed {r['premium_needed']}.",
                      ("Review reclaim" if reclaim else "Review downgrade" if downgrade else "Keep") +
                      f". Potential monthly saving {_money(saving)}.",
                      "Verify usage coverage, leave, feature fit and contract minimums with the owner.")
    yield Finding("Potential savings", "Estimate", f"{len(rows)} seats, one currency.",
                  f"Monthly {_money(total)}, annualized {_money(total * 12)}.", "Validate realized savings against future invoices.")


def _certify(rows):
    _unique(rows, "user", "resource")
    for r in rows:
        unused = r["active"] == "no" or r["needed"] == "no"
        uncertain = r["elevated"] == "yes" or r["needed"] == "unknown" or r["inactive_days"] >= 90
        yield Finding(r["user"] + " / " + r["resource"], "Review" if unused or uncertain else "Keep",
                      f"Active {r['active']}, needed {r['needed']}, inactive {r['inactive_days']} days, elevated {r['elevated']}.",
                      "Recommend rejection for reviewer consideration." if unused else
                      "Request fresh owner justification." if uncertain else "Recommend recertification for reviewer consideration.",
                      "Reviewer records a decision. Administrator confirms any removal with fresh evidence.")


def _records(rows):
    _unique(rows, "record")
    for r in rows:
        complete = r["decision"] == "closed" and r["evidence"].lower() != "none" and r["owner"].lower() != "none"
        yield Finding(r["record"], "Recorded" if complete else "Review",
                      f"Owner {r['owner']}, decision {r['decision']}, evidence {r['evidence']}.",
                      "Retain the decision record." if complete else "Ask the reviewer for a decision and evidence reference.",
                      "Only the responsible team can validate closure.")


def _alerts(rows):
    severity = ["low", "medium", "high", "critical"]
    for (case,), batch in _group(rows, "case").items():
        active = [r for _, r in batch if r["resolved"] != "yes"]
        sources = sorted({r["source"] for _, r in batch})
        level = max((r["severity"] for r in active), key=severity.index, default="none")
        impact = any(r["impact"] == "yes" for r in active)
        urgent = impact or level in ("critical", "high")
        yield Finding(case, "Urgent" if urgent else "Review" if active else "Recorded",
                      f"{len(active)} open, highest {level}, confirmed open impact {'yes' if impact else 'not reported'}. "
                      f"Sources {', '.join(sources)}.",
                      "Request immediate analyst review of impact and related alerts." if urgent else
                      "Ask the analyst to reconcile related alerts." if active else "Check the analyst's recovery evidence.",
                      "Analyst owns severity, response authorization and closure.")


def _network(rows):
    for subject, batch in _group(rows, "site", "service", "window").items():
        factor = max(r["now_ms"] / r["usual_ms"] for _, r in batch)
        loss = max(r["loss"] for _, r in batch)
        affected = max(r["affected"] for _, r in batch)
        bad = factor >= 2 or loss >= 2
        status = "Propose" if bad else "Review" if affected else "Monitor"
        yield Finding(" / ".join(subject), status,
                      f"{len(batch)} reports grouped. Worst latency {factor:.2f}× normal, loss {loss}%, peak affected {affected}.",
                      "Compare service and site health. Ask the owner to review the approved recovery plan." if bad else
                      "Check reported user impact." if affected else "No threshold crossed. Observe the next window.",
                      "Recheck latency, loss and user impact together.",
                      tuple((i, {"now_ms": r["usual_ms"], "loss": 0, "affected": 0}) for i, r in batch) if bad else ())


def _traffic(rows):
    _unique(rows, "site", "app")
    for (site,), batch in _group(rows, "site").items():
        capacity = _single(batch, "capacity")
        usage = sum(r["current"] for _, r in batch)
        baseline = sum(r["usual"] for _, r in batch)
        i, lead = max(batch, key=lambda pair: pair[1]["current"] - pair[1]["usual"])
        growth = lead["current"] - lead["usual"]
        busy = usage >= capacity * Decimal("0.8")
        candidate = busy and growth > 0
        yield Finding(site, "Propose" if candidate else "Review" if busy or growth >= capacity / 5 else "Monitor",
                      f"{baseline} → {usage} Mbps of {capacity} ({usage / capacity:.1%}). "
                      + (f"Largest increase {lead['app']} +{growth} Mbps." if growth > 0 else "No positive app growth."),
                      f"Check whether {lead['app']} work can move off peak without disrupting live traffic." if candidate else
                      "Review demand with the site owner." if busy else "Compare with another similar window.",
                      "Compare peak use and user experience after any approved change.",
                      ((i, {"current": lead["usual"]}),) if candidate else ())


def _runtime(rows):
    _unique(rows, "server", "service")
    for i, r in enumerate(rows):
        factor = r["response_ms"] / r["normal_ms"]
        sustained = factor >= 2 and r["windows"] >= 2
        issue = sustained or r["errors"] >= 2
        yield Finding(r["server"] + " / " + r["service"], "Propose" if issue else "Review" if factor >= 2 else "Monitor",
                      f"Response {factor:.2f}× baseline, slow windows {r['windows']}, errors {r['errors']}%.",
                      "Check service dependencies and recent releases with the owner. Review the approved recovery plan." if issue
                      else "Confirm whether the slowdown persists." if factor >= 2 else "Continue observing.",
                      "Compare service latency and errors across two fresh windows.",
                      ((i, {"response_ms": r["normal_ms"], "errors": 0, "windows": 0}),) if issue else ())


def _events(rows):
    _unique(rows, "server", "window", "source")
    for subject, batch in _group(rows, "server", "window").items():
        actual = sum(r["errors"] for _, r in batch)
        base = sum(r["normal"] for _, r in batch)
        security = any(r["security"] == "yes" for _, r in batch)
        impacted = any(r["impact"] == "yes" for _, r in batch)
        unusual = actual >= max(5, 3 * base)
        status = "Urgent" if security else "Propose" if unusual and impacted else "Review" if unusual or impacted else "Monitor"
        yield Finding(" / ".join(subject), status,
                      f"{len(batch)} sources. {base} usual vs {actual} errors. Security flag {'yes' if security else 'no'}.",
                      "Escalate to the incident owner for authorized investigation." if security else
                      "Compare the service timeline and review recovery with its owner." if status != "Monitor" else "Observe the next interval.",
                      "Owner confirms service recovery and reviews remaining signals.",
                      tuple((i, {"errors": r["normal"], "impact": "no"}) for i, r in batch) if status == "Propose" else ())


_HANDLERS = dict(groups=_groups, build=_build, print=_print, stock=_stock, custody=_custody,
                 budget=_budget, spend=_spend, network_review=_records, network=_network, traffic=_traffic,
                 licenses=_licenses, certify=_certify, alerts=_alerts, server_review=_records,
                 runtime=_runtime, events=_events, meeting=_meeting)


def analyze(key, rows):
    return list(_HANDLERS[key](validate(key, rows)))
