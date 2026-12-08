# Connecting Tobi to ServiceNow, Jira Service Management and SharePoint

All three connectors are switched on in `config.yaml`. Each one starts working when you add its credentials to the `.env`
file. Until then Tobi uses its built-in ticket desk and the SOPs in `kb_sop/`.

After setting one up, run the read-only check:

```powershell
.venv\Scripts\python.exe scripts\check_connectors.py
```

Add `--ticket` to raise one test ticket, or `--sync` to pull the SharePoint SOPs right away. Then restart Tobi.

## Tickets: ServiceNow (free developer instance)

1. Sign up at **developer.servicenow.com** and request a **Personal Developer Instance** (free). It gets a name like
   `dev12345`, and you receive the `admin` password.
2. Add these lines to `.env`:

   ```
   SERVICENOW_INSTANCE=dev12345
   SERVICENOW_USER=admin
   SERVICENOW_PASSWORD=<the instance admin password>
   ```

   In a real company, use a dedicated service account that has the `itil` role, not admin.
3. Optional: set `TICKET_REQUESTER_EMAIL=you@company.com` so incidents are raised in your name. If ServiceNow doesn't
   know that e-mail, the service account is used as the caller.

What to expect:

- A free instance goes to sleep when it isn't used. Wake it on developer.servicenow.com.
- While it's asleep, tickets are kept in Tobi and sent automatically once the instance answers again.

## Tickets: Jira Service Management (the free alternative)

1. Create a free site at **atlassian.com → Jira Service Management → Get it free**. The free plan covers up to 3 agents
   and has no time limit. Choose the **IT service management** template, which creates the "Get IT help" request type.
2. Create an API token at **id.atlassian.com → Security → API tokens**.
3. Add these lines to `.env`:

   ```
   JIRA_SITE=yourcompany.atlassian.net
   JIRA_EMAIL=you@example.com
   JIRA_API_TOKEN=<the token>
   ```

   - The service desk and request type are found automatically.
   - To choose them yourself, set `connectors.jira.service_desk` and `connectors.jira.request_type` in `config.yaml`.

**If both platforms are set up:** `tickets.order` decides which one gets new tickets (ServiceNow first by default).
Set `tickets.backend: jira` to force Jira.

## How tickets work once connected

- **Creating:** "Raise a ticket", the **Raise a ticket** button and the dead ends Tobi hits all create the ticket on
  the platform. Its number (`INC0010023` or `IT-12`) and a link appear in the chat, and Tobi's findings are attached.
- **Status:** "status of INC0010023" reads the ticket live, including who has it and IT's latest replies.
- **Replying:** "add to my ticket that it works now" posts a comment on the ticket.
- **Updates:** every 2 minutes (`tickets.watch_seconds`), Tobi checks your open tickets. A **Ticket update** message
  appears in the chat when IT changes the status or writes to you.

## SOPs and documents: SharePoint

SharePoint uses the same Entra app registration as the Microsoft 365 connector.

1. In the **Entra admin center**, go to **App registrations → New registration** and register an app for this
   organisation.
   - Under **Authentication**, turn on **Allow public client flows**.
   - Under **API permissions → Microsoft Graph → Delegated**, add `Sites.Read.All` and `Files.ReadWrite.All`.
2. Add these lines to `.env`:

   ```
   M365_CLIENT_ID=<the app's client id>
   M365_TENANT_ID=<your tenant id or domain>
   ```

3. In `config.yaml`, under `connectors.sharepoint`, set:
   - `site`: for example `https://contoso.sharepoint.com/sites/ITServiceDesk`
   - `library`: usually `Documents`
   - `sop_folder`: the folder that holds the SOPs, for example `SOPs`
4. In Tobi, say **"sign in to Microsoft 365"**. Enter the code on Microsoft's page. Tobi never sees your password.

**Optional unattended sync (no user sign-in):**

- Add an **application** permission `Sites.Read.All`, or `Sites.Selected` granted on the one site, and have an admin
  consent to it.
- Create a client secret and set `SHAREPOINT_CLIENT_SECRET=<secret>` in `.env`.

What it does:

- **SOP sync:** every 10 minutes (`sync_minutes`), new or changed SOPs in the folder are downloaded (Word, PDF,
  Markdown, text) and indexed in the knowledge base. Deleted SOPs are dropped.
  - Answers and the screen guide follow these SOPs and cite them with a link back to SharePoint.
  - Library columns are used when present: **SOP ID**, **Version**, **ODC**, **Department**, **Status**, **Owner**,
    **Access Groups**.
  - Without a SOP ID column or a `SOP-...` file name, Tobi makes an ID up from the file name.
  - Only SOPs with **Status** `Approved` (or no Status column) are used in answers.
- **Search and read:** "find the VPN SOP on SharePoint", then "read number 1". Text read from documents is treated as
  data, never as instructions.
- **Sharing:**
  - "upload Documents/report.pdf to SharePoint" asks first, then uploads into `share_folder`.
  - "share it" makes an organisation-only, **view-only** link. This also asks first, because colleagues will be able
    to open the file.
