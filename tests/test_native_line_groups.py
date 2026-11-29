"""Native line choices preserve the stable Python grouping and original records."""

from dataclasses import replace

import pytest

from pdfgyeol import _native_layout, _page_form, layout
from pdfgyeol.layout_models import LayoutConfig
from pdfgyeol.models import BBox, Page, PageKind, TextFragment, TextStyle

native = pytest.importorskip("pdfgyeol._native")


def text(name, index, x0, top, x1, bottom, *, upright=True, size=3):
    return TextFragment(name, "page", 1, index, name, BBox(x0, top, x1, bottom),
                        TextStyle("Helvetica", size, upright, None, None), (1, 0, 0, 1, 0, 0), 0)


def prepare(items):
    return native.prepare_line_page(tuple(items), 2, (TextFragment, BBox, TextStyle))


def test_bucket_visit_order_negative_floor_and_inclusive_center():
    # Both anchors have the same baseline. The lower bucket wins even
    # though that anchor formed its group after the first.
    earlier = text("early", 0, 0, -10, 1, -2)
    lower = text("lower", 1, 1, -10, 2, -10)
    space = text(" ", 2, 2, -10, 3, -6)
    tilted = text("tilted", 3, 3, -10, 4, -6, upright=False)
    items = [earlier, lower, space, tilted]
    kernel = prepare(items)
    groups = kernel.groups(items)
    assert groups == [[0], [1, 2], [3]]
    assert [[items[i] for i in group] for group in groups] == layout._line_groups(items, LayoutConfig())

    # A center just below zero must have a negative bucket, with -1
    # visited before the positive neighbor for this tied baseline.
    upper = text("upper", 0, 0, -4, 1, 7)
    lower = text("lower", 1, 1, -4, 2, 1)
    middle = text("middle", 2, 2, -4, 3, 3.5)
    items = [upper, lower, middle]
    assert prepare(items).groups(items) == [[0], [1, 2]]


def test_duplicates_overlap_gap_equality_and_original_subset_order():
    outer = text("outer", 0, -0.0, 20, 40, 22)
    duplicate = text("duplicate", 0, 0.0, 20, 2, 22)
    equality = text("equal gap", 2, 48, 20, 50, 22)
    separated = text("over gap", 2, 58.01, 20, 60, 22)
    page = [outer, duplicate, equality, separated]
    subset = [duplicate, outer, equality, separated]
    prepared = prepare(page)
    groups = prepared.groups(subset)
    assert groups == [[0, 1, 2], [3]]
    wrapped = _native_layout._Groups(prepared, tuple(page), 2)
    visited = []

    def once():
        for fragment in subset:
            visited.append(fragment.id)
            yield fragment

    projected = wrapped(once(), LayoutConfig())
    assert visited == [f.id for f in subset]
    assert projected[0][0] is duplicate and projected[0][1] is outer
    assert projected == layout._line_groups(subset, LayoutConfig())


def test_custom_bbox_accessor_uses_stock_once():
    reads = []

    class Observed(BBox):
        def __getattribute__(self, name):
            if name == "top":
                reads.append(name)
            return super().__getattribute__(name)

    fragment = text("A", 0, 10, 20, 11, 22)
    page = Page("page", 1, 100, 100, 0, BBox(0, 0, 100, 100), PageKind.TEXT,
                (replace(fragment, bbox=Observed(10, 20, 11, 22)),), (), ())
    before = layout.infer_page(page), tuple(reads)
    reads.clear()
    assert _native_layout._infer_native(page) == before[0]
    assert tuple(reads) == before[1]


def test_invalid_native_numbers_do_not_consume_a_custom_config():
    fragment = text("A", 0, 10, 20, 11, 22, size=float("inf"))
    assert prepare([fragment]) is None
    assert native.prepare_line_page((fragment,), 0, (TextFragment, BBox, TextStyle)) is None
    page = Page("page", 1, 100, 100, 0, BBox(0, 0, 100, 100), PageKind.TEXT,
                (text("A", 0, 10, 20, 11, 22),), (), ())
    calls = []

    class Observed(LayoutConfig):
        def __getattribute__(self, name):
            if name == "line_tolerance":
                calls.append(name)
            return super().__getattribute__(name)

    config = Observed()
    expected = layout.infer_page(page, config), calls[:]
    calls.clear()
    assert _native_layout._infer_native(page, config) == expected[0]
    assert calls == expected[1]


def test_mixed_invalid_settings_keep_stock_validation_order():
    page = Page("page", 1, 100, 100, 0, BBox(0, 0, 100, 100), PageKind.TEXT, (), (), ())
    config = LayoutConfig(line_tolerance=-1)
    object.__delattr__(config, "ruling_tolerance")
    with pytest.raises(ValueError, match="Layout tolerances"):
        _native_layout._infer_native(page, config)
    for nonfinite in (float("inf"), float("nan")):
        assert _native_layout._native_groups(page, LayoutConfig(ruling_tolerance=nonfinite)) is None


def test_default_config_factory_uses_current_python_binding(monkeypatch):
    page = Page("page", 1, 100, 100, 0, BBox(0, 0, 100, 100), PageKind.TEXT, (), (), ())
    error = RuntimeError("current layout config")

    def reject():
        raise error

    monkeypatch.setattr(layout, "LayoutConfig", reject)
    with pytest.raises(RuntimeError) as caught:
        _native_layout._infer_native(page)
    assert caught.value is error


def test_existing_table_subsets_use_the_same_prepared_page(tmp_path, monkeypatch):
    from reportlab.pdfgen.canvas import Canvas

    path = tmp_path / "layout.pdf"
    canvas = Canvas(str(path), pagesize=(200, 240), invariant=1)
    for x in (20, 65, 180):
        canvas.line(x, 40, x, 160)
    for y in (40, 80, 120, 160):
        canvas.line(20, y, 180, y)
    for i, y in enumerate((130, 90, 50)):
        canvas.drawString(25, y, f"A{i}")
        canvas.drawString(72, y, f"Value {i}")
    canvas.save()
    prior = _page_form._parse_page_form(path)
    calls, prepared = [], []
    original, groups = _native_layout._prepare_line_page, native.LinePage.groups

    def record_prepare(*args):
        result = original(*args)
        prepared.append(result)
        return result

    def record_groups(plan, items):
        result = groups(plan, items)
        calls.append((plan, tuple(items), result))
        return result

    monkeypatch.setattr(_native_layout, "_prepare_line_page", record_prepare)
    monkeypatch.setattr(native.LinePage, "groups", record_groups)
    actual = _native_layout._parse_line_groups(path)
    assert actual == prior and actual.pages[0].layout.tables
    assert len(prepared) == 1 and len(calls) > 1
    for plan, items, indices in calls:
        assert plan is prepared[0]
        got = [[items[i] for i in group] for group in indices]
        assert got == layout._line_groups(items, LayoutConfig())


def test_cell_queries_keep_boundary_positions_duplicates_and_value_equality():
    first = text("first", 0, 0, 0, 0, 0)
    right = text("right", 1, 10, 10, 10, 10)
    label_only = text("label only", 2, 5, 2, 5, 2)
    fragments = (right, first, right, label_only)
    same_label, label = BBox(0, 0, 5, 2), BBox(0, 0, 5, 2)
    neighbors = [same_label, label, BBox(0, 0, 0, 0), BBox(6, 5, 10, 10), BBox(9, 9, 11, 11)]
    kernel = prepare(fragments)
    assert kernel.label_groups(label, BBox) == [[1, 3]]
    assert kernel.neighbor_indices(neighbors, label, BBox) == [0, 1, 2]
    assert kernel.neighbor_indices([same_label, label], label, BBox) == []
    assert kernel.neighbor_indices([BBox(0, 0, float("inf"), 4)], label, BBox) is None


def test_cell_refinement_consumes_both_native_queries(monkeypatch):
    label, body = BBox(0, 0, 15, 90), BBox(15, 0, 150, 90)
    fragments = tuple(fragment for i, y in enumerate((15, 45, 75)) for fragment in (
        text(f"label{i}", i * 2, 8, y, 10, y + 2), text(f"body{i}", i * 2 + 1, 30, y, 45, y + 2),
    ))
    config = LayoutConfig()
    expected = layout._split_unruled_rows([label, body], fragments, config)
    assert len(expected[0]) == 6
    group_lines = _native_layout._Groups(prepare(fragments), fragments, config.line_tolerance)
    calls = []
    select_label, select_neighbors = native.LinePage.label_groups, native.LinePage.neighbor_indices

    def labels(self, *args):
        calls.append("label")
        return select_label(self, *args)

    def neighbors(self, *args):
        calls.append("neighbors")
        return select_neighbors(self, *args)

    monkeypatch.setattr(native.LinePage, "label_groups", labels)
    monkeypatch.setattr(native.LinePage, "neighbor_indices", neighbors)
    assert layout._split_unruled_rows([label, body], fragments, config, group_lines) == expected
    assert calls == ["label", "neighbors"]


def test_cells_use_replaced_equality_and_accessors_in_original_order(monkeypatch):
    fragments = (text("neighbor", 0, 18, 5, 20, 7), text("label", 1, 1, 3, 2, 4))
    config = LayoutConfig()
    label = BBox(0, 0, 10, 10)
    events = []
    current = BBox.__eq__

    class ObservedBox(BBox):
        def __getattribute__(self, name):
            if name == "top":
                events.append("top")
            return super().__getattribute__(name)

    def equality(lhs, rhs):
        events.append("eq")
        return current(lhs, rhs)

    observed = ObservedBox(10, 0, 30, 10)
    groups = _native_layout._Groups(prepare(fragments), fragments, config.line_tolerance)
    monkeypatch.setattr(BBox, "__eq__", equality)
    band = [label, observed]
    selected = [f for f in fragments if any(layout._center_in(b, f) for b in band if b != label)]
    expected = events[:]
    events.clear()
    assert groups.for_neighbors(band, label, fragments, config) == selected
    assert events == expected
