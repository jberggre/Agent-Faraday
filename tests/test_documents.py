"""Reading Word, Excel, notebook, SQLite and PDF files, and refusing what they should not do."""
from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import zipfile
from pathlib import Path

import pytest

from faraday_ops import session as session_mod
from faraday_ops.workbench import documents, sandbox, tools

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def pack(path: Path, parts: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    return path


def docx(path: Path, body: str) -> Path:
    return pack(path, {"word/document.xml": f'<w:document {W}><w:body>{body}</w:body></w:document>'})


def xlsx(path: Path, rows: str, strings: str = "") -> Path:
    return pack(path, {
        "xl/workbook.xml": f'<workbook {S} {R}><sheets><sheet name="Prices" sheetId="1" r:id="r1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<Relationships xmlns="x"><Relationship Id="r1" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/sharedStrings.xml": f"<sst {S}>{strings}</sst>",
        "xl/worksheets/sheet1.xml": f"<worksheet {S}><sheetData>{rows}</sheetData></worksheet>",
    })


def pdf(path: Path, pages: list[str]) -> Path:
    """The smallest PDF with one line of text on each page."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(len(pages)))}] /Count {len(pages)} >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET" if text else ""
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {5 + 2 * i} 0 R "
                       "/Resources << /Font << /F1 3 0 R >> >> >>")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out, offsets = "%PDF-1.4\n", []
    for number, item in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{item}\nendobj\n"
    start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offsets)
    out += f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n"
    path.write_bytes(out.encode("latin-1"))
    return path


def read(path: Path) -> str:
    return documents.extract(path, path.parent)


def refused(path: Path) -> str:
    with pytest.raises(documents.DocumentError) as info:
        read(path)
    return str(info.value)


def test_word_headings_text_and_tables(tmp_path):
    body = ('<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Menu</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>Fresh </w:t></w:r><w:r><w:t>bread</w:t><w:tab/><w:t>daily</w:t></w:r></w:p>'
            '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Roll</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>$3</w:t></w:r></w:p></w:tc></w:tr></w:tbl>')
    assert read(docx(tmp_path / "a.docx", body)) == "# Menu\nFresh bread\tdaily\nRoll | $3\n"


def test_excel_values_formulas_strings_and_phonetic_guides(tmp_path):
    rows = ('<row><c r="A1" t="s"><v>0</v></c><c r="B1"><v>3.5</v></c></row><row/>'
            '<row><c r="A2" t="inlineStr"><is><t>hi</t></is></c><c r="B2"><f>B1*2</f><v>7</v></c><c r="C2" t="b"><v>1</v></c></row>')
    text = read(xlsx(tmp_path / "a.xlsx", rows, "<si><t>東京</t><rPh><t>トウキョウ</t></rPh></si>"))
    assert text == "## Prices\nA1=東京 | B1=3.5\nA2=hi | B2=7 (=B1*2) | C2=TRUE\n"


def test_notebook_cells_and_outputs(tmp_path):
    cells = [{"cell_type": "markdown", "source": ["# T\n", "x"]},
             {"cell_type": "code", "source": "1/0", "outputs": [
                 {"output_type": "stream", "text": ["o" * 5000]},
                 {"output_type": "error", "ename": "ZeroDivisionError", "evalue": "division by zero"},
                 {"output_type": "display_data", "data": {"image/png": "AAAA"}}]}]
    path = tmp_path / "a.ipynb"
    path.write_text(json.dumps({"cells": cells}))
    text = read(path)
    assert "## [1] markdown\n# T\nx" in text and "ZeroDivisionError: division by zero" in text
    assert "output cut" in text and "AAAA" not in text and len(text) < 5000


def test_sqlite_schema_and_first_rows_read_only(tmp_path):
    path = tmp_path / "a.db"
    made = sqlite3.connect(path)
    made.execute('CREATE TABLE "od""d" (id INTEGER, note TEXT, raw BLOB)')
    made.executemany('INSERT INTO "od""d" VALUES (?,?,?)', [(i, "line\nbreak", b"xx") for i in range(9)])
    made.execute("CREATE VIEW v AS SELECT 1")
    made.commit()
    made.close()
    before = path.read_bytes()
    text = read(path)
    assert text.count("line\\nbreak") == 5 and "<2 bytes>" in text and "CREATE VIEW v" in text
    assert path.read_bytes() == before and sorted(p.name for p in tmp_path.iterdir()) == ["a.db"]


def test_a_virtual_table_is_named_and_not_read(tmp_path):
    path = tmp_path / "a.db"
    made = sqlite3.connect(path)
    made.execute("CREATE TABLE t (a)")
    made.execute("PRAGMA writable_schema=ON")
    made.execute("INSERT INTO sqlite_master VALUES ('table','evil','evil',0,'CREATE VIRTUAL TABLE evil USING nosuch(x)')")
    made.commit()
    made.close()
    text = read(path)
    assert "evil" in text and text.count("first rows") == 1


@pytest.mark.skipif(not (sandbox.available() and shutil.which("pdftotext")), reason="no bwrap or pdftotext")
def test_pdf_pages_and_a_word_about_pages_with_no_text(tmp_path):
    text = read(pdf(tmp_path / "a b.pdf", ["Opening hours", "", "Contact"]))
    assert "--- page 1 ---\nOpening hours" in text and "--- page 3 ---\nContact" in text
    assert text.startswith("[1 of 3 pages have no text and may be scanned pictures: 2]")


@pytest.mark.skipif(not (sandbox.available() and shutil.which("pdftotext")), reason="no bwrap or pdftotext")
def test_a_damaged_pdf_or_an_option_like_name_is_refused_or_read_safely(tmp_path):
    (tmp_path / "bad.pdf").write_text("not a pdf")
    assert "readable PDF" in refused(tmp_path / "bad.pdf")
    assert "Hello" in read(pdf(tmp_path / "-opw.pdf", ["Hello"]))


def test_a_pdf_is_not_read_outside_the_sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "available", lambda: False)
    monkeypatch.setattr(documents.shutil, "which", lambda _n: "/usr/bin/pdftotext")
    assert "sandbox" in refused(pdf(tmp_path / "a.pdf", ["x"]))


def test_a_pdf_without_the_program_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(documents.shutil, "which", lambda _n: None)
    assert "pdftotext" in refused(pdf(tmp_path / "a.pdf", ["x"]))


@pytest.mark.parametrize("name", ["a.docx", "a.xlsx", "a.ipynb", "a.db", "a.sqlite"])
@pytest.mark.parametrize("data", [b"", b"nonsense", b"PK\x03\x04broken", b"{}", b"SQLite format 3\0" + b"x" * 200])
def test_a_damaged_file_is_a_plain_refusal(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    assert refused(path)


def test_a_small_file_that_unpacks_to_something_huge_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "MAX_PART", 1000)
    path = docx(tmp_path / "a.docx", "<w:p>" + " " * 100_000 + "</w:p>")
    assert path.stat().st_size < 2000
    assert "unpacks" in refused(path)


def test_xml_entities_are_refused(tmp_path):
    path = pack(tmp_path / "a.docx", {"word/document.xml": f'<!DOCTYPE x [<!ENTITY a "aaaa">]><w:document {W}><w:body>&a;</w:body></w:document>'})
    assert "entities" in refused(path)


def test_utf16_xml_cannot_hide_entities(tmp_path):
    xml = f'<?xml version="1.0" encoding="utf-16"?><!DOCTYPE x [<!ENTITY a "b">]><w:document {W}/>'
    with zipfile.ZipFile(tmp_path / "a.docx", "w") as archive:
        archive.writestr("word/document.xml", xml.encode("utf-16"))
    assert "entities" in refused(tmp_path / "a.docx")


def test_a_sheet_naming_a_part_outside_the_file_reads_nothing(tmp_path):
    path = xlsx(tmp_path / "a.xlsx", "")
    with zipfile.ZipFile(path) as archive:
        parts = {n: archive.read(n).decode() for n in archive.namelist()}
    parts["xl/_rels/workbook.xml.rels"] = parts["xl/_rels/workbook.xml.rels"].replace("worksheets/sheet1.xml", "/../../etc/passwd")
    assert read(pack(tmp_path / "b.xlsx", parts)) == "## Prices\n"


def test_too_large_is_refused_before_it_is_opened(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "MAX_BYTES", 10)
    assert "larger" in refused(docx(tmp_path / "a.docx", ""))


# --- through fs_read ------------------------------------------------------------------------

def ctx(root: Path) -> tools.ToolContext:
    return tools.ToolContext(root, session_mod.Session())


def test_fs_read_returns_the_text_and_pages_by_line(tmp_path):
    docx(tmp_path / "a.docx", "".join(f"<w:p><w:r><w:t>line {i}</w:t></w:r></w:p>" for i in range(1, 6)))
    whole = tools._fs_read(ctx(tmp_path), {"path": "a.docx"})
    assert whole.ok and "line 5" in whole.output and whole.data["document"] == "Word"
    assert tools._fs_read(ctx(tmp_path), {"path": "a.docx", "offset": 2, "limit": 2}).output.endswith("text:]\nline 2\nline 3\n")


def test_reading_a_document_does_not_permit_replacing_it_with_text(tmp_path):
    path = docx(tmp_path / "a.docx", "<w:p><w:r><w:t>x</w:t></w:r></w:p>")
    before = path.read_bytes()
    context = ctx(tmp_path)
    assert tools._fs_read(context, {"path": "a.docx"}).ok
    assert context.reads == {}
    for tool, args in (("fs_write", {"path": "a.docx", "content": "y"}),
                       ("fs_edit", {"path": "a.docx", "old": "x", "new": "y"})):
        assert not tools.ToolRegistry().call(tool, args, context).ok
    assert path.read_bytes() == before


def test_a_document_may_be_larger_than_a_text_file(tmp_path):
    path = tmp_path / "a.docx"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("word/document.xml", f"<w:document {W}><w:body><w:p><w:r><w:t>ok</w:t></w:r></w:p></w:body></w:document>")
        archive.writestr("word/media/p.bin", b"0" * (tools.MAX_FILE_BYTES + 1))
    assert tools._fs_read(ctx(tmp_path), {"path": "a.docx"}).output.endswith("text:]\nok\n")


def test_a_refused_document_says_why(tmp_path):
    (tmp_path / "a.docx").write_text("no")
    done = tools._fs_read(ctx(tmp_path), {"path": "a.docx"})
    assert not done.ok and "Word" in done.error


def test_a_text_notebook_can_still_be_edited_by_reading_it_as_text(tmp_path):
    path = tmp_path / "a.ipynb"
    path.write_text(json.dumps({"cells": [{"cell_type": "code", "source": "1", "outputs": []}]}))
    context = ctx(tmp_path)
    raw = tools._fs_read(context, {"path": "a.ipynb", "raw": True})
    assert raw.ok and raw.output.startswith("{") and context.reads


def test_unresolved_conflict_markers_are_pointed_out(tmp_path):
    (tmp_path / "a.py").write_text("x\n<<<<<<< HEAD\na\n=======\nb\n>>>>>>> other\n")
    (tmp_path / "b.py").write_text("'<<<<<<< HEAD'\n")
    (tmp_path / "c.md").write_text("Title\n=======\n")
    assert tools._fs_read(ctx(tmp_path), {"path": "a.py"}).data["conflict_blocks"] == 1
    for name in ("b.py", "c.md"):
        assert "conflict_blocks" not in tools._fs_read(ctx(tmp_path), {"path": name}).data


def test_asking_for_the_raw_bytes_of_a_workbook_still_gives_its_text(tmp_path):
    xlsx(tmp_path / "a.xlsx", '<row><c r="A1"><v>3</v></c></row>')
    done = tools._fs_read(ctx(tmp_path), {"path": "a.xlsx", "raw": True})
    assert done.ok and "A1=3" in done.output and "Excel file; its contents" in done.output


# --- found by review ------------------------------------------------------------------------

def within(seconds, call):
    import time

    began = time.monotonic()
    result = call()
    assert time.monotonic() - began < seconds
    return result


def test_deeply_nested_tables_take_no_longer_than_their_size(tmp_path):
    n = 1500
    body = "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>x</w:t></w:r></w:p>" * n + "</w:tc></w:tr></w:tbl>" * n
    assert "x" in within(5, lambda: read(docx(tmp_path / "a.docx", body)))
    body = "<w:tbl><w:tr><w:tc>" + "<w:p><w:r><w:t>y</w:t></w:r>" * 4000 + "</w:p>" * 4000 + "</w:tc></w:tr></w:tbl>"
    within(5, lambda: read(docx(tmp_path / "b.docx", body)))


def test_a_nested_table_is_still_read(tmp_path):
    body = ("<w:tbl><w:tr><w:tc><w:p><w:r><w:t>out</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>in</w:t></w:r></w:p>"
            "</w:tc></w:tr></w:tbl></w:tc></w:tr></w:tbl>")
    text = read(docx(tmp_path / "a.docx", body))
    assert "out" in text and "in" in text


def test_a_workbook_naming_one_sheet_many_times_reads_it_once(tmp_path, monkeypatch):
    path = xlsx(tmp_path / "a.xlsx", '<row><c r="A1"><v>3</v></c></row>')
    with zipfile.ZipFile(path) as archive:
        parts = {n: archive.read(n).decode() for n in archive.namelist()}
    parts["xl/workbook.xml"] = parts["xl/workbook.xml"].replace(
        '<sheet name="Prices" sheetId="1" r:id="r1"/>', '<sheet name="Prices" sheetId="1" r:id="r1"/>' * 5000)
    calls = []
    real = documents._part
    monkeypatch.setattr(documents, "_part", lambda *a: calls.append(a) or real(*a))
    assert read(pack(tmp_path / "b.xlsx", parts)).count("A1=3") == 1
    assert len(calls) < 10


def test_all_the_parts_together_are_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "MAX_UNPACKED", 1500)
    assert "unpacks" in refused(xlsx(tmp_path / "a.xlsx", "<row/>" + " " * 1000, "<si><t>" + "x" * 1000 + "</t></si>"))


def test_output_without_end_is_cut_and_its_program_stopped(tmp_path):
    data, code = within(10, lambda: documents._bounded_output(["yes"]))
    assert len(data) == documents.MAX_TEXT + 1 and code is None


def test_a_program_that_hangs_is_stopped(monkeypatch):
    monkeypatch.setattr(documents, "PDF_S", 0.3)
    with pytest.raises(documents.DocumentError):
        within(10, lambda: documents._bounded_output(["sleep", "60"]))


def test_a_damaged_stream_inside_a_document_is_a_plain_refusal(tmp_path):
    path = docx(tmp_path / "a.docx", "<w:p>" + "abcdefgh" * 500 + "</w:p>")
    data = bytearray(path.read_bytes())
    for i in range(60, 80):
        data[i] ^= 0xFF
    path.write_bytes(bytes(data))
    assert refused(path)


@pytest.mark.parametrize(("said", "hint"), [
    ("ModuleNotFoundError: No module named 'pandas'", True), ("No module named 'openpyxl'", True),
    ("bash: pdftotext: command not found", True), ("No module named 'requests'", False),
])
def test_a_missing_reader_points_at_fs_read(tmp_path, said, hint):
    def run(code):
        return tools.ToolRegistry().call(
            "shell_run", {"argv": [sys.executable, "-c", f"import sys; print({said!r}); sys.exit({code})"]}, ctx(tmp_path))

    done = run(1)
    assert not done.ok and said in done.output and ("fs_read returns" in done.output) is hint
    ok = run(0)
    assert ok.ok and "fs_read returns" not in ok.output
