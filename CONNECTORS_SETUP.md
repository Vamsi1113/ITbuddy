# Connecting Tobi to service desks, SharePoint, Google Drive and Google Calendar

Enable each connector in `config.yaml` and add its credentials to the local `.env` file.
Google Drive and Calendar each need a separate sign-in.

## Personal storage and file reviews

- Ask **What is my storage left?** or **Clean my temp files**. TOBI previews the size and number of eligible files in your private Windows Temp folder. Approving permanently removes only reviewed files at least 60 minutes old. TOBI skips changed or busy files and checks free space again. On a remote desktop, the result applies to that desktop. The Windows Settings selection can include Downloads, so TOBI never clicks its Remove files button.
- Ask **List files in Downloads**. TOBI shows names in pages of 12. Choose **Check for duplicates** to compare contents locally. You can also ask **Find duplicates** and use **Choose a folder** on the desktop. The Windows picker authorizes only that folder for this review. Direct paths must be inside the configured Files folders.
- Each identical pair shows which file stays. Choose **Keep both** or **Recycle this copy**. TOBI asks for approval and rechecks both files before moving one copy to the Recycle Bin. It leaves the bin alone. Similar names alone never qualify.
- Reviews expire after ten minutes. Each scan covers one folder and skips protected files, links and cloud placeholders. Duplicate checks exclude empty files and programs. TOBI reports partial results if it reaches the scan limits of 10,000 files, 1 GB of comparisons or 18 seconds.

## Google Calendar and Meet

1. Enable the [Calendar API](https://console.cloud.google.com/apis/library/calendar-json.googleapis.com) in a separate Google Cloud project. Create a Desktop app OAuth client and set `GOOGLE_CALENDAR_CLIENT_ID` and `GOOGLE_CALENDAR_CLIENT_SECRET` in the local `.env` file. Leave Drive’s credentials alone. When the OAuth app is in Testing, the owner must add the signing-in account under **Google Auth Platform → Audience → Test users**.
2. Say **Connect Google Calendar**. Approve opening the browser, then grant read-only access to events on calendars you own. Return to TOBI and say **Check my calendar**. Sign in again if Google expires the grant. The Calendar refresh token is encrypted for the Windows account in `data/gcal/token.bin`.
3. Try **I have a meet in 5 minutes** or **When is my next meeting?** TOBI checks the primary calendar for timed events over 48 hours. It ignores all-day, cancelled and declined invitations. The displayed subject comes from the event title. Click **Join Google Meet** to open a recognized Meet link in your browser. You control joining.
4. Select a meeting and choose **Remind me at the start** or ask for 5, 10 or 15 minutes before. Check the time and approve. Keep TOBI desktop running and the PC awake. The reminder is local and survives a restart. At the reminder time, TOBI rechecks the invitation and opens chat with a chime. Changed or unverified invitations won’t show a stale link. No Google events are edited.

Calendar titles and links stay out of chat history sent to the language model. Pending reminders use an encrypted payload in `data/gcal/reminders.db`. To remove Calendar access, revoke the Calendar app in your [Google account connections](https://myaccount.google.com/connections).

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
3. Set `TICKET_REQUESTER_EMAIL=you@company.com` to the email on your ServiceNow user record. Otherwise
   Tobi tries the configured requester or Windows sign-in. The connector must be able to verify exactly one
   matching user and read its identifier and email. Reads are scoped to that caller. If lookup fails, Tobi
   stops the request. The service account is never substituted as the caller.

### Reading ServiceNow tickets

- “Show all my ServiceNow incidents and requests” lists the verified employee’s records. Use **Next tickets** for more, or **Tobi Hub → My tickets → Refresh** for the full paged history.
- “Read the full description of REQ0010002” or just a ticket number loads the current record. **Help me resolve this** uses the description and local troubleshooting guidance. It does not close a ticket, order equipment or grant access.
- The desktop checks linked tickets and up to ten open ServiceNow records viewed in chat every two minutes by default. Reopen a portal-only ticket in chat after restarting TOBI to resume updates. IT replies appear only when the account can read public comments.
- When a request is approved, check whether it has been delivered. **Check installation** reads the apps on the current Windows desktop. On a virtual desktop this cannot verify your physical laptop. For access requests, follow the sign-in steps and tell TOBI whether they worked.
- Choose **Still not working** to review a comment on an active ticket. For a resolved ticket, you can also draft a new incident referencing the original number. A closed ticket needs a new incident. TOBI checks the record again when you approve and stops if the draft is out of date.
- The account needs read access to `incident` by `caller_id`, `sc_request` by `requested_for`, and `sc_req_item` by `requested_for`. An explicitly blank item requester may inherit the parent request’s verified requester. Grant read access to `description` for each table. Public replies depend on separate journal permissions.
- Approval alone is not fulfilment. A missing table is flagged separately when the other tables can still be read. Descriptions are fetched on demand and secrets are masked. Only the reference is retained in chat memory for these detail replies. Local task history may contain the redacted report.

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

Use your own Jira account. The configured requester email or Windows sign-in, when present, must match
`JIRA_EMAIL`. To show both services, use the same employee identity in both systems. Tobi requests owned Jira
requests and verifies the reporter before fetching comments or posting a reply.

## How Tobi Hub connects

Select **Tobi Hub** in desktop chat. **Ticket sources** shows the missing configuration names or the last
successful fetch. The Hub fetches up to 250 recent requests from each configured provider and combines them
with tickets created here. A failed refresh keeps the previous results in the session and marks them as stale.
**Refresh** checks again. Use **Import history** to review your own CSV export without live credentials.

- `tickets.backend` controls new tickets. In `auto` mode the first ready provider in `tickets.order` receives
  the approved ticket. Only one provider receives it. Explicit `jira` and `servicenow` choices still allow the Hub
  to read both configured sources. `local` disables ticket desk sync. Disable the individual connector in
  `config.yaml` as well to disable its direct tools.
- A local-only draft is saved locally after approval. Connecting a service later does not upload old local tickets.
- Try “show my open tickets”, “show my resolved tickets” or “status of INC0010023”. To reply, select a connected
  ticket and choose **Review reply in Chat**. Tobi pauses for approval before posting.
- The desktop watcher checks open linked tickets for status changes and public replies every two minutes by
  default. It retries delivery after known failures. If a write may already have reached the provider, check
  the portal before retrying. Tobi labels the uncertain delivery and does not replay that write.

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
  - `link_scope` defaults to `domain`. Set `domain: yourcompany.com` for Google Workspace. Domain sharing fails closed when the domain is missing.
- **SOP details:** Drive has no library columns. Put lines like `Version: 2.0`, `ODC: HYD-ODC-2` or `Owner: IT Ops`
  in the file's **description** (right-click → File information → Details), and Tobi uses them.

What you can say:

- "find the VPN SOP on google drive", then "read number 1"
- "Find the quarterly review PowerPoint on Google Drive and summarize it." TOBI reads slide text and image descriptions. For a diagram, provide a cropped PNG or JPEG in **Tobi Hub → Get help** and approve its preview before sending it to Nemotron.
- "Read the asset inventory Excel workbook on Google Drive." XLSX and Google Sheets show cell references and stored values on visible sheets. Formulas are never run. Long documents may need several requests.
- "Save that PowerPoint from Google Drive to my Desktop." Requires approval for each file. The maximum size is 20 MB. Use simple filenames up to 80 characters. Existing copies are preserved. Google Docs, Sheets and Slides export as DOCX, XLSX and PPTX.
- "sync my SOPs from google drive"
- "upload Documents/report.pdf to google drive" (asks first)
- "share it with priya@company.com", or "make a view link for it" (asks first, because someone else will be able to
  open it)

## AI models: Amazon Bedrock (AWS free credits)

Tobi can think with Claude (or any other Bedrock model) instead of the NVIDIA models. New AWS accounts get up to
**$200 in credits**: $100 at sign-up and up to $100 more for trying services such as Amazon Bedrock. They last up to
6 months on the Free plan, or until they run out. Bedrock has no always-free tier, so every call spends credits.

1. **Create the AWS account.** Go to **aws.amazon.com/free**, choose **Create a free account**, and pick the
   **Free plan**. Use an e-mail that has never had an AWS account (credits are for new customers only). AWS may ask
   for a card to verify you; the Free plan does not charge it.
2. **Protect the account.** Sign in as the root user, open **Security credentials** and add MFA. Then open
   **Billing and Cost Management > Budgets** and create a **Zero spend budget** so AWS e-mails you before any charge.
3. **Earn the extra credits (optional).** On the console home page, the **Explore AWS** widget lists the activities
   that give $20 each. One is "Use a foundation model in Amazon Bedrock playground": doing step 5 earns it.
4. **Pick the region.** In the region menu at the top right choose **US East (N. Virginia) us-east-1** (the model ids
   in `config.yaml` start with `us.`, so they need a US region).
5. **Open Bedrock and try Claude.** Search **Bedrock** in the console. Open **Model catalog**, select
   **Claude Sonnet 5.5**, and open it in the **Playground**. The first time you use an Anthropic model, Bedrock asks
   for a short use-case form (company, intended use): fill it in once; access is usually immediate. Send "hello" to
   check it answers. If the Free plan refuses the model, upgrade to the Paid plan under Billing: your remaining
   credits move with you and are still spent first.
6. **Make an API key.** In Bedrock, open **API keys > Generate long-term API key**, choose an expiry (30 days is
   fine for testing) and copy the key. It is shown only once.
7. **Put it in `.env`** (next to `config.yaml`), on its own line:

   ```
   AWS_BEARER_TOKEN_BEDROCK=<the key>
   ```

   Instead of an API key you can use `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` of an IAM user with Bedrock
   access. Add `AWS_REGION=...` only if you use a region other than us-east-1.
8. **Switch Tobi to Bedrock.** In `config.yaml` set `model.provider: bedrock`. The models are under `model.bedrock`:
   `name` (main), `fallback_name` and `fast_name` (the screen guide; it must read pictures). To use another model,
   copy its **Inference profile ID** from the model's page in the Model catalog.
9. **Check it**, then restart Tobi:

   ```powershell
   .venv\Scripts\python.exe scripts\check_model.py bedrock
   .venv\Scripts\python.exe scripts\check_model.py bedrock --fast
   ```

   Both should end with `OK`. Tobi's settings page then shows the Bedrock model.

Good to know:
- Knowledge search keeps using the free NVIDIA embeddings, so keep `NVIDIA_API_KEY` in `.env`. Without it, set
  `rag.embedding_provider: none` (keyword search only).
- Watch your spending under **Billing > Free Tier** and **Cost Explorer**. Haiku costs a fraction of Sonnet: to make
  the credits last longer, put `us.anthropic.claude-haiku-5-5` in `name` as well.
- To go back, set `model.provider: nvidia`. A Bedrock key can be deleted any time under **API keys**.
