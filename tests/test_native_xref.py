"""Classic xref handoff on ordinary generated PDFs."""

import subprocess
import sys

import pdfplumber
import pytest
from pdfminer import pdfdocument
from pdfminer.pdfparser import PDFParser
from pdfminer.pdftypes import PDFObjRef
from reportlab.lib.pdfencrypt import StandardEncryption
from reportlab.pdfgen.canvas import Canvas

from pdfgyeol import _native_extraction as native_extraction, extract_pdf

native = pytest.importorskip("pdfgyeol._native")


def make_updated_pdf(path):
    data = bytearray(b"%PDF-1.4\n")

    def obj(objid, generation, body):
        offset = len(data)
        data.extend(b"%d %d obj\n%s\nendobj\n" % (objid, generation, body))
        return offset

    def content(text):
        stream = b"BT /F1 12 Tf 20 20 Td (" + text + b") Tj ET"
        return b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream)

    offsets = [
        obj(1, 0, b"<< /Type /Catalog /Pages 2 0 R >>"),
        obj(2, 0, b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"),
        obj(3, 0, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] "
            b"/Contents 5 0 R /Resources << /Font << /F1 4 0 R >> >> >>"),
        obj(4, 0, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"),
        obj(5, 0, content(b"Before")),
    ]
    older = len(data)
    data.extend(b"xref\n0 7\n0000000006 65535 f \n")
    for offset in offsets:
        data.extend(b"%010d 00000 n \n" % offset)
    data.extend(b"0000000000 00002 f \ntrailer\n<< /Size 7 /Root 1 0 R >>\n"
                b"startxref\n%d\n%%%%EOF\n" % older)
    changed = obj(5, 0, content(b"After"))
    reused = obj(6, 2, b"<< /Title (Updated) >>")
    latest = len(data)
    data.extend(b"xref\r\n0 1\r\n0000000000 65535 f\r\n5 2\r\n"
                b"%010d 00000 n\r\n%010d 00002 n\r\n"
                b"trailer\r\n<< /Size 7 /Root 1 0 R /Info 6 2 R /Prev %d >>\r\n"
                b"startxref\r\n%d\r\n%%%%EOF\r\n" % (changed, reused, older, latest))
    path.write_bytes(data)
    return bytes(data), latest, older


def test_incremental_handoff_uses_native_records_in_lazy_lookup(tmp_path, monkeypatch):
    path = tmp_path / "updated.pdf"
    tail, latest, older = make_updated_pdf(path)
    assert native.classic_startxref(tail) == latest

    gets = []
    original = pdfdocument.PDFXRef.get_pos

    def get_pos(xref, objid):
        value = original(xref, objid)
        gets.append((objid, value))
        return value

    monkeypatch.setattr(pdfdocument.PDFXRef, "get_pos", get_pos)
    stock = native_extraction.handoff_classic_xrefs
    calls = []

    def handoff(stream, pdf, block):
        doc = pdf.doc
        parser = doc._parser
        cursor = (stream.tell(), parser.bufpos, parser.buf, parser.charpos)
        cached = tuple(doc._cached_objs.items())
        prior, initial = doc.xrefs
        assert prior.trailer["Prev"] == older
        info = prior.trailer["Info"]
        assert type(info) is PDFObjRef and info.doc is doc and info.objid == 6
        assert prior.get_pos(6)[2] == 2
        old_id = id(prior.offsets[5])
        old_info = prior.offsets[6]
        mappings = (prior.offsets, initial.offsets)
        expected = tuple(tuple((key, *value) for key, value in table.items()) for table in mappings)
        results = stock(stream, pdf, block)
        assert results is not None and [row[:3] for row in results] == [(2, 3, 1), (1, 7, 2)]
        assert prior.offsets is mappings[0] and initial.offsets is mappings[1]
        assert tuple(tuple((key, *value) for key, value in table.items()) for table in mappings) == expected
        assert id(prior.offsets[5]) != old_id
        assert prior.offsets[6] is old_info
        assert info is prior.trailer["Info"]
        assert tuple(doc._cached_objs.items()) == cached
        assert (stream.tell(), parser.bufpos, parser.buf, parser.charpos) == cursor
        calls.append(prior.offsets[5])

    monkeypatch.setattr(native_extraction, "handoff_classic_xrefs", handoff)
    result = extract_pdf(path)
    assert len(calls) == 1
    assert "".join(fragment.text for fragment in result.pages[0].fragments) == "After"
    assert any(objid == 5 and value is calls[0] for objid, value in gets)


def test_accepted_and_declined_row_batches_preserve_order_and_stock_rules():
    table = (b"xref\r0 1\r0000000000 65535 f\r"
             b" 2 +1 \r0000000017 +00001 n\r"
             b"1 0\r1 2\r0000000009 00000 n\r0000000017 00001 n\rtrailer\r")
    stock = {2: (None, 17, 1), 1: (None, 9, 0)}
    retained = stock[2]
    old_first_id = id(stock[1])
    assert native.accept_classic_xrefs([(table, stock), (table, {1: (None, 8, 0)})]) is None
    assert id(stock[1]) == old_first_id
    stats = native.accept_classic_xrefs([(table, stock)])
    assert stats is not None and stats[0][:3] == (4, 4, 1)
    assert stats[0][3] == table.index(b"trailer")
    assert list(stock) == [2, 1] and stock[2] is retained
    assert stock[1] == (None, 9, 0)


def test_encrypted_and_non_file_stay_stock(tmp_path, monkeypatch):
    path = tmp_path / "encrypted.pdf"
    canvas = Canvas(str(path), invariant=1, encrypt=StandardEncryption("test", "owner"))
    canvas.drawString(30, 60, "Encrypted drawing")
    canvas.save()
    tail = path.read_bytes()

    def must_not_probe(*args):
        pytest.fail("stock-only input reached native xref")

    monkeypatch.setattr(native_extraction, "_classic_startxref", must_not_probe)
    assert len(extract_pdf(path, password="test").pages) == 1
    from io import BytesIO

    with BytesIO(tail) as stream, pdfplumber.open(stream, password="test") as pdf:
        assert native_extraction.handoff_classic_xrefs(stream, pdf, tail) is None


def test_stock_callbacks_and_passive_audit_order_match(tmp_path):
    path = tmp_path / "updated.pdf"
    make_updated_pdf(path)
    subprocess.run(
        [sys.executable, "-c", """
import sys
from pdfminer import pdfdocument
from pdfminer.pdfparser import PDFParser
from pdfgyeol import extract_pdf
from pdfgyeol import _native_extraction as bridge

path = sys.argv[1]
extract_pdf(path)
events = []
callbacks = []
active = False
original_nextline = PDFParser.nextline
original_safe_int = pdfdocument.safe_int
original_lookup = pdfdocument.PDFXRef.__getattribute__
native = bridge._accept_classic_xrefs
assert native is not None

def observe(event, args):
    if active:
        events.append(event)

def line(parser):
    result = original_nextline(parser)
    callbacks.append(("line", result))
    return result

def integer(data):
    callbacks.append(("int", data))
    return original_safe_int(data)

def attribute(xref, name):
    callbacks.append(("xref attribute", name))
    return original_lookup(xref, name)

PDFParser.nextline = line
pdfdocument.safe_int = integer
pdfdocument.PDFXRef.__getattribute__ = attribute
sys.addaudithook(observe)

def run(accept):
    global active
    bridge._accept_classic_xrefs = accept
    active = True
    try:
        document = extract_pdf(path)
    finally:
        active = False
    result = document, events[:], callbacks[:]
    events.clear()
    callbacks.clear()
    return result

baseline = run(None)
candidate = run(native)
assert candidate == baseline
assert any(event == "open" for event in candidate[1])
assert sum(kind == "int" for kind, _ in candidate[2]) == 14
""", str(path)],
        check=True,
    )
