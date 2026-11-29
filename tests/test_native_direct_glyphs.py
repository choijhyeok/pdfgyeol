"""Direct glyph leaves and real fallback consumers on ordinary PDFs."""

import subprocess
import sys

import pytest
from pdfminer.layout import LTChar, LTFigure, LTLine
from pdfminer.pdfinterp import PDFResourceManager
from pdfplumber.utils.exceptions import PdfminerException

from pdfgyeol import _direct_glyphs, _page_form
from pdfgyeol import extraction
from pdfgyeol._native_extraction import NativePageAggregator
from pdfgyeol.extraction import _extract_page, _layout_leaves
from test_extraction import write_pdf
from test_native_container import _stream
from test_native_resolver import make_resource_pdf

native = pytest.importorskip("pdfgyeol._native")


def mixed_page(path):
    write_pdf(path, [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 /MediaBox [10 5 270 275]"
        b" /Resources << /Font << /F1 4 0 R >> /XObject << /Part 6 0 R /Pixel 9 0 R >> >> >>",
        b"<< /Type /Page /Parent 2 0 R /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        _stream(b"", b".2 .4 .8 rg q 1 0 .125 1 2 3 cm /Span << /MCID 7 >> BDC"
                      b" BT /F1 11 Tf 42 200 Td [(Head) 20 ( A)] TJ ET EMC"
                      b" 12 30 m 70 30 l S /Part Do /Pixel Do Q"
                      b" BT /F1 9 Tf 40 120 Td (Tail) Tj ET"),
        _stream(b"/Type /XObject /Subtype /Form /BBox [0 0 149 113] /Matrix [1 .25 0 1 6 8]"
                b" /Resources << /Font << /F1 7 0 R >> >>",
                b"/Span << /MCID 12 >> BDC BT /F1 10 Tf 50 90 Td [<0041> 30 <0042>] TJ ET EMC"),
        b"<< /Type /Font /Subtype /Type0 /BaseFont /Vertical /Encoding /Identity-V"
        b" /DescendantFonts [8 0 R] /ToUnicode /Identity-V >>",
        b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /Vertical"
        b" /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> >>",
        _stream(b"/Type /XObject /Subtype /Image /Width 1 /Height 1"
                b" /ColorSpace /DeviceGray /BitsPerComponent 8", b"\x80"),
    ])


def test_mixed_glyph_vector_image_order_and_tagged_batches(tmp_path):
    path = tmp_path / "mixed.pdf"
    mixed_page(path)
    expected = _page_form._parse_page_form(path)
    actual = _direct_glyphs._parse_direct(path)
    assert expected.to_json(indent=None) == actual.to_json(indent=None)

    with path.open("rb") as source, _direct_glyphs._open_direct(source, password=None) as pdf:
        page = pdf.pages[0]
        extracted = _extract_page(page, "fixture")
        leaves = list(_layout_leaves(page.layout._objs))
        assert type(leaves[0]) is native.GlyphBatch
        assert type(leaves[1]) is LTLine
        assert len([item for item in page.layout._objs if type(item) is LTFigure]) == 2
        chars = [item for item in leaves if type(item) is LTChar]
        batches = [item for item in leaves if type(item) is native.GlyphBatch]
        assert sum(map(len, batches)) == 10 and len(chars) == 2
        assert "".join(f.text for f in extracted.fragments) == "Head AABTail"
        assert [f.source_index for f in extracted.fragments] == list(range(12))
        assert [(c.mcid, c.tag) for c in batches[0].materialize(LTChar)] == [(7, "Span")] * 6
        assert [(c.mcid, c.tag) for c in chars] == [(12, "Span")] * 2


def test_custom_font_metrics_use_the_original_path_once(tmp_path, monkeypatch):
    path = tmp_path / "nested.pdf"
    make_resource_pdf(path, compressed=False, classic=True)
    real_get_font = PDFResourceManager.get_font
    seen = []
    attached = set()
    sentinel = ValueError("preview width")

    def install(manager, key, spec):
        font = real_get_font(manager, key, spec)
        if font in attached:
            return font
        attached.add(font)
        real_width, real_text = font.char_width, font.to_unichr

        def width(cid):
            seen.append(("width", cid))
            if state["fail"]:
                # A custom callback can raise a non-PDF error. Use the same
                # sentinel outside the normal native plan's tolerated types.
                raise state["error"]
            return real_width(cid) + 0.005

        def text(cid):
            seen.append(("unicode", cid))
            return real_text(cid).lower()

        font.char_width, font.to_unichr = width, text
        return font

    state = {"fail": False, "error": RuntimeError(sentinel)}
    monkeypatch.setattr(PDFResourceManager, "get_font", install)
    results = []
    for parse in (_page_form._parse_page_form, _direct_glyphs._parse_direct):
        results.append((parse(path).to_json(indent=None), seen[:]))
        seen.clear()
        attached.clear()
    assert results[0] == results[1] and results[0][1]

    state["fail"] = True
    for parse in (_page_form._parse_page_form, _direct_glyphs._parse_direct):
        with pytest.raises(PdfminerException) as exc:
            parse(path)
        assert exc.value.args[0] is state["error"]
        assert [kind for kind, _ in seen] == ["unicode", "width"]
        seen.clear()
        attached.clear()


def test_layout_observer_receives_original_ltchars(tmp_path, monkeypatch):
    path = tmp_path / "nested.pdf"
    make_resource_pdf(path, compressed=False, classic=True)
    original = NativePageAggregator.render_string
    observations = []

    def render(device, *args):
        observations.append([type(item).__name__ for item in device.cur_item._objs])
        return original(device, *args)

    monkeypatch.setattr(NativePageAggregator, "render_string", render)
    expected = _page_form._extract_page_form(path)
    before = observations[:]
    observations.clear()
    assert _direct_glyphs._extract_direct(path) == expected
    assert before == observations and any("LTChar" in row for row in observations)


def test_extend_callback_registered_before_direct_import(tmp_path):
    path = tmp_path / "nested.pdf"
    make_resource_pdf(path, compressed=False, classic=True)
    subprocess.run([sys.executable, "-c", """
import sys
from pdfminer.layout import LTChar, LTContainer
from pdfplumber.utils.exceptions import PdfminerException

stop = ValueError("stop at the original layout boundary")
stock = LTContainer.extend
observations = []

def extend(self, chars):
    chars = list(chars)
    observations.append([char.get_text() for char in chars if isinstance(char, LTChar)])
    if observations[-1]:
        raise stop
    return stock(self, chars)

LTContainer.extend = extend
from pdfgyeol import _direct_glyphs, _page_form

def observe(extract):
    try:
        extract(sys.argv[1])
    except PdfminerException as error:
        assert error.args[0] is stop
    else:
        raise AssertionError("extend was bypassed")
    events = observations[:]
    observations.clear()
    return events

assert observe(_page_form._extract_page_form) == observe(_direct_glyphs._extract_direct)
""", str(path)], check=True)


def test_factory_type_error_and_call_order_match_parent(tmp_path, monkeypatch):
    path = tmp_path / "ordinary.pdf"
    mixed_page(path)
    bbox, style = extraction.BBox, extraction.TextStyle
    calls = []

    def make_bbox(*args, **kwargs):
        calls.append("bbox")
        return bbox(*args, **kwargs)

    def make_style(*args, **kwargs):
        calls.append("style")
        if calls.count("style") == 1:
            raise TypeError("use stock projection")
        return style(*args, **kwargs)

    monkeypatch.setattr(extraction, "BBox", make_bbox)
    monkeypatch.setattr(extraction, "TextStyle", make_style)
    prior = _page_form._extract_page_form(path)
    old_calls = calls[:]
    calls.clear()
    assert _direct_glyphs._extract_direct(path) == prior
    assert calls == old_calls and calls[:2] == ["bbox", "style"]


def test_restore_preceding_batch_without_replaying_new_constructor(tmp_path):
    path = tmp_path / "ordinary.pdf"
    mixed_page(path)
    # Changing __new__ can change CPython's inherited slot dispatch even
    # after attribute deletion. Keep the observer out of the main runner.
    subprocess.run([sys.executable, "-c", """
import sys
from pathlib import Path
from pdfminer.layout import LTChar
from pdfgyeol import _direct_glyphs, _native, extraction

with Path(sys.argv[1]).open("rb") as source, _direct_glyphs._open_direct(source, password=None) as pdf:
    page = pdf.pages[0]
    extraction._extract_page(page, "fixture")
    batch = page.layout._objs[0]
    assert type(batch) is _native.GlyphBatch

    def stop(*args, **kwargs):
        raise AssertionError("late hook was replayed on a prior show")

    LTChar.__new__ = staticmethod(stop)
    LTChar.__setattr__ = stop
    chars = list(extraction._restore_glyphs(batch))
    assert "".join(char.get_text() for char in chars) == "Head A"
    assert [(char.mcid, char.tag) for char in chars] == [(7, "Span")] * 6
""", str(path)], check=True)
