# Connecting Tobi to ServiceNow, Jira Service Management, SharePoint and Google Drive

All four connectors are switched on in `config.yaml`. Each one starts working when you add its credentials to the `.env`
file. Until then Tobi uses its built-in ticket desk and the SOPs in `kb_sop/`.

After setting one up, run the read-only check:

```powershell
.venv\Scripts\python.exe scripts\check_connectors.py
```

Add `--ticket` to raise one test ticket, or `--sync` to pull the SharePoint and Google Drive SOPs right away. Then restart Tobi.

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

## SOPs and documents: Google Drive (when SharePoint is not reachable)

Use this when Tobi runs somewhere that cannot reach SharePoint, for example an Azure Virtual Desktop. It does the
same jobs as the SharePoint connector: SOP sync into the knowledge base, search and read, upload, and view-only sharing.
It uses your own Google account: a free Gmail account works, and a Google Workspace account works too.

**What you need (two values for `.env`):** an OAuth client ID and client secret of type **Desktop app**.

1. Go to **console.cloud.google.com** and sign in with the Google account you want Tobi to use.
2. Create a project: **Select a project → New project**, name it `Tobi`, then **Create**.
3. Switch on the Drive API: **APIs & Services → Library**, search **Google Drive API**, then **Enable**.
4. Set up the consent screen (**APIs & Services → OAuth consent screen**, or **Google Auth Platform → Branding**):
   - App name `Tobi`, and your e-mail as the support and developer contact.
   - Audience: **External** for a Gmail account, or **Internal** for a Workspace account.
   - With **External**, add your own address under **Test users**.
5. Create the client: **APIs & Services → Credentials → Create credentials → OAuth client ID**.
   - Application type: **Desktop app**. Name: `Tobi desktop`.
   - Copy the **Client ID** and **Client secret**.
6. Add these lines to `.env` (never to config.yaml):

   ```
   GOOGLE_CLIENT_ID=<the client id>.apps.googleusercontent.com
   GOOGLE_CLIENT_SECRET=<the client secret>
   ```

7. In Google Drive, make a folder called **Tobi SOPs** and put your SOP files in it.
   - Word, PDF, Markdown, text and Google Docs all work.
   - A name like `SOP-IT-NET-002 VPN.docx` keeps that SOP ID. The files in `SOP-library/organisation-SOPs/` can be
     uploaded as they are.
8. Restart Tobi and say **"sign in to Google Drive"**.
   - Approve the card, and Google's sign-in page opens in the browser.
   - Choose your account. Click **Continue** on the "Google hasn't verified this app" page (it is your own app), then
     **Allow**.
   - The page says "Google Drive is connected". Tell Tobi **"done"**.
9. Check it:

   ```powershell
   .venv\Scripts\python.exe scripts\check_connectors.py --sync
   ```

**Good to know:**

- **The sign-in is kept** encrypted for your Windows user (`data/gdrive/token.bin`), so you sign in once.
  - While the consent screen is in **Testing** (External), Google ends the sign-in after **7 days**. Tobi then asks you
    to sign in again.
  - To avoid that, click **Publish app** on the consent screen. For your own use, the unverified-app warning is fine.
- **On an AVD the sign-in still works,** because the browser and Tobi run on the same virtual desktop. Google sends
  the answer to `http://127.0.0.1:<port>` on that machine.
  - If the AVD blocks google.com, ask IT to allow `accounts.google.com`, `oauth2.googleapis.com` and
    `www.googleapis.com`.
- **Access:** Tobi asks for full Drive access (`auth/drive`) so it can read the SOP folder, search your files and
  upload into folders. It can only reach what your Google account can reach. Say "sign out of Google Drive" to revoke it.
- **Settings** in `config.yaml` under `connectors.gdrive`:
  - `sop_folder`: a folder name, its ID, or its `drive.google.com/drive/folders/...` address.
  - `share_folder`: where uploads go. It is created if it is missing.
  - `sync_minutes`, `max_upload_mb`.
  - `link_scope`: `anyone` (anyone with the link can view), or `domain` together with `domain: yourcompany.com` for
    Workspace.
- **SOP details:** Drive has no library columns. Put lines like `Version: 2.0`, `ODC: HYD-ODC-2` or `Owner: IT Ops`
  in the file's **description** (right-click → File information → Details), and Tobi uses them.

What you can say:

- "find the VPN SOP on google drive", then "read number 1"
- "sync my SOPs from google drive"
- "upload Documents/report.pdf to google drive" (asks first)
- "share it with priya@company.com", or "make a view link for it" (asks first, because someone else will be able to
  open it)
