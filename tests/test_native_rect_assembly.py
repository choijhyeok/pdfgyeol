"""Compare the public rect consumer with and without native assembly."""

from types import FunctionType

import pytest
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from pdfgyeol import extract_pdf, extraction
from test_native_line_assembly import native


@pytest.fixture(params=(0, 90))
def mixed_rects(tmp_path, request):
    path = tmp_path / "rects.pdf"
    canvas = Canvas(str(path), invariant=1)
    canvas.setPageRotation(request.param)
    canvas.setDash([3, 4.25], 1)
    canvas.setStrokeColorRGB(0.1, 0.2, 0.3)
    canvas.line(2, 3, 10, 11)
    canvas.rect(12, 13, 25, 26)
    canvas.rect(12, 13, 25, 26)
    canvas.beginForm("Inner")
    canvas.setFillColorRGB(0.4, 0.5, 0.6)
    canvas.rect(14, 15, 20, 22, fill=1)
    canvas.endForm()
    canvas.beginForm("Outer")
    canvas.translate(30, 40)
    canvas.doForm("Inner")
    canvas.endForm()
    canvas.doForm("Outer")
    canvas.bezier(25, 30, 50, 60, 70, 75, 80, 90)
    canvas.drawInlineImage(Image.new("RGB", (2, 2)), 80, 89)
    canvas.drawString(40, 150, "Text")
    canvas.showPage()
    canvas.save()
    return path


def test_rect_assembly_matches_public_vector_order(native, mixed_rects, monkeypatch):
    assemble = native.assemble_rects
    calls = []

    def observed(rows, page_id, number, origin, output, *context):
        start = len(output)
        result = assemble(rows, page_id, number, origin, output, *context)
        assert result is None
        calls.extend(output[start:])
        return result

    monkeypatch.setattr(native, "assemble_rects", observed)
    document = extract_pdf(mixed_rects)
    page = document.pages[0]
    assert tuple(v.kind for v in page.vectors) == ("line", "rect", "rect", "rect", "curve")
    assert all(v is expected for v, expected in zip(page.vectors[1:4], calls, strict=True))
    assert page.vectors[1].bbox == page.vectors[2].bbox
    assert [v.source_index for v in calls] == [0, 1, 2]
    assert calls[0].dash == ((3.0, 4.25), 1.0)
    assert len(page.images) == 1
    monkeypatch.setattr(extraction, "_USE_NATIVE_RECT_ASSEMBLY", False)
    assert extract_pdf(mixed_rects) == document


def test_declined_rect_continues_the_same_iterator(native, mixed_rects, monkeypatch):
    calls = []
    project = extraction._NativePage.process_object
    assemble = native.assemble_rects
    projected = []
    first = []

    class ObservedDict(dict):
        def get(self, key, default=None):
            calls.append(key)
            return super().get(key, default)

    def observe_projection(self, item):
        result = project(self, item)
        if result["object_type"] == "rect":
            projected.append(item)
            if len(projected) == 2:
                return ObservedDict(result)
        return result

    def observed(rows, page_id, number, origin, output, *context):
        start = len(output)
        result = assemble(rows, page_id, number, origin, output, *context)
        assert result is not None and result[0] == 1 and type(result[1]) is ObservedDict
        assert not calls
        first.extend(output[start:])
        return result

    monkeypatch.setattr(extraction._NativePage, "process_object", observe_projection)
    monkeypatch.setattr(native, "assemble_rects", observed)
    page = extract_pdf(mixed_rects).pages[0]
    assert len(projected) == 3
    assert page.vectors[1] is first[0]
    assert calls == ["dash", "pts", "path", "linewidth", "stroke", "fill",
                     "evenodd", "stroking_color", "non_stroking_color"]
    assert [v.source_index for v in page.vectors if v.kind == "rect"] == [0, 1, 2]


def test_native_rect_reads_late_fields_and_propagates_the_original_error(native, mixed_rects, monkeypatch):
    stop = ValueError("late rect color")
    original = extraction._bbox
    stock = FunctionType(original.__code__, original.__globals__)
    changes = []

    def read_bbox(obj, origin):
        if obj.get("object_type") == "rect":
            _rect_test_changes.append(obj)
            if len(_rect_test_changes) == 1:
                obj["linewidth"] = 7.5
            else:
                raise _rect_test_stop
        return _rect_test_bbox(obj, origin)

    monkeypatch.setattr(extraction, "_rect_test_bbox", stock, raising=False)
    monkeypatch.setattr(extraction, "_rect_test_changes", changes, raising=False)
    monkeypatch.setattr(extraction, "_rect_test_stop", stop, raising=False)
    monkeypatch.setattr(original, "__code__", read_bbox.__code__)
    assemble = native.assemble_rects
    outputs = []

    def observed(rows, page_id, number, origin, output, *context):
        outputs.append(output)
        return assemble(rows, page_id, number, origin, output, *context)

    monkeypatch.setattr(native, "assemble_rects", observed)
    with pytest.raises(ValueError) as caught:
        extract_pdf(mixed_rects)
    assert caught.value is stop
    assert len(changes) == 2 and len(outputs) == 1
    assert [v.line_width for v in outputs[0] if v.kind == "rect"] == [7.5]


def test_changed_vector_factory_keeps_python_keyword_calls(native, mixed_rects, monkeypatch):
    original = extraction.VectorEvidence
    calls = []

    def factory(**kwargs):
        calls.append((kwargs["kind"], kwargs["source_index"]))
        return original(**kwargs)

    def unexpected(*args):
        raise AssertionError("a user factory must use the original rect loop")

    monkeypatch.setattr(extraction, "VectorEvidence", factory)
    monkeypatch.setattr(native, "assemble_rects", unexpected)
    page = extract_pdf(mixed_rects).pages[0]
    assert [entry for entry in calls if entry[0] == "rect"] == [
        ("rect", 0), ("rect", 1), ("rect", 2),
    ]
    assert len(page.images) == 1
