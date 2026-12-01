"""Differentials for direct closed rectangle painting in the public extractor."""

import builtins
import sys
from importlib.metadata import version
from types import CodeType

import pytest
from pdfminer import converter
from pdfminer.layout import LTPage, LTRect
from pdfminer.pdfinterp import PDFGraphicState, PDFResourceManager

from pdfgyeol import extract_pdf
from test_extraction import pdf_stream, write_pdf
from test_native_vectors import _typed


@pytest.fixture
def paint():
    if (version("pdfplumber"), version("pdfminer.six")) != ("0.11.11", "20260107"):
        pytest.skip("native PDF extraction requires the audited dependencies")
    pytest.importorskip("pdfgyeol._native")
    from pdfgyeol import _native_extraction, _rect_paint

    return _native_extraction, _rect_paint


def _device(nx, matrix):
    device = nx.NativePageAggregator(PDFResourceManager())
    device.set_ctm(matrix)
    device.cur_item = LTPage(1, (0, 0, 200, 200))
    device.cur_mcid, device.cur_tag = 3, "Square"
    return device


def _closed(duplicate=False):
    path = [("m", 0.0, -0.0), ("l", 8.0, 0.0), ("l", 8.0, 6.0), ("l", 0.0, 6.0)]
    if duplicate:
        path.append(("l", -0.0, 0.0))
    return [*path, ("h",)]


@pytest.mark.parametrize("matrix", [
    (-1, -0.0, -0.0, -1, -0.0, -0.0),
    (0, -1, 1, 0, -15, -20),
    (1, 0, 0, 1, 15, 20),
    (0, 1, -1, 0, 100, -20),
])
@pytest.mark.parametrize("duplicate", [False, True])
def test_closed_rectangle_preserves_stock_values_and_signed_zero(paint, matrix, duplicate, monkeypatch):
    nx, kernel = paint
    path = _closed(duplicate)
    gstate = PDFGraphicState()
    gstate.linewidth, gstate.dash = 0.75, ([3.0, 2.0], 1)
    gstate.scolor, gstate.ncolor = (0.1, 0.2, 0.3), 0.4

    fast = _device(nx, matrix)
    assert kernel.prepare_rectangle(fast, path) is not None
    fast.paint_path(gstate, True, True, True, path)

    stock = _device(nx, matrix)
    monkeypatch.setattr(nx, "_USE_NATIVE_CLOSED_RECT", False)
    stock.paint_path(gstate, True, True, True, path)
    assert type(fast.cur_item._objs[0]) is type(stock.cur_item._objs[0]) is LTRect
    assert _typed(fast.cur_item._objs[0].__dict__) == _typed(stock.cur_item._objs[0].__dict__)
    assert len(fast.cur_item._objs[0].original_path) == len(path)
    assert fast.cur_item._objs[0].mcid == 3


def test_public_rectangle_paint_in_nested_form(paint, tmp_path, monkeypatch):
    nx, kernel = paint
    pdf = tmp_path / "direct-rect.pdf"
    form = b"/Type /XObject /Subtype /Form /BBox [0 0 100 100] "
    write_pdf(pdf, [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [-10 -20 200 180] /Rotate 90 "
        b"/Resources << /XObject << /Outer 5 0 R >> >> /Contents 4 0 R >>",
        pdf_stream(b"[3 2] 1 d 0.5 w .1 .2 .3 RG .4 g /Span << /MCID 3 >> BDC "
                   b"1 2 13 14 re B /Outer Do EMC "
                   b"q 1 .25 .5 1 0 0 cm 0 0 5 6 re S Q "
                   b"4 5 0 6 re S 10 20 5 6 re 33 44 5 6 re S"),
        pdf_stream(b"q 1 0 0 1 8 6 cm /Inner Do Q",
                   form + b"/Resources << /XObject << /Inner 6 0 R >> >>"),
        pdf_stream(b"/P << /MCID 7 >> BDC 0 0 m 5 0 l 5 6 l 0 6 l 0 0 l h B EMC",
                   form + b"/Matrix [1.125 0 0 1.25 12 24]"),
    ])
    counts = []
    real = kernel.closed_rectangle

    def counted(matrix, path):
        plan = real(matrix, path)
        counts.append((len(path), plan is not None))
        return plan

    monkeypatch.setattr(kernel, "closed_rectangle", counted)
    observed = extract_pdf(pdf)
    assert [length for length, accepted in counts if accepted] == [5, 6]
    assert sum(not accepted for _, accepted in counts) == 2
    monkeypatch.setattr(nx, "_USE_NATIVE_CLOSED_RECT", False)
    assert extract_pdf(pdf) == observed


def test_closed_rectangle_keeps_live_graphics_add_and_tag_order(paint, monkeypatch):
    nx, kernel = paint
    records = []
    path = _closed(duplicate=True)
    calls = []
    original = kernel.closed_rectangle

    def planned(matrix, path):
        result = original(matrix, path)
        assert result is not None
        calls.append(path)
        return result

    def observe(name, value):
        records.append(name)
        return value

    class State:
        linewidth = property(lambda _: observe("width", 2.5))
        scolor = property(lambda _: observe("stroke", (0.1, 0.2, 0.3)))
        ncolor = property(lambda _: observe("fill", 0.5))
        dash = property(lambda _: observe("dash", ([3.0], 1.0)))

    class Container(LTPage):
        def add(self, item):
            records.append("add")
            super().add(item)
            device.cur_mcid = 42

    monkeypatch.setattr(kernel, "closed_rectangle", planned)
    results = []
    for enabled in (False, True):
        device = _device(nx, (1, 0, 0, 1, 0, 0))
        device.cur_item = Container(1, (0, 0, 200, 200))
        stock_tag = device.tag_cur_item
        device.tag_cur_item = lambda: (records.append("tag"), stock_tag())
        monkeypatch.setattr(nx, "_USE_NATIVE_CLOSED_RECT", enabled)
        records.clear()
        device.paint_path(State(), True, True, False, path)
        assert records == ["width", "stroke", "fill", "dash", "add", "tag"]
        assert device.cur_item._objs[0].mcid == 42
        results.append(_typed(device.cur_item._objs[0].__dict__))
    assert results[0] == results[1]
    assert calls == [path]


def test_closed_rectangle_rejects_user_class_binding_without_equality(paint, monkeypatch):
    nx, _ = paint

    class Replacement:
        def __eq__(self, other):
            raise AssertionError("stock paint never compares this binding")

    monkeypatch.setattr(converter, "PDFPageAggregator", Replacement())
    device = _device(nx, (1, 0, 0, 1, 0, 0))
    device.paint_path(PDFGraphicState(), True, False, False, _closed())
    assert type(device.cur_item._objs[0]) is LTRect


@pytest.mark.parametrize("hook", ["matrix", "parent", "factory", "ctm", "number", "same-function-code"])
def test_closed_rectangle_defers_before_observable_hook(paint, hook, monkeypatch):
    nx, kernel = paint
    stop = LookupError(hook)
    events = []
    path = _closed()
    state = PDFGraphicState()
    device = _device(nx, (1, 0, 0, 1, 0, 0))

    def raising(*_args):
        events.append(device._stock_painting)
        raise stop

    if hook == "matrix":
        monkeypatch.setattr(converter, "apply_matrix_pt", raising)
    elif hook == "parent":
        monkeypatch.setattr(converter.PDFLayoutAnalyzer, "paint_path", raising)
    elif hook == "factory":
        monkeypatch.setattr(converter, "LTRect", raising)
    elif hook == "ctm":
        monkeypatch.setattr(nx.NativePageAggregator, "ctm", property(raising), raising=False)
    elif hook == "number":
        class Number(float):
            def __rmul__(self, other):
                return raising(other)

        path[0] = ("m", Number(0.0), 0.0)
    else:
        def altered(m, v):
            return _rect_test_raise(m, v)

        monkeypatch.setattr(converter.apply_matrix_pt, "__code__", altered.__code__)
        monkeypatch.setitem(converter.apply_matrix_pt.__globals__, "_rect_test_raise", raising)

    for enabled in (False, True):
        monkeypatch.setattr(nx, "_USE_NATIVE_CLOSED_RECT", enabled)
        events.clear()
        with pytest.raises(LookupError) as observed:
            device.paint_path(state, True, True, True, path)
        assert observed.value is stop
        assert events == [True]
        assert len(device.cur_item._objs) == 0
        assert device._stock_painting is False


@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("name", ["all", "sorted", "repr", "zip", "type"])
def test_closed_rectangle_does_not_call_extra_builtins(paint, monkeypatch, name, warm):
    nx, kernel = paint
    device = _device(nx, (1, 0, 0, 1, 0, 0))
    state, path = PDFGraphicState(), _closed()
    monkeypatch.setattr(kernel, "_codes", ())
    if warm:
        assert kernel.prepare_rectangle(device, path) is not None
    original = getattr(builtins, name)
    calls = []
    results = []
    for enabled in (False, True):
        monkeypatch.setattr(nx, "_USE_NATIVE_CLOSED_RECT", enabled)
        calls.clear()

        def replacement(*args, **kwargs):
            calls.append((args, kwargs))
            return original(*args, **kwargs)

        # Restore type immediately so pytest and the comparison use stock builtins.
        with monkeypatch.context() as patch:
            patch.setattr(builtins, name, replacement)
            device.paint_path(state, True, False, False, path)
        results.append(([len(args) for args, _ in calls], _typed(device.cur_item._objs[-1].__dict__)))
    assert results[0] == results[1]


@pytest.mark.parametrize("name", ["type", "len"])
def test_closed_rectangle_does_not_speculate_on_replaced_path_checks(paint, monkeypatch, name):
    nx, _ = paint
    lookups = []

    class Path(list):
        def __getitem__(self, index):
            lookups.append(index)
            return super().__getitem__(index)

    path = Path(_closed()) if name == "type" else []
    original = getattr(builtins, name)
    replacement = list if name == "type" else 5
    state = PDFGraphicState()
    results = []
    for enabled in (False, True):
        monkeypatch.setattr(nx, "_USE_NATIVE_CLOSED_RECT", enabled)
        device = _device(nx, (1, 0, 0, 1, 0, 0))
        lookups.clear()
        with monkeypatch.context() as patch:
            patch.setattr(builtins, name, lambda *args: replacement if args.__len__() == 1 and args[0] is path
                          else original(*args))
            device.paint_path(state, True, False, False, path)
        results.append((list(lookups), _typed([obj.__dict__ for obj in device.cur_item._objs])))
    assert results[0] == results[1]


@pytest.mark.parametrize("kind", ["trace", "profile", "monitoring"])
@pytest.mark.parametrize("raises", [False, True])
def test_closed_rectangle_defers_before_observing_stock_paint(paint, monkeypatch, kind, raises):
    nx, kernel = paint
    device = _device(nx, (1, 0, 0, 1, 0, 0))
    state, path = PDFGraphicState(), _closed()
    # Warm admission first, then observe the exact code that native skips.
    assert kernel.prepare_rectangle(device, path) is not None
    target = converter.PDFLayoutAnalyzer.paint_path.__code__
    stop = LookupError(kind)
    observed = []

    def callback(code, _offset):
        observed.append(code)
        if raises:
            raise stop

    def watch(frame, event, _arg):
        if frame.f_code is target and event == "call":
            callback(target, 0)

    def unexpected(*_args):
        pytest.fail("native geometry ran while stock paint was observed")

    monkeypatch.setattr(kernel, "closed_rectangle", unexpected)
    monitoring = getattr(sys, "monitoring", None)
    if kind == "monitoring":
        if monitoring is None:
            pytest.skip("requires CPython code-local monitoring")
        event = monitoring.events.PY_START
        tool = 4
        monitoring.use_tool_id(tool, "pdfgyeol test")
        monitoring.register_callback(tool, event, callback)
        monitoring.set_local_events(tool, target, event)
    elif kind == "trace":
        sys.settrace(watch)
    else:
        sys.setprofile(watch)
    failure = None
    try:
        for _ in range(3):
            device.paint_path(state, True, True, False, path)
    except LookupError as error:
        failure = error
    finally:
        if kind == "monitoring":
            monitoring.set_local_events(tool, target, 0)
            monitoring.register_callback(tool, event, None)
            monitoring.free_tool_id(tool)
        elif kind == "trace":
            sys.settrace(None)
        else:
            sys.setprofile(None)
    assert failure is (stop if raises else None)
    assert observed == [target] * (1 if raises else 3)
    assert len(device.cur_item._objs) == (0 if raises else 3)


@pytest.mark.parametrize("change_code", [False, True])
@pytest.mark.parametrize("raises", [False, True])
def test_closed_rectangle_observes_live_nested_code(paint, monkeypatch, change_code, raises):
    nx, kernel = paint
    monitoring = getattr(sys, "monitoring", None)
    if monitoring is None:
        pytest.skip("requires CPython code-local monitoring")
    device = _device(nx, (1, 0, 0, 1, 0, 0))
    state, path = PDFGraphicState(), _closed()
    stock = converter.PDFLayoutAnalyzer.paint_path
    original = stock.__code__
    calls = []
    real = kernel.closed_rectangle

    def counted(*args):
        calls.append(args)
        return real(*args)

    monkeypatch.setattr(kernel, "closed_rectangle", counted)
    device.paint_path(state, True, True, False, path)
    assert len(calls) == 1
    current = original
    if change_code:
        current = original.replace(co_consts=tuple(
            c.replace() if type(c) is CodeType else c for c in original.co_consts
        ))
        monkeypatch.setattr(stock, "__code__", current)
    target = next(c for c in current.co_consts if type(c) is CodeType and c.co_name == "<genexpr>")
    stop = LookupError("nested paint")
    seen = []

    def callback(code, _offset):
        seen.append(code)
        if raises:
            raise stop

    tool, event = 4, monitoring.events.PY_START
    monitoring.use_tool_id(tool, "pdfgyeol test")
    monitoring.register_callback(tool, event, callback)
    monitoring.set_local_events(tool, target, event)
    try:
        if raises:
            with pytest.raises(LookupError) as error:
                device.paint_path(state, True, True, False, path)
            assert error.value is stop
        else:
            device.paint_path(state, True, True, False, path)
        assert seen == [target]
        assert len(calls) == 1
    finally:
        monitoring.set_local_events(tool, target, 0)
        monitoring.register_callback(tool, event, None)
        monitoring.free_tool_id(tool)
    device.paint_path(state, True, True, False, path)
    assert len(calls) == 2
    assert len(device.cur_item._objs) == (2 if raises else 3)


@pytest.mark.parametrize("warm", [False, True])
def test_closed_rectangle_rejects_heap_type_before_comparing_module(paint, monkeypatch, warm):
    nx, kernel = paint
    device = _device(nx, (1, 0, 0, 1, 0, 0))
    path = _closed()
    monkeypatch.setattr(kernel, "_codes", ())
    if warm:
        assert kernel.prepare_rectangle(device, path) is not None

    class ObservedModule:
        def __eq__(self, other):
            pytest.fail("stock paint never compares zip class metadata")

    class AlternateZip(zip):
        __module__ = ObservedModule()

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "zip", AlternateZip)
        device.paint_path(PDFGraphicState(), True, False, False, path)
    assert len(device.cur_item._objs) == 1
    assert type(device.cur_item._objs[0]) is LTRect
