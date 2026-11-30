"""Observe the public layout boundary through ordinary PDFs."""

from subprocess import run
import sys

import pytest
from reportlab.pdfgen.canvas import Canvas

from pdfgyeol import _native_layout, api, layout, parse_pdf
from pdfgyeol.layout_models import LayoutConfig
from pdfgyeol.models import BBox, Page


def _pdf(path, pages):
    canvas = Canvas(str(path), pagesize=(180, 180), invariant=1)
    for _ in range(pages):
        canvas.drawString(22, 135, "North West")
        canvas.drawString(22, 110, "East")
        canvas.showPage()
    canvas.save()


def test_public_layout_uses_the_api_binding_for_each_page(tmp_path, monkeypatch):
    path = tmp_path / "two-pages.pdf"
    _pdf(path, 2)
    with monkeypatch.context() as hooks:
        hooks.setattr(_native_layout, "_prepare_line_page", None)
        expected = parse_pdf(path)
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
    assert parse_pdf(path) == expected
    monkeypatch.setattr(api, "infer_page", first)
    with pytest.raises(RuntimeError) as caught:
        parse_pdf(path, layout_config=LayoutConfig())
    assert caught.value is stopped and calls == [1, 2]


@pytest.mark.parametrize("vector_accessor", [True, False])
def test_bbox_change_after_layout_starts_uses_live_geometry(tmp_path, monkeypatch, vector_accessor):
    path = tmp_path / "live-bbox.pdf"
    _pdf(path, 1)
    top_slot, vector_slot, edges = BBox.top, Page.vectors, layout._edges

    def run(enabled):
        with monkeypatch.context() as hooks:
            if not enabled:
                hooks.setattr(_native_layout, "_prepare_line_page", None)
            extract = api.extract_pdf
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

            hooks.setattr(api, "extract_pdf", before_layout)
            result = parse_pdf(path)
            assert len(result.pages[0].layout.lines) == 3
            return result.to_json(indent=None), observations

    assert run(False) == run(True)


@pytest.mark.parametrize("dependency", ["floor", "median", "both", "same-median-object"])
def test_dependencies_replaced_before_import_skip_native_page(tmp_path, dependency):
    path = tmp_path / "columns.pdf"
    canvas = Canvas(str(path), pagesize=(180, 180), invariant=1)
    canvas.drawString(22, 130, "Left")
    canvas.drawString(104, 130, "Right")
    canvas.save()
    script = """
import math
import statistics
import sys
from functools import wraps

which, path = sys.argv[1:]
seen = []
stop = RuntimeError("layout dependency")
floor = math.floor
median = statistics.median

@wraps(floor)
def outside_floor(value):
    if sys._getframe(1).f_globals.get("__name__") == "pdfgyeol.layout":
        seen.append("floor")
        raise stop
    return floor(value)

@wraps(median)
def outside_median(values):
    if sys._getframe(1).f_code.co_name == "_line_groups":
        seen.append("median")
        raise stop
    return median(values)

if which in ("floor", "both"):
    math.floor = outside_floor
if which in ("median", "both"):
    statistics.median = outside_median
if which == "same-median-object":
    def stop_median(data):
        raise _pdfgyeol_test_stop
    statistics._pdfgyeol_test_stop = stop
    statistics.median.__code__ = stop_median.__code__

from pdfgyeol import _native_layout, parse_pdf

def prepare(*args):
    raise AssertionError("declined page must not prepare native geometry")

if _native_layout._prepare_line_page is not None:
    _native_layout._prepare_line_page = prepare
try:
    parse_pdf(path)
except RuntimeError as error:
    assert error is stop
else:
    raise AssertionError("the original exception was skipped")
assert seen == ([] if which == "same-median-object" else
                ["median" if which == "median" else "floor"])
"""
    run_process = run([sys.executable, "-Bs", "-c", script, dependency, str(path)],
                      capture_output=True, text=True)
    assert run_process.returncode == 0, run_process.stderr


def test_cached_median_binding_checks_current_code_before_preparing(tmp_path, monkeypatch):
    path = tmp_path / "one-page.pdf"
    _pdf(path, 1)
    parse_pdf(path)
    median = layout.median
    stop = RuntimeError("median body replaced")

    def replacement(data):
        raise _pdfgyeol_test_stop

    def prepare(*args):
        pytest.fail("declined page must not prepare native geometry")

    monkeypatch.setitem(median.__globals__, "_pdfgyeol_test_stop", stop)
    monkeypatch.setattr(median, "__code__", replacement.__code__)
    if _native_layout._prepare_line_page is not None:
        monkeypatch.setattr(_native_layout, "_prepare_line_page", prepare)
    with pytest.raises(RuntimeError) as caught:
        parse_pdf(path)
    assert caught.value is stop


@pytest.mark.parametrize("lookup", ["getattr", "vars"])
def test_median_admission_does_not_call_global_metadata_lookup(tmp_path, lookup):
    path = tmp_path / "one-page.pdf"
    _pdf(path, 1)
    script = """
import builtins
import statistics
import sys

lookup, path = sys.argv[1:]
median = statistics.median
original = builtins.__dict__[lookup]
events = []

def observe(*args):
    if ((lookup == "getattr" and len(args) > 1 and args[0] is median
         and args[1] == "__builtins__")
            or (lookup == "vars" and args and args[0] is statistics)):
        events.append(lookup)
        raise RuntimeError("extra metadata lookup")
    if lookup == "vars" and not args:
        return sys._getframe(1).f_locals
    return original(*args)

builtins.__dict__[lookup] = observe
try:
    from pdfgyeol import parse_pdf
    result = parse_pdf(path)
finally:
    builtins.__dict__[lookup] = original
assert not events
assert result == parse_pdf(path)
"""
    process = run([sys.executable, "-Bs", "-c", script, lookup, str(path)],
                  capture_output=True, text=True)
    assert process.returncode == 0, process.stderr


@pytest.mark.parametrize("shape", ["global", "argument", "positional"])
def test_median_with_equal_instructions_can_still_require_python(tmp_path, monkeypatch, shape):
    path = tmp_path / "one-page.pdf"
    _pdf(path, 1)
    original = parse_pdf(path)
    median = layout.median
    code = median.__code__
    if shape == "global":
        monkeypatch.setitem(median.__globals__, "_test_size", len)
        replacement = code.replace(co_names=("sorted", "_test_size", "StatisticsError"))
    elif shape == "argument":
        replacement = code.replace(co_varnames=("values", "n", "i"))
    else:
        replacement = code.replace(co_posonlyargcount=1)
    assert replacement.co_code == code.co_code

    def prepare(*args):
        pytest.fail("declined page must not prepare native geometry")

    monkeypatch.setattr(median, "__code__", replacement)
    if _native_layout._prepare_line_page is not None:
        monkeypatch.setattr(_native_layout, "_prepare_line_page", prepare)
    assert parse_pdf(path) == original
