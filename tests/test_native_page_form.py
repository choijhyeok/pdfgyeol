"""Private page ownership with real Form rendering and ordinary fallbacks."""

import subprocess
import sys
from collections import Counter

import pytest
from pdfminer.pdfdocument import PDFXRef
from pdfminer.pdfinterp import PDFPageInterpreter
from pdfminer.pdfpage import PDFPage
from pdfminer.pdftypes import PDFStream
from pdfminer.psparser import LIT
from pdfplumber.utils.exceptions import PdfminerException

from pdfgyeol import _page_form, _resolver, parse_pdf
from test_extraction import write_pdf
from test_native_container import _stream, make_pdf
from test_native_resolver import make_resource_pdf

pytest.importorskip("pdfgyeol._native")


@pytest.mark.parametrize("classic", [False, True])
def test_native_page_tree_and_form_invocations_have_one_consumer(tmp_path, monkeypatch, classic):
    path = tmp_path / "garden.pdf"
    make_resource_pdf(path, compressed=not classic, classic=classic)
    expected = _resolver._parse_resolved(path)
    actual_trees = []
    stock_walks = []
    form_orders = []
    native_invocations = []
    stock_lookup = PDFXRef.get_pos
    calls = Counter()
    original_tree = _page_form._new_tree
    original_run = _page_form._execute_xobject
    original_render = PDFPageInterpreter.render_contents
    original_walk = PDFPage.create_pages

    def tree(*args):
        item = original_tree(*args)
        actual_trees.append(item)
        return item

    def walk(doc):
        stock_walks.append(doc)
        return original_walk(doc)

    def render(interpreter, resources, streams, *args, **kwargs):
        for stream in streams:
            if type(stream) is PDFStream and stream.get("Subtype") is LIT("Form"):
                form_orders.append(stream)
        return original_render(interpreter, resources, streams, *args, **kwargs)

    def run(*args):
        invoked = original_run(*args)
        if invoked:
            native_invocations.append(args[1])
        return invoked

    def position(table, objid):
        calls[objid] += 1
        return stock_lookup(table, objid)

    monkeypatch.setattr(_page_form, "_new_tree", tree)
    monkeypatch.setattr(_page_form, "_execute_xobject", run)
    monkeypatch.setattr(PDFPage, "create_pages", staticmethod(walk))
    monkeypatch.setattr(PDFPageInterpreter, "render_contents", render)
    monkeypatch.setattr(PDFXRef, "get_pos", position)
    actual = _page_form._parse_page_form(path)
    assert actual.to_json(indent=None) == expected.to_json(indent=None)
    assert len(actual_trees) == 1 and actual_trees[0].visits() == 2 and not stock_walks
    assert [form.objid for form in form_orders] == [6, 7, 8, 6, 7]
    assert form_orders[0] is form_orders[3] and form_orders[1] is form_orders[4]
    assert native_invocations == ["Same", "Same", "NoLocal", "Same", "Same"]
    if classic:
        assert all(calls[objid] == 1 for objid in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 16))


def make_nested_pages(path):
    write_pdf(path, [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [6 0 R 3 0 R] /Count 2 /MediaBox [0 0 220 300]"
        b" /CropBox [0 0 210 280] /Rotate 0 /Resources << /Font << /F1 7 0 R >> >> >>",
        b"<< /Type /Page /Parent 2 0 R /Contents 8 0 R >>",
        b"<< /Type /Page /Parent 6 0 R /Contents 9 0 R >>",
        b"<< /Note (unused) >>",
        b"<< /Type /Pages /Parent 2 0 R /Kids [4 0 R] /Count 1"
        b" /MediaBox [0 0 120 160] /CropBox [10 10 110 150] /Rotate 90"
        b" /Resources << /Font << /F1 10 0 R >> >> >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        _stream(b"", b"BT /F1 12 Tf 20 30 Td (Sibling) Tj ET"),
        _stream(b"", b"/Span <</MCID 9>> BDC q 1 0 0 1 2 3 cm"
                      b" BT /F1 12 Tf 20 30 Td (Shadow) Tj ET Q EMC"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
    ])


def test_nested_tree_order_lazy_sibling_and_closest_inheritance(tmp_path):
    path = tmp_path / "garden.pdf"
    make_nested_pages(path)
    expected = parse_pdf(path)
    assert _page_form._parse_page_form(path) == expected
    with path.open("rb") as source:
        pdf = _page_form._open_page_form(source, password=None)
        doc = pdf.doc
        visit = pdf._iterate_pages(doc, _page_form._new_tree)
        page = next(visit)
        assert page.pageid == 4
        assert (page.mediabox, page.cropbox, page.rotate) == ((0, 0, 120, 160), (10, 10, 110, 150), 90)
        assert page.resources is doc.getobj(6)["Resources"]
        assert 3 not in doc._cached_objs and 5 not in doc._cached_objs
        sibling = next(visit)
        assert sibling.pageid == 3
        assert (sibling.mediabox, sibling.cropbox, sibling.rotate) == ((0, 0, 220, 300), (0, 0, 210, 280), 0)
        assert sibling.resources is doc.getobj(2)["Resources"]
        assert "Resources" not in doc.getobj(3) and "Resources" not in doc.getobj(4)
        with pytest.raises(StopIteration):
            next(visit)
    assert [item.source.rotation for item in expected.pages] == [90, 0]
    assert {f.style.font_name for f in expected.pages[0].source.fragments} == {"Courier"}
    assert {f.style.font_name for f in expected.pages[1].source.fragments} == {"Helvetica"}


def test_classic_lookup_error_is_propagated_without_replay(tmp_path, monkeypatch):
    path = tmp_path / "garden.pdf"
    make_nested_pages(path)
    original = PDFXRef.get_pos
    stop = ValueError("stop during lazy second leaf lookup")
    calls = []

    def lookup(table, objid):
        if objid == 3:
            calls.append(objid)
            raise stop
        return original(table, objid)

    monkeypatch.setattr(PDFXRef, "get_pos", lookup)
    with pytest.raises(PdfminerException) as error:
        _page_form._parse_page_form(path)
    assert error.value.args[0] is stop and calls == [3]


def test_hybrid_uses_existing_tree_and_form_pipeline(tmp_path, monkeypatch):
    path = tmp_path / "garden.pdf"
    make_pdf(path, "hybrid")
    expected = _resolver._parse_resolved(path)

    def unexpected(*args):
        pytest.fail("hybrid entered the native page or Form path")

    monkeypatch.setattr(_page_form, "_new_tree", unexpected)
    monkeypatch.setattr(_page_form, "_execute_xobject", unexpected)
    assert _page_form._parse_page_form(path) == expected


def test_passive_audit_no_extra_file_hooks_on_classic(tmp_path):
    path = tmp_path / "garden.pdf"
    make_resource_pdf(path, compressed=False, classic=True)
    subprocess.run([sys.executable, "-c", """
import sys
from pdfgyeol import _page_form, _resolver
from pdfminer.pdfdocument import PDFXRef

path = sys.argv[1]
_resolver._extract_resolved(path)
_page_form._extract_page_form(path)
load = PDFXRef.load
events = []
special = []
active = False

def instrument(table, parser):
    load(table, parser)
    def fileno():
        special.append("fileno")
        raise RuntimeError("unexpected user callback")
    parser.fp.fileno = fileno
    parser.fp.raw.fileno = fileno

def record(event, args):
    if active:
        events.append(event)

PDFXRef.load = instrument
sys.addaudithook(record)

def check(extract):
    global active
    active = True
    try:
        result = extract(path)
    finally:
        active = False
    snapshot = result, events[:], special[:]
    events.clear()
    special.clear()
    return snapshot

prior = check(_resolver._extract_resolved)
native = check(_page_form._extract_page_form)
assert prior == native and "open" in native[1] and not native[2]
""", str(path)], check=True)
