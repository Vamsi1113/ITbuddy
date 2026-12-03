"""Copy every SOP and IT guide Tobi uses into one folder, SOP-library/, with an index, so they are easy to find and share.

    python scripts/export_sop_library.py

SOP-library/
  README.md                  what is inside, one line per document
  organisation-SOPs/         the company SOPs (kb_sop/): rules per ODC, and the guided self-service tasks
  IT-how-to-guides/          the IT knowledge-base articles (kb/)
  microsoft-learn-sources.md the public Microsoft Learn pages Tobi also searches (links only, not copied)

The library is a copy. Edit the originals in kb/ and kb_sop/ (Tobi reads those) and run this script again.
"""
from __future__ import annotations

import re
import shutil
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "SOP-library"
sys.path.insert(0, str(ROOT))


def _front(text: str) -> dict:
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
    meta = {}
    for line in (m.group(1).splitlines() if m else []):
        if ":" in line and not line.startswith(" "):
            k, _, v = line.partition(":")
            meta[k.strip()] = v.split("#")[0].strip().strip('"')
    return meta


def _title(text: str, meta: dict) -> str:
    if meta.get("title"):
        return meta["title"]
    m = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
    return m.group(1).strip() if m else ""


def _sections(text: str) -> list[str]:
    return re.findall(r"^##\s+(.+)$", text, re.MULTILINE)


def main() -> None:
    from agent.guided import GUIDED
    used_by = {item["sop"]: f"guided task: {item['title']}" for item in GUIDED.values()}
    used_by["SOP-IT-GDE-001"] = "guided task: Password reset"

    if OUT.exists():
        shutil.rmtree(OUT)
    sops, guides = OUT / "organisation-SOPs", OUT / "IT-how-to-guides"
    sops.mkdir(parents=True)
    guides.mkdir()

    rows_sop, rows_kb = [], []
    for f in sorted((ROOT / "kb_sop").glob("*.md")):
        if f.name.lower() == "readme.md":
            continue
        text = f.read_text(encoding="utf-8")
        meta = _front(text)
        shutil.copy2(f, sops / f.name)
        rows_sop.append(f"| [{meta.get('sop_id', f.stem)}](organisation-SOPs/{f.name}) | {_title(text, meta)} | "
                        f"{meta.get('version', '')} | {meta.get('odc', 'all')} | {used_by.get(meta.get('sop_id', ''), 'answers and rule checks')} |")
    for f in sorted((ROOT / "kb").glob("*.md")):
        text = f.read_text(encoding="utf-8")
        shutil.copy2(f, guides / f.name)
        rows_kb.append(f"| [{f.stem}](IT-how-to-guides/{f.name}) | {_title(text, {})} | {len(_sections(text))} |")

    links = []
    for f in sorted((ROOT / "kb_vendor" / "microsoft_learn").rglob("*.md")):
        if f.name == "NOTICE.md":
            continue
        first = f.read_text(encoding="utf-8").splitlines()[:1]
        m = re.search(r"source:\s*(\S+)", first[0]) if first else None
        if m:
            links.append(f"- [{f.stem.replace('-', ' ')}]({m.group(1).rstrip(' ->')}) ({f.parent.name})")
    (OUT / "microsoft-learn-sources.md").write_text(
        "# Microsoft Learn pages Tobi searches\n\n"
        "Public Microsoft documentation (CC BY 4.0, © Microsoft) imported into Tobi's knowledge base by "
        "scripts/import_mslearn.py. Listed here as links, not copied.\n\n" + "\n".join(links) + "\n", encoding="utf-8")

    readme = f"""# Tobi SOP library

Every SOP and IT guide that Tobi uses to answer questions and to guide people through tasks, in one place to read or share.
Exported {date.today():%d %b %Y} by `scripts/export_sop_library.py`.

**This is a copy.** Tobi reads the originals in `kb_sop/` and `kb/`. Edit those, then run
`python scripts/export_sop_library.py` to refresh this folder.

## Organisation SOPs ({len(rows_sop)})

The company's rules. The `SOP-IT-GDE-*` SOPs are the self-service tasks Tobi guides step by step: it opens the page,
reads it as it changes and follows the SOP.

| SOP | Title | Version | Applies to | Used for |
|---|---|---|---|---|
{chr(10).join(rows_sop)}

## IT how-to guides ({len(rows_kb)})

The IT knowledge base: how-to steps and troubleshooting, one topic per `##` section.

| Guide | Title | Sections |
|---|---|---|
{chr(10).join(rows_kb)}

## Microsoft Learn ({len(links)} pages)

Public Microsoft documentation Tobi also searches: see [microsoft-learn-sources.md](microsoft-learn-sources.md).
"""
    (OUT / "README.md").write_text(readme, encoding="utf-8")
    print(f"SOP-library: {len(rows_sop)} SOPs, {len(rows_kb)} guides, {len(links)} Microsoft Learn links")


if __name__ == "__main__":
    main()
