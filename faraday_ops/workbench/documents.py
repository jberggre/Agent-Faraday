"""Text from a Word, Excel, notebook, SQLite or PDF file, so it can be read like any other.

Standard library only. A document comes from anywhere: sizes are bounded before anything is unpacked, XML
that declares entities is refused, a database is opened read-only with its own code switched off, and a PDF
is read by `pdftotext` inside the read-only sandbox or not at all.
"""
from __future__ import annotations

import io
import json
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import zipfile
import zlib
from pathlib import Path
from xml.etree import ElementTree

from . import sandbox as sandbox_mod
from .procs import stop_process_group

MAX_BYTES = 20_000_000
MAX_PART = 30_000_000  # one unpacked part of a Word or Excel file
MAX_UNPACKED = 100_000_000  # all of its parts together
MAX_TEXT = 2_000_000
MAX_SHEETS = 50
MAX_OUTPUT = 4_000  # one notebook cell's output
SQLITE_S = 5.0
PDF_S = 30.0
KINDS = {".docx": "Word", ".xlsx": "Excel", ".ipynb": "notebook", ".pdf": "PDF",
         ".db": "SQLite", ".sqlite": "SQLite", ".sqlite3": "SQLite"}
_SQLITE_MAGIC = b"SQLite format 3\0"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


class DocumentError(ValueError):
    """Why the document could not be read, safe to show."""


def handles(path: Path) -> bool:
    return path.suffix.lower() in KINDS


def extract(path: Path, workspace: Path) -> str:
    """The document as plain text. `path` is already inside `workspace`."""
    kind = KINDS[path.suffix.lower()]
    if path.stat().st_size > MAX_BYTES:
        raise DocumentError(f"the document is larger than {MAX_BYTES // 1_000_000} MB")
    try:
        if kind == "PDF":
            text = _pdf(path, workspace)
        elif kind == "SQLite":
            text = _sqlite(path)
        else:
            data = path.read_bytes()
            text = {"Word": _docx, "Excel": _xlsx, "notebook": _notebook}[kind](data)
    except (zipfile.BadZipFile, ElementTree.ParseError, KeyError, IndexError, TypeError, AttributeError, ValueError,
            NotImplementedError, RuntimeError, sqlite3.Error, OSError, zlib.error, EOFError) as exc:
        if isinstance(exc, DocumentError):
            raise
        raise DocumentError(f"this does not look like a readable {kind} file ({type(exc).__name__})") from exc
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + "\n… the rest of the document was not read …\n"
    return text


class _Archive(zipfile.ZipFile):
    unpacked = 0


def _part(archive: _Archive, name: str) -> ElementTree.Element | None:
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None
    with archive.open(info) as handle:  # the stated size can lie, so what is read is bounded too
        data = handle.read(MAX_PART + 1)
    archive.unpacked += len(data)
    if len(data) > MAX_PART or archive.unpacked > MAX_UNPACKED:
        raise DocumentError("a part of the document unpacks to more than is read")
    head = data.replace(b"\0", b"")
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise DocumentError("the document declares XML entities, which are not read")
    return ElementTree.fromstring(data)


def _paragraph(node: ElementTree.Element) -> str:
    out: list[str] = []
    for item in node.iter():
        if item.tag == _W + "t":
            out.append(item.text or "")
        elif item.tag == _W + "tab":
            out.append("\t")
        elif item.tag in (_W + "br", _W + "cr"):
            out.append("\n")
    return "".join(out)


def _style(node: ElementTree.Element) -> str:
    found = node.find(f"{_W}pPr/{_W}pStyle")
    return (found.get(_W + "val") or "") if found is not None else ""


def _docx(data: bytes) -> str:
    with _Archive(io.BytesIO(data)) as archive:
        root = _part(archive, "word/document.xml")
    if root is None:
        raise DocumentError("this is not a Word document")
    body = root.find(_W + "body")
    lines: list[str] = []
    # Blocks are walked, never searched for, so each is read once however deeply tables are nested.
    stack = list(reversed(body)) if body is not None else []
    while stack:
        node = stack.pop()
        if node.tag == _W + "p":
            text = _paragraph(node)
            heading = re.fullmatch(r"Heading([1-6])", _style(node))
            lines.append(f"{'#' * int(heading.group(1))} {text}" if heading and text else text)
        elif node.tag == _W + "tbl":
            stack += reversed(list(node))
        elif node.tag == _W + "tr":
            inner: list[ElementTree.Element] = []
            cells = []
            for cell in node.findall(_W + "tc"):
                cells.append(" ".join(_paragraph(item) for item in cell if item.tag == _W + "p"))
                inner += [item for item in cell if item.tag == _W + "tbl"]
            lines.append(" | ".join(cells))
            stack += reversed(inner)
    return "\n".join(lines).strip() + "\n"


def _si(node: ElementTree.Element) -> str:
    """A string's text without the phonetic guide printed above it."""
    out = []
    for child in node:
        if child.tag == _S + "t":
            out.append(child.text or "")
        elif child.tag == _S + "r":
            out += [t.text or "" for t in child.findall(_S + "t")]
    return "".join(out)


def _xlsx(data: bytes) -> str:
    with _Archive(io.BytesIO(data)) as archive:
        book, rels = _part(archive, "xl/workbook.xml"), _part(archive, "xl/_rels/workbook.xml.rels")
        if book is None or rels is None:
            raise DocumentError("this is not an Excel workbook")
        strings_root = _part(archive, "xl/sharedStrings.xml")
        strings = [_si(node) for node in strings_root] if strings_root is not None else []
        targets = {rel.get("Id"): str(rel.get("Target") or "") for rel in rels}
        out: list[str] = []
        size = 0
        done: set[str] = set()
        for sheet in book.iter(_S + "sheet"):
            target = targets.get(sheet.get(_R + "id"), "")
            name = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
            if name in done:
                continue
            if len(done) >= MAX_SHEETS:
                out.append(f"… only the first {MAX_SHEETS} sheets were read …")
                break
            done.add(name)
            root = _part(archive, name)
            out.append(f"## {sheet.get('name') or 'Sheet'}")
            for row in root.iter(_S + "row") if root is not None else ():
                cells = [f"{cell.get('r') or ''}={value}" for cell in row.findall(_S + "c")
                         if (value := _cell(cell, strings)) != ""]
                if cells:
                    out.append(" | ".join(cells))
                    size += len(out[-1])
                if size > MAX_TEXT:
                    return "\n".join(out)
            out.append("")
    return "\n".join(out).strip() + "\n"


def _cell(cell: ElementTree.Element, strings: list[str]) -> str:
    kind = cell.get("t") or ""
    if kind == "inlineStr":
        node = cell.find(_S + "is")
        return _si(node) if node is not None else ""
    raw = (cell.findtext(_S + "v") or "").strip()
    if kind == "s" and raw:
        return strings[int(raw)]
    if kind == "b":
        return "TRUE" if raw == "1" else "FALSE"
    formula = cell.findtext(_S + "f")
    return f"{raw} (={formula})" if formula and raw else raw or (f"={formula}" if formula else "")


def _notebook(data: bytes) -> str:
    book = json.loads(data.decode("utf-8"))
    out: list[str] = []
    for number, cell in enumerate(book["cells"], 1):
        kind = str(cell.get("cell_type") or "cell")
        out.append(f"## [{number}] {kind}\n{_joined(cell.get('source'))}")
        for item in cell.get("outputs") or []:
            text = _joined(item.get("text")) or _joined((item.get("data") or {}).get("text/plain"))
            if item.get("output_type") == "error":
                text = f"{item.get('ename')}: {item.get('evalue')}"
            if text:
                cut = text if len(text) <= MAX_OUTPUT else text[:MAX_OUTPUT] + "\n… output cut …"
                out.append(f"### output\n{cut}")
    return "\n\n".join(out) + "\n"


def _joined(value: object) -> str:
    return "".join(str(part) for part in value) if isinstance(value, list) else str(value or "")


def _sqlite(path: Path) -> str:
    with path.open("rb") as handle:
        if handle.read(16) != _SQLITE_MAGIC:
            raise DocumentError("this is not a SQLite database")
    if any(path.with_name(path.name + end).exists() for end in ("-wal", "-journal")):
        note = "-- another program may have it open; changes it has not written yet are not shown\n"
    else:
        note = ""
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    connection = sqlite3.connect(uri, uri=True, timeout=1)
    try:
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("PRAGMA query_only=ON")
        connection.text_factory = lambda raw: raw.decode("utf-8", "replace")
        stop = time.monotonic() + SQLITE_S
        connection.set_progress_handler(lambda: 1 if time.monotonic() > stop else 0, 10_000)
        rows = connection.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
            "ORDER BY type='table' DESC, name LIMIT 200"
        ).fetchall()
        out = []
        for kind, name, sql in rows:
            out.append(f"-- {kind}\n{sql};")
            # A virtual table or a view can run code when it is read; only its definition is shown.
            if kind != "table" or re.match(r"\s*CREATE\s+VIRTUAL", str(sql), re.I):
                continue
            quoted = '"' + str(name).replace('"', '""') + '"'
            try:
                found = connection.execute(f"SELECT * FROM {quoted} LIMIT 5")
                heads = [column[0] for column in found.description]
                out.append("-- first rows: " + " | ".join(heads))
                out += ["--   " + " | ".join(_value(value) for value in row) for row in found]
            except sqlite3.Error as exc:
                out.append(f"-- its rows could not be read ({exc})")
        return note + "\n".join(out) + "\n"
    finally:
        connection.close()


def _value(value: object) -> str:
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    text = str(value).replace("\n", "\\n")
    return text if len(text) <= 200 else text[:200] + "…"


def _pdf(path: Path, workspace: Path) -> str:
    binary = shutil.which("pdftotext")
    if binary is None:
        raise DocumentError("reading a PDF needs `pdftotext`, which is not installed here")
    if not sandbox_mod.available():
        raise DocumentError("a PDF is only read inside the sandbox, which is not available here")
    argv = sandbox_mod.wrap([binary, "-layout", "-enc", "UTF-8", "-q", str(path), "-"], workspace, "read-only")
    data, code = _bounded_output(argv)
    if code not in (0, None):
        raise DocumentError("this does not look like a readable PDF, or it has a password")
    pages = data.decode("utf-8", "replace").split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    empty = [str(number) for number, page in enumerate(pages, 1) if not page.strip()]
    note = ""
    if empty:
        shown = ", ".join(empty[:20]) + (" and more" if len(empty) > 20 else "")
        note = f"[{len(empty)} of {len(pages)} pages have no text and may be scanned pictures: {shown}]\n\n"
    return note + "\n".join(f"--- page {number} ---\n{page.rstrip()}" for number, page in enumerate(pages, 1)) + "\n"


def _bounded_output(argv: list[str]) -> tuple[bytes, int | None]:
    """(output, exit code); the program is stopped, and the code is None, once it has said more than is read."""
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=errors, stdin=subprocess.DEVNULL, start_new_session=True
    ) as process:
        late = threading.Event()

        def stop() -> None:
            late.set()
            stop_process_group(process)

        timer = threading.Timer(PDF_S, stop)
        timer.start()
        try:
            assert process.stdout is not None
            data = process.stdout.read(MAX_TEXT + 1)
            full = len(data) > MAX_TEXT
            if full:
                stop_process_group(process)
            process.wait()
        finally:
            timer.cancel()
    if late.is_set():
        raise DocumentError("the PDF took too long to read")
    return data, None if full else process.returncode
