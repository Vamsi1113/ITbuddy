"""Deterministic synthetic cases. No enterprise data, system writes or live model calls."""
import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent import graph, llm, operations, runner
from agent.operations import REVIEWS, analyze, demo, guide
from agent.operations.catalog import read_csv, write_csv
from agent.operations.review import advice, compare, packet, simulate
from safety import policy


def sample(key, **changes):
    return [{**REVIEWS[key].sample()[0], **changes}]


@pytest.mark.parametrize("key", REVIEWS)
def test_every_workflow_round_trips_and_reaches_chat(key, monkeypatch):
    spec = REVIEWS[key]
    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: pytest.fail("model call"))
    monkeypatch.setattr(policy.ToolRunner, "run", lambda *a, **k: pytest.fail("tool dispatch"))
    data = write_csv(spec.fields, spec.sample()).encode()
    assert read_csv(key, data) == spec.sample()
    assert all(i.evidence and i.action and i.check for i in analyze(key, spec.sample()))
    state = runner.start(graph.build_graph(MemorySaver()), "Show example " + spec.name, mode="autopilot")["state"]
    assert state["outcome"] == "chat" and state["tool_calls"] == 0
    assert "synthetic example" in state["report"] and guide(key).citation(key) in state["report"]
    assert not state.get("ticket") and not state.get("proposal")
    assert len(guide(key).questions) == 2


def test_index_and_bundled_guides_agree():
    from rag import index, ingest
    from appconfig import ROOT
    from agent.operations import DOCUMENT
    assert not guide("stock").indexed
    chunks = ingest.parse_markdown_file(ROOT / "kb" / f"{DOCUMENT}.md")
    ingest._upsert_with_embedding(chunks)
    for key in REVIEWS:
        assert guide(key).indexed and guide(key).reference.startswith("https://")
    chunk = next(c for c in index.get_document_chunks(DOCUMENT) if c.section_path.endswith(" > Joiner group access"))
    chunk.text_original = "Stay out of the answer"
    ingest._upsert_with_embedding([chunk])
    assert not guide("groups").indexed


@pytest.mark.parametrize("text", [
    "Check meeting readiness", "Printer offline", "Help with my laptop", "Open Kiro",
    "Raise a ticket for IT: device provisioning", "Give me admin access for group membership",
    "Can you remove my permissions?", "Show my tickets", "Is my Wi-Fi working?",
])
def test_existing_intents_untouched(text):
    assert operations.match(text) is None


@pytest.mark.parametrize("text,expected", [
    ("Which laptop should I allocate to this joiner?", "stock"),
    ("Which groups should a new hire have?", "groups"),
    ("Can we prepare the meeting room?", "meeting"),
    ("Review unused M365 licenses", "licenses"),
    ("Show me a budget forecast for next year", "budget"),
    ("Analyze our network traffic", "traffic"),
    ("Do you support server performance analysis?", "runtime"),
    ("Check this server log correlation", "events"),
    ("Find asset allocation report on SharePoint", None),
    ("Open my annual budget spreadsheet in Notepad", None),
])
def test_natural_requests(text, expected):
    assert operations.match(text) == expected


def test_hub_deep_link(monkeypatch):
    from streamlit.testing.v1 import AppTest
    from appconfig import ROOT
    import hub
    from rag import startup
    monkeypatch.setattr(startup, "ensure_rag_index", lambda **_: None)
    monkeypatch.setattr(hub, "sources", lambda: [])
    app = AppTest.from_file(str(ROOT / "app.py"))
    app.query_params.update(view="hub", review="stock")
    app.run(timeout=30)
    assert not app.exception and app.session_state.ops_review == "stock"
    assert app.tabs[0].label == "Operations"


def test_desktop_link_is_allowlisted(monkeypatch):
    from desktop import bridge
    calls = []
    monkeypatch.setattr(bridge.os, "startfile", calls.append)
    monkeypatch.setattr(bridge.socket.socket, "connect_ex", lambda s, addr: 0)
    assert not bridge.Api.open_console(None, "groups&other=123")
    assert bridge.Api.open_console(None, "stock")
    assert calls == ["http://127.0.0.1:8501/?view=hub&review=stock"]


@pytest.mark.parametrize("key", [k for k, s in REVIEWS.items() if s.mode == "AI"])
def test_approval_is_local_and_sample_only(key, monkeypatch):
    def records():
        return demo.records(key) if demo.available() else REVIEWS[key].sample()

    data = records()
    i = next(i for i, r in enumerate(analyze(key, data)) if r.change)
    with pytest.raises(PermissionError):
        simulate(key, i, False)
    result = simulate(key, i, True)
    assert result["source"] == "Synthetic simulation" and result["before"] != result["after"]
    assert records() == data
    monkeypatch.setattr(policy, "is_read_only", lambda: True)
    with pytest.raises(PermissionError):
        simulate(key, i, True)


@pytest.mark.parametrize("key", [k for k, s in REVIEWS.items() if s.mode != "AI"])
def test_never_simulate_assistive_or_evidence_only(key):
    with pytest.raises(ValueError):
        simulate(key, 0, True)


def test_role_protection_and_device_readiness():
    for field in (dict(verified="no"), dict(role="other"), dict(scope="privileged")):
        assert not analyze("groups", sample("groups", **field))[0].change
    assert analyze("groups", sample("groups", member="yes"))[0].status == "Recorded"
    for field in (dict(allocated="no"), dict(build="pending"), dict(compliant="no")):
        assert analyze("build", sample("build", **field))[0].status == "Hold"


def test_allocation_custody_and_duplicates():
    assert sum(bool(f.change) for f in analyze("stock", REVIEWS["stock"].sample())) == 1
    assert not analyze("stock", sample("stock", custodian="Someone"))[0].change
    assert not analyze("custody", sample("custody", receipt_holder="Other"))[0].change
    with pytest.raises(ValueError):
        analyze("stock", sample("stock") * 2)
    with pytest.raises(ValueError):
        analyze("stock", sample("stock") + sample("stock", asset="Z9", employee="other"))


def test_financial_precision_baselines_and_no_double_count():
    total = analyze("budget", REVIEWS["budget"].sample())[-1]
    assert "168,000.00 / 181,440.00 / 192,240.00" in total.action
    with pytest.raises(ValueError):
        analyze("budget", sample("budget", low=20, high=-1))
    assert "no prior baseline" in analyze("spend", sample("spend", typical=0))[0].evidence
    assert "Potential saving 400.00" in analyze("spend", sample("spend"))[0].evidence
    assert "difference -50.00" in analyze("spend", sample("spend", confirmed="yes", later_invoice="1600"))[0].evidence
    seats = analyze("licenses", REVIEWS["licenses"].sample())
    assert "Monthly 70.00, annualized 840.00" in seats[-1].action
    assert seats[2].status == "Keep"
    assert analyze("certify", sample("certify", needed="yes", active="yes"))[0].status == "Review"


def test_grouping_severity_checks_and_residual_risk():
    incidents = analyze("network", REVIEWS["network"].sample())
    assert len(incidents) == 2 and "peak affected 12" in incidents[0].evidence
    assert "90.0%" in analyze("traffic", REVIEWS["traffic"].sample())[0].evidence
    assert analyze("events", REVIEWS["events"].sample())[1].status == "Urgent"
    assert analyze("alerts", REVIEWS["alerts"].sample())[0].status == "Urgent"
    assert analyze("runtime", sample("runtime", windows=1, errors=0))[0].status == "Review"
    assert "driver" in analyze("print", REVIEWS["print"].sample())[1].action
    assert "display" in analyze("meeting", REVIEWS["meeting"].sample())[1].action
    assert analyze("server_review", sample("server_review"))[0].status == "Review"


def test_second_snapshot_never_infers_success_from_missing_rows():
    changes = list(compare("groups", REVIEWS["groups"].sample(), sample("groups", member="yes")))
    assert changes[0]["after"] == "Recorded" and changes[1]["after"] == "Missing evidence"


@pytest.mark.parametrize("payload", [
    b"", b"bad\xff", b"record,owner,decision,evidence,evidence\nA,B,closed,D,D",
    b"record,owner,decision,evidence\n=1+1,B,closed,C", b"x" * 524289,
    b"record,owner,decision,evidence\n" + b"A,B,closed,C\n" * 501,
    b"record,owner,decision,evidence\nA,B,closed,http://abc", b"record,owner,decision,evidence\nA,B,unknown,C",
])
def test_invalid_csv(payload):
    with pytest.raises(ValueError):
        read_csv("network_review", payload)


def test_private_values_not_in_model_preview(monkeypatch):
    rows = sample("spend", item="BusinessSecret", typical="989898.95")
    draft = packet("spend", rows)
    assert "BusinessSecret" not in draft and "989898" not in draft
    monkeypatch.setattr(llm, "provider", lambda: "nvidia")
    def fake(system, user, validate):
        assert user == draft
        return validate(dict(row=1, question=1, reason="The quote needs a comparable volume assumption."))
    monkeypatch.setattr(llm, "ask_json", fake)
    assert advice("spend", rows)["question"] == guide("spend").questions[0]
    with pytest.raises(ValueError):
        packet("server_review", sample("server_review"))


@pytest.mark.parametrize("row, reason", [(2, "Please review the lower severity case."),
                                          (1, "Latency is three times the baseline."),
                                          (1, "Latency is 4× the baseline."),
                                          (1, "Approved and completed."), (1, "See https://example.org"),
                                          (0, "Something feels odd.")])
def test_model_cannot_overrule_urgent_or_invent_execution(monkeypatch, row, reason):
    monkeypatch.setattr(llm, "provider", lambda: "nvidia")
    monkeypatch.setattr(llm, "ask_json", lambda s, u, check: check(dict(row=row, question=1, reason=reason)))
    with pytest.raises(ValueError):
        advice("alerts", REVIEWS["alerts"].sample())


def test_hub_operations_interaction():
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_string("from agent.operations.ui import render\nrender()").run(timeout=30)
    assert not app.exception
    next(x for x in app.button if x.label == "Approve simulation").click().run(timeout=15)
    assert not app.exception and "Example check passed" in app.session_state.ops_demo[1]["verification"]
    for key in REVIEWS:
        app.selectbox[0].select(key).run(timeout=15)
        assert not app.exception
    app.radio[0].set_value("Enter or import my records").run(timeout=15)
    assert not app.exception and "ops_demo" not in app.session_state
    spec = REVIEWS["meeting"]
    data = write_csv(spec.fields, spec.sample()).encode()
    app.file_uploader[0].upload("rooms.csv", data, "text/csv").run(timeout=15)
    assert not app.exception and len(app.file_uploader) == 2
    assert not any("simulation" in b.label.lower() for b in app.button)
    app.text_input[0].input("CASE-11")
    next(b for b in app.button if b.label == "Note external decision").click().run(timeout=15)
    assert app.session_state.ops_decisions["decisions"][0] == ("Awaiting review", "CASE-11")
    app.file_uploader[1].upload("new.csv", data, "text/csv").run(timeout=15)
    assert not app.exception
    assert any(b.label == "Download comparison CSV" for b in app.get("download_button"))
    next(b for b in app.button if b.label == "Clear records").click().run(timeout=15)
    assert len(app.file_uploader) == 1 and not app.exception
    assert "ops_decisions" not in app.session_state


def test_fictional_workforce_and_handoffs(local_demo_snapshot):
    import hub
    import io
    import zipfile
    employees = demo.register("Employees")
    laptops = {a["asset_tag"]: a for a in demo.register("Laptops")}
    devices = {a["asset_tag"]: a for a in demo.register("Devices")}
    assert len(employees) == len({p["name"] for p in employees}) == len({p["employee_id"] for p in employees}) == 60
    assert len(laptops) == 72 and len(devices) == 58
    assert len({p["department"] for p in employees}) == 6
    assert len({p["business_unit"] for p in employees}) == 4
    assert len({a["model"].split()[0] for a in laptops.values()}) == 5
    tickets = {}
    for service in ("ServiceNow", "Jira"):
        assert len(hub.parse_export(demo.FILES[service].read_bytes(), service.lower())) == 30
        tickets.update({t["ref"]: t for t in demo.register(service)})
    assert len(tickets) == 60
    for p in employees:
        ticket = tickets[p["request"]]
        assert (ticket["employee_id"], ticket["requester"], ticket["office"]) == (p["employee_id"], p["name"], p["office"])
        if p["asset_tag"]:
            a = laptops[p["asset_tag"]]
            assert (a["custodian"], a["employee_id"], a["model"]) == (p["name"], p["employee_id"], p["entitlement_model"])
            assert devices[p["asset_tag"]]["assigned_to"] == p["name"]
        else:
            assert p["status"] == "Preboarding"
    for key in REVIEWS:
        assert demo.records(key) == read_csv(key, demo.FILES[key].read_bytes())
    with zipfile.ZipFile(io.BytesIO(demo.archive())) as bundle:
        assert len(bundle.namelist()) == len(demo.FILES) + 2
        assert bundle.testzip() is None


def test_named_joiner_never_uses_another_persons_stock(local_demo_snapshot):
    for person in demo.people("stock"):
        name = person["name"]
        findings = analyze("stock", demo.records("stock", name))
        assert all(person["office"] in f.subject for f in findings)
        assert sum(bool(f.change) for f in findings) == (not person["asset_tag"])
        if person["asset_tag"]:
            assert any(f.status == "Recorded" and f.subject == person["asset_tag"] for f in findings)
    report, _ = operations.chat("groups", "Show demo joiner group access for Ananya Rao")
    assert all(v in report for v in ["Ananya Rao", "BI-Readers", "AP-Review", "Propose", "Recorded", "Hold"])
    assert "E17" not in report and "Rohan Kulkarni" not in report
    report, _ = operations.chat("build", "Show demo device provisioning for Ananya Rao")
    assert "no fictional" in report
    report, _ = operations.chat("stock", "Show demo asset allocation for Dia Banerjee")
    assert "Apple MacBook Pro" in report and "Hyderabad" not in report


def test_demo_profile_and_fleet_have_no_side_effects(monkeypatch, local_demo_snapshot):
    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: pytest.fail("model call"))
    for text, expected in (("Show demo profile for Ananya Rao", ["RITM4058701", "Asset Desk", "Awaiting allocation"]),
                           ("Which laptops are available for new joiners in the TCS demo?", ["12 laptops", "Apple", "Dell"]),
                           ("Show demo profile for Ishaan Mehta", ["TCS-BLR-LT-4171", "Compliant", "Lenovo"])):
        state = runner.start(graph.build_graph(MemorySaver()), text, mode="autopilot")["state"]
        assert state["outcome"] == "chat" and state["tool_calls"] == 0
        assert all(t in state["report"] for t in expected)
    for person in demo.register("Employees"):
        assert person["request"] in demo.profile(person)
    assert operations.match("Show my employee profile") is None
