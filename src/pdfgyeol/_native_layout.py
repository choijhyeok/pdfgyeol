"""Page-local native geometry for line grouping, table cells and reading order."""

from __future__ import annotations

import builtins
import math
import statistics
import sys
from collections import defaultdict
from collections.abc import Callable, Iterable
from math import isfinite
from types import BuiltinFunctionType, CodeType, FunctionType, MemberDescriptorType, ModuleType
from typing import TYPE_CHECKING

from . import layout
from .layout_models import LayoutConfig
from .models import BBox, Page, TextFragment, TextStyle, _BBOX_INIT, _BBOX_VALUE_EQUAL

if TYPE_CHECKING:
    from statistics import StatisticsError

    from ._native import LineGroupUnobserved, LinePage

try:
    from ._native import prepare_line_page
except ImportError:
    _prepare_line_page = None
else:
    _prepare_line_page = prepare_line_page

try:
    from ._native import gutter_cut
except ImportError:
    _gutter_cut = None
else:
    _gutter_cut = gutter_cut

try:
    from ._native import LineGroupUnobserved, project_line_groups
except ImportError:
    _project_line_groups = None
else:
    _project_line_groups = project_line_groups

_group_unobserved: LineGroupUnobserved | bool = False
_group_weakref_count: Callable[[object], int] | None = None
if _project_line_groups is not None and sys.implementation.name == "cpython":
    import _weakref

    _type = ().__class__.__class__
    _count = _weakref.__dict__.get("getweakrefcount") if _type(_weakref) is ModuleType else None
    if (_count is not None and _type(_count) is BuiltinFunctionType
            and _count.__self__ is _weakref and _count.__name__ == "getweakrefcount"):
        _group_weakref_count = _count
        _group_unobserved = LineGroupUnobserved(sys)

_select_cells = True
_assign_cells = True
_use_gutter = True
_GUTTER_BUILTINS = ("abs", "len", "list", "max", "min", "sorted", "sum", "zip")


def _median_reference(data: Iterable[float]) -> float:
    """Provide the compiler's code shape for the supported median body."""
    # Compile the supported stdlib body with this interpreter. The admission
    # check compares its instructions, and never calls this function.
    data = sorted(data)
    n = len(data)
    if n == 0:
        raise StatisticsError("no median for empty data")
    if n % 2 == 1:
        return data[n // 2]
    else:
        i = n // 2
        return (data[i - 1] + data[i]) / 2


if _prepare_line_page is None or sys.implementation.name != "cpython":
    _median_gate = None
else:
    try:
        from ._native import LayoutMedian
    except ImportError:
        _median_gate = None
    else:
        _median_gate = LayoutMedian(_median_reference, FunctionType, CodeType)


def _builtin(function: object, module: ModuleType, name: str) -> bool:
    # These fields on an exact built-in function cannot be reassigned or
    # copied onto an ordinary Python wrapper.
    return (type(function) is BuiltinFunctionType
            and function.__self__ is module and function.__name__ == name)


def _stock_median() -> bool:
    median, gate = layout.median, _median_gate
    if (gate is None or type(statistics) is not ModuleType or median is not layout._PYTHON_MEDIAN
            or type(median) is not FunctionType):
        return False
    namespace = median.__globals__
    # Exact CPython functions expose this attribute on all supported versions.
    intrinsics = median.__builtins__  # type: ignore[attr-defined, unused-ignore]
    if (namespace is not statistics.__dict__ or type(intrinsics) is not dict
            or "sorted" in namespace or "len" in namespace
            or not _builtin(intrinsics.get("sorted"), builtins, "sorted")
            or not _builtin(intrinsics.get("len"), builtins, "len")):
        return False
    return gate.matches(median)


def _stock_dependencies() -> bool:
    floor = layout.floor
    return floor is layout._PYTHON_FLOOR and _builtin(floor, math, "floor") and _stock_median()


def _plain_slots(cls: type, *fields: str) -> bool:
    if type(cls) is not type:
        return False
    for base in cls.__mro__[:-1]:
        namespace = vars(base)
        if "__getattribute__" in namespace or "__getattr__" in namespace:
            return False
    namespace = vars(cls)
    for name in fields:
        field = namespace.get(name)
        if (type(field) is not MemberDescriptorType or field.__objclass__ is not cls
                or field.__name__ != name):
            return False
    return True


def _group_slots() -> bool:
    return (_plain_slots(TextFragment, "bbox", "style", "source_index")
            and _plain_slots(BBox, "top", "bottom", "x0", "x1")
            and _plain_slots(TextStyle, "size", "upright")
            and _plain_slots(LayoutConfig, "line_tolerance"))


def _eligible(page: Page, config: LayoutConfig) -> bool:
    return (
        type(page) is Page and type(config) is LayoutConfig
        and layout.LayoutConfig is LayoutConfig
        and _plain_slots(Page, "fragments", "vectors")
        and _plain_slots(LayoutConfig, "ruling_tolerance", "minimum_column_lines",
                         "max_table_edges", "max_intersections")
        and _group_slots()
        and layout._line_groups is layout._PYTHON_LINE_GROUPS
        and layout._grids is layout._PYTHON_GRIDS
        and layout._split_unruled_rows is layout._PYTHON_SPLIT_ROWS
        and _stock_dependencies()
    )


def _native_gutter(items: list[layout._Item], config: LayoutConfig) -> float | None:
    stock, cut = layout._gutter, _gutter_cut
    if (stock is not layout._PYTHON_GUTTER or cut is None or type(items) is not list or len(items) < 2
            or type(config) is not LayoutConfig):
        return stock(items, config)
    scope, item_class, box_fields = vars(layout), layout._PYTHON_ITEM, vars(BBox)
    item_fields = vars(item_class)
    if (layout._Item is not item_class or not item_fields.keys().isdisjoint(("__getattribute__", "__getattr__"))
            or item_fields.get("bbox") is not layout._ITEM_GEOMETRY_FIELDS[0]
            or item_fields.get("size") is not layout._ITEM_GEOMETRY_FIELDS[1]
            or scope.get("BBox") is not BBox or box_fields.get("__init__") is not _BBOX_INIT
            or "__new__" in box_fields or layout._union is not layout._PYTHON_UNION
            or not _stock_median() or not scope.keys().isdisjoint(_GUTTER_BUILTINS)
            or not _plain_slots(BBox, "x0", "top", "x1", "bottom")
            or not _plain_slots(LayoutConfig, "minimum_column_lines")):
        return stock(items, config)
    try:
        minimum = config.minimum_column_lines
    except AttributeError:
        return stock(items, config)
    result = cut(items, minimum, item_class, BBox)
    return stock(items, config) if result is None else result[0]


class _Groups:
    def __init__(self, prepared: LinePage, fragments: tuple[TextFragment, ...], tolerance: float) -> None:
        self.prepared = prepared
        self.fragments = fragments
        self.tolerance = tolerance

    def _current(self, config: LayoutConfig) -> bool:
        if (layout._line_groups is not layout._PYTHON_LINE_GROUPS or type(config) is not LayoutConfig
                or not _stock_dependencies()
                or vars(layout).get("defaultdict") is not defaultdict
                or not _group_slots()):
            return False
        try:
            tolerance = config.line_tolerance
        except AttributeError:
            return False
        return type(tolerance) in (int, float) and tolerance == self.tolerance

    def for_content(self, stock: layout._GroupLines, fragments: list[TextFragment] | tuple[TextFragment, ...],
                    config: LayoutConfig) -> list[list[TextFragment]]:
        if (stock is layout._PYTHON_LINE_GROUPS
                and (type(fragments) is list or type(fragments) is tuple) and self._current(config)):
            return self._project(fragments, config, stock)
        return stock(fragments, config)

    def __call__(self, fragments: Iterable[TextFragment], config: LayoutConfig) -> list[list[TextFragment]]:
        stock = layout._line_groups
        if (type(fragments) is list or type(fragments) is tuple) and self._current(config):
            return self._project(fragments, config, stock)
        return stock(fragments, config)

    def gutter(self) -> layout._FindGutter | None:
        return _native_gutter if _use_gutter and _gutter_cut is not None else None

    def for_label(self, label: BBox, fragments: tuple[TextFragment, ...],
                  config: LayoutConfig) -> list[list[TextFragment]]:
        stock = layout._line_groups
        if (fragments is not self.fragments or layout._center_in is not layout._PYTHON_CENTER_IN
                or type(label) is not BBox or not self._current(config)):
            return stock((fragment for fragment in fragments if layout._center_in(label, fragment)), config)
        if _select_cells:
            groups = self.prepared.label_groups(label, BBox)
            if groups is not None:
                return [[fragments[index] for index in group] for group in groups]
        elif all(type(value) in (int, float) for value in (label.x0, label.top, label.x1, label.bottom)):
            return self._project([fragment for fragment in fragments if layout._center_in(label, fragment)], config, stock)
        return stock((fragment for fragment in fragments if layout._center_in(label, fragment)), config)

    def for_neighbors(self, band: list[BBox], label: BBox, fragments: tuple[TextFragment, ...],
                      config: LayoutConfig) -> list[TextFragment]:
        if (_select_cells and type(band) is list and fragments is self.fragments
                and layout._center_in is layout._PYTHON_CENTER_IN
                and vars(BBox).get("__eq__") is _BBOX_VALUE_EQUAL and "__ne__" not in vars(BBox)
                and self._current(config)):
            indices = self.prepared.neighbor_indices(band, label, BBox)
            if indices is not None:
                return [fragments[index] for index in indices]
        return [fragment for fragment in fragments
                if any(layout._center_in(box, fragment) for box in band if box != label)]

    def assign_owners(self, builder: layout._Builder, page: Page, config: LayoutConfig) -> bool:
        if (not _assign_cells or type(builder) is not layout._PYTHON_BUILDER
                or layout._Builder is not layout._PYTHON_BUILDER or not layout._stock_builder(type(builder))
                or layout._area is not layout._PYTHON_AREA
                or layout._center_in is not layout._PYTHON_CENTER_IN or not self._current(config)
                or not _plain_slots(Page, "fragments")):
            return False
        if any(name in vars(type(builder)) for name in (
            "assigned", "grids", "__getattribute__", "__getattr__", "__setattr__",
        )):
            return False
        grids, assigned = builder.grids, builder.assigned
        if (type(grids) is not list or type(assigned) is not defaultdict or assigned
                or assigned.default_factory is not list):
            return False
        try:
            if page.fragments is not self.fragments:
                return False
        except AttributeError:
            return False
        if not grids:
            if self.fragments:
                assigned[None].extend(self.fragments)
            return True
        if (layout._Grid is not layout._PYTHON_GRID or any(name in vars(layout._Grid)
                                                        for name in ("cells", "__getattribute__", "__getattr__"))):
            return False
        cells = []
        for grid in grids:
            if type(grid) is not layout._PYTHON_GRID:
                return False
            try:
                boxes = grid.cells
            except AttributeError:
                return False
            if type(boxes) is not list:
                return False
            cells.append(boxes)
        plan = self.prepared.owners(cells, BBox)
        if plan is None:
            return False
        keys, owners = plan
        python_keys = [None, *keys]
        for fragment, owner in zip(self.fragments, owners, strict=True):
            assigned[python_keys[owner]].append(fragment)
        return True

    def _project(self, items: list[TextFragment] | tuple[TextFragment, ...],
                 config: LayoutConfig, stock: layout._GroupLines) -> list[list[TextFragment]]:
        if _project_line_groups is not None and _group_weakref_count is not None and _group_unobserved:
            groups = self.prepared.groups
            try:
                # Lookup can activate observation or leave a weakly watched
                # callable. Keep that binding for the original call.
                project = _project_line_groups
                weakref_count = _group_weakref_count
                projected = (project(groups, items, self)
                             if project is not None and weakref_count is not None
                             and _group_unobserved and not weakref_count(groups) else False)
                if projected is False:
                    indices = groups(items)
            finally:
                # Release temporary callables before indexing or fallback.
                del groups
            if projected is not False:
                return stock(items, config) if projected is None else projected
        else:
            # Preserve the method descriptor and receiver in the CALL event.
            indices = self.prepared.groups(items)
        if indices is None:
            return stock(items, config)
        return [[items[index] for index in group] for group in indices]


def _native_groups(page: Page, config: LayoutConfig) -> _Groups | None:
    prepare = _prepare_line_page
    if prepare is not None and _eligible(page, config):
        try:
            items, tolerance = page.fragments, config.line_tolerance
            ruling = config.ruling_tolerance
            valid = (
                (type(ruling) is int or (type(ruling) is float and isfinite(ruling)))
                and type(config.minimum_column_lines) is int
                and type(config.max_table_edges) is int
                and type(config.max_intersections) is int
            )
        except AttributeError:
            # Let the stock path raise an uninitialized slot in its own order.
            pass
        else:
            if type(items) is tuple and valid:
                prepared = prepare(items, tolerance, (TextFragment, BBox, TextStyle))
                if prepared is not None:
                    return _Groups(prepared, items, tolerance)
    return None
