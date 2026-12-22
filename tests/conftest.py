import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Mask the real ticket providers before importing appconfig, including at collection time.
# Empty values prevent .env defaults. Connector tests opt in with fake credentials.
for name in ("SERVICENOW_INSTANCE", "SERVICENOW_USER", "SERVICENOW_PASSWORD",
             "SERVICENOW_CLIENT_ID", "SERVICENOW_CLIENT_SECRET", "JIRA_SITE", "JIRA_EMAIL", "JIRA_API_TOKEN"):
    os.environ[name] = ""

os.environ["IT_BUDDY_NO_DENSE"] = "1"      # tests never call the hosted embedding model
os.environ["IT_BUDDY_NO_UNDERSTAND"] = "1"  # nor the model that works out unclear messages (tests turn it on)


@pytest.fixture
def local_demo_snapshot():
    """Only the optional 60-person export checks require the owner's local CSV bundle."""
    from agent.operations import demo
    if not any(path.exists() for path in demo.FILES.values()):
        pytest.skip("Optional local demo export is absent")
    assert demo.available(), "Incomplete local demo export"


@pytest.fixture(autouse=True)
def _isolated_calendar(tmp_path, monkeypatch):
    from connectors import gcal
    monkeypatch.setattr(gcal, "DIR", tmp_path / "calendar")
    monkeypatch.setattr(gcal, "_session", {})
    monkeypatch.setattr(gcal, "_cache", {})


@pytest.fixture(autouse=True)
def _temp_audit_db(tmp_path, monkeypatch):
    """Tests never write to the real audit log."""
    import appconfig

    real = appconfig.data_path

    def fake(key):
        return tmp_path / f"{key}.db" if key in ("audit_db", "checkpoint_db") else real(key)

    monkeypatch.setattr(appconfig, "data_path", fake)
    import safety.audit
    monkeypatch.setattr(safety.audit, "data_path", fake)


@pytest.fixture(autouse=True)
def _temp_rag_db(tmp_path, monkeypatch):
    """Tests never touch the real RAG index (gaps, feedback, drafts and usage counters are written to it)."""
    import rag.index as idx
    monkeypatch.setattr(idx, "RAG_DB", tmp_path / "rag_index.db")
    monkeypatch.setattr(idx, "_conn", None)
    yield
    if idx._conn is not None:
        idx._conn.close()


@pytest.fixture(autouse=True)
def _no_real_google_drive(tmp_path, monkeypatch):
    """Tests never use the real Google Drive sign-in on this computer (data/gdrive/token.bin) or its synced files."""
    from connectors import gdrive
    monkeypatch.setattr(gdrive, "_TOKEN_FILE", tmp_path / "gdrive_token.bin")
    monkeypatch.setattr(gdrive, "_STATE", tmp_path / "gdrive_state.json")
    monkeypatch.setattr(gdrive, "SYNC_DIR", tmp_path / "gdrive_sops")
    gdrive._session.clear()
    gdrive._last.clear()
    yield
    gdrive._session.clear()
