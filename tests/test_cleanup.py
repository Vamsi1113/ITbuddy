"""Storage chat and guide tests use a disposable personal profile. No live deletes or shell operations."""
import os
import time

import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent import graph, guide, runner, cleanup
from connectors import files
from desktop.bridge import Api
from safety import policy
from tools import cleanup as tools, fileops, org_context, storage


@pytest.fixture
def profile(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    temp = profile / "AppData" / "Local" / "Temp"
    downloads = profile / "Downloads"
    temp.mkdir(parents=True)
    downloads.mkdir()
    monkeypatch.setattr(tools.Path, "home", classmethod(lambda cls: profile))
    monkeypatch.setenv("TEMP", str(temp))
    monkeypatch.setattr(storage, "allowed_temp_folders", lambda: [temp, tmp_path / "shared"])
    monkeypatch.setattr(files, "allowed_folders", lambda: [downloads])
    monkeypatch.setattr(org_context, "environment", lambda: {"kind": "avd"})
    monkeypatch.setattr(fileops, "recycle_copy", lambda p: p.rename(tmp_path / p.name))
    monkeypatch.setattr(graph.live, "capture", lambda *a: None)
    return temp, downloads


@pytest.fixture
def chat(profile):
    flow = graph.build_graph(MemorySaver())
    journey = None

    def ask(text, approve=None):
        nonlocal journey
        result = (runner.start(flow, text, mode="autopilot", journey=journey) if approve is None
                  else runner.resume(flow, text["task_id"], approve))
        journey = result.get("state", {}).get("journey")
        return result.get("state", result)
    return ask


def old(path):
    path.write_bytes(b"x" * 123)
    t = time.time() - 7200
    os.utime(path, (t, t))
    return path


def test_private_temp_on_avd_rechecks_and_reports(profile, chat):
    temp, downloads = profile
    first = old(temp / "old.txt")
    changed = old(temp / "changed.txt")
    private = old(downloads / "old.txt")
    fresh = temp / "recent.tmp"
    fresh.write_bytes(b"new")
    space = chat("what is my storage left")
    assert "GB free" in space["report"]
    card = chat("yes")
    assert "2 files" in card["approval"]["diagnosis"] and first.exists()
    changed.write_text("modified")
    extra = old(temp / "not-in-preview.txt")
    done = chat(card, True)
    assert "removed 1" in done["report"] and "skipped 1" in done["report"] and "GB free" in done["report"]
    assert not first.exists() and all(p.exists() for p in [changed, extra, fresh, private])
    with pytest.raises(policy.PolicyError):
        policy.check_step("storage", "clean_approved_temp_files", {})


def test_temp_deny_stale_disabled_and_untrusted_root(profile, chat, monkeypatch):
    file = old(profile[0] / "old.txt")
    card = chat("Delete my temporary files")
    assert "left" in chat(card, False)["report"] and file.exists()
    assert not tools.clean_personal_temp("bogus")["ok"]
    monkeypatch.setattr(policy, "is_read_only", lambda: True)
    assert "Read-only" in chat("remove temp files")["report"]
    monkeypatch.setenv("TEMP", str(profile[1]))
    assert "couldn’t verify" in chat("clean temp files")["report"] and file.exists()


@pytest.mark.parametrize("text", ["remive those files", "u remove them", "yes", "clean temp files"])
def test_storage_guide_hands_back(text):
    events = []
    session = guide.GuideSession("t", "what is my storage left", "auto", "Settings", events.append)
    session._last_say = ""
    page = dict(ok=True, title="Settings", items=[dict(name=name, kind="button") for name in
                ("Temporary files", "Remove files", "Downloads")])
    step = session._decide(page)
    session._say(step)
    assert events[0]["choices"][0]["send"] == cleanup.TEMP
    assert session._decide(page)["quiet"]
    api = Api.__new__(Api)
    api._guide = session
    session._thread = type("Active", (), {"is_alive": lambda _: True})()
    api._request = lambda message, followup: cleanup.intent(message, {})
    assert api.send(text) == ("temp", "")
    assert not session.active
    assert not cleanup.guide_request("yes", False)
    assert not cleanup.guide_request("delete all my files", True)


def test_names_paged_no_content_reads_and_identical_copy(profile, chat, monkeypatch):
    downloads = profile[1]
    for i in range(14):
        (downloads / f"document-{i}.txt").write_text(str(i))
    for name in ("Budget.xlsx", "Budget (1).xlsx", "Renamed.xlsx"):
        (downloads / name).write_bytes(b"same data")
    other = downloads / "Budget (2).xlsx"
    other.write_bytes(b"new value")
    (downloads / ".env").write_bytes(b"same data")
    (downloads / "passwords.txt").write_bytes(b"same data")
    with monkeypatch.context() as patch:
        patch.setattr(tools, "_digest", lambda *a: pytest.fail("No file reads during listing"))
        first = chat("show me file names in my Downloads folder")
        assert "Budget (1).xlsx" in first["report"] and ".env" not in first["report"]
        assert "13–18" in chat("next files")["report"]
    result = chat("Check for duplicates")
    assert "pair 1 of 2" in result["report"] and "Budget (2)" in result["report"]
    card = chat("Recycle this copy")
    assert "Budget (1).xlsx" in card["approval"]["diagnosis"]
    assert (downloads / "Budget (1).xlsx").exists()
    done = chat(card, True)
    assert "Recycle Bin" in done["report"] and (downloads / "Budget.xlsx").exists()
    assert not (downloads / "Budget (1).xlsx").exists()
    assert "Renamed.xlsx" in chat("yes")["report"]
    assert "last pair" in chat("Keep both")["report"]
    assert other.exists() and (downloads / "Renamed.xlsx").exists()


@pytest.mark.parametrize("changed", ["one.txt", "one (1).txt"])
def test_stop_if_either_changed_even_same_size(profile, chat, changed):
    downloads = profile[1]
    for name in ("one.txt", "one (1).txt"):
        (downloads / name).write_bytes(b"1")
    assert "Identical" in chat("Find duplicates in Downloads")["report"]
    card = chat("delete it")
    (downloads / changed).write_bytes(b"2")
    assert "changed" in chat(card, True)["report"]
    assert len(list(downloads.iterdir())) == 2


def test_named_folder_different_content_secrets_and_links(profile, chat):
    folder = profile[1] / "My Plans"
    folder.mkdir()
    a = folder / "Plan.pdf"
    a.write_bytes(b"v1")
    (folder / "Plan (1).pdf").write_bytes(b"v2")
    (folder / "setup.exe").write_bytes(b"v1")
    (folder / "passwords.txt").write_bytes(b"v1")
    result = chat(f'Check duplicates in "{folder}"')
    assert "weren’t verified" in result["report"] and "passwords" not in result["report"]
    assert all("Recycle" not in c["label"] for c in result["choices"])
    assert not tools.review_folder_files(str(profile[0]), "names")["ok"]
    assert not tools.review_folder_files(r"Downloads\..\Downloads", "duplicates")["ok"]
    assert not tools.review_folder_files(r"\\server\share", "duplicates")["ok"]
    os.link(a, folder / "other.pdf")
    assert tools.review_folder_files(str(folder), "duplicates")["duplicates"] == 0


def test_duplicates_policy_and_no_approval(profile, chat):
    for name in ("a.txt", "a (1).txt"):
        (profile[1] / name).write_bytes(b"example")
    assert "Which folder" in chat("find duplicates")["report"]
    state = chat("Downloads")
    ref = state["journey"]["ref"]
    with pytest.raises(policy.PolicyError):
        policy.ToolRunner("t", "computer_use").run("recycle_reviewed_copy", {"review": ref, "index": 0})
    assert "left" in chat(chat("yes"), False)["report"]
    assert len(list(profile[1].iterdir())) == 2


def test_explicit_folder_picker_only_grants_one_directory(profile, chat):
    root = profile[1].parent / "Project files"
    root.mkdir()
    (root / "meeting.docx").write_bytes(b"notes")
    (root / "meeting (1).docx").write_bytes(b"notes")
    (root / "unrelated").mkdir()
    (root / "unrelated" / "meeting (2).docx").write_bytes(b"notes")
    assert not tools.review_folder_files(str(root), "names")["ok"]
    api = Api.__new__(Api)
    api._window = type("Picker", (), {"create_file_dialog": lambda self, *a, **kw: [str(root)]})()
    api._request = lambda text, followup: cleanup.intent(text, api._journey)
    mode, grant = api.send("Choose a folder to check for duplicates")
    result = tools.review_folder_files(grant, mode)
    assert result["duplicates"] == 1 and result["count"] == 2
    assert not tools.review_folder_files(str(root), "names")["ok"]
    assert not tools.review_folder_files(grant + "/unrelated", "names")["ok"]
    tools.review_data(grant[7:])["until"] = 0
    assert not tools.recycle_reviewed_copy(result["review"], 0)["ok"]
    assert (root / "meeting (1).docx").exists()


def test_disabled_and_sensitive_requests_do_not_select_files(profile, chat, monkeypatch):
    assert not cleanup.intent("delete all my files", {})
    assert not cleanup.intent("find my files in Google Drive", {})
    assert not cleanup.intent("show me my ServiceNow tickets", {})
    assert not cleanup.intent("u remove them", {})
    assert cleanup.intent("find duplicate files in Downloads folder and delete them", {}) == ("duplicates", "Downloads")
    assert cleanup.intent("Downloads", {"flow":"choose_folder", "mode":"names"}) == ("names", "Downloads")
    from connectors import base
    monkeypatch.setattr(base, "ensure", lambda *a: {"ok":False})
    assert not tools.review_folder_files("Downloads", "duplicates")["ok"]
