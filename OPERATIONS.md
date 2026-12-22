# Using Operations in Tobi Hub

TOBI can analyze records from a file or a table without connecting to an enterprise system. These reviews belong to the existing assistant. No new department agents or background jobs run.

## Chat walkthroughs

**Office Wi-Fi** — Say “My Wi-Fi isn’t connecting.” Confirm the suggested desk to check this PC, choose **At home** for an offsite check, or choose **Different location** and enter a city and ODC. A visit lasts only for the current conversation. TOBI never changes the assigned seat or grants Wi-Fi access. In a remote desktop, check Wi-Fi on the physical laptop.

The sample starts at Hyderabad ODC 2, seat 3-B-17 when there is no local assignment. To try a restricted visit, select Pune ODC 1, then **Temporary access** and type “5 days” or choose **Permanent access**. Review the location, network and duration. **Decline the approval to test without submitting.** Approval sends an access ticket to the configured desk (currently a ServiceNow incident). IT still decides whether to grant access.

The rules in `config.yaml` are examples. In each office’s `wifi` section, `visiting_staff` can be `allowed` for managed employee laptops, `request` for approval, or `blocked`. A missing rule never implies permission. Personal devices follow the separate guest rule. The Hyderabad example allows managed employee laptops with a valid certificate. Pune requires prior approval and has no guest network.

For a local directory export, use the Git-ignored `data/user_seats.csv` with the header `login,odc,floor,seat` and one row per Windows login, for example `EXAMPLE\employee,HYD-ODC-2,3,3-B-17`. Use only authorized records on this PC. An existing file takes precedence. Missing or duplicate matches prompt for location. Without the file, TOBI checks configured overrides, the device seat list and the saved location, then the clearly labelled sample. Set `organisation.wifi_demo_seat` to `{}` outside the demo. This lookup does not query live Entra or verify an individual network entitlement.

**Onboarding** — Ask “I just joined” for a personal checklist. Use **Next**, **Back**, or **Finish**, or ask about Teams or Copilot directly. Each step shows one check and guidance. TOBI can prepare a personal access ticket for approval.

The optional employee directory in `demo/TOBI Enterprise Data` stays on the demo PC. With it installed, try “Show onboarding for Ananya Rao” for an employee example. Demo drafts stay local. **Full profile** shows the original summary. In **Tobi Hub → Operations**, select **Joiner group access** or **Asset allocation**, choose an employee and use **Onboarding step**. Without the directory, the personal checklist and built-in synthetic reviews still work.

## Try a review

1. Open **Tobi Hub → Operations** or ask TOBI **Show an example of asset allocation** and choose **Open this review in Tobi Hub**.
2. Select **Synthetic example**. The built-in example proposes LT-17. With the optional fictional TCS snapshot installed, choose a joiner to check their office stock or try **Show demo joiner group access for Ananya Rao** in chat.
3. For an AI workflow, select a proposal. **Approve simulation** substitutes the displayed fictional observations into a fresh copy of the sample and runs the checks again. **Decline simulation** leaves the example unchanged. The evidence download identifies the simulation. You can repeat it to compare alternatives.
4. For a real review, choose **Enter or import my records**. Download the header template or enter rows in the grid. Use the supplied aliases, field names and allowed values. The review updates locally. Download the CSV before switching reviews or leaving the page.
5. **Prepare an owner handoff** shows the proposed action and the check to request. Record an existing case or decision reference if available. Export the review to keep those notes. An entered reference does not establish approval or trigger an external action.
6. To check what changed, upload a separate **Follow-up CSV** using exactly the same columns and subject identifiers. Recheck the evidence as well as the status. A missing subject stays unverified. Use identical window labels to compare corresponding monitoring periods.

A synthetic approval has no effect on identity, inventory, hardware, invoices, services or tickets. Actual decisions, authentication, physical work and changes stay with the responsible organization. The application does not send a handoff or independently verify the source of a CSV.

## Data boundaries

- Keep the single-user Hub private on the Windows test machine. Enter approved, minimized records only in **Operations**. Ordinary chat uses TOBI's existing memory, audit and model settings.
- UTF-8 CSV with a header and commas, up to 512 KB and 500 data rows. Use short non-sensitive aliases instead of names, email addresses, log messages, credentials or internal links. Each alias begins with a letter or digit and permits single spaces, dots, hyphens and underscores. Use consistent spelling and case across files.
- Use one currency, one unit and comparable periods per analysis. Enter decimal values without thousands separators or currency symbols. Use percentage points, for example 5 for five percent. Fixed amounts are applied once. The Hub does not convert exchange rates.
- Session records are excluded from chat, ticket history, the knowledge base and training examples. Switching modes, changing reviews or clearing records discards working edits. Export before leaving. Protect downloaded records like the original input.
- **Ask Nemotron for a second opinion** is optional for up to 40 input rows. Review the exact evidence preview first. Temporary aliases, categories and qualitative signals may still reveal sensitive patterns. Only the explicit send button submits the preview and general review instructions to the configured NVIDIA model. No precise financial or telemetry values, input IDs or decision references are sent by this path. Model advice is displayed as text and cannot execute tools. If the model is unavailable, local results remain available.
- Public background references are linked in [the knowledge article](kb/tobi_operations.md). The example rules and thresholds are design assumptions for testing. The references do not establish an employer's approved thresholds or entitlements.

## Scope by business requirement

| Requirement | Review | Evidence and limits |
|---|---|---|
| 1.2 | Joiner group access | Compare verified role and supplied standard group mapping. Hold mismatches and privileged scope. No software licensing. |
| 1.3 | Device provisioning | Check assignment, build, compliance and delivery with EUC. No build deployment or allocation changes. |
| 2.2 | Printer and scanner diagnosis | Interpret availability, driver, queue and output tests. Technician confirms a print or scan. |
| 3.1 | Asset allocation | Check one employee against candidate inventory, existing custody and entitlement. Prefer the newest eligible asset in this example. |
| 3.4 | Asset handover and recovery | Match the recorded holder and receipt for each asset. Use none for a missing receipt and stores for a returned device. |
| 5.3 | Annual budget scenarios | Use prior recurring annual spend, low/base/high rates and fixed additions. Round categories before totaling. |
| 5.4 | Spend anomalies and savings | Compare baseline with actual spend and supplier quote. Enter 0 as the placeholder for an unconfirmed later invoice. Verify comparable volume before claiming savings. |
| 6.3 | Network review evidence | Administrative record only. Tracks an assigned review and evidence references. |
| 6.4 | Network incident triage | Group by site, service and time window. Retain the worst measurements and peak reported impact. |
| 6.5 | Traffic and congestion | Compare non-overlapping application averages against site capacity and normal use. |
| 8.2 | Microsoft 365 licence optimization | Compare seat usage and price alternatives. Preserve protected seats and required premium features. |
| 8.4 | Access review and certification | Flag stale, unneeded or elevated access for the reviewer. The administrator owns any changes. |
| 8.5 | M365 incident review | Group alerts by case and surface the highest open severity and impact for an analyst. |
| 9.4 | Server review evidence | Administrative record only. The responsible engineer supplies decisions and evidence. |
| 9.5 | Server performance anomalies | Compare response time and errors with normal service periods. Excludes capacity planning and patching. |
| 9.6 | Server log correlation | Group counts by server and window. Flag security indicators for the incident owner. Do not submit raw logs. |
| 11.1 | Conference room setup | Interpret device, presentation and test call checks. A technician verifies the experience at both ends. |

## Technical notes

- The review catalogue and examples live in [catalog.py](agent/operations/catalog.py). [analysis.py](agent/operations/analysis.py) implements local calculations, and [review.py](agent/operations/review.py) prepares the optional model request and rechecks example results.
- The public guide is ingested with the standard Markdown knowledge base. Retrieval uses the matching section and falls back to its bundled text while the index is unavailable or out of date. User records are never inserted into this document.
- Test with the project environment using `.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/test_operations.py tests/test_hub.py`. Tests use synthetic rows, temporary databases and simulated AI replies.
