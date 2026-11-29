"""Native direct records consumed by stock page-tree and nested Form readers."""

import subprocess
import sys
import zlib
from collections import Counter

import pytest
from pdfminer.pdfdocument import PDFDocument, PDFXRefStream
from pdfminer.pdfinterp import PDFPageInterpreter
from pdfminer.pdftypes import PDFStream
from pdfminer.psparser import KWD, LIT

from pdfgyeol import _container, _resolver, parse_pdf
from test_native_container import _stream, make_pdf

pytest.importorskip("pdfgyeol._native")


def make_resource_pdf(path, *, compressed, flate_inner=False, classic=False):
    pdf = bytearray(b"%PDF-1.5\n")
    positions = {0: (0, 0, 65535)}

    def append(number, value, generation=0):
        positions[number] = (1, len(pdf), generation)
        pdf.extend(b"%d %d obj\n%s\nendobj\n" % (number, generation, value))

    tree = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 /Resources 16 0 R /MediaBox [0 0 200 200] >>",
        b"<< /Type /Page /Parent 2 0 R /Contents 10 0 R >>",
    ]
    if compressed:
        headers, body = bytearray(), bytearray()
        for i, item in enumerate(tree, 1):
            positions[i] = (2, 11, i - 1)
            headers.extend(b"%d %d " % (i, len(body)))
            body.extend(item + b"\n")
        append(11, _stream(b"/Type /ObjStm /N 3 /First %d" % len(headers), headers + body))
    else:
        for i, item in enumerate(tree, 1):
            append(i, item)

    def draw(text):
        return b"BT /F1 11 Tf 10 30 Td (" + text + b") Tj ET\n"

    def form(resources, content):
        return _stream(b"/Type /XObject /Subtype /Form /BBox [0 0 100 100] " + resources, content)

    append(4, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>", 2)
    append(5, b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>")
    append(6, form(b"/Resources 9 0 R", draw(b"Outer") + b"/Same Do\n" + draw(b"OuterAfter")))
    inner = draw(b"Inner")
    if flate_inner:
        inner = zlib.compress(b"BT /F 10 Tf 10 20 Td (Inner) Tj ET ")
        append(7, form(b"/Filter /FlateDecode /Resources << /Font << /F 4 2 R >> >>", inner))
    else:
        append(7, form(b"", inner))
    append(8, form(b"", draw(b"Inherited")))
    append(9, b"<< /Font << /F1 5 0 R >> /XObject << /Same 7 0 R >> >>")
    append(10, _stream(b"", draw(b"Page") + b"/Same Do\n" + draw(b"PageAfter") +
                       b"/NoLocal Do\n/Same Do\n"))
    append(13, b"<< /Unused (unused until requested) >>")
    append(14, b"<< /Length 15 0 R >>\nstream\nq Q\nendstream")
    append(15, b"3")
    append(16, b"<< /Font << /F1 4 2 R >> /XObject << /Same 6 0 R /NoLocal 8 0 R >> >>")
    xref = len(pdf)
    if classic:
        assert not compressed
        pdf.extend(b"xref\n0 17\n")
        for i in range(17):
            kind, offset, generation = positions.get(i, (0, 0, 0))
            pdf.extend(b"%010d %05d %s \n" % (offset, generation, b"n" if kind else b"f"))
        pdf.extend(b"trailer\n<< /Size 17 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref)
        path.write_bytes(pdf)
        return
    positions[12] = (1, xref, 0)
    rows = [positions.get(i, (0, 0, 0)) for i in range(17)]
    data = b"".join(bytes((kind,)) + offset.to_bytes(4, "big") + generation.to_bytes(2, "big")
                    for kind, offset, generation in rows)
    append(12, _stream(b"/Type /XRef /W [1 4 2] /Size 17 /Root 1 0 R", data))
    pdf.extend(b"startxref\n%d\n%%%%EOF\n" % xref)
    path.write_bytes(pdf)


@pytest.mark.parametrize("compressed", [False, True])
def test_resolved_objects_feed_inherited_and_nested_form_resources(tmp_path, monkeypatch, compressed):
    path = tmp_path / "forms.pdf"
    make_resource_pdf(path, compressed=compressed)
    expected = parse_pdf(path).to_json(indent=None)
    assert _container._parse_owned(path).to_json(indent=None) == expected
    native = _resolver._decode_direct
    stock = PDFDocument._getobj_parse
    render = PDFPageInterpreter.render_contents
    native_records = {}
    stock_reads = []
    forms = []
    docs = []

    def decode(data, identity, *factories):
        result = native(data, identity, *factories)
        if result is not None:
            native_records[identity[0]] = result[0]
        return result

    def read_stock(doc, pos, objid):
        stock_reads.append(objid)
        return stock(doc, pos, objid)

    original_getobj = _resolver._ResolverDocument.getobj

    def getobj(doc, objid):
        if not docs:
            docs.append(doc)
        return original_getobj(doc, objid)

    def render_contents(interpreter, resources, streams, *args, **kwargs):
        for stream in streams:
            if type(stream) is PDFStream and stream.attrs.get("Subtype") is LIT("Form"):
                forms.append(stream)
        return render(interpreter, resources, streams, *args, **kwargs)

    monkeypatch.setattr(_resolver, "_decode_direct", decode)
    monkeypatch.setattr(PDFDocument, "_getobj_parse", read_stock)
    monkeypatch.setattr(_resolver._ResolverDocument, "getobj", getobj)
    monkeypatch.setattr(PDFPageInterpreter, "render_contents", render_contents)
    actual = _resolver._parse_resolved(path)
    assert actual.to_json(indent=None) == expected
    assert set(native_records) >= {4, 5, 6, 7, 8, 9, 10, 16}
    assert not set(native_records).intersection(stock_reads)
    doc = docs[0]
    assert 13 not in native_records and 13 not in doc._cached_objs
    assert [form.objid for form in forms] == [6, 7, 8, 6, 7]
    assert all(native_records[form.objid] is form for form in forms)
    assert doc._cached_objs[4][1] == 2
    assert all(doc.getobj(key) is value for key, value in native_records.items())
    assert doc.getobj(16)["XObject"]["Same"].doc is doc
    if compressed:
        assert 11 in native_records and 3 not in native_records
        assert doc._cached_objs[3][1] == 0 and 11 in doc._member_plans
    else:
        assert set(native_records) >= {1, 2, 3}
    chars = actual.pages[0].source.fragments
    assert "".join(c.text for c in chars if c.style.font_name == "Helvetica") == "PagePageAfterInherited"
    assert "".join(c.text for c in chars if c.style.font_name == "Courier") == "OuterInnerOuterAfter" * 2


@pytest.mark.parametrize("revision", ["incremental", "hybrid"])
def test_revision_selection_and_cache(tmp_path, revision):
    path = tmp_path / "revisions.pdf"
    make_pdf(path, revision)
    assert _resolver._parse_resolved(path) == _container._parse_owned(path) == parse_pdf(path)
    with path.open("rb") as source, _resolver._open_resolver(source, password=None) as pdf:
        assert len([x for x in pdf.doc.xrefs if isinstance(x, _resolver._ResolverXRef)]) == (
            2 if revision == "incremental" else 0
        )
        assert b"Spring" in pdf.doc.getobj(9).rawdata


def test_unsupported_indirect_length_and_shared_file_cursor(tmp_path, monkeypatch):
    path = tmp_path / "forms.pdf"
    make_resource_pdf(path, compressed=True)
    stock = PDFDocument._getobj_parse
    with path.open("rb") as source, _resolver._open_resolver(source, password=None) as pdf:
        doc = pdf.doc
        parser = doc._parser

        def cursor():
            return source.tell(), parser.buf, parser.bufpos, parser.charpos, parser._curtokenpos

        before = cursor()
        assert doc.getobj(13)["Unused"] == b"unused until requested"
        assert before == cursor()
        calls = []

        def read_stock(current, pos, objid):
            if objid == 14:
                calls.append(cursor())
            return stock(current, pos, objid)

        monkeypatch.setattr(PDFDocument, "_getobj_parse", read_stock)
        value = doc.getobj(14)
        assert value.get_data() == b"q Q" and doc.getobj(14) is value
        assert calls == [before]


def test_passive_audit_and_no_instance_fileno_callbacks(tmp_path):
    path = tmp_path / "forms.pdf"
    make_resource_pdf(path, compressed=True)
    subprocess.run([sys.executable, "-c", """
import sys
from pdfgyeol import _container, _resolver
from pdfminer.pdfdocument import PDFXRefStream

path = sys.argv[1]
_container._extract_owned(path)
_resolver._extract_resolved(path)
load = PDFXRefStream.load
calls = []
events = []
active = False
decode = _resolver._decode_direct
accepted = []

def snapshot(table, parser):
    result = load(table, parser)
    def fileno():
        calls.append("fileno")
        raise RuntimeError("user file callback")
    parser.fp.fileno = fileno
    parser.fp.raw.fileno = fileno
    return result

def audit(event, args):
    if active:
        events.append(event)

def observed_decode(*args):
    result = decode(*args)
    if result is not None:
        accepted.append(args[1][0])
    return result

PDFXRefStream.load = snapshot
_resolver._decode_direct = observed_decode
sys.addaudithook(audit)

def run(extract):
    global active
    active = True
    try:
        doc = extract(path)
    finally:
        active = False
    result = doc, events[:], calls[:]
    events.clear()
    calls.clear()
    return result

prior, resolved = run(_container._extract_owned), run(_resolver._extract_resolved)
assert prior == resolved and "open" in resolved[1] and not resolved[2]
assert {6, 7, 8, 11, 16}.issubset(accepted)
""", str(path)], check=True)


def test_live_file_read_override_declines_before_decode(tmp_path, monkeypatch):
    path = tmp_path / "forms.pdf"
    make_resource_pdf(path, compressed=True)
    load = PDFXRefStream.load
    counts = Counter()

    def setup(table, parser):
        load(table, parser)
        original = parser.fp.read

        def read(*args):
            counts["read"] += 1
            return original(*args)

        parser.fp.read = read

    def forbidden(*args):
        pytest.fail("direct decode reached an overridden file reader")

    monkeypatch.setattr(PDFXRefStream, "load", setup)
    monkeypatch.setattr(_resolver, "_decode_direct", forbidden)
    a = _container._extract_owned(path)
    prior = counts["read"]
    counts.clear()
    b = _resolver._extract_resolved(path)
    assert a == b and counts["read"] == prior > 0


@pytest.mark.parametrize("hook", ["nextline", "fillbuf"])
def test_live_parser_read_hooks_preserve_calls_and_cursor(tmp_path, monkeypatch, hook):
    path = tmp_path / "forms.pdf"
    make_resource_pdf(path, compressed=True, flate_inner=True)
    records = []
    for opener in (_container.open_container, _resolver._open_resolver):
        with path.open("rb") as source, opener(source, password=None) as pdf:
            parser = pdf.doc._parser
            original = getattr(parser, hook)
            calls = []

            def tracked(*args, **kwargs):
                calls.append(hook)
                return original(*args, **kwargs)

            monkeypatch.setattr(parser, hook, tracked)
            assert 7 not in pdf.doc._cached_objs
            form = pdf.doc.getobj(7)
            assert form is pdf.doc.getobj(7)
            records.append((len(calls), source.tell(), parser.bufpos, parser.charpos,
                            parser._curtokenpos, parser.buf, form.rawdata))
    assert records[0] == records[1] and records[1][0] > 0


def test_fallback_stream_keeps_stock_raw_bytes(tmp_path, monkeypatch):
    path = tmp_path / "forms.pdf"
    make_resource_pdf(path, compressed=True, flate_inner=True)
    values = []
    for opener in (_container.open_container, _resolver._open_resolver):
        with path.open("rb") as source, opener(source, password=None) as pdf:
            monkeypatch.setattr(pdf.doc._parser, "fallback", True)
            form = pdf.doc.getobj(7)
            assert form["Length"] == 39
            assert len(form.rawdata) == 40
            values.append((form.rawdata, form.get_data()))
    assert values[0] == values[1]


def test_endobj_delimiter_must_be_inside_window():
    decode = _resolver._decode_direct
    ordinary = b"4 2 obj << /Name /Plant >> endobj\n"
    calls = []

    def name(value):
        calls.append(value)
        return LIT(value)

    assert decode(ordinary[:-1], (4, 2), name, KWD, lambda value: value, PDFStream) is None
    assert not calls
    assert decode(ordinary, (4, 2), name, KWD, lambda value: value, PDFStream) == ({"Name": LIT("Plant")},)
