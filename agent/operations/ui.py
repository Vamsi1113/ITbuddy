"""One Operations tab in Tobi Hub. User records never enter chat, memory or the RAG index."""
from __future__ import annotations

import hashlib
import json

import pandas as pd
import streamlit as st

from agent import llm
from safety import policy

from . import REVIEWS, analyze, guide
from .catalog import convert, read_csv, write_csv
from .review import advice, compare, packet, simulate


def _editor(key, spec, version):
    data = st.file_uploader("Import records", type=["csv"], key=f"ops_upload_{key}_{version}",
                            help="UTF-8, comma separated, up to 500 rows and 512 KB.")
    if data is not None:
        raw = data.getvalue()
        rows = read_csv(key, raw)
        token = hashlib.sha256(raw).hexdigest()
    else:
        rows, token = [], "blank"
    config = {}
    for name, kind in spec.fields.items():
        allowed = {"yn": "yes/no", "yn?": "yes/no/unknown"}.get(kind, kind)
        if "/" in allowed:
            config[name] = st.column_config.SelectboxColumn(name, options=allowed.split("/"), required=True)
        else:
            config[name] = st.column_config.TextColumn(name, help=kind, required=True)
    table = pd.DataFrame(rows, columns=list(spec.fields), dtype="string")
    edited = st.data_editor(table, column_config=config, num_rows="dynamic", hide_index=True,
                            key=f"ops_rows_{key}_{version}_{token}", width="stretch")
    return edited.fillna("").to_dict("records")


def _demo(key, findings, locked):
    eligible = [i for i, f in enumerate(findings) if f.change]
    if not eligible:
        return
    with st.container(border=True):
        st.markdown("#### Try an approval with sample records")
        i = st.selectbox("Example proposal", eligible, format_func=lambda i: findings[i].subject)
        item = findings[i]
        st.write(item.action)
        st.caption(f"Example approver · {REVIEWS[key].owner}. The following observations are invented to test verification.")
        st.json([{"sample row": n + 1, **{k: str(v) for k, v in values.items()}} for n, values in item.change])
        marker = (key, i)
        a, b = st.columns(2)
        if a.button("Approve simulation", disabled=locked):
            st.session_state.ops_demo = (marker, simulate(key, i, True))
        if b.button("Decline simulation", disabled=locked):
            st.session_state.ops_demo = (marker, None)
        if st.session_state.get("ops_demo", (None,))[0] == marker:
            result = st.session_state.ops_demo[1]
            if not result:
                st.info("Declined. No sample changes applied.")
            else:
                st.write("**Simulation only** · " + result["verification"])
                st.text(f"Before — {result['before']}\nAfter — {result['after']}\n{item.check}")
                st.download_button("Download simulated evidence", json.dumps(result, indent=2),
                                   f"sample-{key}.json", "application/json")


def _ai(key, rows, findings, digest, locked):
    if REVIEWS[key].mode == "Records only":
        return
    with st.expander("Ask Nemotron for a second opinion"):
        if len(rows) > 40:
            st.caption("Select up to 40 input rows for AI review. Local calculations still cover all rows.")
            return
        st.caption("Optional. NVIDIA receives the guide, temporary aliases, categories, qualitative signals and result "
                   "statuses shown below. These patterns may still be sensitive. Only share authorized data.")
        st.code(packet(key, rows), language="json")
        if st.button("Send preview to Nemotron", disabled=locked or llm.provider() != "nvidia"):
            st.session_state.pop("ops_ai", None)
            try:
                with st.spinner("Comparing the findings…"):
                    st.session_state.ops_ai = (digest, advice(key, rows))
            except (llm.ModelError, PermissionError, ValueError):
                st.warning("I couldn't validate a model response. Your local review is still available.")
        saved = st.session_state.get("ops_ai")
        if saved and saved[0] == digest:
            note = saved[1]
            st.write(f"**Suggested focus · Result {note['row']}**")
            st.text(findings[note["row"] - 1].subject)
            st.text(note["reason"])
            st.text(note["question"])
            st.caption("Advisory only. Check this suggestion against the evidence before deciding.")


def _clear():
    for name in ("ops_ai", "ops_demo", "ops_decisions"):
        st.session_state.pop(name, None)
    st.session_state.ops_version = st.session_state.get("ops_version", 0) + 1


def _handoff(spec, digest, idx, report, locked):
    """Record an external decision reference, never an authorization for TOBI."""
    saved = st.session_state.get("ops_decisions")
    if not saved or saved["digest"] != digest:
        saved = {"digest": digest, "decisions": {}}
        st.session_state.ops_decisions = saved
    decisions = saved["decisions"]
    with st.expander("Prepare an owner handoff"):
        st.caption("Download the review for the responsible team. You can also note decisions made elsewhere. "
                   "Entries apply only to this exact snapshot and clear when you edit it. No requests are sent.")
        row = report[idx]
        st.text(f"To {spec.owner} · {row['subject']}\n{row['recommendation']}\nPlease verify — {row['verification']}")
        with st.form(f"ops_decision_{digest}_{idx}"):
            status = st.selectbox("External review status", ["Awaiting review", "Accepted by owner", "Declined by owner",
                                                            "More evidence requested"])
            ref = st.text_input("Decision reference or case ID", max_chars=40)
            if st.form_submit_button("Note external decision", disabled=locked):
                try:
                    reference = convert("id", ref)
                except ValueError as error:
                    st.warning(str(error))
                else:
                    decisions[idx] = (status, reference)
        st.caption(f"{len(decisions)} referenced decisions. Save the review CSV to retain these notes.")
        for i, record in enumerate(report):
            record["reported_decision"], record["external_reference"] = decisions.get(i, ("Awaiting review", ""))
        if idx in decisions:
            st.text(" · ".join(decisions[idx]))


def render():
    st.subheader("Operations")
    key = st.selectbox("What would you like to review?", list(REVIEWS), format_func=lambda k: REVIEWS[k].name,
                       key="ops_review", on_change=_clear)
    spec = REVIEWS[key]
    st.caption(f"{spec.mode} · Decision owner — {spec.owner}")
    st.write(spec.instructions)
    source = guide(key)
    with st.expander("Review guide and source"):
        st.write(source.note)
        for q in source.questions:
            st.write("• " + q)
        st.caption(source.citation(key) + (" · Local index" if source.indexed else " · Bundled copy"))
        st.link_button("Read background reference", source.reference)
    mode = st.radio("Records", ["Synthetic example", "Enter or import my records"], horizontal=True,
                    key="ops_mode", on_change=_clear)
    sample = mode == "Synthetic example"
    label = "Synthetic example" if sample else "User-supplied snapshot"
    version = st.session_state.get("ops_version", 0)
    if sample:
        st.info("Synthetic example. All records and outcomes are fictional. No systems will be changed.")
        rows = spec.sample()
        st.dataframe(rows, hide_index=True, width="stretch")
    else:
        st.info("Use aliases and one currency. Data stays in this Hub session unless you choose to share a preview. "
                "Switching review or input mode clears your edits. Download results before leaving.")
        st.button("Clear records", on_click=_clear)
        with st.expander("Accepted column values"):
            st.table([{"Column": name, "Values": {"id": "Short alias", "yn": "yes / no",
                      "yn?": "yes / no / unknown", "count": "Whole number ≥ 0", "months": "Whole months ≥ 0",
                      "money": "Amount ≥ 0, no currency symbol", "positive": "Greater than zero",
                      "number": "Number ≥ 0", "pct": "0 to 100", "rate": "−100 to 1000 percent"}.get(kind, kind)}
                      for name, kind in spec.fields.items()])
    st.download_button("Download example CSV" if sample else "Download empty CSV template",
                       write_csv(spec.fields, spec.sample() if sample else []),
                       f"{'example' if sample else 'template'}-{key}.csv", "text/csv")
    try:
        if not sample:
            st.caption("Add rows directly below or upload a file. IDs use letters, digits, dots, hyphens and underscores.")
            rows = _editor(key, spec, version)
            if not rows:
                return
        findings = analyze(key, rows)
    except ValueError as error:
        st.warning(str(error))
        return

    st.markdown("#### Review results")
    st.caption("Local analysis · Illustrative rules only. Approval, live changes and closure belong to the responsible owner.")
    output = [{"result": i, "subject": item.subject, "status": item.status, "evidence": item.evidence,
               "recommendation": item.action, "verification": item.check} for i, item in enumerate(findings, 1)]
    st.dataframe(output, hide_index=True, width="stretch")
    digest = hashlib.sha256(json.dumps([key, label, rows], sort_keys=True).encode()).hexdigest()
    idx = st.selectbox("Inspect result", range(len(findings)), format_func=lambda i: f"{i + 1} · {findings[i].subject}",
                       key=f"ops_detail_{digest}")
    focus = findings[idx]
    st.text(f"{focus.status} · {focus.evidence}\n{focus.action}\n{focus.check}")
    report = [dict(source=label, review=spec.name, owner=spec.owner, **row, guide=source.citation(key)) for row in output]
    locked = policy.is_read_only() or bool(st.session_state.get("pending"))
    if not sample and spec.mode != "Records only":
        _handoff(spec, digest, idx, report, locked)
    st.download_button("Download review CSV", write_csv(report[0], report), f"review-{key}.csv", "text/csv")
    _ai(key, rows, findings, digest, locked)
    if sample:
        _demo(key, findings, locked)
    else:
        with st.expander("Verify a follow-up snapshot"):
            st.caption("Use matching identifiers and the same CSV format. A status change isn't proof of approval.")
            newer = st.file_uploader("Follow-up CSV", type=["csv"], key=f"ops_compare_{version}_{digest}")
            if newer is not None:
                try:
                    delta = list(compare(key, rows, read_csv(key, newer.getvalue())))
                except ValueError as error:
                    st.warning(str(error))
                    return
                st.dataframe(delta, hide_index=True, width="stretch")
                st.download_button("Download comparison CSV", write_csv(delta[0], delta),
                                   f"comparison-{key}.csv", "text/csv")
