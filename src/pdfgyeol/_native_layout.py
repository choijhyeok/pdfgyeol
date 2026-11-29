"""Private layout entrypoint with page-local native line grouping."""

from __future__ import annotations

from collections.abc import Iterable
from math import isfinite
from pathlib import Path
from types import MemberDescriptorType
from typing import TYPE_CHECKING

from . import api, layout
from ._page_form import _extract_page_form
from .layout_models import LayoutConfig, PageLayout
from .models import BBox, Page, TextFragment, TextStyle, _BBOX_VALUE_EQUAL

if TYPE_CHECKING:
    from ._native import LinePage
    from .api import ParsedDocument
    from .decision import DecisionConfig, DecisionProvider

try:
    from ._native import prepare_line_page
except ImportError:
    _prepare_line_page = None
else:
    _prepare_line_page = prepare_line_page

_select_cells = True


def _plain_slots(cls: type, *fields: str) -> bool:
    if (type(cls) is not type or getattr(cls, "__getattribute__") is not object.__getattribute__
            or hasattr(cls, "__getattr__")):
        return False
    for name in fields:
        field = vars(cls).get(name)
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
    )


class _Groups:
    def __init__(self, prepared: LinePage, fragments: tuple[TextFragment, ...], tolerance: float) -> None:
        self.prepared = prepared
        self.fragments = fragments
        self.tolerance = tolerance

    def _current(self, config: LayoutConfig) -> bool:
        if (layout._line_groups is not layout._PYTHON_LINE_GROUPS or type(config) is not LayoutConfig
                or layout.floor is not layout._PYTHON_FLOOR or layout.median is not layout._PYTHON_MEDIAN
                or not _group_slots()):
            return False
        try:
            tolerance = config.line_tolerance
        except AttributeError:
            return False
        return type(tolerance) in (int, float) and tolerance == self.tolerance

    def __call__(self, fragments: Iterable[TextFragment], config: LayoutConfig) -> list[list[TextFragment]]:
        if (type(fragments) is list or type(fragments) is tuple) and self._current(config):
            return self._project(fragments, config)
        return layout._line_groups(fragments, config)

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
            return self._project([fragment for fragment in fragments if layout._center_in(label, fragment)], config)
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

    def _project(self, items: list[TextFragment] | tuple[TextFragment, ...],
                 config: LayoutConfig) -> list[list[TextFragment]]:
        indices = self.prepared.groups(items)
        if indices is None:
            return layout._line_groups(items, config)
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


def _infer_native(page: Page, config: LayoutConfig | None = None) -> PageLayout:
    bound = api.infer_page
    if (_prepare_line_page is None or bound is not layout._PYTHON_INFER
            or layout.infer_page is not layout._PYTHON_INFER
            or layout._infer_page is not layout._PYTHON_INFER_PAGE):
        return bound(page, config=config)
    return layout._infer_page(page, config, _native_groups)


def _parse_line_groups(
    path: str | Path, *, password: str | None = None, layout_config: LayoutConfig | None = None,
    decision_config: DecisionConfig | None = None, provider: DecisionProvider | None = None,
    insurance: bool = False,
) -> ParsedDocument:
    from .api import _parse_pdf

    return _parse_pdf(path, password=password, layout_config=layout_config,
                      decision_config=decision_config, provider=provider, insurance=insurance,
                      extractor=_extract_page_form, layout_infer=_infer_native)
