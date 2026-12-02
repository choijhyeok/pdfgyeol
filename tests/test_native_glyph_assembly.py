"""Compare batched source records against stock pdfplumber."""

from dataclasses import asdict
from importlib.metadata import version
from json import dumps
from pathlib import Path

import pdfplumber
import pytest
from pdfminer.layout import LTChar, LTFigure
from reportlab.pdfgen.canvas import Canvas

from pdfgyeol import DecisionConfig, extract_pdf, parse_pdf
from pdfgyeol import extraction
from test_extraction_perf import projection_pdf
from test_native_extraction import native_content_pdf


@pytest.fixture
def native():
    if (version("pdfplumber"), version("pdfminer.six")) != ("0.11.11", "20260107"):
        pytest.skip("native PDF extraction requires the audited dependencies")
    return pytest.importorskip("pdfgyeol._native")


def _stock_json(path: Path, document_id: str) -> str:
    with pdfplumber.open(path) as pdf:
        return dumps([asdict(extraction._extract_page(page, document_id)) for page in pdf.pages])


def test_native_page_production_keeps_mixed_form_source_order(
    native, native_content_pdf: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assemble = native.assemble_page_glyphs
    calls = []

    def observe(*args):
        result = assemble(*args)
        assert result is not None
        calls.append((len(result[0]), [type(item).__name__ for item in result[1]]))
        return result

    monkeypatch.setattr(native, "assemble_page_glyphs", observe)
    document = extract_pdf(native_content_pdf)
    assert [count for count, _ in calls] == [len(page.fragments) for page in document.pages]
    assert "LTImage" in calls[0][1] and "LTLine" in calls[1][1]
    assert dumps([asdict(page) for page in document.pages]) == _stock_json(native_content_pdf, document.id)
    monkeypatch.setattr(extraction, "_USE_NATIVE_PAGE_PRODUCTION", False)
    calls.clear()
    assert extract_pdf(native_content_pdf) == document
    assert not calls


@pytest.fixture
def two_forms_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "forms.pdf"
    canvas = Canvas(str(path), invariant=1)
    canvas.beginForm("nested")
    canvas.drawString(1, 30, "AB")
    canvas.endForm()
    canvas.beginForm("first")
    canvas.doForm("nested")
    canvas.drawString(5, 40, "XY")
    canvas.endForm()
    canvas.beginForm("second")
    canvas.drawString(10, 50, "CD")
    canvas.endForm()
    canvas.doForm("first")
    canvas.doForm("second")
    canvas.showPage()
    canvas.save()
    return path


@pytest.mark.parametrize(("change", "expected", "events"), [
    ("render", "YXABDC", ["replacement"] * 3),
    ("child", "BAXYDC", ["children", "replacement", "replacement"]),
])
def test_native_page_production_uses_live_form_walker(
    native, two_forms_pdf: Path, monkeypatch: pytest.MonkeyPatch, change, expected, events,
) -> None:
    from pdfgyeol import _native_extraction

    device = _native_extraction.NativePageAggregator
    end_page, walk = device.end_page, extraction._layout_leaves
    observed = []

    def replacement(items):
        observed.append("replacement")
        yield from reversed(list(walk(items)))

    class Children(list):
        def __iter__(self):
            observed.append("children")
            monkeypatch.setattr(extraction, "_layout_leaves", replacement)
            return super().__iter__()

    def end_and_replace(self, page):
        observed.append("end_page")
        end_page(self, page)
        if change == "render":
            monkeypatch.setattr(extraction, "_layout_leaves", replacement)
        else:
            figure = next(item for item in self.get_result() if isinstance(item, LTFigure))
            figure._objs = Children(figure._objs)

    monkeypatch.setattr(device, "end_page", end_and_replace)
    document = parse_pdf(two_forms_pdf, decision_config=DecisionConfig(enabled=False))
    fragments = document.pages[0].source.fragments
    assert "".join(fragment.text for fragment in fragments) == expected
    assert [fragment.source_index for fragment in fragments] == list(range(len(expected)))
    assert observed == ["end_page", *events]


@pytest.mark.parametrize("error_type", [StopIteration, ValueError])
def test_native_page_production_preserves_generator_errors(
    native, two_forms_pdf: Path, monkeypatch: pytest.MonkeyPatch, error_type,
) -> None:
    from pdfgyeol import _native_extraction

    device = _native_extraction.NativePageAggregator
    end_page = device.end_page
    error = error_type("Form children")
    events = []

    class ObservedFigure(LTFigure):
        def __getattribute__(self, name):
            if name == "_objs":
                events.append("children")
                raise error
            return super().__getattribute__(name)

    def end_and_replace(self, page):
        events.append("end_page")
        end_page(self, page)
        figure = next(item for item in self.get_result() if isinstance(item, LTFigure))
        figure.__class__ = ObservedFigure

    monkeypatch.setattr(device, "end_page", end_and_replace)
    expected = RuntimeError if error_type is StopIteration else error_type
    with pytest.raises(expected) as caught:
        parse_pdf(two_forms_pdf, decision_config=DecisionConfig(enabled=False))
    original = caught.value.__cause__ if error_type is StopIteration else caught.value
    assert original is error
    assert events == ["end_page", "children"]


@pytest.mark.parametrize("override", ["initializer", "glyph_descriptor"])
def test_native_page_production_defers_hooks_installed_by_the_device(
    native, native_content_pdf: Path, monkeypatch: pytest.MonkeyPatch, override: str,
) -> None:
    from pdfgyeol import _native_extraction

    device = _native_extraction.NativePageAggregator
    end_page = device.end_page
    stop = ValueError("live source projection hook")
    calls = []

    def fail(*args):
        calls.append("source")
        raise stop

    def end_and_install(self, page):
        calls.append("end_page")
        end_page(self, page)
        if override == "initializer":
            monkeypatch.setattr(extraction.TextStyle, "__init__", fail)
        else:
            monkeypatch.setattr(LTChar, "fontname", property(fail), raising=False)

    def unexpected(*args):
        raise AssertionError("page assembly after a live source hook")

    monkeypatch.setattr(device, "end_page", end_and_install)
    monkeypatch.setattr(native, "assemble_page_glyphs", unexpected)
    with pytest.raises(ValueError) as caught:
        extract_pdf(native_content_pdf)
    assert caught.value is stop
    assert calls == ["end_page", "source"]


def test_batches_preserve_order_without_projected_character_dictionaries(
    native, native_content_pdf: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(extraction, "_GLYPH_BATCH", 2)
    assemble = native.assemble_glyphs
    project = extraction._NativePage.process_object
    batches = []

    def track(chars, page_id, number, start, *args):
        records = assemble(chars, page_id, number, start, *args)
        assert records is not None
        batches.append((number, start, len(records)))
        return records

    def noncharacters_only(self, obj):
        assert not isinstance(obj, LTChar)
        return project(self, obj)

    monkeypatch.setattr(native, "assemble_glyphs", track)
    monkeypatch.setattr(extraction._NativePage, "process_object", noncharacters_only)
    doc = extract_pdf(native_content_pdf)
    assert dumps([asdict(page) for page in doc.pages]) == _stock_json(native_content_pdf, doc.id)
    for page in doc.pages:
        offsets = range(0, len(page.fragments), 2)
        assert [(start, count) for num, start, count in batches if num == page.page_number] == [
            (start, min(2, len(page.fragments) - start)) for start in offsets
        ]


@pytest.mark.parametrize("rotation", [90])
def test_late_decline_replays_page_and_unicode_normalization_uses_stock(
    native, projection_pdf: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(extraction, "_GLYPH_BATCH", 2)
    assemble = native.assemble_glyphs
    results = []

    def track(*args):
        records = assemble(*args)
        results.append(records is not None)
        return records

    monkeypatch.setattr(native, "assemble_glyphs", track)
    doc = extract_pdf(projection_pdf)
    assert results == [True, True, False]  # Last glyph has a byte-encoded font name.
    assert dumps([asdict(page) for page in doc.pages]) == _stock_json(projection_pdf, doc.id)
    results.clear()
    with pdfplumber.open(projection_pdf, unicode_norm="NFKC") as pdf:
        stock = pdf.pages[0]
        page = extraction._NativePage(pdf, stock.page_obj, stock.page_number)
        normal = extraction._extract_page(page, doc.id)
        assert normal.fragments[0].text == "fi"
        assert dumps(asdict(normal)) == dumps(asdict(extraction._extract_page(stock, doc.id)))
    assert not results


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_accepted_batch_preserves_transformed_patterned_glyphs(native, projection_pdf: Path) -> None:
    with pdfplumber.open(projection_pdf) as pdf:
        stock = pdf.pages[0]
        old = extraction._extract_page(stock, "document")
        glyphs = [item for item in extraction._layout_leaves(stock.layout._objs) if type(item) is LTChar]
        # The first four glyphs cover the patterned text and nested Forms.
        records = native.assemble_glyphs(
            glyphs[:4], old.id, old.page_number, 0, (*stock.mediabox[:2], stock.height, *stock.bbox[:2]),
            (extraction.BBox, extraction.TextStyle, extraction.TextFragment, extraction.PatternColor),
        )
        assert records is not None
        assert dumps([asdict(record) for record in records]) == dumps(
            [asdict(record) for record in old.fragments[:4]],
        )


def test_batch_reuses_only_exact_colors_and_keeps_live_constructor_calls(
    native, native_content_pdf: Path,
) -> None:
    with pdfplumber.open(native_content_pdf) as pdf:
        page = pdf.pages[0]
        glyphs = [item for item in extraction._layout_leaves(page.layout._objs) if type(item) is LTChar][:4]
        assert len(glyphs) == 4
        for glyph in glyphs:
            glyph.graphicstate = glyph.graphicstate.copy()
        shared = (-0.0, .25, .5)
        replacement = (.5, .25, 0.0)
        for glyph in glyphs:
            glyph.graphicstate.scolor = shared
            glyph.graphicstate.ncolor = ("P",)

        pattern_calls = []
        strokes = []

        def pattern(name, *components):
            pattern_calls.append((name, components))
            return extraction.PatternColor(name, *components)

        def style(font, size, upright, stroke, fill):
            strokes.append(stroke)
            if len(strokes) == 2:
                glyphs[2].graphicstate.scolor = replacement
            return extraction.TextStyle(font, size, upright, stroke, fill)

        records = native.assemble_glyphs(
            glyphs, "päge", 1, 99_999_998, (*page.mediabox[:2], page.height, *page.bbox[:2]),
            (extraction.BBox, style, extraction.TextFragment, pattern),
        )
        assert records is not None
        assert len(strokes) == 4
        assert strokes[0] is shared and strokes[1] is shared and strokes[3] is shared
        assert strokes[2] is replacement
        assert pattern_calls == [("P", ())] * 4
        assert records[0].style.stroking_color[0].hex() == "-0x0.0p+0"
        assert [record.id for record in records] == [
            "päge:c99999998", "päge:c99999999", "päge:c100000000", "päge:c100000001",
        ]
