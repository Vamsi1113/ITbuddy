"""Bounded, local text extraction for Drive Office files. No external relationships or formula execution."""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
import zlib

from lxml import etree

MAX_BYTES = 20 * 1024 * 1024
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _xml(bundle, part):
    info = bundle.getinfo(part)
    if info.file_size > 8 * 1024 * 1024:
        raise ValueError("One section is too large to read.")
    parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True, huge_tree=False)
    root = etree.fromstring(bundle.read(part), parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError("I can't read documents containing XML declarations for external data.")
    return root


def _parts(bundle, slides):
    folder, book, child, pattern = (("ppt", "presentation", "sldId", r"ppt/slides/slide\d+\.xml")
                                    if slides else ("xl", "workbook", "sheet", r"xl/worksheets/sheet\d+\.xml"))
    root = _xml(bundle, f"{folder}/{book}.xml")
    links = _xml(bundle, f"{folder}/_rels/{book}.xml.rels")
    targets = {e.get("Id"): posixpath.normpath(posixpath.join(folder, e.get("Target", ""))).lstrip("/")
               for e in links if e.get("TargetMode") != "External"}
    seen = set()
    for number, entry in enumerate(root.iter("{*}" + child), 1):
        target = targets.get(entry.get(_REL), "")
        if entry.get("state", "visible") != "visible" or not re.fullmatch(pattern, target) or target in seen:
            continue
        seen.add(target)
        part = _xml(bundle, target)
        if slides and part.get("show") in ("false", "0"):
            continue
        yield f"Slide {number}" if slides else "Sheet " + entry.get("name", str(number)), part


def _text(node):
    return "".join(t.text or "" for t in node.iter("{*}t"))


def _sheet(part, shared):
    for row in part.iter("{*}row"):
        if row.get("hidden") in ("1", "true"):
            continue
        cells = []
        for cell in row.findall("{*}c"):
            value = cell.findtext("{*}v") or ""
            kind = cell.get("t")
            if kind == "s" and value.isdigit() and len(value) <= 8:
                value = shared[int(value)]
            elif kind == "inlineStr":
                value = _text(cell)
            elif kind == "b":
                value = "TRUE" if value == "1" else "FALSE"
            if value:
                cells.append(f"{cell.get('r', '')} {value}")
        if cells:
            yield " | ".join(cells)


def extract(data, suffix):
    if len(data) > MAX_BYTES:
        raise ValueError("Choose an Office file up to 20 MB.")
    slides = suffix == ".pptx"
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as bundle:
            entries = bundle.infolist()
            if len(entries) > 3000 or sum(e.file_size for e in entries) > 64 * 1024 * 1024:
                raise ValueError("This Office file is too large to inspect.")
            if any(e.filename.lower().endswith("vbaproject.bin") for e in entries):
                raise ValueError("Choose an Office file without macros.")
            shared = []
            if not slides and "xl/sharedStrings.xml" in bundle.namelist():
                shared = [_text(si) for si in _xml(bundle, "xl/sharedStrings.xml").iter("{*}si")]
            output = io.StringIO()
            for title, part in _parts(bundle, slides):
                output.write(title + "\n")
                if slides:
                    lines = [_text(p) for p in part.iter("{*}p")]
                    lines.extend(pic.get("descr") or "[Image without a description]" for pic in
                                 part.iter("{*}cNvPr") if pic.getparent().tag.endswith("nvPicPr"))
                else:
                    lines = _sheet(part, shared)
                for line in lines:
                    if line.strip():
                        output.write(line + "\n")
                    if output.tell() > 500_000:
                        raise ValueError("Choose a smaller workbook or presentation for a complete review.")
            if not output.tell():
                raise ValueError("I couldn't find visible sheets or slides.")
            return output.getvalue()
    except (KeyError, IndexError, OSError, RuntimeError, zipfile.BadZipFile, etree.XMLSyntaxError, zlib.error) as error:
        raise ValueError("I couldn't read this Office file. Check its format and whether it is encrypted.") from error
