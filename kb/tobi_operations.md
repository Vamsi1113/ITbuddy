# TOBI operations review guides

These are illustrative procedures for a local demonstration. Confirm company rules and thresholds with the designated owner. External references provide background. Examples and thresholds are TOBI design choices.

## Joiner group access

Example guidance only. Match an employer-verified identity and role to each explicitly mapped standard group. Exclude privileged groups, software and licences. Hold missing approvals and mismatches. Ask the group owner to confirm the exact user and group. Compare the subsequent membership export with that decision.

- Does this mapping apply to the employee’s current role?
- Is the user already a member through another entitlement?

Reference [Microsoft](https://learn.microsoft.com/entra/id-governance/what-are-lifecycle-workflows)

## Device provisioning

Example guidance only. Start with the approved asset reference. EUC checks build progress, policy compliance and any exception before scheduling delivery. Keep an unresolved build open. Obtain the delivery receipt independently of the build result. Send custody changes to Asset Management.

- Has EUC cleared all mandatory configuration checks?
- Does the receipt match the approved device and recipient?

Reference [Microsoft](https://learn.microsoft.com/en-us/intune/device-enrollment/windows/setup-status-page)

## Printer and scanner diagnosis

Example guidance only. Separate availability, driver and application issues. A reachable printer with a stalled queue suggests a print service or job issue. Check scanner device recognition and test a local scan independently of the business application. The technician owns repair and confirmation of usable output.

- Does another application produce the same symptom?
- Can the technician confirm device availability independently of the driver?

Reference [Microsoft](https://support.microsoft.com/en-gb/windows/hardware/printer/fix-printer-connection-and-printing-problems-in-windows)

## Asset allocation

Example guidance only. Reconcile each unique inventory tag with its stock and custody records. Check for an existing reservation first. Only consider free stock matching entitlement. The demo prefers the newest eligible device. The asset owner approves a reservation before EUC receives the reference. Reservation alone never proves physical custody.

- Is a device already reserved for this employee?
- Does the register match the physical inventory check?

Reference [NIST](https://www.nccoe.nist.gov/publication/1800-5/VolB/index.html)

## Asset handover and recovery

Example guidance only. Match the employee and asset tag against the allocation for a joiner or the current holder for a leaver. Logistics collects or delivers the equipment. Record signed receipt by the new employee or by stores before changing custody. Investigate mismatches with the custodian. Handle identity changes separately.

- Does the signed receipt name the expected recipient?
- Has logistics reconciled all assigned accessories?

Reference [NIST](https://www.nccoe.nist.gov/publication/1800-5/VolB/index.html)

## Annual budget scenarios

Example guidance only. Use a comparable annual run rate and document fixed additions separately. Apply each growth assumption to recurring actuals, then add the fixed amount once. Round category amounts to cents before consolidation. Flag wide ranges for discussion with Finance. The budget owner selects assumptions and publishes the approved plan.

- Which recurring cost has the widest scenario range?
- Will any one-time addition recur next year?

Reference [FinOps Foundation](https://www.finops.org/framework/capabilities/forecasting/)

## Spend anomalies and savings

Example guidance only. Compare like periods in one currency. The demo flags absolute changes of at least 20 percent or a missing baseline. Check a comparable quote against current spend. Route the option to procurement. Count invoice differences separately from forecasts and confirm equivalent volume, term and service before attributing a saving.

- Has usage volume changed since the baseline period?
- Does the quoted price cover the same service terms?

Reference [FinOps Foundation](https://www.finops.org/framework/capabilities/anomaly-management/)

## Network review evidence

Example guidance only. This register records existing reviewer decisions only. Retain the assigned owner, decision and evidence reference. A closed item with missing evidence stays open for administrative follow-up. Only the responsible team validates the decision.

- Is the assigned reviewer recorded?
- Is the evidence reference complete?

Reference [NIST](https://csrc.nist.gov/pubs/sp/800/61/r3/final)

## Network incident triage

Example guidance only. Group reports by site, service and time window. Keep the worst measured latency ratio and loss. Use the maximum affected count to avoid double counting. This demo flags twice the usual latency or at least 2 percent loss. Ask the owner to check site impact and confirm recovery with another comparable observation.

- Is the degradation isolated to this service?
- Does the next time window still show user impact?

Reference [Microsoft](https://learn.microsoft.com/en-us/azure/azure-monitor/alerts/alerts-dynamic-thresholds)

## Traffic and congestion

Example guidance only. Compare non-overlapping application rates at each site in matching windows. The demo flags utilization at 80 percent and large application increases of 20 percent of link capacity. Check whether deferrable work explains a peak. Protect interactive traffic. Obtain change approval and compare the next peak with the baseline.

- Is the increase explained by planned background activity?
- Would peak demand still be high without the largest increase?

Reference [Microsoft](https://learn.microsoft.com/en-us/azure/azure-monitor/alerts/alerts-dynamic-thresholds)

## Microsoft 365 licence optimization

Example guidance only. Compare activity across relevant services over a complete reporting period. The demo uses 90 inactive days for a reclaim review. Preserve protected seats and necessary features. Compare lower plans only when service fit is confirmed. Check leave, commitments and invoice changes with the licence administrator.

- Do all required workloads appear in the report?
- Does the contract allow a lower quantity at renewal?

Reference [Microsoft](https://learn.microsoft.com/en-us/microsoft-365/admin/activity-reports/activity-reports)

## Access review and certification

Example guidance only. Check account status, current need and the owner of each resource. Elevated or unclear entitlements require justification. The demo flags 90 days of inactivity for review. Absence of recent activity alone cannot establish that access is unnecessary. Retain reviewer decisions and separate administrator confirmation.

- Has the reviewer confirmed current business need?
- Is there a documented exception for intermittent access?

Reference [Microsoft](https://learn.microsoft.com/entra/id-governance/manage-access-review)

## M365 incident review

Example guidance only. Combine reports sharing a case reference. Review the highest open severity and whether business impact has been confirmed. Preserve unresolved signals even when related alerts are closed. The analyst validates scope, authorizes any response and checks recovery evidence.

- Which open source still needs analyst confirmation?
- Has the service owner confirmed business impact?

Reference [Microsoft](https://learn.microsoft.com/en-us/defender-xdr/incidents-overview)

## Server review evidence

Example guidance only. Track the owner and formal disposition of existing server review records separately from network reviews. Missing evidence requires follow-up even if the supplied status is closed. Decisions belong to the responsible engineering team.

- Has the owner signed off?
- Can the reviewer locate the referenced evidence?

Reference [NIST](https://csrc.nist.gov/pubs/sp/800/61/r3/final)

## Server performance anomalies

Example guidance only. Compare response time with the same service and workload period. In the demo, two consecutive windows at twice the usual latency or errors at 2 percent warrant owner review. Check releases and dependent service health before attributing cause. Verify fresh measurements after recovery. Capacity forecasting and patch schedules are separate.

- Did the slowdown coincide with a service release?
- Do comparable time windows show the same pattern?

Reference [Microsoft](https://learn.microsoft.com/en-us/azure/azure-monitor/alerts/alerts-dynamic-thresholds)

## Server log correlation

Example guidance only. Reconcile system and application summaries for the same server and interval. The demo flags at least five errors and at least three times normal volume. Preserve any security flag for the incident owner. Confirm user impact separately and retain a subsequent service health observation. Avoid treating simultaneous events as proof of causation.

- Is impact independently confirmed by the service owner?
- Are related reports still open in the next window?

Reference [NIST](https://csrc.nist.gov/pubs/sp/800/61/r3/final)

## Conference room setup

Example guidance only. Confirm the room, platform and sharing needs. Select the room microphone, speaker and camera. Test the display when presenting. For desktop Teams use Settings, Devices and Make a test call when available. Have a remote participant confirm both audio directions and visible content before the meeting.

- Can the far end hear the room and be heard?
- Can the far end see both the presenter and shared content?

Reference [Microsoft](https://support.microsoft.com/en-us/teams/calls-devices/manage-your-call-settings-in-microsoft-teams)
