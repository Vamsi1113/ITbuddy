"""Check the ServiceNow, Jira Service Management, SharePoint and Google Drive connectors against the real systems, read-only.

    .venv\\Scripts\\python.exe scripts\\check_connectors.py            # read-only checks
    .venv\\Scripts\\python.exe scripts\\check_connectors.py --ticket   # also raise one test ticket on the ticket platform
    .venv\\Scripts\\python.exe scripts\\check_connectors.py --sync     # also sync the SharePoint and Google Drive SOP folders now

Nothing is changed unless --ticket or --sync is given. Credentials come from .env (see CONNECTORS_SETUP.md).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import appconfig  # noqa: E402,F401  (loads .env)
import tools.registry  # noqa: E402,F401  (registers the connectors)
from connectors import gdrive, itsm, jira_sm, servicenow, sharepoint  # noqa: E402
from connectors.base import CONNECTORS  # noqa: E402


def line(ok: bool | None, text: str) -> None:
    print(f"  {'OK  ' if ok else 'FAIL' if ok is False else 'SKIP'}  {text}")


def check_servicenow() -> None:
    print("ServiceNow")
    st = CONNECTORS["servicenow"].status()
    if st != "ready":
        line(None, f"{st}: {', '.join(CONNECTORS['servicenow'].missing()) or 'switched off in config.yaml'}")
        return
    try:
        rows = servicenow.PROVIDER.list_open()
        line(True, f"signed in to {servicenow._base()}; {len(rows)} open incident(s) for you")
        caller = servicenow._caller_id(itsm.requester_email())
        line(bool(caller), f"tickets will be raised for: {itsm.requester_email() or '(service account)'}"
             + ("" if caller else " (not found in ServiceNow: the service account is used)"))
    except itsm.ItsmError as e:
        line(False, str(e))


def check_jira() -> None:
    print("Jira Service Management")
    st = CONNECTORS["jira"].status()
    if st != "ready":
        line(None, f"{st}: {', '.join(CONNECTORS['jira'].missing()) or 'switched off in config.yaml'}")
        return
    try:
        desk, kind = jira_sm._desk_id(), jira_sm._request_type_id()
        line(True, f"signed in to {jira_sm._site()}; service desk {desk}, request type {kind}")
        line(True, f"{len(jira_sm.PROVIDER.list_open())} open request(s) of yours")
    except itsm.ItsmError as e:
        line(False, str(e))


def check_sharepoint(sync: bool) -> None:
    print("SharePoint")
    problem = sharepoint.configured()
    if problem:
        line(None, problem["error"])
        return
    try:
        sharepoint.site_id()
        line(True, f"site {sharepoint.site_url()} ({sharepoint._ids.get('site_name')}), library found")
        folder = str(sharepoint._settings().get("sop_folder") or "SOPs")
        files = sharepoint.list_files(folder)
        line(True, f"SOP folder '{folder}': {len(files)} file(s)")
        if sync:
            out = sharepoint.sync_sops()
            line(out.get("ok", False), f"synced: {out.get('downloaded')} downloaded, {out.get('unchanged')} unchanged, "
                                       f"{out.get('removed')} removed, errors: {out.get('errors') or 'none'}")
    except sharepoint.SharePointError as e:
        line(False, str(e))


def check_gdrive(sync: bool) -> None:
    print("Google Drive")
    problem = gdrive.configured()
    if problem:
        line(None, problem["error"])
        return
    try:
        line(True, f"signed in as {gdrive._account() or '(unknown account)'}")
        folder = str(gdrive._settings().get("sop_folder") or "Tobi SOPs")
        files = gdrive.list_files(folder)
        line(True, f"SOP folder '{folder}': {len(files)} file(s)")
        if sync:
            out = gdrive.sync_sops()
            line(out.get("ok", False), f"synced: {out.get('downloaded')} downloaded, {out.get('unchanged')} unchanged, "
                                       f"{out.get('removed')} removed, errors: {out.get('errors') or 'none'}")
    except gdrive.DriveError as e:
        line(False, str(e))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticket", action="store_true", help="raise one test ticket on the ticket platform")
    ap.add_argument("--sync", action="store_true", help="sync the SharePoint and Google Drive SOP folders now")
    a = ap.parse_args()
    check_servicenow()
    check_jira()
    check_sharepoint(a.sync)
    check_gdrive(a.sync)
    p = itsm.active()
    print(f"\nNew tickets go to: {p.name if p else 'the built-in ticket desk only'}")
    if a.ticket:
        from tools import tickets
        t = tickets.create_ticket("Tobi connector test", "Test ticket raised by scripts/check_connectors.py. "
                                  "Please close it.", priority="P4", category="question")
        print(f"Test ticket: {t['ref']} {t.get('url', '')} {t.get('sync_error', '')}")


if __name__ == "__main__":
    main()
