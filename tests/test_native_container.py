"""Original PDFs exercising binary xrefs and compressed members."""

import subprocess
import sys
from collections import Counter

import pdfplumber
import pytest
from pdfminer import pdfdocument
from pdfminer.pdfdocument import PDFDocument, PDFXRefStream
from pdfminer.pdfexceptions import PDFKeyError
from pdfminer.pdfparser import PDFStreamParser
from pdfminer.pdftypes import PDFObjRef, PDFStream
from pdfminer.psparser import KWD, LIT
from pdfplumber.utils.exceptions import PdfminerException

from pdfgyeol import _container, extract_pdf, parse_pdf

native = pytest.importorskip("pdfgyeol._native")


def _stream(attrs, data):
    return b"<< /Length %d %s >>\nstream\n%s\nendstream" % (len(data), attrs, data)


def make_pdf(path, revision=None, name_separator=b" "):
    doc = bytearray(b"%PDF-1.5\n")

    def append(objid, gen, value):
        offset = len(doc)
        doc.extend(b"%d %d obj\n%s\nendobj\n" % (objid, gen, value))
        return offset

    def member_stream():
        members = [
            (1, b"<< /Type /Catalog /Pages 2 0 R >>"),
            (2, b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"),
            (3, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100]"
             b" /Resources << /Font << /F1 4 2 R >> >> /Contents 9 0 R >>"),
            (6, b"<< /Value (garden" + bytes([92, 13, 10]) +
             b"\\040bed) /Name /Plant" + name_separator + b"/Link 7 0 R /Alias 7 0 R /Null null >>"),
            (7, b"<< /Fields [42 true false -0.0 <4142F> /Named] >>"),
            (8, b"<< /#4Cabel (gardenplot) >>"),
        ]
        header = bytearray()
        bodies = bytearray()
        for objid, body in members:
            header.extend(b"%d %d " % (objid, len(bodies)))
            bodies.extend(body + b"\n")
        value = _stream(b"/Type /ObjStm /N %d /First %d" % (len(members), len(header)),
                        header + bodies)
        return {objid: (2, 5, i) for i, (objid, _) in enumerate(members)}, value

    def content(label):
        return _stream(b"", b"BT /F1 12 Tf 10 20 Td (" + label + b") Tj ET")

    def xref(attrs, rows):
        body = b"".join(bytes((kind,)) + second.to_bytes(4, "big") + third.to_bytes(2, "big")
                        for kind, second, third in rows)
        return _stream(b"/Type /XRef /W [1 4 2] /Root 1 0 R " + attrs, body)

    font = append(4, 2, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    rows, member_bytes = member_stream()
    bundle = append(5, 0, member_bytes)
    old_content = append(9, 0, content(b"First"))
    original = len(doc)
    rows.update({0: (0, 0, 65535), 4: (1, font, 2), 5: (1, bundle, 0),
                 9: (1, old_content, 0), 10: (1, original, 0)})
    append(10, 0, xref(b"/Size 11", [rows[i] for i in range(11)]))
    doc.extend(b"startxref\n%d\n%%%%EOF\n" % original)
    if revision is not None:
        new_content = append(9, 0, content(b"Spring"))
        recent = len(doc)
        new_rows = [(1, new_content, 0), (1, recent, 0)]
        index = b"/Size 12 /Index [9 1 11 1]"
        if revision == "hybrid":
            append(11, 0, xref(index, new_rows))
            classic = len(doc)
            doc.extend(
                b"xref\n9 1\n%010d 00000 n \n11 1\n%010d 00000 n \n"
                b"trailer\n<< /Size 12 /Root 1 0 R /Prev %d /XRefStm %d >>\n"
                b"startxref\n%d\n%%%%EOF\n" % (new_content, recent, original, recent, classic),
            )
        else:
            append(11, 0, xref(index + b" /Prev %d" % original, new_rows))
            doc.extend(b"startxref\n%d\n%%%%EOF\n" % recent)
    path.write_bytes(doc)


@pytest.mark.parametrize("revision", [None, "incremental", "hybrid"])
def test_differential_extraction_resolution_and_cache(tmp_path, revision):
    path = tmp_path / "garden.pdf"
    make_pdf(path, revision)
    original = parse_pdf(path).to_json(indent=None)
    assert _container._parse_owned(path).to_json(indent=None) == original
    assert ("First" if revision is None else "Spring") in parse_pdf(path).text

    def snapshot(pdf):
        parser = pdf.doc._parser
        return pdf.stream.tell(), parser.bufpos, parser.buf, parser.charpos, parser._curtokenpos

    with path.open("rb") as a, path.open("rb") as b:
        with pdfplumber.open(a) as base, _container.open_container(b, password=None) as owned:
            assert snapshot(base) == snapshot(owned)
            native_tables = [x for x in owned.doc.xrefs if isinstance(x, _container._NativeXRef)]
            expected = {None: 1, "incremental": 2, "hybrid": 0}[revision]
            assert len(native_tables) == expected
            for stock_xref, chosen in zip(base.doc.xrefs, owned.doc.xrefs, strict=True):
                assert list(stock_xref.get_objids()) == list(chosen.get_objids())
                for key in range(12):
                    try:
                        stock_position = stock_xref.get_pos(key)
                    except KeyError:
                        with pytest.raises(KeyError):
                            chosen.get_pos(key)
                    else:
                        assert stock_position == chosen.get_pos(key)
            assert snapshot(base) == snapshot(owned)
            for pdf in (base, owned):
                doc = pdf.doc
                value = doc.getobj(6)
                link, alias = value["Link"], value["Alias"]
                assert type(link) is PDFObjRef and link.doc is doc and link.objid == 7
                assert link.resolve() is alias.resolve() is doc.getobj(7)
                assert doc.getobj(7)["Fields"][3].hex() == "-0x0.0p+0"
                assert doc.getobj(7)["Fields"][4:] == [b"AB\x0f", LIT("Named")]
                assert doc.getobj(6) is value and value["Null"] is KWD(b"null")
                assert value["Value"] == b"garden bed"
                assert doc._cached_objs[6][1] == 0
                assert doc.getobj(4)["BaseFont"] is LIT("Helvetica")
                assert doc._cached_objs[4][1] == 2
            assert snapshot(base) == snapshot(owned)
            if revision != "hybrid":
                assert list(owned.doc._member_plans) == [5]
                assert 8 not in owned.doc._cached_objs and 5 not in owned.doc._parsed_objs
            original_values = [p.doc.getobj(6) for p in (base, owned)]
            for i, pdf in enumerate((base, owned)):
                assert pdf.doc.getobj(8)["Label"] == b"gardenplot"
                assert pdf.doc.getobj(6) is original_values[i]
                assert pdf.doc._cached_objs[8][1] == 0
                assert 5 in pdf.doc._parsed_objs
            assert snapshot(base) == snapshot(owned)


def test_lookup_width_defaults_and_sparse_ranges():
    stock = PDFXRefStream()
    stock.fl1, stock.fl2, stock.fl3 = 0, 2, 0
    stock.data = b"\x01\x02\x03\x04\x05\x06"
    stock.ranges = [(4, 2), (30, 1)]
    stock.entlen = 2
    plan = native.index_binary_xref(stock.data, (0, 2, 0), stock.ranges)
    assert plan is not None
    for key in (4, 5, 30):
        assert plan.position(key) == stock.get_pos(key)
    assert plan.position(6) is None


@pytest.mark.parametrize("newline_at", [4095, 4096, 4097])
def test_member_continuation_matches_original_stream_buffer(newline_at):
    header = b"1 0 "
    body = b"(" + b"x" * (newline_at - len(header) - 3) + bytes([92, 13, 10]) + b"end)"
    data = header + body
    stock = PDFStreamParser(data)
    stock.nextobject()
    stock.nextobject()
    _, value = stock.nextobject()
    plan = native.index_object_stream(data, 1, len(header))
    assert plan is not None
    assert plan.member(0, 1, LIT, KWD, lambda oid: oid) == (value,)


def test_custom_instance_lookup_and_filter_callbacks(tmp_path, monkeypatch):
    path = tmp_path / "garden.pdf"
    make_pdf(path)
    load, filter_data = PDFXRefStream.load, PDFStream.get_data
    called = []

    def custom_load(table, parser):
        load(table, parser)
        stock = table.get_pos
        fileno = parser.fp.fileno

        def bind(objid):
            called.append(("lookup", objid))
            if objid == 6:  # A legitimate metadata alias explicitly defined by the callback.
                return stock(7)
            return stock(objid)

        def file_handle():
            called.append(("fileno", 0))
            return fileno()

        table.get_pos = bind
        parser.fp.fileno = file_handle

    def filter_wrapper(stream):
        called.append(("filter", stream.objid))
        return filter_data(stream)

    monkeypatch.setattr(PDFXRefStream, "load", custom_load)
    monkeypatch.setattr(PDFStream, "get_data", filter_wrapper)
    observations = []
    for factory in (pdfplumber.open, lambda f: _container.open_container(f, password=None)):
        called.clear()
        with path.open("rb") as fp, factory(fp) as pdf:
            assert type(pdf.doc.xrefs[0]) is PDFXRefStream
            assert pdf.doc.getobj(6)["Fields"][0] == 42
            assert len(pdf.pages) == 1
        observations.append(called[:])
    assert observations[0] == observations[1]
    assert all(event != "fileno" for event, _ in observations[1])


def test_explicit_pdfplumber_parser_factory_stays_stock(tmp_path, monkeypatch):
    path = tmp_path / "garden.pdf"
    make_pdf(path)
    from pdfplumber import pdf as plumber

    stock = plumber.PDFParser
    calls = []

    def parser_factory(source):
        calls.append(source.tell())
        return stock(source)

    monkeypatch.setattr(plumber, "PDFParser", parser_factory)
    with path.open("rb") as source, _container.open_container(source, password=None) as pdf:
        assert type(pdf.doc) is PDFDocument
        assert len(pdf.pages) == 1
    assert calls == [0]


def test_owned_member_fallback_reuses_filter_data(tmp_path, monkeypatch):
    path = tmp_path / "garden.pdf"
    make_pdf(path)
    filter_data = PDFStream.get_data
    stock_parser = pdfdocument.PDFStreamParser
    calls = Counter()
    fallback_inputs = []

    def instrument(stream):
        calls[stream.objid] += 1
        return filter_data(stream)

    def fallback(data):
        fallback_inputs.append(id(data))
        return stock_parser(data)

    monkeypatch.setattr(PDFStream, "get_data", instrument)
    monkeypatch.setattr(pdfdocument, "PDFStreamParser", fallback)
    with path.open("rb") as fp, _container.open_container(fp, password=None) as pdf:
        doc = pdf.doc
        item = doc.getobj(6)
        assert calls[5] == 1 and not fallback_inputs
        assert doc.getobj(8)["Label"] == b"gardenplot"
        assert doc.getobj(6) is item
        assert calls[5] == 1
        assert fallback_inputs == [id(doc.getobj(5).data)]


def test_audit_and_file_callbacks_match_with_native_lookup(tmp_path):
    path = tmp_path / "garden.pdf"
    make_pdf(path, "incremental")
    subprocess.run([sys.executable, "-c", """
import sys
from pdfgyeol import extract_pdf
from pdfgyeol._container import _extract_owned
from pdfminer.pdfdocument import PDFXRefStream

path = sys.argv[1]
extract_pdf(path)
_extract_owned(path)

events = []
active = False
file_calls = []
load = PDFXRefStream.load

def audit(event, args):
    if active:
        events.append(event)

def setup(table, parser):
    load(table, parser)
    fileno = parser.fp.fileno
    def track_file():
        file_calls.append("fileno")
        return fileno()
    parser.fp.fileno = track_file

PDFXRefStream.load = setup
sys.addaudithook(audit)

def run(owned):
    global active
    active = True
    try:
        result = (_extract_owned if owned else extract_pdf)(path)
    finally:
        active = False
    record = result, events[:], file_calls[:]
    events.clear()
    file_calls.clear()
    return record

base, owned = run(False), run(True)
assert base == owned
assert "open" in owned[1] and not owned[2]
""", str(path)], check=True)


def test_nul_name_uses_single_stock_parse_of_decoded_object_stream(tmp_path, monkeypatch):
    path = tmp_path / "garden.pdf"
    make_pdf(path, name_separator=b"\0")
    with path.open("rb") as fp, pdfplumber.open(fp) as stock:
        assert stock.doc.getobj(6)["Name"].name == "Plant\0"
    data_calls = []
    parse_calls = []
    get_data = PDFStream.get_data
    parser_factory = pdfdocument.PDFStreamParser

    def track_data(stream):
        data = get_data(stream)
        if stream.objid == 5:
            data_calls.append(data)
        return data

    def track_parser(data):
        parse_calls.append(data)
        return parser_factory(data)

    monkeypatch.setattr(PDFStream, "get_data", track_data)
    monkeypatch.setattr(pdfdocument, "PDFStreamParser", track_parser)
    with path.open("rb") as fp, _container.open_container(fp, password=None) as owned:
        doc = owned.doc
        assert isinstance(doc.xrefs[0], _container._NativeXRef)
        item = doc.getobj(6)
        assert item["Name"].name == "Plant\0"
        assert item["Link"].resolve() is doc.getobj(7) and doc.getobj(6) is item
        assert not doc._member_plans and 5 in doc._parsed_objs
        assert len(data_calls) == len(parse_calls) == 1 and parse_calls[0] is data_calls[0]


def test_public_calls_preserve_open_and_lookup_error(tmp_path, monkeypatch):
    path = tmp_path / "garden.pdf"
    make_pdf(path, "incremental")
    seen = []
    original_open = pdfplumber.open
    preview = RuntimeError("stop at xref preview")

    def track_open(*args, **kwargs):
        seen.append("open")
        return original_open(*args, **kwargs)

    def reject_position(*args):
        seen.append("position")
        raise preview

    monkeypatch.setattr(pdfplumber, "open", track_open)
    monkeypatch.setattr(PDFXRefStream, "get_pos", reject_position)
    for entry in (extract_pdf, parse_pdf):
        with pytest.raises(PdfminerException) as error:
            entry(path)
        assert error.value.args[0] is preview
    assert seen == ["open", "position", "open", "position"]
