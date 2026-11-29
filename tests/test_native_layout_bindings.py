"""Observe the private layout boundary through ordinary PDFs."""

import pytest
from reportlab.pdfgen.canvas import Canvas

from pdfgyeol import _native_layout, _page_form, api, layout
from pdfgyeol.layout_models import LayoutConfig
from pdfgyeol.models import BBox, Page


def _pdf(path, pages):
    canvas = Canvas(str(path), pagesize=(180, 180), invariant=1)
    for _ in range(pages):
        canvas.drawString(22, 135, "North West")
        canvas.drawString(22, 110, "East")
        canvas.showPage()
    canvas.save()


def test_private_layout_uses_the_api_binding_for_each_page(tmp_path, monkeypatch):
    path = tmp_path / "two-pages.pdf"
    _pdf(path, 2)
    expected = _page_form._parse_page_form(path)
    active = api.infer_page
    stopped = RuntimeError("stop second page")
    calls = []

    def stop(page, *, config):
        calls.append(page.page_number)
        raise stopped

    def first(page, *, config):
        calls.append(page.page_number)
        monkeypatch.setattr(api, "infer_page", stop)
        return active(page, config)

    # A replacement in the source module never changes the already-bound API callback.
    monkeypatch.setattr(layout, "infer_page", stop)
    assert _native_layout._parse_line_groups(path) == expected
    monkeypatch.setattr(api, "infer_page", first)
    with pytest.raises(RuntimeError) as caught:
        _native_layout._parse_line_groups(path, layout_config=LayoutConfig())
    assert caught.value is stopped and calls == [1, 2]


@pytest.mark.parametrize("vector_accessor", [True, False])
def test_bbox_change_after_layout_starts_uses_live_geometry(tmp_path, monkeypatch, vector_accessor):
    path = tmp_path / "live-bbox.pdf"
    _pdf(path, 1)
    top_slot, vector_slot, edges = BBox.top, Page.vectors, layout._edges

    def run(parse, module):
        with monkeypatch.context() as hooks:
            extract = module._extract_page_form
            shift = set()
            observations = []

            def top(box):
                value = top_slot.__get__(box, BBox)
                if id(box) in shift:
                    observations.append(value)
                    return value - 14
                return value

            def register():
                if BBox.top is top_slot:
                    hooks.setattr(BBox, "top", property(top, lambda box, value: top_slot.__set__(box, value)))

            def vectors(page):
                register()
                return vector_slot.__get__(page, Page)

            def observe_edges(page, tolerance):
                result = edges(page, tolerance)
                register()
                return result

            def before_layout(*args, **kwargs):
                document = extract(*args, **kwargs)
                shift.update(id(f.bbox) for f in document.pages[0].fragments
                             if f.text in "West" and f.bbox.x0 > 50)
                if vector_accessor:
                    hooks.setattr(Page, "vectors", property(vectors))
                else:
                    hooks.setattr(layout, "_edges", observe_edges)
                return document

            hooks.setattr(module, "_extract_page_form", before_layout)
            result = parse(path)
            assert len(result.pages[0].layout.lines) == 3
            return result.to_json(indent=None), observations

    assert run(_page_form._parse_page_form, _page_form) == run(_native_layout._parse_line_groups, _native_layout)
