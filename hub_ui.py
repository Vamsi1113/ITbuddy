"""The personal support workspace inside Tobi's existing Streamlit app."""
from __future__ import annotations

from datetime import datetime
from urllib.parse import urlsplit

import streamlit as st

import hub
from connectors import itsm, jira_sm, servicenow
from connectors.base import CONNECTORS
from safety import policy
from tools import tickets


def _chat(prompt):
    st.session_state.update(page="Chat", queued_prompt=prompt, queued_followup="exact")


def _ask(label, prompt, *, key=None, disabled=False):
    st.button(label, key=key, width="stretch", on_click=_chat, args=(prompt,),
              disabled=disabled or bool(st.session_state.get("pending")))


def _sync():
    state = st.session_state
    left, right = st.columns([4, 1])
    left.title("Tobi Hub")
    refresh = right.button("Refresh", width="stretch", type="primary")
    if refresh or "hub_sync" not in state or tuple(state.hub_sync) != hub.sources():
        with st.spinner("Checking your ticket sources…"):
            state.hub_sync = hub.refresh(state.get("hub_sync"))
        state.pop("hub_detail", None)
    batches = state.hub_sync
    active = itsm.active()
    caption = "New tickets go to " + (active.name + " after approval." if active else "your local Tobi desk only.")
    st.caption(caption + "  •  Imported tickets stay in this tab.")
    if any(r.get("limited") for r in batches.values()):
        st.caption("Includes up to 250 recent Jira tickets.")
    for batch in batches.values():
        if batch.get("missing"):
            st.warning("I couldn’t refresh these ServiceNow records — " + ", ".join(batch["missing"]) + ".")
    with st.expander("Ticket sources", expanded=any(b["failed"] for b in batches.values())):
        for pid in ("jira", "servicenow"):
            batch = batches.get(pid)
            name = hub.NAMES[pid]
            if batch is None:
                c = CONNECTORS[pid]
                info = "local mode" if c.status() == "ready" else c.status()
                if info == "needs setup":
                    info += " · Missing " + ", ".join(c.missing())
                st.caption(f"{name} · {info}")
                continue
            at = str(batch.get("at", ""))[:19].replace("T", " ")
            if batch["failed"]:
                stale = f"Last successful refresh {at}." if at else "No live results available."
                st.warning(f"{name} couldn’t refresh. {stale} Check your connection, account and requester email.")
            else:
                count = len(batch["rows"])
                size = f"latest {count}" if batch.get("limited") else str(count)
                st.success(f"{name} · Connected · {size} tickets · {at}")
        st.caption("Use your own Jira account and a verified ServiceNow requester email. "
                   "Configure credentials in .env, then restart Tobi. Never paste keys into chat.")
    if not batches:
        st.info("Local mode · You can import your own Jira or ServiceNow CSV export below.")
    else:
        good = [hub.NAMES[pid] for pid, b in batches.items() if not b["failed"]]
        if good:
            st.caption("Connected to " + " and ".join(good) + " · Refresh to check for updates.")
    return batches


def _local(row):
    options = ("open", "in_progress", "resolved", "closed")
    if row["status"] not in options:
        return
    with st.form(f"edit_{row['local_id']}"):
        st.caption("Local ticket only · No message will be sent to IT.")
        status = st.selectbox("Status", options, index=options.index(row["status"]),
                              format_func=lambda value: value.replace("_", " ").capitalize())
        note = st.text_area("What fixed it?", row["resolution"], max_chars=1500,
                            help="Saved for resolved and closed tickets only. Leave out passwords and private data.")
        reuse = st.checkbox("Let Tobi reuse this fix", value=row.get("reuse_fix", False),
                            help="The title and resolution can enter the searchable knowledge base and may be "
                                 "sent to NVIDIA for embedding and answers. Leave out personal information.")
        if st.form_submit_button("Save local status", disabled=policy.is_read_only()):
            if reuse and status in ("resolved", "closed") and len(note.strip()) < 20:
                st.error("Describe the fix in at least 20 characters or turn off reuse.")
            elif tickets.set_status(row["local_id"], status, note, reuse_fix=reuse):
                if reuse or row.get("reuse_fix"):
                    try:
                        from rag.index import delete_document
                        from rag.ingest import ingest_ticket
                        delete_document("ticket_" + row["ref"])
                        if reuse and status in ("resolved", "closed"):
                            ingest_ticket({"ref": row["ref"], "title": row["title"],
                                           "resolution": itsm.safe_text(note, 1500)})
                    except Exception:
                        st.warning("Local status saved. I couldn’t update the knowledge index. Retry after restarting.")
                        return
                st.rerun()
            else:
                st.error("The ticket could not be updated. Refresh and try again.")


def _connected(row):
    pid, ref = row["source"], row["ref"]
    state = st.session_state
    snow = pid == "servicenow"
    if snow:
        _ask("Help me resolve this", f"Help me resolve {ref}", key="resolve_" + ref)
    check = st.button("Refresh details and replies" if snow else "Check latest replies", key="replies_" + ref)
    if check or (snow and (state.get("hub_detail") or ())[:2] != (pid, ref)):
        state.pop("hub_detail", None)
        try:
            with st.spinner("Checking the latest details and public replies…"):
                latest = itsm.PROVIDERS[pid].get(ref)
            state.hub_detail = (pid, ref, latest)
        except Exception:
            st.warning("I couldn’t verify the latest details. Check your connection and ticket permissions.")
    detail = state.get("hub_detail")
    if detail and detail[:2] == (pid, ref):
        live = detail[2]
        st.text("Latest status · " + itsm.safe_text(live.get("status"), 100))
        if snow:
            st.markdown("**ServiceNow description**")
            st.text(live.get("description") or "No description was available to this account.")
        if live.get("assigned_to"):
            st.text("Assigned to " + itsm.safe_text(live["assigned_to"], 160))
        if not live.get("comments"):
            st.caption("No public replies available.")
        for comment in live.get("comments", [])[-5:]:
            st.text(itsm.safe_text(f"{comment.get('by') or 'IT'} · {comment.get('at', '')}", 160))
            st.text(itsm.safe_text(comment.get("text"), 1500))
        url = live.get("url") or ""
        try:
            parsed = urlsplit(url)
            host = jira_sm._site() if pid == "jira" else urlsplit(servicenow._base()).hostname
            if parsed.scheme == "https" and parsed.netloc == host:
                st.link_button("Open in " + hub.NAMES[pid], url)
        except (ValueError, itsm.ItsmError):
            pass
    comment = st.text_area("Reply to IT", key="comment_" + ref, max_chars=1500,
                           placeholder="Tell IT what you tried or ask for an update.")
    _ask("Review reply in Chat", f"Add to ticket {ref}: {comment.strip()}",
         disabled=not comment.strip() or policy.is_read_only())


def _browse(rows):
    left, middle, right = st.columns([2, 1, 1])
    query = left.text_input("Search", placeholder="Ticket number, issue or fix").strip().casefold()
    group = middle.selectbox("Status", ["All", "Open", "Needs reply", "Resolved", "Cancelled", "Unknown"])
    source = right.selectbox("Source", ["All"] + sorted({hub.NAMES[r["source"]] for r in rows}))
    matches = [r for r in rows if (source == "All" or hub.NAMES[r["source"]] == source)
               and (group == "All" or group == r["group"])
               and query in " ".join(r.get(k, "") for k in ("ref", "title", "summary", "resolution")).casefold()]
    if not matches:
        st.info("No matches. Try another filter or import your ticket history." if rows else
                "No tickets to display yet. You can draft one in Get help or import an export.")
        return
    st.caption(f"{len(matches)} matching tickets · Recent updates first")
    if len(matches) > 8:
        page = st.selectbox("Page", range(1, (len(matches) + 7) // 8 + 1))
        matches = matches[8 * (page - 1):8 * page]
    selected = st.session_state.get("hub_selected")
    choices = {(row["source"], row["ref"]): row for row in matches}
    if selected not in choices:
        selected = next(iter(choices))
    for key, row in choices.items():
        with st.container(border=True):
            a, b, c = st.columns([3, 2, 1])
            a.text(row["title"] or row["ref"])
            a.caption(f"{row['ref']} · {hub.NAMES[row['source']]} · {row['origin']}")
            b.text(row["status"].replace("_", " "))
            b.text(" · ".join(filter(None, [row["priority"], (row["updated"] or row["created"])[:10]])))
            if c.button("Details", key=f"select_{key}", type="primary" if selected == key else "secondary"):
                st.session_state.hub_selected = key
                st.rerun()
    row = choices[selected]
    st.subheader("Ticket details")
    with st.container(border=True):
        st.text(row["ref"] + "  ·  " + row["title"])
        if row.get("summary") and row["source"] == "servicenow" and row["origin"] != "Imported":
            st.caption("Saved summary")
        if row.get("summary"):
            st.text(row["summary"])
        if row.get("work_notes"):
            with st.expander("Local notes"):
                st.text(row["work_notes"])
        if row.get("resolution"):
            st.markdown("**Resolution**")
            st.text(row["resolution"])
        elif row["group"] == "Resolved":
            st.caption("No fix was recorded in this source.")
        if row["origin"] == "Imported":
            st.caption("Imported snapshot · Read only")
        elif row["source"] == "local":
            _local(row)
        elif row["origin"] == "Check delivery":
            st.warning("The platform may have received this request. Check the portal before raising it again. "
                       "Automatic retries are paused to avoid duplicates.")
        elif row["origin"] == "Delivery pending":
            st.warning("Saved here. Delivery to IT hasn’t been confirmed.")
        elif row["source"] in hub.sources():
            _connected(row)
        else:
            st.caption("Saved copy · Reconnect to check for updates.")


def _imports():
    st.subheader("Import my tickets")
    st.write("Use your own authorised CSV export. Imports are read-only, stay in this browser session "
             "and are never sent to a model or ticket provider.")
    source = st.selectbox("Exported from", ["jira", "servicenow", "csv"], format_func=hub.NAMES.get)
    upload = st.file_uploader("UTF-8 CSV · 2 MB maximum · 2,000 tickets", type=["csv"])
    st.caption("Use native Jira or ServiceNow headings, or these columns. Only the first three are required.")
    st.code("ref,title,status,priority,created,updated,resolution", language=None)
    if st.button("Load export", disabled=not upload):
        try:
            rows = hub.parse_export(upload.getvalue(), source)
            state = st.session_state.setdefault("hub_imports", {})
            state[source] = (datetime.now().strftime("%d %b %H:%M"), rows)
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))
    for pid, (at, rows) in st.session_state.get("hub_imports", {}).items():
        st.caption(f"{hub.NAMES[pid]} · {len(rows)} tickets · Imported {at}")
        if st.button("Remove " + hub.NAMES[pid] + " import"):
            del st.session_state.hub_imports[pid]
            st.rerun()


def _reminders():
    from agent import care
    st.subheader("Device reminders")
    st.caption("While the desktop app runs, check battery, disk space and memory every five minutes from "
               "8 am to 8 pm local time. No automatic fixes. Reminders are off in remote sessions.")
    prefs = care.preferences()
    enabled = bool(prefs["enabled"])
    now = datetime.now().timestamp()
    if st.toggle("Send tips in desktop chat", value=enabled, disabled=policy.is_read_only()) != enabled:
        care.configure(not enabled)
        st.rerun()
    if enabled:
        snoozed = prefs["snooze_until"] > now
        if snoozed:
            st.caption("Paused until " + datetime.fromtimestamp(prefs["snooze_until"]).strftime("%H:%M"))
        if st.button("Resume tips" if snoozed else "Pause for 4 hours", disabled=policy.is_read_only()):
            care.configure(True, 0 if snoozed else now + 4 * 3600)
            st.rerun()


def _error_image():
    import hashlib
    from agent import visual_help
    st.subheader("Explain an error screenshot or diagram")
    diagram = st.checkbox("This is a diagram, chart or presentation slide")
    st.caption("Crop to the relevant area first. Remove passwords, codes, personal information and confidential "
               "content. Tobi does not automatically hide text in images.")
    upload = st.file_uploader("PNG or JPEG · 4 MB maximum", type=["png", "jpg", "jpeg"], key="error_image")
    if not upload:
        st.session_state.pop("vision_result", None)
        return
    try:
        jpeg = visual_help.preview(upload.getvalue())
    except Exception:
        st.warning("Choose a valid PNG or JPEG up to 4 MB and 12 megapixels.")
        return
    token = hashlib.sha256(jpeg + bytes([diagram])).hexdigest()
    st.image(jpeg, caption="Preview of the image NVIDIA would receive")
    if st.button("Send this image to NVIDIA Nemotron", key="vision_" + token, disabled=policy.is_read_only()):
        st.session_state.pop("vision_result", None)
        try:
            with st.spinner("Reading the image…"):
                st.session_state.vision_result = (token, visual_help.explain(jpeg, approved=True, diagram=diagram))
        except Exception:
            st.warning("I couldn’t get a Nemotron response. Check your connection or describe the image in Chat.")
    result = st.session_state.get("vision_result")
    if result and result[0] == token:
        st.caption("Suggested explanation · Nothing was changed")
        st.text(result[1])


def render():
    sync = _sync()
    imports = [row for _, batch in st.session_state.get("hub_imports", {}).values() for row in batch]
    rows = hub.history(sync, imports)
    for col, name in zip(st.columns(4), ("All tickets", "Open", "Needs reply", "Resolved")):
        col.metric(name, len(rows) if name == "All tickets" else sum(r["group"] == name for r in rows))
    if st.session_state.get("pending"):
        st.info("Finish your pending approval in Chat before starting another request.")
    for topic, count in hub.recurring(rows)[:1]:
        st.info(f"{count} tickets mention {topic}. Search for “{topic}” and filter by Resolved to check past fixes.")
    sections = ["My tickets", "Get help", "Import history", "Operations"]
    if st.session_state.get("ops_landing"):
        operations_tab, desk, help_tab, uploads = st.tabs(["Operations", *sections[:-1]])
    else:
        desk, help_tab, uploads, operations_tab = st.tabs(sections)
    with desk:
        _browse(rows)
    with help_tab:
        st.subheader("Quick checks")
        a, b, c = st.columns(3)
        with a:
            _ask("Check meeting readiness", "Check meeting readiness")
        with b:
            _ask("Review recent changes", "What changed since yesterday?")
        with c:
            _ask("Undo last setting", "Undo last setting", disabled=policy.is_read_only())
        st.subheader("Ask IT for help")
        description = st.text_area("What’s happening?", max_chars=500, placeholder="What stopped working and when?")
        for suggestion in hub.related(description, rows):
            if suggestion["group"] == "Resolved":
                st.caption("A past fix you saved · " + suggestion["ref"])
                st.text(suggestion["resolution"])
            else:
                st.caption("Possibly related · Check before opening another ticket")
                st.text(f"{suggestion['ref']} · {suggestion['title']} · {suggestion['status']}")
        _ask("Draft ticket in Chat", "Raise a ticket for IT: " + description.strip(),
             disabled=not description.strip() or policy.is_read_only())
        st.caption("You’ll review the draft and its destination before Tobi saves or sends anything.")
        _reminders()
        _error_image()
    with uploads:
        _imports()
    with operations_tab:
        from agent.operations import ui
        ui.render()
