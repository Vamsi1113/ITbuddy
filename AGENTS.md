# Tobi (IT Buddy): the end-to-end guide for whoever works on this project next

This file explains the whole project, for a person or an AI agent picking up the work:
- what Tobi is for
- how a message travels through it
- which models and APIs it calls
- every agent and tool
- the safety rules
- the knowledge base and the connectors
- the user interfaces and the data it keeps
- the tests, and how to extend it

Read it before changing anything. Paths are relative to this folder (`it-buddy/`). Every count here was checked against the code on 2026-12-11. If the code has changed since, re-check them with the command in section 18.

---

## 0. Ground rules

- **Run Tobi only on the test machine or test VM.** After approval it changes real Windows settings, closes apps and moves files to the Recycle Bin. Never run it on a real employee's PC.
- **Secrets live only in `.env`**, which is git-ignored. Never print, log, copy or commit their values.
  - `data/` is also git-ignored. It holds tokens, the audit log, the RAG index and the chat memory.
- **Ask after cleanup.** At the end of each work session with changes, summarize the changes and ask the owner whether to commit and push them to `https://github.com/Vamsi1113/ITbuddy` on `main`. Wait for explicit approval before committing or pushing.
- **Clean up after testing.** Before ending each session, remove all test files, scratch scripts and temporary test outputs you created in that session. Preserve pre-existing tests and user files.
- **Safety lives in Python, never in a prompt.** Prompts guide the model; `safety/policy.py` decides what may run.
  - Never weaken the policy gate, the risk tiers, the allow-lists or the redaction to make a feature work.
- **Write every user-facing sentence for non-technical staff:** short, friendly, first person, no jargon.
- **Run the full test suite before handing work back:** `.venv\Scripts\python.exe -m pytest -q`. It has 677 tests and takes about 5 minutes.

---

## 1. What Tobi is and why it exists

Tobi is a **Windows desktop IT-support agent**. It is built for employees of an organisation with several offshore delivery centres (ODCs).

It sits on the desktop as a small 3D mascot; clicking it opens a chat window. The user writes in everyday English, often misspelled. Tobi then:

1. **Understands** the message, using the earlier conversation to resolve follow-ups, typos and shorthand.
2. **Measures the real computer** with read-only checks (CPU, memory, disk, network, printers, settings, event logs) instead of guessing.
3. **Answers** from one of three places:
   - those measurements
   - the company knowledge base and SOPs, with citations
   - its own general knowledge, clearly labelled, when the company sources have nothing
4. **Fixes** what it safely can, only after the user approves the exact change on an approval card. Examples: close an app, clean temp files, flush DNS, clear a print queue, open the right Settings page.
5. **Verifies** the fix by running the checks again and showing the before and after values.
6. **Escalates** what it must not or cannot do as a ticket with all findings attached.
   - Examples: password resets, installs outside the approved catalogue, admin rights, security changes, other people's data.
   - The ticket goes to ServiceNow or Jira Service Management when connected, otherwise to Tobi's own ticket desk.
   - Tobi then follows the ticket for the user.
7. **Guides** the user step by step through pages they must use themselves by reading the window as it changes. Examples: password reset, MFA, out-of-office, Windows Update.
8. **Applies the organisation's rules for the user's ODC**, such as which printers, Wi-Fi and VPN they may use.
   - The rules come from SOPs and a structured rules catalogue.
   - Tobi works out where the user sits, including inside an Azure Virtual Desktop (AVD).
9. **Logs everything** to a local audit log: request, route, plan, every tool call, approvals, results and tickets.

Design principles that run through all the code:
- **The model chooses; Python decides and executes.** Tools are fixed functions with typed, allow-listed arguments.
- **Every tool has a risk tier, R0 to R3.** R1 and R2 need approval; R3 is never done by the agent.
- **Everything Tobi reads is untrusted data, never instructions.** That covers tools, files, web pages, mail, SOPs and screens.
- **Tobi degrades gracefully.** No API key, no network or a missing library must never crash it.
  - It falls back to the local model, keyword search or the built-in ticket desk.
  - It tells the user what is missing.

---

## 2. Quick facts

| Item | Value |
|---|---|
| Language and platform | Python 3.11+ (venv in `.venv`, Python 3.13 in use), Windows 10/11 only |
| Agent framework | LangGraph `StateGraph` with a SQLite checkpointer; pauses for approval with `interrupt()` |
| Main chat model | NVIDIA cloud `nvidia/nemotron-3-ultra-550b-a55b`. Backup: `nvidia/nemotron-3.5-super-vl-120b-a12b`. Last resort: local Ollama `qwen2.5:7b` |
| Guide-mode model | `nvidia/nemotron-3.5-super-vl-120b-a12b` (fast, and can read a screenshot) |
| Optional provider | Amazon Bedrock (`model.provider: bedrock`): Claude Sonnet 5.5 main, Claude Haiku 5.5 backup and guide |
| Embeddings | NVIDIA `nvidia/nemotron-3.5-embed-1b`, then `nvidia/nemotron-3-embed-1b`. Alternatives: local sentence-transformers, or none |
| Tools | 136 tools in 24 tool domains: 87 R0 (read-only), 41 R1, 8 R2, 0 R3 |
| Agents | 14 routing domains in `agent/specialists.py`; 22 sub-agents shown in the UI catalogue (`agent/catalog.py`) |
| Connectors | 15 in `connectors/base.py`: 4 built-in, 3 local, 8 cloud |
| Knowledge | 23 company articles (`kb/`), 590 Microsoft Learn articles in 19 areas (`kb_vendor/microsoft_learn/`), 12 SOPs (`kb_sop/`), plus SOPs synced from SharePoint and Google Drive |
| User interfaces | Desktop mascot and chat window (pywebview), Streamlit console (`app.py`, port 8501), CLI (`cli.py`) |
| Tests | 677 tests in 26 test files (`tests/`), about 5 minutes |
| Repo | github.com/Vamsi1113/ITbuddy, branch `main` |

---

## 3. Repository map

```
it-buddy/
  run_desktop.py        desktop app: mascot window + chat window (pywebview), single instance, watchdog
  start_desktop.bat     starts run_desktop.py
  app.py                Streamlit console: Chat, Agents and connectors, Tickets, History
  cli.py                terminal runner: python cli.py "my pc is slow" [--yes|--no] [--auto]
  appconfig.py          loads config.yaml once (cfg(...)), loads .env into the environment, data paths
  config.yaml           ALL settings (models, memory, guide, limits, allow-lists, organisation, connectors, rag)
  ui_theme.py           Streamlit styling
  requirements.txt      dependencies
  agent/                the brain
    graph.py            LangGraph workflow and its nodes (route, diagnose, gate, approval, execute, verify, report)
    router.py           fast_route (regex rules in Python) and the model router
    specialists.py      the 14 domains; plan/answer/verify engine; ComputerUse task picker; slow-PC explainer
    autopilot.py        the general agent loop (think -> run or approve -> think)
    memory.py           conversation memory, compaction, the "understand" step
    llm.py              model clients (NVIDIA, Ollama), ask_json with retries
    prompts.py          every system prompt
    guide.py            guide mode engine (GuideSession, playbooks, model and vision steps)
    guided.py           guided self-service tasks (MFA, out of office ...); guide context from SOP, KB or web
    choices.py          clickable next-step buttons
    basis.py            the "Steps taken" lines under an answer
    voice.py            how Tobi words offers, "done", "failed" and "declined"
    live.py             live-view screenshots after changes
    catalog.py          the 22 sub-agents shown in the UI
    runner.py           start/resume the graph (used by the CLI, Streamlit and the desktop bridge)
  tools/                the tool catalogue (each module registers its tools with @tool)
    registry.py         ToolSpec, Param, @tool, validate_args, tools_for; imports every tool module
    powershell.py       the ONLY way tools run PowerShell: fixed scripts, one argument via env var ITB_ARG
    performance.py storage.py network.py settings.py software.py devices.py printing.py logs.py security.py
    account.py knowledge.py tickets.py org_context.py org_rules.py desktop.py automation.py browser.py
    fileops.py pdfprint.py screen.py windows.py knownfolders.py urlsafe.py
  connectors/           systems beyond this PC
    base.py             connector registry, GUARDS (extra argument checks), domain_ready()
    files.py shell.py web.py msgraph.py sharepoint.py gdrive.py servicenow.py jira_sm.py itsm.py textutil.py
  rag/                  retrieval-augmented generation
    index.py ingest.py retrieval.py embed.py sop_ingest.py tools_rag.py startup.py error_catalog.py
  safety/               policy.py (gate + ToolRunner), audit.py (SQLite audit), redact.py (secret removal)
  desktop/              bridge.py (JS <-> Python Api), winanim.py (window animation),
                        web/ (index.html, app.js, style.css, pet.html, vendor/three.min.js)
  kb/                   23 company how-to and troubleshooting articles (Markdown, samples)
  kb_sop/               12 organisation SOPs with front matter (samples) + README.md
  kb_vendor/microsoft_learn/   590 imported Microsoft Learn articles (CC BY 4.0, see NOTICE.md)
  organisation/         seats.csv (computer -> ODC, floor, seat) + README.md (samples)
  SOP-library/          an exported, shareable copy of kb/ and kb_sop/ (scripts/export_sop_library.py)
  scripts/              check_connectors.py, check_model.py, init_rag.py, import_mslearn.py,
                        export_sop_library.py, install_app.py
  tests/                pytest suite + conftest.py
  assets/               logo.png, favicon.png, itbuddy.ico
  README.md             user-facing overview (its "58 tools in 12 specialists" table is OUT OF DATE, see section 2)
  CONNECTORS_SETUP.md   step-by-step setup for ServiceNow, Jira Service Management, SharePoint, Google Drive
  RAG_IMPLEMENTATION_DOC.md   design notes for the rag/ package
  data/                 (git-ignored) runtime data, see section 15
  .env                  (git-ignored) secrets, see section 14
```

---

## 4. How to run it

```powershell
# one-time setup
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
# then put NVIDIA_API_KEY=nvapi-... in .env (free key from build.nvidia.com)

# desktop app (the real product)
.\.venv\Scripts\python.exe run_desktop.py            # mascot bottom-right; click it to chat
.\.venv\Scripts\python.exe run_desktop.py --open     # start with the chat already open
.\.venv\Scripts\python.exe run_desktop.py --demo "my pc is slow"   # send one message (for checks and demos)
.\.venv\Scripts\python.exe scripts\install_app.py    # Desktop and Start menu icon "Tobi" (--uninstall removes it)

# web console and terminal
.\.venv\Scripts\python.exe -m streamlit run app.py   # http://localhost:8501
.\.venv\Scripts\python.exe cli.py "Is developer mode on?" --yes
.\.venv\Scripts\python.exe cli.py --auto "summarise my unread email"

# checks
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\check_connectors.py [--sync] [--ticket]
.\.venv\Scripts\python.exe scripts\init_rag.py       # rebuild the knowledge index (the app also does this at start)
```

Running and supervision:
- Only one desktop copy runs, enforced by the lock file `data/desktop.pid`. Launching Tobi again opens the running chat, or replaces a frozen one.
- A watchdog restarts the window if it stops answering. Log: `data/desktop.log`.
- Ollama is needed only if `model.provider: ollama` is set, or as the fallback when the cloud fails.

---

## 5. Models and AI APIs

Code: `agent/llm.py` and `rag/embed.py`. Settings: `model`, `guide` and `rag` in `config.yaml`.

### 5.1 Chat models

**Choosing the provider.** `model.provider` is `nvidia` (the default), `bedrock` or `ollama`.

**Amazon Bedrock** (paid from AWS credits; setup in `CONNECTORS_SETUP.md`).
- Client: `BedrockChat`, boto3 `bedrock-runtime` **Converse** API, so any Bedrock model id works.
- Sign-in: `AWS_BEARER_TOKEN_BEDROCK` (a Bedrock API key; needs boto3 1.39+), or the usual AWS keys or profile. Region: `model.bedrock.region` or `AWS_REGION`.
- Models: `model.bedrock.name` (`us.anthropic.claude-sonnet-5-5`), `fallback_name` and `fast_name` (`us.anthropic.claude-haiku-5-5`; the guide's steps and pictures, via `llm.fast_model()` and `llm.ask_image()`).
- Retries: throttling and service errors wait and retry (4 attempts); access, validation and not-found errors move to the next model; then the local Ollama model if `model.bedrock.fallback_to_ollama`.
- Embeddings stay on NVIDIA (`rag.embedding_provider`).
- Check: `.venv\Scripts\python.exe scripts\check_model.py bedrock [--fast]`.

**NVIDIA API catalogue.**
- Endpoint: OpenAI-compatible `POST https://integrate.api.nvidia.com/v1/chat/completions`.
- Key: bearer token from the environment variable `NVIDIA_API_KEY`.
- Client: `NvidiaChat`, built on plain `requests`, no SDK.
- Order tried: a model the call prefers (if any), then `model.nvidia.name`, then `model.nvidia.fallback_name`.
- Retries:
  - Up to 4 attempts per model.
  - HTTP 429 and 5xx wait and retry (honouring `Retry-After`, at most 15 s).
  - Other errors move on to the next model.
- Request settings: `max_tokens 4096`, `temperature 0`. `extra_body` adds request fields, for example `reasoning_effort`.
- If every cloud model fails and `fallback_to_ollama: true`, the local Ollama model answers.

**Ollama (local).**
- Client: `langchain_ollama.ChatOllama`.
- Model `qwen2.5:7b` at `http://localhost:11434`, JSON format, `num_ctx 4096`.
- Kimi (`moonshotai/kimi-k3.1-pro`) also works with the NVIDIA key: put it in `model.nvidia.name`.

**What leaves the machine.**
- Every message is redacted (`safety.redact`) before it leaves: passwords, tokens, keys and card numbers are removed.
- The request text and tool results (system data) DO go to the cloud. Use `ollama` when that is not acceptable.

### 5.2 `ask_json(system, user, validate, model=None)`

Every model call that drives logic goes through this function:
1. The reply must be one JSON object. `<think>` blocks and code fences are stripped first.
2. `validate(dict)` cleans the object or raises `ValueError`.
3. A rejected reply is retried `limits.malformed_output_retries` times (2), with the rejection reason added to the prompt.
4. After that it raises `MalformedOutput`.

Validators also run the policy check, so the model is told why a step would be blocked and can choose again. For example, Autopilot rejects a tool the gate would block.

### 5.3 Where models are called (one short call each)

| Call | Prompt (`agent/prompts.py`) | Code |
|---|---|---|
| Understand an unclear message or a follow-up | `UNDERSTAND` | `memory.understand` |
| Compact old turns into a running summary | `COMPACT_MEMORY` | `memory.summarize` |
| Route to a specialist (when no regex rule matched) | `ROUTER` | `router.route` |
| Plan 1 to 4 read-only checks | `PLANNER` | `specialists.plan` |
| Answer from tool output and pick at most one fix | `ANSWER` (+ `HOWTO_GUIDANCE`) | `specialists.answer` |
| Answer from general knowledge when the KB has nothing | `GENERAL_ANSWER` | `specialists.general_answer` |
| Explain a slow PC from measurements | `SLOW_PC` | `specialists.explain_slowness` |
| Small talk and greetings | `CHAT` | `specialists.chat_reply` |
| Ticket intake | `IT_REQUEST` | `specialists.intake` |
| Pick a computer task, or write a note | `COMPUTER_USE`, `NOTE_WRITER` | `ComputerUse.pick_task`, `compose_note` |
| Autopilot: next tool or final answer | `AUTOPILOT` (with the live tool catalogue) | `autopilot.think_node` |
| Guide mode: next step from screen text or a picture | `GUIDE` | `guide.model_step`, `guide.vision_step` |

### 5.4 Embeddings (`rag/embed.py`)

| `rag.embedding_provider` | What it uses |
|---|---|
| `nvidia` (default) | NVIDIA embeddings endpoint with the same key; models from `rag.nvidia_embedding_models` (first that works). Passages and queries use different `input_type` values |
| `local` | sentence-transformers `all-MiniLM-L6-v2`, if installed |
| `none` | no vectors: keyword (BM25) and exact error-code search only |

Storage and failures:
- Vectors are L2-normalised and stored as float16 base64.
- Any failure returns `None`, and search keeps working without vectors.
- The environment variable `IT_BUDDY_NO_DENSE=1` switches vectors off.

---

## 6. The life of one message

```
UI (desktop bridge / Streamlit / CLI)
  -> agent/runner.start(graph, request, history, mode, followup)      thread_id = task_id, recursion_limit 120
     LangGraph:  START -> route -+-> diagnose -> gate -> approval* -> execute -> verify -> report -> END
                                 +-> auto_think <-> auto_run / auto_approval*   (Autopilot loop) -> report
                                 +-> report (chat, refused, escalated, error)
     * The approval nodes call interrupt(). The graph is checkpointed in data/checkpoints.db and returns
       {"status": "needs_approval", "approval": card}. runner.resume(task_id, approved) continues it.
```

### 6.1 `route_node` (`agent/graph.py`)

1. **Redact.** `redact(request)` removes secrets. If any were found, the reply later warns the user.
2. **Understand.** One model call turns the message into a clear standalone request plus a one-line restatement, for example "So your laptop freezes when Teams is open ...".
   - It runs for a follow-up (`memory.needs_context`), an answer to Tobi's own question (`followup == "choice"`), or a message no regex rule recognises (`_worth_understanding`).
   - If it is impossible to tell what the user means, Tobi asks one short question instead of guessing.
3. **R3 check in Python** (`policy.sensitive_reason`). These requests open a ticket at once, with no model call:
   - password resets
   - installs
   - switching off security
   - admin rights
   - registry, policy or permission changes
   - deleting user files
   - wiping a device
   - creating or removing accounts
   - joining a domain
   - reading someone else's data

   Three exceptions may continue:
   - an install from the approved catalogue
   - a password reset or unlock, answered by opening the official self-service page
   - a guided self-service task whose `r3_ok` covers the reason
4. **Autopilot mode.** `mode == "autopilot"` (the UI toggle or `--auto`) sends everything to Autopilot.
5. **Routing.** `router.fast_route` applies regex rules in Python (section 7.1); otherwise `router.route` asks the model with the `ROUTER` prompt. Then:
   - A print request where nothing is broken moves from `devices` to `workplace`.
   - `none` gets a friendly chat reply.
   - A `computer_use` request that is not one of the fixed tasks goes to Autopilot.

### 6.2 `diagnose_node`

Special paths are checked first:

| Request | Path | What happens |
|---|---|---|
| A fixed computer task | `_diagnose_computer_use` | A fixed plan: open a website, app, folder or file; delete a file; save as PDF; close an app or tab; install approved software; write a Notepad note; open a guided page |
| A ticket request | `_service_desk` | Raise, list, check status of, or comment on tickets |
| A printing problem, or "is a printer connected" | `_diagnose_printing` | `diagnose_printing` checks 4 layers (computer, file, printer, network), then `specialists.print_proposal` builds the fix |
| "close X (pid N)" | `_close_one` | Proposes closing that one process |
| "How much memory is left" (RAM or disk is unclear) | `_memory_overview` | Reports both |
| "My PC is slow" | `_explain_slowness` | See below |

**Slow PC (`_explain_slowness`).**
1. Measures health, processes, pending reboot and disk.
2. `slowness_findings` summarises the measurements.
3. The model explains the cause in plain words.
4. Option buttons follow, such as close the heaviest app, restart, or free up disk. Nothing is changed at this point.

**Everything else (`_diagnose(domain)`).**
1. `specialists.plan` lets the model pick up to 4 R0 tools of that domain.
   - `howto` and `workplace` have regex shortcuts.
   - If the model fails, the domain's `default_plan` is used.
2. The tools run through `ToolRunner`.
3. `specialists.answer` has the model answer from the tool output and choose `fix`: `None`, `"escalate"`, or one R1/R2 tool of the domain.

**Knowledge answers (`howto`).**
- If the KB found nothing, or the answer says the KB missed, `general_answer` is used and labelled "General guidance from Tobi's own knowledge".
- If a guided task matches ("how do I set up out of office?"), the answer ends with an offer to open the page and guide the user.

**Proposal format:**
```
{"diagnosis", "fix", "reason", "summary", "what_changes",
 "steps": [{"tool", "args", "label", "domain"?}],
 "risk", "offer"?, "guide"?, "choices"?}
```

### 6.3 Gate, approval, execute, verify

1. **Gate (`gate_node`).**
   - Every step goes through `policy.check_step`: the tool exists and belongs to that domain, it is not R3, read-only mode is off (for changes), and the argument types and allow-lists pass.
   - The per-request budget of 10 tool calls is checked.
   - Anything blocked ends as `refused`.
2. **Approval (`approval_node`).**
   - `interrupt({...})` sends the card: a friendly line (`voice.offer`), the diagnosis, the summary, what changes, the risk and the step labels.
   - The user clicks "OK, do it" or "Not now", or types "ok" or "no". The decision is logged in the audit.
3. **Execute (`execute_node`).**
   - Runs each step with `approved=True` and stops at the first failure.
   - `"escalate"` opens a ticket instead.
   - Before opening a page it takes a snapshot of the open windows, so guide mode can find the new one.
4. **Verify (`verify_node`).**
   - Re-runs checks through the `VERIFIERS` map: close_process, disk space, DNS, printing, or a generic before/after comparison.
   - A failed step is never reported as fixed.
   - A failed fix opens a ticket, except for computer tasks.
   - Small extras ("offers", such as opening a page) and `verify: steps_ok` plans are reported as "done", not "fixed".

### 6.4 `report_node`

Builds the reply for the outcome: `fixed | done | not_fixed | rejected | refused | no_action | escalated | unsupported | chat | error`.

It adds:
- `voice` wording
- the ticket line
- `choices.build` buttons (at most 4)
- `basis.build` "Steps taken" lines (You / This PC / Rule / File / Source / Checked / Result)
- the secret warning, when one applies
- a `guide` spec, when a page was opened

Finally it closes the task in the audit log.

### 6.5 Outcomes and what the user sees

| Outcome | Reply |
|---|---|
| `fixed`, `done` | "Done! ... ✓", plus a before/after table (not for simple computer tasks) |
| `not_fixed` | An honest failure message and the ticket line |
| `rejected` | "Okay, I'll leave it", with alternatives as buttons |
| `escalated` | Why Tobi can't do it, the ticket number, and "ask me 'status of INC...' any time" |

---

## 7. Agents

### 7.1 Routing domains

The 14 domains live in `DOMAINS` in `agent/specialists.py`:

| Domain | What it covers |
|---|---|
| `performance` | slow PC, running apps, memory and CPU |
| `storage` | disk space |
| `network` | internet, Wi-Fi, DNS, VPN |
| `settings` | Windows settings |
| `software` | installed programs and updates |
| `devices` | printers and other devices |
| `logs` | crashes and errors |
| `security` | antivirus, firewall, suspicious links |
| `account` | who am I, admin rights, password expiry |
| `workplace` | ODC rules: printers, Wi-Fi, VPN |
| `howto` | the Knowledge agent |
| `it_request` | the Service Desk |
| `autopilot` | the general agent |
| `computer_use` | doing things on the computer |

Each `Domain` has a label, a `route_hint` (fed to the router prompt), planner `guidance` and a `default_plan`.

**`router.fast_route`** applies these rules in order, in Python, before any model call:

1. Ticket-desk phrases ("show my tickets", "status of INC0010023", "IT-12", "add to my ticket") go to `it_request`.
2. "close X (pid N)" goes to `performance`.
3. ServiceNow or Jira together with ticket words go to `it_request`. SharePoint, Jira or ServiceNow documents or records go to `autopilot`.
4. Google Drive mentions go to `autopilot`, except a plain "open google drive", which opens the website.
5. A `ComputerUse.quick_pick` match (open, close, delete, save as PDF, install ...) goes to `computer_use`.
6. PowerShell, Intune, SharePoint or Jira go to `autopilot`. "show/read/find ... email/calendar/files/..." also goes to `autopilot`.
7. "How do I ..." goes to `howto`.
8. Another ODC's printer, or an access request, goes to `workplace`; so does "which printer / wifi / my ODC".
9. SOP and "am I allowed" questions go to `howto`.
10. A printing problem or printer status goes to `devices`. A message that only mentions a printer goes to `workplace`.
11. A screen recording or screenshot goes to `autopilot`.

### 7.2 UI catalogue

`agent/catalog.py` lists 22 sub-agents.

| Group | Sub-agents |
|---|---|
| Specialists (10) | Performance, Storage, Network, Settings, Software, Logs, Security, Account, Devices and printing, Knowledge |
| Special agents (12) | Autopilot, Service desk (tickets), SharePoint agent, Google Drive agent, Computer use, Web agent, Files agent, PowerShell agent, Mail and calendar agent (M365), Account self-service (directory), Device management (Intune), Security alerts (Defender) |

Status (ready, needs setup or disabled) and tool counts are computed live from the connector and tool registries. The `workplace` domain has no card of its own.

### 7.3 Autopilot, the general agent (`agent/autopilot.py`)

**The loop:**
1. `think_node`: the model picks ONE tool, or gives the final answer.
2. An R0 tool runs at once (`run_node`). An R1 or R2 tool goes to `approval_node`, which interrupts with the exact command, text or mail.
3. The result is added to the history, and the model thinks again.
4. This repeats up to `autopilot.max_steps` (8) times.

**The tool menu (`eligible_specs()`)** is every registered tool that:
- has a ready connector
- is not R3
- is not in `_EXCLUDED` (the KB maintenance tools and `run_browser_task`)
- is R0, when read-only mode is on

**Rules inside the loop:**
- Repeating an identical step is refused.
- Once the user approves a UI action in a window (`press_keys`, `click_control`, `type_text`), later UI actions in that same window during the same task skip the card. They are still audited and policy-checked.
- The final answer lists "What I did".

### 7.4 Guide mode (`agent/guide.py`, `agent/guided.py`)

**When it starts.** After Tobi opens a page the user must work through themselves. Examples:
- the password reset page
- Security info, for MFA
- Outlook out-of-office
- Windows Update, Storage Sense, Default apps
- any Settings page

**How it follows the page.** A `GuideSession`:
- Reads the window as text every `guide.poll_seconds` (1.5 s) with Windows UI Automation (`tools/screen.py`). Password boxes and typed values are never read.
- Posts the next step to the chat whenever the page changes.

**Where the steps come from:**
- a written playbook in `PLAYBOOKS`, for example `password_reset`, when one exists
- otherwise the model, given the user's goal plus context from `guided.guide_context`: the SOP (`kb_sop/SOP-IT-GDE-*`), the KB, SharePoint or Drive documents, or a web help page
- for pages with little readable text, a picture of that one window (password boxes blacked out), sent to the vision model

**How it behaves:**
- Checks in after 45 s without progress.
- Reacts to errors and dialogs.
- Stops on success, when the window closes, when the user says "stop", after `timeout_minutes` (10), or after `max_steps` (25).

**Guided tasks** are defined in `GUIDED`: `mfa`, `out_of_office`, `windows_update`, `storage_sense`, `default_apps`. Each has:
- a match regex
- the page to open
- a window regex
- an SOP id
- the R3 reasons it may override

---

## 8. Tools

Tools are defined in `tools/`, in `connectors/` and in `rag/tools_rag.py`.

### 8.1 How tools work

```python
from tools.registry import tool, Param, R0, R1
@tool("network", R0, "What it does, in words the model can match.",
      params=(Param("host", "str", "hostname"),), change_note="", summary="")
def my_check(host: str) -> dict:
    return {"ok": True, ...}       # JSON-able dict; keep it short (cut at 1,500 chars)
```

- **Registering** a tool means importing its module. `tools/registry.py` imports every tool and connector module at the bottom.
- **`domain`** is the ONE agent allowed to call the tool.
- **`risk`** is the tier:
  - R0: read-only, runs on its own
  - R1: reversible change, needs approval
  - R2: bigger or not reversible, needs approval with a stronger warning
  - R3: never executed
- **`Param`** takes `name`, `type` ("str" or "int"), `description`, `choices` (a tuple or a callable), `required` and `max_len` (200).
- **Errors:** return `{"ok": False, "error": "..."}` on failure; never raise for expected problems.
- **PowerShell:** add a fixed script to `powershell.SCRIPTS`. At most ONE validated argument is passed, through the `ITB_ARG` environment variable, never spliced into the command.
- **Pick-up:** the router, planner, policy gate, approval card, audit log and UI catalogue find a new tool automatically.

### 8.2 All 136 tools by domain

| Domain (count) | Tools |
|---|---|
| performance (8) | get_system_health R0, get_running_processes R0, close_process R1, get_system_info R0, check_pending_reboot R0, list_startup_items R0, list_stopped_services R0, get_battery_status R0 |
| storage (8) | get_disk_usage R0, find_large_temp_folders R0, clean_approved_temp_files R1, get_user_folder_sizes R0, get_recycle_bin_size R0, get_disk_health R0, empty_recycle_bin R2, clear_app_cache R1 |
| network (12) | check_network_connection, check_dns_resolution, get_network_config, get_wifi_info, check_port, check_website, check_ssl_certificate, get_proxy_settings, get_vpn_status, check_clock, check_connection_quality (all R0); flush_dns_cache R1 |
| settings (4) | read_setting R0, read_common_settings R0, open_settings_page R1, set_user_preference R1 |
| software (4) | find_installed_software, get_recent_software_changes, get_windows_update_status, search_approved_software (all R0) |
| devices (10) | list_printers, get_print_queue, list_problem_devices, list_devices, diagnose_printing (R0); clear_print_queue, set_default_printer, set_printer_online, print_test_page (R1); restart_print_spooler R2 |
| logs (3) | get_recent_errors, get_app_crashes, get_unexpected_shutdowns (all R0) |
| security (5) | get_antivirus_status, get_firewall_status, get_recent_threats, check_suspicious_link (R0); start_quick_scan R1 |
| account (2) | get_current_user, get_password_info (R0) |
| workplace (8) | get_my_org_context, get_printer_access_rules, get_my_print_options, get_my_network_options, get_workplace_sop (R0); set_my_location, request_printer_access, print_file (R1) |
| howto (12) | search_knowledge_base, search_knowledge_base_rag, get_kb_document, match_runbook, lookup_error_code, lookup_policy, lookup_sop, find_similar_tickets, report_kb_gap, submit_kb_feedback, draft_kb_article, kb_index_stats (all R0) |
| it_request (4) | list_my_tickets R0, get_ticket R0, raise_ticket R1, add_ticket_comment R1 |
| computer_use (16) | wait_seconds, list_controls, read_screen (R0); record_screen, take_screenshot, press_keys, run_browser_task, open_website, open_application, click_control, type_text, delete_file, open_file, save_as_pdf, close_window (R1); install_software R2 |
| files (7) | list_folder, search_files, read_text_file (R0); write_text_file, make_folder, open_folder, open_in_notepad (R1) |
| shell (1) | run_powershell R2 |
| web (2) | read_webpage, web_search (R0) |
| directory (1) | start_password_reset R1 (opens the official self-service page; never resets anything) |
| m365 (9) | my_account_info, mail_list_recent, mail_search, mail_read, calendar_upcoming (R0); m365_sign_in, mail_create_draft (R1); mail_send, calendar_create_event (R2) |
| intune (2) | intune_my_devices R0, intune_sync_device R1 |
| defender (1) | defender_my_alerts R0 |
| servicenow (3) | servicenow_get_incident, servicenow_recent_incidents (R0); servicenow_create_incident R1 |
| jira (2) | jira_get_request, jira_my_requests (R0) |
| sharepoint (5) | sharepoint_search, sharepoint_read, sharepoint_sync_sops (R0); sharepoint_upload R1; sharepoint_share_link R2 |
| gdrive (7) | gdrive_search, gdrive_read, gdrive_sync_sops (R0); gdrive_sign_in, gdrive_sign_out, gdrive_upload (R1); gdrive_share R2 |

### 8.3 Notable tool behaviour

| Tool | Behaviour |
|---|---|
| `close_process` | Refuses everything in `performance.protected_processes`: system processes, Tobi itself, Ollama |
| `close_window` (`tools/windows.py`) | Closes an app window, a whole app, or one browser tab the way a user would (WM_CLOSE or Ctrl+W), so "Save changes?" still appears. Never force-kills, and never touches Tobi, the desktop or the taskbar |
| `delete_file` (`tools/fileops.py`) | Finds ONE file from the user's words and moves it to the Recycle Bin. Never programs, shortcuts or system files. "Delete all my files" is R3 |
| `save_as_pdf` (`tools/pdfprint.py`) | Drives Microsoft Print to PDF, then checks the PDF exists. Never overwrites |
| `record_screen`, `take_screenshot` (`tools/automation.py`) | Use the bundled ffmpeg (`imageio-ffmpeg`). Save to Videos or Pictures; recordings are at most 30 s. Never sent to a model |
| `install_software` | Only for `software.approved_catalog` entries that have a `winget_id` |
| `open_application` | Only apps in `desktop.allowed_apps` |
| `open_website` | Only public http(s) addresses (`tools/urlsafe.clean_url`) |
| Window tools (`click_control`, `type_text`, `press_keys`, `list_controls`) | Only windows in `desktop.allowed_windows` |
| `run_browser_task` | Only tasks in `browser.allowed_tasks` (Playwright with Edge) |

---

## 9. Safety model

| Layer | Where | What it does |
|---|---|---|
| Secret redaction | `safety/redact.py` | Removes secrets from user text before the model, the memory or the audit log sees it: passwords after keywords, AWS keys, sk-/ghp-/xox tokens, JWTs, private keys, card numbers |
| R3 request check | `_R3_PATTERNS` in `safety/policy.py` | "Never do" requests become tickets before any model call |
| Tool ownership | `check_step` | A tool runs only for its own domain; Autopilot uses each tool's own domain |
| Risk tier | `check_step`, `ToolRunner.run` | R3 never runs. R1 and R2 need `approved=True`, which is set only after the approval card |
| Read-only kill switch | `policy.set_read_only`, `safety.read_only_mode` | Blocks every R1 and R2 tool; Autopilot is offered only R0 tools |
| Argument checks | `registry.validate_args`, `policy.check_args`, `connectors.base.GUARDS` | Types, lengths, choices and allow-lists (see below) |
| Budget and time | `ToolRunner` | 10 tool calls per request; 30 s per tool (longer for recordings); output cut to 1,500 chars; 4 worker threads |
| Audit | `safety/audit.py` writing `data/audit.db` | Tables `tasks` and `audit`. Events: request, context, route, plan, tool_call, blocked, proposal, approval, result, ticket, autopilot, guide, report |
| Untrusted data | prompts and code | Text from tools, files, the web, mail, SOPs and screens is data. The prompts say so, and the gate blocks any out-of-policy action anyway |
| No free shell | `tools/powershell.py` | Tools run only fixed scripts (see the next row for the one exception) |
| PowerShell connector | `connectors/shell.py` | `run_powershell` is the only free-form shell. It is R2, shows the exact command, has a deny-list, and runs unelevated with no profile and a 25 s limit |
| Files connector | `connectors/files.py` | Only folders in `connectors.files.folders`. Paths are resolved first, so `..` cannot escape. Never reads secret files; never writes programs or scripts; an overwrite keeps a `.bak` |
| Web connector | `connectors/web.py` | Public http(s) only; every redirect is re-checked; the host must resolve to public IPs (no internal servers or cloud metadata address); 1 MB max; text only |
| Sign-ins | Microsoft 365, Google Drive | Tobi never sees passwords: device-code flow (M365) or browser OAuth with PKCE (Google). Refresh tokens are encrypted with Windows DPAPI for the current user |

The argument allow-lists cover:
- apps, windows, websites, app caches and browser tasks
- process ids
- upload paths: inside the allowed folders, and not secret files
- the e-mail format for shares
- the PowerShell deny-list

---

## 10. Conversation memory and understanding

Code: `agent/memory.py`. Settings: `memory` in `config.yaml`.

**What is kept.**
- `Conversation` holds the turns of one chat and is thread-safe.
- Up to `max_turns` (30) messages, about 15 exchanges, are kept word for word. Each message is cut to 1,200 chars.

**Compaction.**
- Past 30 messages, the oldest are summarised by the model (`COMPACT_MEMORY`) into a running summary under 1,800 chars.
- The newest 12 messages stay word for word.
- If the model fails, `fallback_summary` is used instead.

**What prompts get.** At most 6,000 chars of conversation, with the summary first (`as_text`).

**Saving (desktop app).**
- The chat is saved to `data/memory/chat.json` after every message.
- It is loaded back at start if it is less than 24 h old.
- "New chat" deletes it.
- User text is redacted before it is stored.

**Understanding.** `understand()` makes one model call with the `UNDERSTAND` prompt. It returns one of:
- the message rewritten as a standalone request
- a one-line restatement of what Tobi understood
- a clarifying question

It is skipped:
- for plain commands and greetings (`is_plain`)
- when `memory.understand: false` is set
- when the environment variable `IT_BUDDY_NO_UNDERSTAND` is set (the tests set it)

**Where the user sits.** The user's ODC or floor answer is saved separately in `data/org_profile.json`, so it survives "New chat".

---

## 11. Knowledge and RAG

Code: `rag/` and `tools/knowledge.py`.

### 11.1 Sources, in trust order

1. **Company KB.** `kb/*.md`, 23 how-to and troubleshooting articles. Most trusted and always cited.
2. **SOPs.**
   - `kb_sop/` holds 12 sample SOPs: printing and network per ODC, housekeeping, the guided self-service tasks GDE-001 to GDE-006, and printer access for another ODC.
   - SOPs are also synced from SharePoint into `data/sharepoint/sops/` and from Google Drive into `data/gdrive/sops/`.
   - When the same `sop_id` exists in several places, the later folder wins: `kb_sop` < SharePoint < Google Drive.
3. **Microsoft Learn.** `kb_vendor/microsoft_learn/`, 590 articles in 19 areas, licensed CC BY 4.0.
   - Refresh it with `scripts/import_mslearn.py`.
   - Ranked a little lower (`rag.vendor_trust` 0.8), and cites the learn.microsoft.com page.
4. **Error-code catalogue** (`rag/error_catalog.py`), plus resolved tickets from the audit database.
5. **The model's general knowledge.**
   - Used only for how-to questions when nothing above answers, and labelled as such (`rag.general_knowledge_fallback`).
   - Company rules are never guessed; Tobi offers a ticket instead.

### 11.2 Ingest

Code: `rag/ingest.py` and `rag/sop_ingest.py`.

1. Parse Markdown, Word (.docx) or PDF.
2. Clean the text.
3. Split into chunks by structure:
   - at headings
   - long sections at about 600 words
   - chunks under 30 tokens are dropped
4. Add a context prefix: "[Doc: title] section: heading".
5. Mask PII: emails, phone numbers, IP addresses.
6. Embed, then upsert. Unchanged chunks are skipped and removed ones are deleted.

Ingest runs at app start (`rag/startup.py`) and from `scripts/init_rag.py`.

### 11.3 Index (`rag/index.py`)

- SQLite database `data/rag/rag_index.db`: FTS5 for BM25 search, with the vectors in the chunk rows.
- Collections: `kb_chunks`, `ticket_resolutions`, `error_codes`.
- Every chunk carries metadata: doc type, trust, owner, version, effective date, ODC list, access groups, status, url.

### 11.4 Retrieval (`rag/retrieval.py`)

1. **Search three ways:** query variants plus error-code extraction, then BM25, dense kNN and exact error-code match.
2. **Fuse:** Reciprocal Rank Fusion (k = 60) over 50 candidates.
3. **Filter by metadata:** approved only, access groups, ODC, not expired.
4. **Rank:** boosts for trust, freshness, document type and user feedback.
5. **Expand:** a long section that was split is returned whole.
6. **Check sufficiency** (CRAG style): sufficient, partial or irrelevant, with an irrelevance threshold of 0.25.
7. **Return** up to 6 results, about 2,000 tokens, with citations.
8. **Fall back** if nothing is good enough: broaden the filters and retry (twice), then say "don't know" and log the gap.

### 11.5 SOP rules

- SOP front matter has: `sop_id, title, version, effective_date, owner, odc, department, access_groups, status`.
- `lookup_sop` returns only the sections for the user's ODC plus the company-wide ones.
- Restricted SOPs go only to members of their groups; drafts are never used.
- Citations look like `[SOP-IT-PRN-005 Printing in Pune ODC 1 v1.4 § Approved printers]`.
- When a SharePoint or Drive copy has its own front matter, each field is kept unless the connector fills that field in (`sharepoint.merge_own`).

---

## 12. Organisation and workplace rules

Code: `tools/org_context.py` and `tools/org_rules.py`. Settings: `organisation` in `config.yaml`.

**Kind of computer.** Physical, virtual machine, or AVD/remote desktop. On an AVD:
- the PC's own network says nothing about where the user sits
- only redirected or IT-mapped printers exist

Tobi says so to the user.

**Where the user is.** The first match wins:
1. `odc_override` or the environment variable `ITBUDDY_ODC`
2. what the user told Tobi earlier (saved)
3. the network: the remote client's IP in a remote session, else this PC's IP. Subnets also give the floor
4. `organisation/seats.csv`
5. the computer-name prefix
6. the user's security group

If nothing matches, Tobi asks once: "Which ODC do you sit in?"

**ODCs (samples).** `HYD-ODC-2` (Hyderabad ODC 2) and `PUNE-ODC-1` (Pune ODC 1). Each has:
- aliases, subnets and floors
- printers: queue, floor, colour, accepted file types, page limit, secure release, allowed groups, approval
- Wi-Fi: corporate and guest networks
- VPN: GlobalProtect gateway, and when it is needed
- devices, SOP ids, and rules for access to other ODCs' printers

**Printers.**
- Each printer is classified `ready | offline | add_first | not_allowed` by comparing the catalogue with what is installed.
- `print_file` (R1) prints only to a `ready` printer, after file-type and page checks.

**Another ODC's printer.**
- The answer comes from the `printer_access` rules and SOP-IT-PRN-006: the portal, the approvers, the turnaround, and a ready-to-send e-mail.
- If the user says "raise it" and gives a reason, `request_printer_access` raises a ticket after approval.

---

## 13. Connectors

Code: `connectors/`, with the registry in `connectors/base.py`.

A connector groups the tools for one system.
- Switch it on or off with `connectors.<id>.enabled` in `config.yaml`. Credentials come from `.env` only.
- `status()` reports ready, needs setup, or disabled.
- A tool whose connector is not ready returns a clear "needs setup" message, and Autopilot does not offer it.

| id | Kind | Needs (env) | Auth | Tool domain | Notes |
|---|---|---|---|---|---|
| system | built-in | none | none | performance, storage, network, settings, software, logs, security, account, devices | this PC |
| knowledge | built-in | none | none | howto | RAG |
| tickets | built-in | none | none | it_request | own ticket desk; forwards to ITSM |
| desktop | built-in | none | none | computer_use | apps, websites, windows, recordings |
| files | local | none | none | files | allowed folders: Documents, Desktop, Downloads |
| shell | local | none | none | shell | PowerShell; R2 plus deny-list |
| web | local | none | none | web | read pages, search |
| directory | cloud | none | none | directory | opens `https://aka.ms/sspr` |
| microsoft365 | cloud | M365_CLIENT_ID (+ M365_TENANT_ID) | device-code OAuth; DPAPI token `data/m365_token.bin` | m365 | Graph mail and calendar; scopes Mail.ReadWrite, Mail.Send, Calendars.ReadWrite |
| intune | cloud (off) | same app as M365 | same | intune | DeviceManagementManagedDevices.* |
| defender | cloud (off) | same app as M365 | same | defender | SecurityAlert.Read.All |
| servicenow | cloud | SERVICENOW_INSTANCE, SERVICENOW_USER, SERVICENOW_PASSWORD (or SERVICENOW_CLIENT_ID/SECRET) | basic or OAuth | servicenow | REST Table API; user comments go to `comments`, diagnostics to `work_notes` |
| jira | cloud | JIRA_SITE, JIRA_EMAIL, JIRA_API_TOKEN (optional JIRA_SERVICE_DESK_ID, JIRA_REQUEST_TYPE_ID) | API token | jira | `/rest/servicedeskapi` |
| sharepoint | cloud | M365_CLIENT_ID, plus the site in config or SHAREPOINT_SITE_URL (optional SHAREPOINT_CLIENT_SECRET for app-only) | M365 sign-in | sharepoint | Graph; Sites.Read.All, Files.ReadWrite.All |
| gdrive | cloud | GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET | browser OAuth with PKCE, loopback `http://127.0.0.1:<port>`; DPAPI token `data/gdrive/token.bin` | gdrive | Drive v3 REST; scope `https://www.googleapis.com/auth/drive` |

### 13.1 Tickets (`tools/tickets.py`, `connectors/itsm.py`)

- **Own record.** Tobi always keeps its own record in SQLite (`data/audit.db`), with a context package: findings, proposed fix and results.
- **Forwarding.** `tickets.backend: auto` forwards each ticket to the first ready platform in `tickets.order`: ServiceNow, then Jira.
- **One interface.** Every ITSM provider implements `create`, `get`, `comment`, `list_open` and `owns`.
- **Outages.** If the platform is down, the ticket is kept and sent later.
- **Following up.** The `Watcher` polls open tickets every `watch_seconds` (120) and posts status changes and IT's replies in the chat.

### 13.2 SharePoint and Google Drive (SOPs and documents)

Both connectors can:
- search documents
- read a document as text (treated as untrusted)
- sync the SOP folder every `sync_minutes` (10) into `data/<system>/sops/` with front matter, then re-index. The background classes are `SopSync` and `DriveSync`.
- upload a file from an allowed folder (R1)
- share a file (R2):
  - SharePoint: an organisation-only link
  - Drive: reader access by e-mail, or a link with scope `anyone` or `domain` that cannot be found by searching

Details by connector:

| | SharePoint | Google Drive |
|---|---|---|
| Change detection | `cTag` | `version` and `modifiedTime` |
| Google Docs | n/a | exported as .docx for the index and as text for reading |
| Uploads | max 100 MB | multipart up to 5 MB, resumable above that; max 100 MB |

Google Drive stands in where SharePoint cannot be reached, for example from the owner's AVD.

**Drive sign-in:**
1. The user says "sign in to Google Drive".
2. The browser opens Google's consent page.
3. A local page confirms "Google Drive is connected".

### 13.3 Background workers (desktop app)

`desktop/bridge.py` starts `[Watcher, SopSync(), DriveSync()]`. Each stays quiet while its connector is not ready.

---

## 14. Configuration

### 14.1 `config.yaml` blocks

| Block | What it sets |
|---|---|
| `model` | provider, NVIDIA model names, Ollama |
| `memory` | conversation memory (section 10) |
| `guide` | guide mode (section 7.4) |
| `limits` | 10 calls per request, 30 s per tool, 1,500 chars of output, 2 retries |
| `paths` | `audit_db`, `checkpoint_db` |
| `performance` | `protected_processes` |
| `storage` | allowed temp folders, minimum file age, app caches |
| `network` | test hosts |
| `desktop` | `allowed_apps`, browsers, `website_aliases`, `allowed_windows`, `search_url` |
| `organisation` | ODCs, seats, printer access |
| `automation` | recording limits |
| `browser` | Playwright tasks |
| `safety` | `read_only_mode` |
| `software` | `approved_catalog` |
| `security` | `trusted_domains` |
| `connectors` | one block per connector |
| `tickets` | backend, order, requester, watch interval |
| `live_view` | on or off |
| `autopilot` | `max_steps` 8 |
| `rag` | retrieval and trust settings |

The environment variable `IT_BUDDY_CONFIG` points Tobi at a different config file.

### 14.2 `.env` variable names

The values are secret: never print them. `appconfig._load_dotenv` loads `.env`, and real environment variables take precedence.

**Set on the owner's PC:** `NVIDIA_API_KEY`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`.

**Supported but not set yet:**

| Connector or purpose | Variables |
|---|---|
| Microsoft 365 | `M365_CLIENT_ID`, `M365_TENANT_ID` |
| SharePoint | `SHAREPOINT_SITE_URL`, `SHAREPOINT_CLIENT_SECRET` |
| ServiceNow | `SERVICENOW_INSTANCE`, `SERVICENOW_USER`, `SERVICENOW_PASSWORD`, `SERVICENOW_CLIENT_ID`, `SERVICENOW_CLIENT_SECRET` |
| Jira Service Management | `JIRA_SITE`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, `JIRA_SERVICE_DESK_ID`, `JIRA_REQUEST_TYPE_ID` |
| Tickets | `TICKET_REQUESTER_EMAIL` |

**Switches (not secrets):**

| Variable | Effect |
|---|---|
| `ITBUDDY_ODC` | force an ODC |
| `ITBUDDY_INSTANCE` | run a second desktop copy |
| `IT_BUDDY_NO_UNDERSTAND` | skip the understand step |
| `IT_BUDDY_NO_DENSE` | no vectors |

---

## 15. Data on disk

Everything below is in `data/`. It is git-ignored and rebuilt automatically.

| Path | What |
|---|---|
| `data/audit.db` | audit log (`tasks`, `audit`) and the built-in ticket desk |
| `data/checkpoints.db` | LangGraph checkpoints (paused approvals) |
| `data/rag/rag_index.db` | knowledge index |
| `data/memory/chat.json` | saved desktop conversation |
| `data/org_profile.json` | where the user said they sit |
| `data/live/` | live-view screenshots (newest 40; never sent to a model) |
| `data/m365_token.bin` | Microsoft 365 refresh token (DPAPI) |
| `data/sharepoint/sops/`, `state.json` | SharePoint SOP copies and sync state |
| `data/gdrive/token.bin`, `state.json`, `sops/` | Google refresh token (DPAPI), sync state, Drive SOP copies |
| `data/desktop.pid`, `data/desktop.log` | single-instance lock and desktop log |

---

## 16. User interfaces

### 16.1 Desktop app (`run_desktop.py`, `desktop/`)

The windows are pywebview (Edge WebView2) pages.

**The mascot (`pet.html`)** is a three.js avatar. It blinks, follows the mouse, talks while Tobi works, and shows a red dot for unread answers.

**The chat (`index.html`, `app.js`, `style.css`)** has:
- messages
- approval cards ("OK, do it" / "Not now")
- option buttons
- "Steps taken" lines
- header sheets for Agents, Connectors and Tools
- a gear menu: Autopilot, Live view, Read-only, Open full console, Quit
- a slide-out live-view panel

**The bridge (`desktop/bridge.py`).**
- The `Api` methods called from JavaScript: `info, send, guide, new_chat, resume, set_options, catalog, set_live, show_chat, hide_chat, toggle_chat, quit, set_shape, pin, minimize, close, open_url, open_console`.
- Work runs in background threads and reports back through `ib.onEvent(...)`.
- While a guide session is active, short replies such as "next", "stuck" or "stop" go to the guide (`for_the_guide`).

### 16.2 Streamlit console (`app.py`)

Pages: Chat, Agents and connectors, Tickets, History (the audit trail). Toggles are in the sidebar.

### 16.3 CLI (`cli.py`)

Prints status lines as Tobi works.
- `--yes` / `--no` answer approvals without typing.
- `--auto` uses Autopilot.

---

## 17. Tests (`tests/`)

**Running them.** 677 tests in 26 files, about 5 minutes:

```powershell
.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
```

**Isolation.**
- No test may reach a real system. Model calls, PowerShell, Graph, ServiceNow, Jira, SharePoint and Drive are all monkeypatched, for example `requests.request` or `requests.post`.
- `tests/conftest.py` has autouse fixtures that isolate state. For example, `_no_real_google_drive` points the Drive token, state and sync folder at `tmp_path`.

**Key files:**

| Area | Files |
|---|---|
| Safety | `test_policy.py` |
| Routing and understanding | `test_routing.py`, `test_understanding.py`, `test_memory_understanding.py` |
| Knowledge and SOPs | `test_rag.py`, `test_sop.py` |
| Workplace rules | `test_workplace.py`, `test_printer_access.py` |
| Guide mode | `test_guide.py` |
| Connectors | `test_itsm_sharepoint.py`, `test_gdrive.py` |
| Computer tasks | `test_close.py`, `test_performance.py`, `test_automation.py`, `test_file_jobs.py`, `test_pdfprint.py` |
| Replies | `test_choices.py`, `test_basis.py`, `test_next_step.py` |

**Short outputs.** A guard test runs every read-only tool and checks it returns under 1,500 chars, so keep tool outputs short.

**Live checks.** `scripts/check_connectors.py` checks the real accounts. It is read-only unless `--ticket` or `--sync` is given.

---

## 18. How to extend

**New tool.**
1. Write one `@tool` function in the right `tools/` module, or in a connector.
2. Pick its domain and an honest risk tier.
3. Add allow-list checks in `policy.check_args`, or a `@guard("tool_name")` in the connector.
4. Add tests.

**New connector.**
1. Write a module in `connectors/` that registers its tools and calls `register(Connector(id, name, description, kind, domains, needs=(ENV,...), setup=...))`.
2. Add an `enabled` flag under `connectors:` in `config.yaml`.
3. Import the module in `tools/registry.py`.
4. Add a `SubAgent` in `agent/catalog.py`.
5. Add routing words to `router.fast_route` if needed.
6. Add a setup section to `CONNECTORS_SETUP.md` and a check to `scripts/check_connectors.py`.
7. Add mocked tests, plus conftest isolation if it keeps tokens or state.

**Smaller additions:**

| To add | Do this |
|---|---|
| A specialist domain | Add a `Domain(...)` to `specialists.DOMAINS`, with a route hint, guidance and a default plan |
| An SOP | Put Markdown with front matter in `kb_sop/` (or the SharePoint / Drive SOP folder), then re-index |
| A guided task | Add an entry to `agent/guided.GUIDED` (match, open, window, sop, r3_ok, intro) and write a GDE SOP |
| An ODC, printer or Wi-Fi network | Edit `organisation` in `config.yaml` and `organisation/seats.csv` |

**Re-check the numbers in this file:**

```powershell
.venv\Scripts\python.exe -c "from tools.registry import TOOLS; from agent.catalog import SUBAGENTS; print(len(TOOLS), len(SUBAGENTS))"
```

---

## 19. Current state (2026-12-11) and open items

**Repository.** The latest pushed commit on `main` is `2c87530`, "Google Drive connector, longer memory, closing apps and tabs".

**Working:**
- the NVIDIA models, and RAG with NVIDIA embeddings
- all local tools
- the Google Drive connector: signed in, with the folder "Tobi SOPs" holding the 12 SOPs, synced into the index with Drive links

**Google OAuth app.** Google Cloud project `tobi-517306`; consent screen External, still in **Testing**.
- In Testing, refresh tokens expire after 7 days, so Drive needs a new sign-in every week.
- Publishing the app to Production would stop that. The owner chose not to publish for now.

**Not set up yet.** Microsoft 365, Intune, Defender, ServiceNow, Jira Service Management and SharePoint are implemented but tested only against simulated servers. Their credentials are not set, so tickets stay in the built-in desk for now.

**Housekeeping:**
- The README's tool table ("58 tools in 12 specialists") is out of date. This file has the current numbers.
- `SOP-library.zip` in this folder is a local export and is intentionally not committed.
- A standalone .exe build was discussed and deferred.
- On the owner's network, HTTPS from Git or curl can fail with `CRYPT_E_REVOCATION_OFFLINE` or a dropped connection. Retrying usually works.
