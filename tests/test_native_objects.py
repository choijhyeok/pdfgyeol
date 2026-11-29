"""Differential tests for ordinary, generated PDF container objects."""

import logging
from pathlib import Path
from zlib import compress

import pdfplumber
import pytest
from pdfminer import psparser, settings
from pdfminer import casting, pdfparser
from pdfminer.pdfdocument import PDFDocument
from pdfminer.pdfexceptions import PDFObjectNotFound
from pdfminer.pdfparser import PDFParser
from pdfminer.pdftypes import PDFObjRef, PDFStream
from pdfminer.psparser import PSKeyword, PSLiteral
from reportlab.lib.pdfencrypt import StandardEncryption
from reportlab.pdfgen.canvas import Canvas

from pdfgyeol import extract_pdf
from test_extraction import pdf_stream, write_pdf


@pytest.fixture
def object_reader():
    pytest.importorskip("pdfgyeol._native")
    from pdfgyeol import _pdf_objects as objects

    objects._audit.cache_clear()
    if objects._audit() is None:
        pytest.skip("runtime parser bytecode is outside the audited contract")
    yield objects
    objects._audit.cache_clear()


@pytest.fixture
def mixed_container(tmp_path: Path) -> Path:
    path = tmp_path / "object-bodies.pdf"
    write_pdf(path, [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 180 100] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents [4 0 R 6 0 R] >>",
        pdf_stream(compress(b"BT /F1 12 Tf 17 64 Td (Garden) Tj ET"), b"/Filter /FlateDecode"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Name /F1 >>",
        # Legal indirect Length. The stock path resolves the separate object.
        b"<< /Length 7 0 R >>\r\nstream\r\nq Q\r\nendstream",
        b"3",
        b"<< /Names [/Name /name /Caf\xc3\xa9] /Numbers [1 -0.0 +.125 true false null] "
        b"/Text (a(b)c) /Hex < 4142 43 > /Link 9 0 R /None null >>",
        b"[7 0 R (plain) [1 2] << /Flag false >>]",
        b"null",
        b"-0.0",
        b"<43>",
        # Legal escaped name and string are left to the original lexer.
        b"<< /A#20B (literal\\040space) >>",
        pdf_stream(b"% " + b" " * 8200 + b"\nq Q"),
        b"<< /Array [" + b"0 " * 2300 + b"] >>",
        b"<< /After (a boundary) >>",
    ])
    return path


def typed(obj):
    if isinstance(obj, PDFStream):
        return type(obj), typed(obj.attrs), obj.rawdata, obj.objid, obj.genno, obj.data
    if isinstance(obj, PDFObjRef):
        return type(obj), obj.objid
    if isinstance(obj, (PSLiteral, PSKeyword)):
        return type(obj), obj.name
    if type(obj) is float:
        return type(obj), obj.hex()
    if type(obj) is dict:
        return type(obj), [(key, typed(value)) for key, value in obj.items()]
    if type(obj) is list:
        return type(obj), [typed(value) for value in obj]
    return type(obj), obj


def parser_state(doc):
    parser = doc._parser
    fields = ("bufpos", "buf", "charpos", "_curtokenpos", "_curtoken", "_tokens",
              "eof", "context", "curtype", "curstack", "results", "paren", "hex", "oct")
    return (
        parser.fp.tell(), parser._parse1.__func__,
        tuple(typed(getattr(parser, field, None)) for field in fields),
        tuple(doc._cached_objs),
    )


def test_object_values_cursor_and_cache(mixed_container, object_reader, monkeypatch):
    native = object_reader.parse_indirect
    paths = {}

    def read(data, objid, factories, approved):
        doc = factories[0]
        before = parser_state(doc)
        names = psparser.PSLiteralTable.dict.copy()
        result = native(data, objid, factories, approved)
        assert parser_state(doc) == before
        if result is None:
            assert psparser.PSLiteralTable.dict == names
        paths[objid] = result is not None
        return result

    monkeypatch.setattr(object_reader, "parse_indirect", read)
    with mixed_container.open("rb") as f, mixed_container.open("rb") as other:
        actual = PDFDocument(PDFParser(f))
        expected = PDFDocument(PDFParser(other))
        object_reader.enable_object_reader(actual, f)
        for objid in (8, 9, 10, 11, 12, 4, 6, 13, 14, 15, 16):
            got, stock = actual.getobj(objid), expected.getobj(objid)
            assert typed(got) == typed(stock)
            assert actual.getobj(objid) is got
            assert parser_state(actual) == parser_state(expected)
        assert paths == {8: True, 9: True, 10: True, 11: True, 12: True, 4: True,
                         6: False, 7: True, 13: False, 14: False, 15: False, 16: True}
        assert actual.getobj(8)["Link"].doc is actual
        assert actual.getobj(8)["Link"].resolve() is actual.getobj(9)
        for doc in (actual, expected):
            with pytest.raises(PDFObjectNotFound):
                doc.getobj(60)


def test_incremental_xref_and_public_api(mixed_container, object_reader, monkeypatch):
    data = mixed_container.read_bytes()
    prev = int(data.rpartition(b"startxref\n")[2].splitlines()[0])
    # Set valid, matching generations in the original revision, then keep
    # those generations when appending replacements.
    objects, xref = data[:prev], data[prev:]
    objects = objects.replace(b"4 0 obj\n", b"4 2 obj\n").replace(b"4 0 R", b"4 2 R")
    objects = objects.replace(b"8 0 obj\n", b"8 1 obj\n")
    lines = xref.splitlines(keepends=True)
    for objid, generation in ((4, b"00002"), (8, b"00001")):
        record = lines[2 + objid]
        lines[2 + objid] = record[:11] + generation + record[16:]
    data = objects + b"".join(lines)
    revisions = [b"4 2 obj\n" + pdf_stream(b"BT /F1 12 Tf 17 64 Td (Revised) Tj ET") + b"\nendobj\n",
                 b"8 1 obj\n<< /Label (Updated) /Link 9 0 R >>\nendobj\n"]
    new_xref = len(data) + sum(map(len, revisions))
    update = (
        f"xref\n4 1\n{len(data):010d} 00002 n \n"
        f"8 1\n{len(data) + len(revisions[0]):010d} 00001 n \n"
        f"trailer\n<< /Size 17 /Root 1 0 R /Prev {prev} >>\nstartxref\n{new_xref}\n%%EOF\n".encode()
    )
    mixed_container.write_bytes(data + b"".join(revisions) + update)
    calls = []
    read = object_reader.parse_indirect

    def track(data, objid, factories, approved):
        result = read(data, objid, factories, approved)
        if result is not None:
            calls.append(objid)
        return result

    monkeypatch.setattr(object_reader, "parse_indirect", track)
    accelerated = extract_pdf(mixed_container)
    assert {2, 3, 4, 5}.issubset(calls)
    assert "".join(item.text for item in accelerated.pages[0].fragments) == "Revised"
    with pdfplumber.open(mixed_container) as stock, mixed_container.open("rb") as f:
        doc = PDFDocument(PDFParser(f))
        object_reader.enable_object_reader(doc, f)
        assert len(doc.xrefs) == 2
        assert typed(doc.getobj(4)) == typed(stock.doc.getobj(4))
        assert doc.getobj(4).genno == 2
        assert doc.getobj(8)["Label"] == b"Updated"
        assert doc._cached_objs[8][1] == 1
    monkeypatch.setattr(object_reader, "parse_indirect", None)
    assert extract_pdf(mixed_container) == accelerated


@pytest.mark.parametrize("when", ["before", "after"])
def test_numeric_callback_replacement(mixed_container, object_reader, monkeypatch, when):
    events = []

    class Decimal(float):
        def __new__(cls, data):
            events.append(data)
            return super().__new__(cls, 2.0)

    if when == "before":
        object_reader._audit.cache_clear()
        monkeypatch.setattr(psparser, "float", Decimal, raising=False)
    with mixed_container.open("rb") as f:
        doc = PDFDocument(PDFParser(f))
        object_reader.enable_object_reader(doc, f)
        if when == "after":
            assert "_getobj_parse" in vars(doc)
            monkeypatch.setattr(psparser, "float", Decimal, raising=False)
        result = doc.getobj(11)
        assert type(result) is Decimal and result == 2.0
    assert events == [b"-0.0"]


def test_late_descriptor_raises_once_at_stock_boundary(mixed_container, object_reader, monkeypatch):
    events = []

    class StopHere(RuntimeError):
        pass

    class Descriptor:
        def __get__(self, obj, owner):
            events.append(obj)
            raise StopHere("custom object reader")

    with mixed_container.open("rb") as f:
        doc = PDFDocument(PDFParser(f))
        object_reader.enable_object_reader(doc, f)
        before = parser_state(doc)
        monkeypatch.setattr(PDFDocument, "_getobj_parse", Descriptor())
        with pytest.raises(StopHere, match="custom object reader"):
            doc.getobj(8)
        assert events == [doc] and parser_state(doc) == before


def test_late_attribute_observer_sees_only_stock_reads(mixed_container, object_reader, monkeypatch):
    events = []
    names = {"_parser", "encryption", "decipher", "__dict__"}
    original = PDFDocument.__getattribute__

    def record(doc, name):
        if name in names:
            events.append(name)
        return original(doc, name)

    with mixed_container.open("rb") as f, mixed_container.open("rb") as other:
        actual, expected = PDFDocument(PDFParser(f)), PDFDocument(PDFParser(other))
        object_reader.enable_object_reader(actual, f)
        assert "_getobj_parse" in vars(actual)
        monkeypatch.setattr(PDFDocument, "__getattribute__", record)
        got = actual.getobj(11)
        actual_events = events[:]
        events.clear()
        assert typed(got) == typed(expected.getobj(11))
        assert actual_events == events


def test_detached_buffer_uses_stock_io_error(mixed_container, object_reader):
    source = mixed_container.open("rb")
    doc = PDFDocument(PDFParser(source))
    object_reader.enable_object_reader(doc, source)
    raw = source.detach()
    try:
        with pytest.raises(ValueError, match="raw stream has been detached"):
            doc.getobj(11)
    finally:
        raw.close()


def test_debug_and_strict_use_stock(mixed_container, object_reader, monkeypatch, caplog):
    native = object_reader.parse_indirect

    def declined(*args):
        result = native(*args)
        assert result is None
        return result

    monkeypatch.setattr(object_reader, "parse_indirect", declined)
    with mixed_container.open("rb") as f:
        doc = PDFDocument(PDFParser(f))
        object_reader.enable_object_reader(doc, f)
        with caplog.at_level(logging.DEBUG, logger="pdfminer.psparser"):
            assert doc.getobj(11).hex() == (-0.0).hex()
        assert any("nextobject" in item.message for item in caplog.records)
        monkeypatch.setattr(settings, "STRICT", True)
        assert isinstance(doc.getobj(8), dict)


def test_matching_callback_names_and_import_aliases_are_not_proven(
    mixed_container, object_reader, monkeypatch,
):
    object_reader._audit.cache_clear()
    source = "def safe_int(o):\n    return 12 if o == 9 else int(o)\n"
    code = compile(source, casting.__file__, "exec")
    callback = type(casting.safe_int)(code.co_consts[0], vars(casting))
    monkeypatch.setattr(casting, "safe_int", callback)
    monkeypatch.setattr(pdfparser, "safe_int", callback)
    with mixed_container.open("rb") as f:
        doc = PDFDocument(PDFParser(f))
        object_reader.enable_object_reader(doc, f)
        assert "_getobj_parse" not in vars(doc)
        assert doc.getobj(8)["Link"].objid == 12


def test_encrypted_pdf_keeps_the_stock_reader(tmp_path, object_reader, monkeypatch):
    path = tmp_path / "encrypted.pdf"
    canvas = Canvas(str(path), encrypt=StandardEncryption("reader", ownerPassword="owner"))
    canvas.drawString(20, 30, "Encrypted garden")
    canvas.save()

    def unexpected(*args):
        pytest.fail("encrypted input entered the object-body reader")

    monkeypatch.setattr(object_reader, "parse_indirect", unexpected)
    result = extract_pdf(path, password="reader")
    assert "".join(item.text for item in result.pages[0].fragments) == "Encrypted garden"


def test_xref_stream_dispatch_keeps_compressed_objects_in_stock(tmp_path, object_reader, monkeypatch):
    path = tmp_path / "compressed-objects.pdf"
    bodies = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        4: pdf_stream(b"BT /F1 12 Tf 17 64 Td (Garden) Tj ET"),
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        6: pdf_stream(
            b"3 0 << /Type /Page /Parent 2 0 R /MediaBox [0 0 180 100] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
            b"/Type /ObjStm /N 1 /First 4",
        ),
    }
    data = bytearray(b"%PDF-1.5\n")
    positions = {}
    for objid, body in bodies.items():
        positions[objid] = len(data)
        data.extend(b"%d 0 obj\n%s\nendobj\n" % (objid, body))
    positions[7] = len(data)
    entries = bytearray(b"\0\0\0\0\0\xff\xff")
    for objid in range(1, 8):
        if objid == 3:
            entries.extend(b"\x02\0\0\0\x06\0\0")
        else:
            entries.extend(b"\x01" + positions[objid].to_bytes(4, "big") + b"\0\0")
    data.extend(b"7 0 obj\n" + pdf_stream(
        bytes(entries), b"/Type /XRef /Size 8 /Root 1 0 R /W [1 4 2]",
    ))
    data.extend(b"\nendobj\nstartxref\n%d\n%%%%EOF\n" % positions[7])
    path.write_bytes(data)
    outcomes = {}
    native = object_reader.parse_indirect

    def track(data, objid, factories, approved):
        result = native(data, objid, factories, approved)
        outcomes[objid] = result is not None
        return result

    monkeypatch.setattr(object_reader, "parse_indirect", track)
    result = extract_pdf(path)
    assert outcomes[6] is False and 3 not in outcomes and 7 not in outcomes
    assert outcomes[4] is True and outcomes[5] is True
    assert "".join(item.text for item in result.pages[0].fragments) == "Garden"
    monkeypatch.setattr(object_reader, "parse_indirect", None)
    assert extract_pdf(path) == result
