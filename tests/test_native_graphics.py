"""Resource identity, graphics state, and live callbacks on valid content."""

from collections import Counter

import pytest
from pdfminer import pdfinterp
from pdfminer.pdfdevice import PDFDevice
from pdfminer.pdftypes import PDFStream
from pdfminer.psparser import LIT
from pdfminer.utils import MATRIX_IDENTITY
from pdfplumber.utils.exceptions import PdfminerException

from pdfgyeol import _graphics, _page_form
from test_extraction import write_pdf
from test_native_container import _stream
from test_native_resolver import make_resource_pdf

pytest.importorskip("pdfgyeol._native")


def test_graphics_program_uses_actual_bindings_and_renderers(tmp_path, monkeypatch):
    path = tmp_path / "graphics.pdf"
    write_pdf(path, [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 /MediaBox [0 0 240 250] /Resources"
        b" << /Font << /F1 4 0 R /Alias 4 0 R >> /XObject << /Part 6 0 R >> >> >>",
        b"<< /Type /Page /Parent 2 0 R /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        _stream(b"", b"/Span << /MCID 4 >> BDC"
                      b" BT /F1 12 Tf 1 0 0 1 15 180 Tm [(Top) -20 ( Row)] TJ ET"
                      b" q 1 .25 0 1 12 5 cm /Part Do Q"
                      b" BT /Alias 9 Tf 12 30 Td [(End)] TJ ET EMC"),
        _stream(b"/Type /XObject /Subtype /Form /BBox [0 0 150 100]"
                b" /Resources << /Font << /F1 7 0 R >> >>",
                b"q 2 0 0 2 4 5 cm BT /F1 8 Tf 15 20 Td [(Part)] TJ ET Q"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
    ])
    expected = _page_form._parse_page_form(path).to_json(indent=None)
    original_prepare = _graphics._prepare_graphics
    original_register = _graphics._register
    native_ops = Counter()
    scopes = []

    def register(interp, resources, *args):
        counts = original_register(interp, resources, *args)
        scopes.append((interp, resources, counts))
        return counts

    def prepare(*args):
        dispatch = original_prepare(*args)
        if dispatch is None:
            return None

        class Record:
            def run(self):
                dispatch.run()
                pairs = zip(("q", "Q", "cm", "Tf", "Tm", "Td", "TJ"), dispatch.graphics_counts(), strict=True)
                native_ops.update(dict(pairs))

        return Record()

    monkeypatch.setattr(_graphics, "_register", register)
    monkeypatch.setattr(_graphics, "_prepare_graphics", prepare)
    actual = _graphics._parse_graphics(path)
    assert actual.to_json(indent=None) == expected
    assert native_ops == {"q": 2, "Q": 2, "cm": 2, "Tf": 3, "Tm": 1, "Td": 2, "TJ": 3}
    assert [counts for _, _, counts in scopes] == [(2, 1), (1, 0)]
    parent, child = (scope[0] for scope in scopes)
    assert parent.resources is scopes[0][1] and parent.xobjmap["Part"] is scopes[0][1]["XObject"]["Part"]
    assert parent.fontmap["F1"] is parent.fontmap["Alias"]
    assert parent.fontmap["F1"] is not child.fontmap["F1"]
    assert child._xobjects is None
    assert parent.gstack == [] and child.gstack == []


def test_nested_graphics_retains_scope_and_form_order(tmp_path):
    path = tmp_path / "nested.pdf"
    make_resource_pdf(path, compressed=True, classic=False)
    assert _graphics._parse_graphics(path) == _page_form._parse_page_form(path)


def test_active_device_can_replace_next_operation_and_raise_same_exception(monkeypatch):
    error = ValueError("next text matrix callback")
    events = []
    original = _graphics._GraphicsInterpreter.do_Tm

    def replace(interp, *args):
        events.append(("replacement", args))
        raise error

    class Device(PDFDevice):
        def render_string(self, text, seq, ncs, gstate):
            events.append(("render", text.font.fontname, seq))
            monkeypatch.setattr(_graphics._GraphicsInterpreter, "do_Tm", replace)

    mgr = pdfinterp.PDFResourceManager()
    interp = _graphics._GraphicsInterpreter(mgr, Device(mgr))
    stream = PDFStream({}, b"BT /F1 12 Tf 1 0 0 1 10 20 Tm [(One)] TJ 1 0 0 1 10 40 Tm [(Two)] TJ ET")
    stream.set_objid(3, 0)
    resources = {"Font": {"F1": {"Subtype": LIT("Type1"), "BaseFont": LIT("Helvetica")}}}
    with pytest.raises(ValueError) as caught:
        interp.render_contents(resources, [stream], ctm=MATRIX_IDENTITY)
    assert caught.value is error
    assert events == [("render", "Helvetica", [b"One"]), ("replacement", (1, 0, 0, 1, 10, 40))]
    assert interp.textstate.matrix == (1, 0, 0, 1, 10, 20)
    assert _graphics._OWNED["do_Tm"] is original


def test_resource_registration_uses_live_font_callback_once_and_stops(tmp_path, monkeypatch):
    path = tmp_path / "nested.pdf"
    make_resource_pdf(path, compressed=False, classic=True)
    error = ValueError("resource preview")
    original = pdfinterp.PDFResourceManager.get_font
    seen = []

    def font(manager, number, spec):
        seen.append((manager, number, spec))
        raise error

    for parse in (_page_form._parse_page_form, _graphics._parse_graphics):
        monkeypatch.setattr(pdfinterp.PDFResourceManager, "get_font", font)
        with pytest.raises(PdfminerException) as caught:
            parse(path)
        assert caught.value.args[0] is error and len(seen) == 1
        assert seen[0][1] is not None
        seen.clear()
        monkeypatch.setattr(pdfinterp.PDFResourceManager, "get_font", original)
