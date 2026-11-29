"""Private horizontal text output over the existing page/Form resolver."""

from __future__ import annotations

import sys
from io import BufferedReader
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pdfminer.settings as settings
from pdfminer.layout import LTChar, LTContainer, LTFigure, LTItem, LTPage
from pdfminer.pdfcolor import PDFColorSpace
from pdfminer.pdfdevice import PDFTextSeq
from pdfminer.pdffont import PDFFont
from pdfminer.pdfinterp import PDFGraphicState, PDFTextState
from pdfminer.utils import Matrix, Point
from pdfplumber.pdf import PDF
from pdfplumber.page import PDFPageAggregatorWithMarkedContent

from ._native_extraction import NativePageAggregator, _HORIZONTAL_FONTS
from ._page_form import _FormInterpreter, _PageTreePage, _PageTreePDF, _open_page_form
from .extraction import _NativePage
from .models import TextFragment, VectorEvidence

if TYPE_CHECKING:
    from .api import ParsedDocument
    from .decision import DecisionConfig, DecisionProvider
    from .layout_models import LayoutConfig
    from .models import Document

try:
    from ._native import GlyphBatch
except ImportError:
    _batch_type: type[GlyphBatch] | None = None
else:
    _batch_type = GlyphBatch

_ADD = LTContainer.add
_EXTEND = LTContainer.extend
_PYTHON_FONT_FIELDS = {
    "decode", "get_descent", "char_width", "to_unichr", "is_vertical", "is_multibyte",
}
_FONT_HOOKS = tuple(
    (font_type, name, getattr(font_type, name))
    for font_type in _HORIZONTAL_FONTS for name in _PYTHON_FONT_FIELDS
)
_DEVICE_HOOKS = {
    name: getattr(NativePageAggregator, name) for name in (
        "begin_page", "end_page", "begin_figure", "end_figure", "render_char",
        "render_string", "render_string_horizontal", "render_string_vertical",
        "paint_path", "render_image",
        "begin_tag", "end_tag", "tag_cur_item",
    )
}


def _stock_layout() -> bool:
    return (LTContainer.add is _ADD and LTContainer.extend is _EXTEND
            and LTChar.__new__ is object.__new__ and LTChar.__setattr__ is object.__setattr__)


def _solid(color: Any) -> bool:
    if type(color) is tuple:
        return len(color) <= 4 and all(type(component) in (int, float) for component in color)
    return type(color) in (int, float)


def _restore_layout(containers: list[LTContainer[Any]], batch_type: type[GlyphBatch]) -> None:
    while containers:
        objects = cast(list[LTItem | GlyphBatch], containers.pop()._objs)
        for index in range(len(objects) - 1, -1, -1):
            item = objects[index]
            if isinstance(item, batch_type):
                objects[index:index + 1] = item.materialize(LTChar)
            elif isinstance(item, LTContainer):
                containers.append(item)


class _DirectDevice(NativePageAggregator):
    """Own the private layout leaves, with stock device and font dispatch."""

    _direct = True

    def _retire_batches(self, batch_type: type[GlyphBatch]) -> None:
        """Make any prior leaves observable before using a custom consumer."""
        self._direct = False
        _restore_layout([*self._stack, self.cur_item], batch_type)

    def render_string(
        self, textstate: PDFTextState, seq: PDFTextSeq, ncs: PDFColorSpace, graphicstate: PDFGraphicState,
    ) -> None:
        batch_type = _batch_type
        if batch_type is not None and self._direct:
            # Check before the live renderer reads font orientation or
            # text-state properties. Custom callbacks see real prior leaves.
            if type(textstate) is not PDFTextState or type(graphicstate) is not PDFGraphicState:
                self._retire_batches(batch_type)
            else:
                font = textstate.font
                if (type(font) not in _HORIZONTAL_FONTS
                        or not _PYTHON_FONT_FIELDS.isdisjoint(vars(font))):
                    self._retire_batches(batch_type)
        super().render_string(textstate, seq, ncs, graphicstate)

    def render_string_horizontal(
        self, seq: PDFTextSeq, matrix: Matrix, pos: Point, font: PDFFont,
        fontsize: float, scaling: float, charspace: float, wordspace: float,
        rise: float, dxscale: float, ncs: PDFColorSpace, graphicstate: PDFGraphicState,
    ) -> Point:
        batch_type = _batch_type
        if batch_type is not None and self._direct:
            container = self.cur_item
            if (
                type(self) is not _DirectDevice or type(container) not in (LTPage, LTFigure)
                or type(container._objs) is not list or type(container).extend is not _EXTEND
                or type(container).add is not _ADD or not _stock_layout()
                or "extend" in vars(container) or "add" in vars(container)
                or type(font) not in _HORIZONTAL_FONTS
                or type(graphicstate) is not PDFGraphicState
            ):
                self._retire_batches(batch_type)
            elif _solid(graphicstate.scolor) and _solid(graphicstate.ncolor):
                leaves = cast(list[LTItem | GlyphBatch], container._objs)
                last = leaves[-1] if leaves else None
                if isinstance(last, batch_type) and last.appendable():
                    target = last
                else:
                    target = batch_type()
                end = self._horizontal_plan(
                    seq, matrix, pos, font, fontsize, scaling, charspace, wordspace, rise, dxscale,
                    (target, ncs, graphicstate),
                )
                if end is not None:
                    if target is not last and len(target):
                        leaves.append(target)
                    return cast(float, end), pos[1]
                # The shared plan already tried the same glyph cache and font
                # methods. Continue with stock at this show, not the plan again.
                return PDFPageAggregatorWithMarkedContent.render_string_horizontal(
                    self, seq, matrix, pos, font, fontsize, scaling, charspace, wordspace,
                    rise, dxscale, ncs, graphicstate,
                )
        return super().render_string_horizontal(
            seq, matrix, pos, font, fontsize, scaling, charspace, wordspace,
            rise, dxscale, ncs, graphicstate,
        )

    def tag_cur_item(self) -> None:
        batch_type = _batch_type
        items = self.cur_item._objs
        if items and batch_type is not None and isinstance(last := items[-1], batch_type):
            last.tag_last(self.cur_mcid, self.cur_tag)
        else:
            super().tag_cur_item()


class _DirectPage(_PageTreePage):
    def _source_objects(
        self, page_id: str, origin: tuple[float, float], glyph_batch: type[GlyphBatch] | None = None,
    ) -> tuple[tuple[TextFragment, ...], dict[str, list[dict[str, Any]]], list[VectorEvidence]] | None:
        batch_type = _batch_type
        if (
            batch_type is None or type(self) is not _DirectPage
            or not isinstance(self.pdf, _PageTreePDF) or not self.pdf._using_tree
            or self.pdf.laparams is not None or self.pdf.unicode_norm is not None
            or settings.STRICT or hasattr(self, "_layout") or hasattr(self, "_objects")
            or sys.gettrace() is not None or sys.getprofile() is not None
            or not _stock_layout()
            or any(getattr(NativePageAggregator, name) is not hook for name, hook in _DEVICE_HOOKS.items())
            or any(getattr(cls, name) is not hook for cls, name, hook in _FONT_HOOKS)
        ):
            return super()._source_objects(page_id, origin)
        _NativePage._build_layout(self, _FormInterpreter, _DirectDevice)
        if settings.STRICT or self.pdf.unicode_norm is not None or hasattr(self, "_objects"):
            _restore_layout([self._layout], batch_type)
            return super()._source_objects(page_id, origin)
        return super()._source_objects(page_id, origin, batch_type)


class _DirectPDF(_PageTreePDF):
    _page_type = _DirectPage


def _open_direct(stream: BufferedReader, *, password: str | None) -> PDF:
    return _open_page_form(stream, password=password, pdf_type=_DirectPDF)


def _extract_direct(path: str | Path, *, password: str | None = None) -> Document:
    from .extraction import _extract_pdf

    return _extract_pdf(path, password=password, opener=_open_direct, native_page=_DirectPage)


def _parse_direct(
    path: str | Path, *, password: str | None = None, layout_config: LayoutConfig | None = None,
    decision_config: DecisionConfig | None = None, provider: DecisionProvider | None = None,
    insurance: bool = False,
) -> ParsedDocument:
    from .api import _parse_pdf

    return _parse_pdf(path, password=password, layout_config=layout_config,
                      decision_config=decision_config, provider=provider, insurance=insurance,
                      extractor=_extract_direct)
