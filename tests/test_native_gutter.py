"""Differential coverage for the private cut selection boundary."""

import sys
from math import inf, nextafter
from random import Random
from struct import pack
from subprocess import run

import pytest

from pdfgyeol import _native_layout, layout
from pdfgyeol.layout_models import LayoutConfig
from pdfgyeol.models import BBox

native = pytest.importorskip("pdfgyeol._native")


def items(rows):
    return [layout._Item(str(i), BBox(x, y, right, bottom), size)
            for i, (x, y, right, bottom, size) in enumerate(rows)]


def stamp(value):
    return None if value is None else (type(value), pack(">d", value))


def test_gutter_numeric_kernel_matches_stock_ties_and_stride():
    config = LayoutConfig()
    rng = Random(83121)
    symmetry = [(x, y, x + 20, y + 6, 8) for x in (0, 40, 80) for y in (0, 12, 24)]
    weighted = [(0, 0, 20, 30, 0), (80, 0, 100, 30, 0)]
    assert layout._gutter(items(symmetry), config) == 30
    assert layout._gutter(items(weighted), config) == 50
    samples = [[], [weighted[0]], symmetry, weighted]
    for count in (800, 1400):
        samples.append([(i, 0, i + 0.25, 10, 0) for i in range(count)])
    for _ in range(300):
        rows = []
        for _ in range(rng.randrange(2, 40)):
            x = rng.choice([0., -0., 1, 20, 30, 40, 50, nextafter(50., inf), 60, 70, 80, 100])
            y = rng.randrange(0, 20)
            rows.append((x, y, x + rng.choice([0, 2, 4, 10, 20]), y + 10, rng.choice([0, 2, 8.])))
        samples.append(rows)
    for rows in samples:
        lines = items(rows)
        config = LayoutConfig(minimum_column_lines=rng.randrange(1, 5))
        accepted = native.gutter_cut(lines, config.minimum_column_lines, layout._Item, BBox)
        assert accepted is not None
        assert stamp(accepted[0]) == stamp(layout._gutter(lines, config))


def test_gutter_uses_configured_cut_on_recursive_stock_order(monkeypatch):
    config = LayoutConfig()
    lines = items([(x, y, x + 20, y + 6, 8) for x in (0, 40, 80) for y in (0, 12, 24)])
    expected_choices = []
    expected = layout._order(lines, config, expected_choices)
    seen = []
    cut = _native_layout._gutter_cut

    def observe(*args):
        result = cut(*args)
        seen.append(result)
        return result

    monkeypatch.setattr(_native_layout, "_gutter_cut", observe)
    choices = []
    assert layout._order(lines, config, choices, find_gutter=_native_layout._native_gutter) == expected
    assert choices == expected_choices
    assert (30.0,) in seen and (None,) in seen


def test_gutter_declines_before_observable_size_access(monkeypatch):
    config = LayoutConfig()
    lines = items([(0, 0, 20, 30, 0), (80, 0, 100, 30, 0)])
    sentinel = RuntimeError("size observed")
    calls = []

    def size(item):
        calls.append(item.id)
        raise sentinel

    def cut(*args):
        pytest.fail("an observable accessor must use Python")

    monkeypatch.setattr(layout._Item, "size", property(size))
    monkeypatch.setattr(_native_layout, "_gutter_cut", cut)
    with pytest.raises(RuntimeError) as caught:
        _native_layout._native_gutter(lines, config)
    assert caught.value is sentinel and calls == ["0"]


def test_gutter_distinguishes_reject_from_supported_no_cut():
    assert native.gutter_cut(items([(0, 0, 20, 10, 0)] * 2), 3, layout._Item, BBox) == (None,)
    assert native.gutter_cut(items([(0, 0, inf, 10, 0)] * 2), 3, layout._Item, BBox) is None


def test_gutter_uses_definition_site_fields_after_late_import():
    script = """
import sys
from pdfgyeol import layout
from pdfgyeol.models import BBox

assert "pdfgyeol._native_layout" not in sys.modules
config = layout.LayoutConfig()
left = layout._Item("first", BBox(0, 0, 20, 30))
right = layout._Item("second", BBox(80, 0, 100, 30))
sentinel = RuntimeError("observe gutter")
events = []

def stop_ctor(*args):
    raise sentinel

def stop_size(item):
    events.append(item.id)
    raise sentinel

original = BBox.__init__
BBox.__init__ = stop_ctor
from pdfgyeol import _native_layout

def cut_raises(expected):
    try:
        _native_layout._native_gutter([left, right], config)
    except RuntimeError as error:
        assert error is sentinel and events == expected
    else:
        raise AssertionError("original exception lost")

cut_raises([])
BBox.__init__ = original
layout._Item.size = property(stop_size)
from importlib import reload
reload(_native_layout)
assert _native_layout._native_gutter([left, left], config) is None
assert events == []
cut_raises(["first"])
"""
    run([sys.executable, "-B", "-c", script], check=True)
