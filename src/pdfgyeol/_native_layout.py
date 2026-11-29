"""Private layout entrypoint with page-local native line grouping."""

from __future__ import annotations

from collections.abc import Iterable
from math import isfinite
from pathlib import Path
from types import GeneratorType, MemberDescriptorType
from typing import TYPE_CHECKING

from . import layout
from ._page_form import _extract_page_form
from .layout_models import LayoutConfig, PageLayout
from .models import BBox, Page, TextFragment, TextStyle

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


def _eligible(page: Page, config: LayoutConfig) -> bool:
    # These are the fields read before calling the original layout logic.
    # Exact member descriptors allow checking them without running accessors.
    return (
        type(page) is Page and type(config) is LayoutConfig
        and layout.LayoutConfig is LayoutConfig
        and _plain_slots(Page, "fragments")
        and _plain_slots(LayoutConfig, "line_tolerance", "ruling_tolerance", "minimum_column_lines",
                         "max_table_edges", "max_intersections")
        and _plain_slots(TextFragment, "bbox", "style", "source_index")
        and _plain_slots(BBox, "top", "bottom", "x0", "x1")
        and _plain_slots(TextStyle, "size", "upright")
        and layout._line_groups is layout._PYTHON_LINE_GROUPS
        and layout._grids is layout._PYTHON_GRIDS
        and layout._split_unruled_rows is layout._PYTHON_SPLIT_ROWS
    )


class _Groups:
    def __init__(self, prepared: LinePage) -> None:
        self.prepared = prepared

    def __call__(self, fragments: Iterable[TextFragment], config: LayoutConfig) -> list[list[TextFragment]]:
        if layout._line_groups is not layout._PYTHON_LINE_GROUPS:
            return layout._line_groups(fragments, config)
        # Cell refinement generates a subset. Consume it once, in the same
        # order used by the Python sort, and keep references to the originals.
        if type(fragments) is list or type(fragments) is tuple:
            items = fragments
        elif type(fragments) is GeneratorType:
            items = list(fragments)
        else:
            return layout._line_groups(fragments, config)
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
                    return _Groups(prepared)
    return None


def _infer_native(page: Page, config: LayoutConfig | None = None) -> PageLayout:
    if (_prepare_line_page is None or layout.infer_page is not layout._PYTHON_INFER
            or layout._infer_page is not layout._PYTHON_INFER_PAGE):
        return layout.infer_page(page, config)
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
