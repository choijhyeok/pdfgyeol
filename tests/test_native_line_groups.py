"""Native line choices preserve the stable Python grouping and original records."""

from collections import defaultdict
from dataclasses import replace
import subprocess
import sys
import weakref

import pytest

from pdfgyeol import _native_layout, layout, parse_pdf
from pdfgyeol.layout_models import LayoutConfig
from pdfgyeol.models import BBox, Page, PageKind, TextFragment, TextStyle

native = pytest.importorskip("pdfgyeol._native")


def text(name, index, x0, top, x1, bottom, *, upright=True, size=3):
    return TextFragment(name, "page", 1, index, name, BBox(x0, top, x1, bottom),
                        TextStyle("Helvetica", size, upright, None, None), (1, 0, 0, 1, 0, 0), 0)


def prepare(items):
    return native.prepare_line_page(tuple(items), 2, (TextFragment, BBox, TextStyle))


def test_project_line_groups_preserves_objects_and_the_index_api(monkeypatch):
    a = text("first", 0, 1, 1, 2, 4)
    b = text("second", 1, 5, 1, 6, 4)
    prepared = prepare((a, b))
    projected = _native_layout._Groups(prepared, (a, b), 2)
    cases = ([b, a, a], (b, a, a), [], ())
    choices = []
    project = native.project_line_groups

    def record(method, items, owner):
        result = project(method, items, owner)
        assert method.__self__ is prepared
        assert owner is projected
        assert result is not False
        choices.append(items)
        return result

    monkeypatch.setattr(_native_layout, "_project_line_groups", record)
    for items in cases:
        indices = prepared.groups(items)
        groups = projected._project(items, LayoutConfig(), layout._line_groups)
        assert all(type(index) is int for group in indices for index in group)
        for group, positions in zip(groups, indices, strict=True):
            assert all(obj is items[pos] for obj, pos in zip(group, positions, strict=True))
    assert all(sequence is items for sequence, items in zip(choices, cases, strict=True))


def test_project_line_groups_uses_one_resolved_descriptor_and_current_index_protocol():
    item = text("first", 0, 1, 1, 2, 4)
    events = []
    error = LookupError("second custom index")

    class Index:
        def __init__(self, name):
            self.name = name

        def __index__(self):
            events.append(self.name)
            if self.name == "second":
                raise error
            return 0

    # This too is an exact C function. Its entry and receiver are unrelated
    # to the line kernel, so the Python path must consume its result.
    class Alternate:
        @property
        def groups(self):
            events.append("resolve")
            return {(item,): [[Index("first"), Index("second")]]}.get

    wrapped = _native_layout._Groups(Alternate(), (item,), 2)
    with pytest.raises(LookupError) as caught:
        wrapped._project((item,), LayoutConfig(), layout._line_groups)
    assert caught.value is error
    assert events == ["resolve", "first", "second"]


def test_project_line_groups_decline_passes_the_same_input_to_stock():
    events = []
    error = LookupError("stock")
    config = LayoutConfig()

    class AlternateList(list):
        def __iter__(self):
            raise AssertionError("native checked a custom iterable")

    items = AlternateList()

    def stock(current, settings):
        assert current is items and settings is config
        events.append("stock")
        raise error

    prepared = prepare(())
    wrapped = _native_layout._Groups(prepared, (), 2)
    with pytest.raises(LookupError) as caught:
        wrapped._project(items, config, stock)
    assert caught.value is error
    assert events == ["stock"]


def test_project_line_groups_releases_a_temporary_callable_before_projection():
    events = []
    item = text("first", 0, 1, 1, 2, 4)

    class Index:
        def __index__(self):
            events.append("index")
            return 0

    class Callback:
        def __call__(self, items):
            events.append("call")
            return [[Index()]]

        def __del__(self):
            events.append("release")

    class Alternate:
        @property
        def groups(self):
            events.append("resolve")
            return Callback()

    wrapped = _native_layout._Groups(Alternate(), (item,), 2)
    assert wrapped._project([item], LayoutConfig(), layout._line_groups) == [[item]]
    assert events == ["resolve", "call", "release", "index"]


def test_project_line_groups_keeps_temporary_native_receiver_release_before_projection():
    events = []

    class Observed(TextFragment):
        def __del__(self):
            if self.id == "drop":
                events.append("release")
                items[0] = replacement

    style = TextStyle("Helvetica", 8, True, None, None)
    bbox = BBox(1, 1, 2, 4)

    def observed(name):
        return Observed(name, "page", 1, 0, name, bbox, style, (1, 0, 0, 1, 0, 0), 1)

    item, replacement = observed("keep"), observed("replacement")
    items = [item]

    class Alternate:
        @property
        def groups(self):
            events.append("resolve")
            return native.prepare_line_page((item, observed("drop")), 2,
                                            (Observed, BBox, TextStyle)).groups

    wrapped = _native_layout._Groups(Alternate(), (item,), 2)
    result = wrapped._project(items, LayoutConfig(), layout._line_groups)
    assert result[0][0] is replacement
    assert events == ["resolve", "release"]


@pytest.mark.parametrize("clear", [False, True])
def test_project_line_groups_releases_watched_native_method_before_indexing(monkeypatch, clear):
    a = text("a", 0, 1, 1, 2, 4)
    b = text("b", 1, 3, 1, 4, 4)
    items = [a, b]
    owner = _native_layout._Groups(prepare(items), tuple(items), 2)
    descriptor = native.LinePage.groups
    events = []
    watches = []

    def released(_ref):
        events.append("release")
        if clear:
            items.clear()
        else:
            items.reverse()

    class Observed:
        def __get__(self, receiver, cls):
            events.append("resolve")
            method = descriptor.__get__(receiver, cls)
            watches.append(weakref.ref(method, released))
            return method

    monkeypatch.setattr(native.LinePage, "groups", Observed())
    if clear:
        with pytest.raises(IndexError, match="list index out of range"):
            owner._project(items, LayoutConfig(), layout._line_groups)
    else:
        groups = owner._project(items, LayoutConfig(), layout._line_groups)
        assert groups[0][0] is b and groups[0][1] is a
    assert events == ["resolve", "release"]


@pytest.mark.parametrize("mode", ["profile", "global", "local", "disabled", "lookup"])
@pytest.mark.parametrize("raises", [False, True])
def test_project_line_groups_preserves_observed_groups_call(monkeypatch, mode, raises):
    item = text("a", 0, 1, 1, 2, 4)
    prepared = prepare((item,))
    owner = _native_layout._Groups(prepared, (item,), 2)
    config = LayoutConfig()
    target = _native_layout._Groups._project.__code__
    descriptor = native.LinePage.groups
    items = [item]
    calls = []
    lookups = []
    stop = LookupError("observed groups")
    monitoring = getattr(sys, "monitoring", None)
    if mode != "profile" and monitoring is None:
        pytest.skip("CPython monitoring requires Python 3.12")

    def observe(function, first=None):
        calls.append((function, first))
        if raises:
            raise stop

    def profile(frame, event, function):
        if event == "c_call" and frame.f_code is target:
            observe(function)

    def monitor(code, offset, function, first):
        if code is target:
            observe(function, first)

    if mode == "profile":
        sys.setprofile(profile)
    else:
        tool, event = 4, monitoring.events.CALL
        monitoring.use_tool_id(tool, "pdfgyeol group call")
        monitoring.register_callback(tool, event, monitor)
        if mode == "global":
            monitoring.set_events(tool, event)
        elif mode == "lookup":
            class InstallOnLookup:
                def __get__(self, receiver, cls):
                    lookups.append(receiver)
                    monitoring.set_local_events(tool, target, event)
                    return descriptor.__get__(receiver, cls)

            monkeypatch.setattr(native.LinePage, "groups", InstallOnLookup())
        else:
            if mode == "disabled":
                monkeypatch.setattr(_native_layout, "_project_line_groups", None)
            monitoring.set_local_events(tool, target, event)
    caught = None
    groups = None
    try:
        groups = owner._project(items, config, layout._line_groups)
    except LookupError as error:
        caught = error
    finally:
        if mode == "profile":
            sys.setprofile(None)
        else:
            if mode == "global":
                monitoring.set_events(tool, 0)
            else:
                monitoring.set_local_events(tool, target, 0)
            monitoring.register_callback(tool, event, None)
            monitoring.free_tool_id(tool)
    assert caught is (stop if raises else None)
    assert len(calls) == 1
    recorded, first = calls[0]
    if mode in ("profile", "lookup"):
        assert recorded.__self__ is prepared and recorded.__name__ == "groups"
        if mode == "lookup":
            assert len(lookups) == 1 and lookups[0] is prepared
            assert first is items
    else:
        assert recorded is descriptor and first is prepared
    assert groups == (None if raises else [[item]])


def test_project_line_groups_leaves_traced_projection_to_python(monkeypatch):
    item = text("a", 0, 1, 1, 2, 4)
    owner = _native_layout._Groups(prepare((item,)), (item,), 2)

    def unexpected(*args):
        pytest.fail("native projection ran under tracing")

    monkeypatch.setattr(_native_layout, "_project_line_groups", unexpected)
    config = LayoutConfig()
    sys.settrace(lambda *_: None)
    try:
        groups = owner._project([item], config, layout._line_groups)
    finally:
        sys.settrace(None)
    assert groups == [[item]]


def test_project_line_groups_does_not_capture_a_replaced_descriptor_at_import():
    script = """
from pdfgyeol import _native
from pdfgyeol.layout_models import LayoutConfig
from pdfgyeol.models import BBox, TextFragment, TextStyle

original = _native.LinePage.groups
prepared = _native.prepare_line_page((), 2, (TextFragment, BBox, TextStyle))
events = []
class Earlier:
    def __get__(self, instance, owner):
        events.append("resolve")
        def current(items):
            events.append("call")
            return [[]]
        return current
_native.LinePage.groups = Earlier()
from pdfgyeol import _native_layout

wrapped = _native_layout._Groups(prepared, (), 2)
assert wrapped._project([], LayoutConfig(), None) == [[]]
assert events == ["resolve", "call"]
_native.LinePage.groups = original
assert _native.project_line_groups(prepared.groups, [], wrapped) == []
"""
    subprocess.run([sys.executable, "-c", script], check=True)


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
    before = layout._infer_page(page, None), tuple(reads)
    reads.clear()
    assert layout.infer_page(page) == before[0]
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
    expected = layout._infer_page(page, config), calls[:]
    calls.clear()
    assert layout.infer_page(page, config) == expected[0]
    assert calls == expected[1]


def test_mixed_invalid_settings_keep_stock_validation_order():
    page = Page("page", 1, 100, 100, 0, BBox(0, 0, 100, 100), PageKind.TEXT, (), (), ())
    config = LayoutConfig(line_tolerance=-1)
    object.__delattr__(config, "ruling_tolerance")
    with pytest.raises(ValueError, match="Layout tolerances"):
        layout.infer_page(page, config)
    for nonfinite in (float("inf"), float("nan")):
        assert _native_layout._native_groups(page, LayoutConfig(ruling_tolerance=nonfinite)) is None


def test_default_config_factory_uses_current_python_binding(monkeypatch):
    page = Page("page", 1, 100, 100, 0, BBox(0, 0, 100, 100), PageKind.TEXT, (), (), ())
    error = RuntimeError("current layout config")

    def reject():
        raise error

    monkeypatch.setattr(layout, "LayoutConfig", reject)
    with pytest.raises(RuntimeError) as caught:
        layout.infer_page(page)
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
    with monkeypatch.context() as hooks:
        hooks.setattr(_native_layout, "_prepare_line_page", None)
        prior = parse_pdf(path)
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
    actual = parse_pdf(path)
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


def test_cell_owners_keep_strip_edges_nested_priorities_and_positions(monkeypatch):
    def point(x, y, index):
        return text(str(index), index, x, y, x, y)

    first = point(30, -32, 0)
    fragments = (first, point(0, -64, 1), point(20, -20, 2), point(64, 0, 3), point(65, 0, 4), first)
    outer, tied = BBox(0, -64, 64, 0), BBox(0, -32, 32, 0)
    grids = [[outer, tied, tied], [BBox(16, -48, 48, -16), BBox(15, -25, 25, -15)]]
    kernel = prepare(fragments)
    owners = kernel.owners(grids, BBox)
    assert owners == ([(0, 0), (0, 1), (0, 2), (1, 0), (1, 1)], [2, 1, 5, 1, 0, 2])
    shadow, (_, assigned, multiple, ties) = kernel.profile_owners(grids, BBox)
    assert shadow == owners and (assigned, multiple, ties) == (5, 3, 2)
    assert kernel.owners([[BBox(0, 0, 2**26, 2**26)]], BBox) is None
    assert kernel.owners([[BBox(0, 0, float("nan"), 32)]], BBox) is None

    page = Page("page", 1, 100, 100, 0, outer, PageKind.TEXT, fragments, (), ())
    parsed_grids = [layout._Grid(str(i), outer, cells, set(), ()) for i, cells in enumerate(grids)]
    monkeypatch.setattr(layout, "_grids", lambda page, config, warnings: parsed_grids)
    expected = layout._Builder(page, LayoutConfig()).assigned
    plan = _native_layout._Groups(kernel, fragments, 2)
    actual = layout._Builder(page, LayoutConfig(), plan).assigned
    assert tuple(actual) == tuple(expected)
    assert all(a is b for key in actual for a, b in zip(actual[key], expected[key], strict=True))


def test_tableless_page_avoids_owner_plan(monkeypatch):
    fragments = (text("A", 0, 5, 12, 7, 15),)
    page = Page("page", 1, 100, 100, 0, BBox(0, 0, 100, 100), PageKind.TEXT, fragments, (), ())
    group = _native_layout._Groups(prepare(fragments), fragments, 2)

    def no_plan(*args):
        pytest.fail("owner plan on a tableless page")

    monkeypatch.setattr(native.LinePage, "owners", no_plan)
    assigned = layout._Builder(page, LayoutConfig(), group).assigned
    assert assigned[None][0] is fragments[0]


def test_ownership_declines_before_user_geometry_access(monkeypatch):
    fragments = (text("A", 0, 5, 12, 7, 15),)
    box = BBox(0, 0, 100, 100)
    page = Page("page", 1, 100, 100, 0, box, PageKind.TEXT, fragments, (), ())
    plan = _native_layout._Groups(prepare(fragments), fragments, 2)
    grids = [layout._Grid("grid", box, [box], set(), ())]
    builder = object.__new__(layout._Builder)
    builder.grids, builder.assigned = grids, defaultdict(list)
    original = BBox.top
    reads = []

    def top(instance):
        reads.append(instance)
        return original.__get__(instance, BBox)

    monkeypatch.setattr(BBox, "top", property(top))
    assert not plan.assign_owners(builder, page, LayoutConfig())
    assert not reads and not builder.assigned
    monkeypatch.setattr(layout, "_grids", lambda page, config, warnings: grids)
    assigned = layout._Builder(page, LayoutConfig(), plan).assigned
    assert reads and assigned[(0, 0)][0] is fragments[0]


def test_ownership_declines_before_an_observed_bucket_factory(monkeypatch):
    fragments = (text("A", 0, 5, 12, 7, 15),)
    page = Page("page", 1, 100, 100, 0, BBox(0, 0, 100, 100), PageKind.TEXT, fragments, (), ())
    plan = _native_layout._Groups(prepare(fragments), fragments, 2)
    builder = object.__new__(layout._Builder)
    builder.grids, builder.assigned = [], defaultdict(list)
    calls = []

    def buckets(factory):
        calls.append(factory)
        return defaultdict(factory)

    monkeypatch.setattr(layout, "defaultdict", buckets)
    assert not plan.assign_owners(builder, page, LayoutConfig())
    assert not calls and not builder.assigned
    assigned = layout._Builder(page, LayoutConfig(), plan).assigned
    assert calls == [list, list] and assigned[None][0] is fragments[0]
