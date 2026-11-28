"""Optional Rust extraction for the audited pdfminer interpreter."""

import logging
from collections.abc import Sequence
from types import BuiltinFunctionType, FunctionType
from typing import TYPE_CHECKING, Any, Callable, cast

from pdfminer import casting, cmapdb, converter, layout, pdffont, settings
from pdfminer.cmapdb import FileUnicodeMap, IdentityCMap
from pdfminer.layout import LTChar, LTContainer, LTFigure, LTLine, LTPage
from pdfminer.pdfcolor import PDFColorSpace
from pdfminer.pdfdevice import PDFTextSeq
from pdfminer.pdfexceptions import PDFException
from pdfminer.pdffont import PDFCIDFont, PDFFont, PDFTrueTypeFont, PDFType1Font, PDFUnicodeNotDefined
from pdfminer.pdfinterp import PDFGraphicState, PDFPageInterpreter
from pdfminer.pdfpage import PDFPage
from pdfminer.pdftypes import stream_value
from pdfminer.psparser import KWD, LIT
from pdfminer.utils import Matrix, PathSegment, Point, Rect
from pdfplumber import page as plumber_page
from pdfplumber.page import PDFPageAggregatorWithMarkedContent

if TYPE_CHECKING:
    from ._native import ContentDispatch

_parse_content: Callable[
    [bytes, Callable[[str | bytes], Any], Callable[[bytes], Any]],
    list[tuple[list[Any], str | None]] | None,
] | None
try:
    from ._native import parse_content
except ImportError:
    _parse_content = None
else:
    _parse_content = parse_content

_Operator = tuple[Callable[..., None], int]
_prepare_dispatch: Callable[
    [bytes, Callable[[str | bytes], Any], Callable[[bytes], Any], PDFPageInterpreter, dict[str, _Operator]],
    "ContentDispatch | None",
] | None
try:
    from ._native import prepare_dispatch
except ImportError:
    _prepare_dispatch = None
else:
    _prepare_dispatch = prepare_dispatch

_Glyph = tuple[float, str, bool]
_PositionedGlyph = tuple[str, float, float, float, Rect, float, float]
_TextPlan = tuple[float, bool, list[_PositionedGlyph]]
_horizontal_glyphs: Callable[
    [list[_Glyph | int | float], Matrix, Point, float, float, float, float, float, float, float],
    _TextPlan | None,
] | None
try:
    from ._native import horizontal_glyphs
except ImportError:
    _horizontal_glyphs = None
else:
    _horizontal_glyphs = horizontal_glyphs

_identity_cached_glyphs: Callable[
    [PDFTextSeq, dict[int, _Glyph], Matrix, Point, float, float, float, float, float, float, float],
    _TextPlan | None,
] | None
try:
    from ._native import identity_cached_glyphs
except ImportError:
    _identity_cached_glyphs = None
else:
    _identity_cached_glyphs = identity_cached_glyphs

_bound_cid_glyphs: Callable[
    [PDFTextSeq, PDFCIDFont, bool, dict[int, _Glyph], int, Matrix, Point,
     float, float, float, float, float, float, float],
    tuple[_TextPlan, int] | None,
] | None
try:
    from ._native import bound_cid_glyphs
except ImportError:
    _bound_cid_glyphs = None
else:
    _bound_cid_glyphs = bound_cid_glyphs

_straight_line: Callable[
    [Matrix, tuple[str, float, float], tuple[str, float, float]],
    tuple[Point, Point, Rect, float, float] | None,
] | None
try:
    from ._native import straight_line
except ImportError:
    _straight_line = None
else:
    _straight_line = straight_line


def native_available() -> bool:
    return _parse_content is not None


_LOGGERS = (logging.getLogger("pdfminer.pdfinterp"), logging.getLogger("pdfminer.psparser"))
_TEXT_LOGGERS = (logging.getLogger("pdfminer.cmapdb"), logging.getLogger("pdfminer.converter"))
_HORIZONTAL_FONTS = (PDFCIDFont, PDFTrueTypeFont, PDFType1Font)
_MAX_TEXT_RUN = 4096
_MAX_CACHED_GLYPHS = 4096
# Amortize live callback checks on longer shows that missed the page cache.
_MIN_BOUND_CID_ITEMS = 8
_OPERATORS: dict[str, _Operator] = {
    name.removeprefix("do_").replace("_a", "*").replace("_w", '"').replace("_q", "'"):
        (method, method.__code__.co_argcount - 1)
    for name, method in vars(PDFPageInterpreter).items()
    if name.startswith("do_")
}
_FONT_HOOKS = {"decode", "to_unichr", "char_width", "char_disp", "get_descent", "is_vertical"}
_DEVICE_HOOKS = {"render_char", "tag_cur_item", "handle_undefined_char"}
_CID_METHODS = (
    (PDFCIDFont, "decode", pdffont),
    (PDFCIDFont, "to_unichr", pdffont),
    (PDFCIDFont, "char_width", pdffont),
    (PDFCIDFont, "char_disp", pdffont),
    (PDFCIDFont, "get_descent", pdffont),
    (PDFCIDFont, "is_vertical", pdffont),
    (IdentityCMap, "decode", cmapdb),
    (FileUnicodeMap, "get_unichr", cmapdb),
    (PDFPageAggregatorWithMarkedContent, "render_char", plumber_page),
    (PDFPageAggregatorWithMarkedContent, "tag_cur_item", plumber_page),
    (PDFPageAggregatorWithMarkedContent, "handle_undefined_char", converter),
    (converter.PDFLayoutAnalyzer, "render_char", converter),
    (LTChar, "__init__", layout),
    (LTContainer, "add", layout),
    (LTContainer, "extend", layout),
)
_CID_ORIGINALS = tuple(
    (owner, name, fn, fn.__code__)
    for owner, name, module in _CID_METHODS
    if type(fn := getattr(owner, name)) is FunctionType
    and fn.__code__.co_filename == module.__file__
)
_SAFE_FLOAT = casting.safe_float
_UNPACK = cmapdb.struct.unpack
_LT_ADD = LTContainer.add
_LT_EXTEND = LTContainer.extend
_CID_DECODE = PDFCIDFont.decode
_IDENTITY_DECODE = IdentityCMap.decode
_CID_DECODE_CODE = getattr(_CID_DECODE, "__code__", None)
_IDENTITY_DECODE_CODE = getattr(_IDENTITY_DECODE, "__code__", None)
_STOCK_DECODERS = (
    getattr(_CID_DECODE_CODE, "co_filename", None) == pdffont.__file__
    and getattr(_IDENTITY_DECODE_CODE, "co_filename", None) == cmapdb.__file__
    and type(_UNPACK) is BuiltinFunctionType
    and _UNPACK.__module__ == "_struct" and _UNPACK.__name__ == "unpack"
)


def _stock_cid_hooks() -> bool:
    return (len(_CID_ORIGINALS) == len(_CID_METHODS)
            and pdffont.safe_float is _SAFE_FLOAT
            and getattr(getattr(_SAFE_FLOAT, "__code__", None), "co_filename", None) == casting.__file__
            and converter.LTChar is LTChar and LTChar.__new__ is object.__new__
            and all(getattr(owner, name, None) is fn and fn.__code__ is code
                    for owner, name, fn, code in _CID_ORIGINALS))


class NativeInterpreter(PDFPageInterpreter):
    """Dispatch bounded content streams to stock pdfminer operator handlers."""

    def execute(self, streams: Sequence[object]) -> None:
        if type(self) is not NativeInterpreter or type(self.device) is not NativePageAggregator:
            self._execute(streams)
            return
        # Stock init_resources has already bound indirect and descendant fonts.
        # Each subinterpreter supplies its own scope and restores its caller's.
        previous = self.device._font_scope
        self.device._font_scope = {id(font): font for font in self.fontmap.values()}
        try:
            self._execute(streams)
        finally:
            self.device._font_scope = previous

    def _execute(self, streams: Sequence[object]) -> None:
        if (type(self) is not NativeInterpreter or _parse_content is None
                or len(streams) != 1 or settings.STRICT
                or any(logger.isEnabledFor(logging.DEBUG) for logger in _LOGGERS)):
            super().execute(streams)
            return

        stream = stream_value(streams[0])
        # Preserve upstream tracking and warnings for ineligible stream IDs.
        if stream.objid is None or stream.objid in self.parent_stream_ids:
            super().execute(streams)
            return

        data = stream.get_data()
        # Audited handlers consume operands but never add to the stack. An
        # initially empty stack stays empty if every arity matches, including
        # zero-arity color handlers that pop their own operands.
        if _prepare_dispatch is not None and not self.argstack:
            dispatch = _prepare_dispatch(data, LIT, KWD, self, _OPERATORS)
            if dispatch is not None:
                self.stream_ids.clear()
                self.stream_ids.add(stream.objid)
                dispatch.run()
                return

        # A declined plan has not invoked any handlers or changed stream IDs.
        ops = _parse_content(data, LIT, KWD)
        if ops is None:
            super().execute(streams)
            return

        self.stream_ids.clear()
        self.stream_ids.add(stream.objid)
        # Match PDFPageInterpreter.execute's tolerant operator dispatch semantics.
        # In particular, unknown operators leave the existing operand stack intact.
        for operands, name in ops:
            operator = _OPERATORS.get(name) if name is not None else None
            if operator is None:
                self.argstack.extend(operands)
                continue
            method, arity = operator
            if not self.argstack and len(operands) == arity:
                method(self, *operands)
                continue
            self.argstack.extend(operands)
            args = self.pop(arity)
            if len(args) == arity:
                method(self, *args)


class NativePageAggregator(PDFPageAggregatorWithMarkedContent):
    """Apply native geometry to audited horizontal text and straight lines."""

    _font_glyphs: dict[PDFFont, dict[int, _Glyph]]
    _cached_glyph_count: int
    _stock_painting = False
    _font_scope: dict[int, PDFFont] | None = None

    def paint_path(
        self, gstate: PDFGraphicState, stroke: bool, fill: bool, evenodd: bool,
        path: Sequence[PathSegment],
    ) -> None:
        if self._stock_painting or _straight_line is None or settings.STRICT:
            super().paint_path(gstate, stroke, fill, evenodd, path)
            return
        plan = None
        closed = False
        if type(path) is list:
            length = len(path)
            closed = length == 3 and path[2] == ("h",)
            if length == 2 or closed:
                move, line = path[0], path[1]
                if len(move) == 3 and len(line) == 3 and move[0] == "m" and line[0] == "l":
                    try:
                        plan = _straight_line(self.ctm, move, line)
                    except (TypeError, OverflowError):
                        pass
        if plan is None:
            # Compound paths recursively call this override. Keep their
            # children in stock rendering once the parent is declined.
            self._stock_painting = True
            try:
                super().paint_path(gstate, stroke, fill, evenodd, path)
            finally:
                self._stock_painting = False
            return

        first, last, bbox, width, height = plan
        item = LTLine.__new__(LTLine)
        item.x0, item.y0, item.x1, item.y1 = bbox
        item.width, item.height, item.bbox = width, height, bbox
        item.pts = [first, last]
        item.linewidth = gstate.linewidth
        item.stroke, item.fill, item.evenodd = stroke, fill, evenodd
        item.stroking_color, item.non_stroking_color = gstate.scolor, gstate.ncolor
        # pdfminer stores nested points despite the annotation.
        original_path: list[tuple[str, Point] | tuple[str]] = [("m", first), ("l", last)]
        if closed:
            original_path.append(("h",))
        item.original_path = cast(list[PathSegment], original_path)
        item.dashing_style = gstate.dash
        self.cur_item.add(item)
        self.tag_cur_item()

    def begin_page(self, page: PDFPage, ctm: Matrix) -> None:
        self._font_glyphs = {}
        self._cached_glyph_count = 0
        super().begin_page(page, ctm)

    def _prepare_text(self, seq: PDFTextSeq, font: PDFFont) -> list[_Glyph | int | float] | None:
        if not isinstance(seq, (list, tuple)) or not 0 < len(seq) <= _MAX_TEXT_RUN:
            return None
        # Each supported decoder emits at most one CID per input byte.
        # Check the budget before decoding or creating any glyphs.
        size = 0
        for obj in seq:
            if type(obj) is bytes:
                size += len(obj)
            elif type(obj) in (int, float):
                size += 1
            else:
                return None
            if size > _MAX_TEXT_RUN:
                return None

        glyphs = self._font_glyphs.get(font)
        if glyphs is None:
            glyphs = {}
        items: list[_Glyph | int | float] = []
        for obj in seq:
            if isinstance(obj, bytes):
                for cid in font.decode(obj):
                    glyph = glyphs.get(cid)
                    if glyph is None:
                        try:
                            text = font.to_unichr(cid)
                        except PDFUnicodeNotDefined:
                            text = self.handle_undefined_char(font, cid)
                        if not isinstance(text, str):
                            return None
                        glyph = font.char_width(cid), text, cid == 32
                        if self._cached_glyph_count < _MAX_CACHED_GLYPHS:
                            if not glyphs:
                                self._font_glyphs[font] = glyphs
                            glyphs[cid] = glyph
                            self._cached_glyph_count += 1
                    items.append(glyph)
            else:
                items.append(obj)
        return items

    def render_string_horizontal(
        self, seq: PDFTextSeq, matrix: Matrix, pos: Point, font: PDFFont,
        fontsize: float, scaling: float, charspace: float, wordspace: float,
        rise: float, dxscale: float, ncs: PDFColorSpace, graphicstate: PDFGraphicState,
    ) -> Point:
        plan = None
        if (_horizontal_glyphs is not None and type(font) in _HORIZONTAL_FONTS
                and type(font.fontname) is str
                and not settings.STRICT
                and not _TEXT_LOGGERS[0].isEnabledFor(logging.DEBUG)
                and not _TEXT_LOGGERS[1].isEnabledFor(logging.DEBUG)):
            cid_font = font if type(font) is PDFCIDFont else None
            cmap = cid_font.cmap if cid_font is not None else None
            if type(cmap) is not IdentityCMap:
                cid_font = None
            if cid_font is not None and (not _STOCK_DECODERS or PDFCIDFont.decode is not _CID_DECODE
                    or IdentityCMap.decode is not _IDENTITY_DECODE
                    or _CID_DECODE.__code__ is not _CID_DECODE_CODE
                    or _IDENTITY_DECODE.__code__ is not _IDENTITY_DECODE_CODE
                    or cmapdb.struct.unpack is not _UNPACK
                    or "decode" in cid_font.__dict__ or "decode" in cmap.__dict__):
                return super().render_string_horizontal(
                    seq, matrix, pos, font, fontsize, scaling, charspace, wordspace,
                    rise, dxscale, ncs, graphicstate,
                )
            cached_glyphs = self._font_glyphs.get(font) if cid_font is not None else None
            if _identity_cached_glyphs is not None and cached_glyphs:
                try:
                    plan = _identity_cached_glyphs(
                        seq, cached_glyphs, matrix, pos, fontsize, scaling, charspace, wordspace,
                        rise, dxscale, font.get_descent(),
                    )
                except (PDFException, ArithmeticError, LookupError, TypeError, ValueError):
                    pass
            if (plan is None and cid_font is not None and _bound_cid_glyphs is not None
                    and type(seq) is list and len(seq) >= _MIN_BOUND_CID_ITEMS
                    and cid_font.vertical is False
                    and type(cid_font.unicode_map) is FileUnicodeMap
                    and self._font_scope is not None and id(cid_font) in self._font_scope):
                item = self.cur_item
                if (_stock_cid_hooks() and type(self) is NativePageAggregator
                        and vars(cid_font).keys().isdisjoint(_FONT_HOOKS)
                        and vars(self).keys().isdisjoint(_DEVICE_HOOKS)
                        and "get_unichr" not in vars(cid_font.unicode_map)
                        and type(cid_font.disps) is dict and not cid_font.disps
                        and type(cid_font.descent) in (int, float)
                        and type(cid_font.vscale) is float
                        and type(item) in (LTPage, LTFigure)
                        and getattr(item.add, "__func__", None) is _LT_ADD
                        and getattr(item.extend, "__func__", None) is _LT_EXTEND):
                    cache = cached_glyphs if cached_glyphs is not None else {}
                    prepared = _bound_cid_glyphs(
                        seq, cid_font, cid_font.vertical, cache,
                        _MAX_CACHED_GLYPHS - self._cached_glyph_count,
                        matrix, pos, fontsize, scaling, charspace, wordspace,
                        rise, dxscale, font.get_descent(),
                    )
                    if prepared is not None:
                        plan, added = prepared
                        if added:
                            if cached_glyphs is None:
                                self._font_glyphs[font] = cache
                            self._cached_glyph_count += added
                if plan is None:
                    return super().render_string_horizontal(
                        seq, matrix, pos, font, fontsize, scaling, charspace, wordspace,
                        rise, dxscale, ncs, graphicstate,
                    )
            if plan is None:
                try:
                    items = self._prepare_text(seq, font)
                    if items:
                        plan = _horizontal_glyphs(
                            items, matrix, pos, fontsize, scaling, charspace, wordspace,
                            rise, dxscale, font.get_descent(),
                        )
                except (PDFException, ArithmeticError, LookupError, TypeError, ValueError):
                    # Preserve malformed-font errors and their order in stock rendering.
                    pass
        if plan is None:
            return super().render_string_horizontal(
                seq, matrix, pos, font, fontsize, scaling, charspace, wordspace,
                rise, dxscale, ncs, graphicstate,
            )

        x, upright, glyphs = plan
        a, b, c, d, _, _ = matrix
        # Populate the same LTChar fields as pdfminer after the complete run
        # has been accepted. Extend the device only after preparing all items.
        new_char = LTChar.__new__
        fontname, mcid, tag = font.fontname, self.cur_mcid, self.cur_tag
        rendered = []
        for text, tx, ty, advance, bbox, width, height in glyphs:
            char = new_char(LTChar)
            char._text = text
            char.matrix = (a, b, c, d, tx, ty)
            char.fontname = fontname
            char.ncs = ncs
            char.graphicstate = graphicstate
            char.adv = advance
            char.upright = upright
            char.x0, char.y0, char.x1, char.y1 = bbox
            char.width, char.height, char.size, char.bbox = width, height, height, bbox
            char.mcid, char.tag = mcid, tag  # type: ignore[attr-defined]
            rendered.append(char)
        self.cur_item.extend(rendered)
        return x, pos[1]
