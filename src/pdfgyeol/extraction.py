"""Lossless-to-pdfplumber character extraction, without layout inference or OCR."""

from collections.abc import Iterator, Sequence
from hashlib import sha256
from importlib.metadata import version
from io import BufferedReader
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast
from unicodedata import normalize

import pdfplumber
from pdfminer import settings
from pdfminer.layout import LTChar, LTContainer, LTItem, LTLine, LTPage
from pdfminer.pdfinterp import PDFPageInterpreter
from pdfminer.utils import Point
from pdfplumber.page import Page as PDFPage
from pdfplumber.pdf import PDF

from .models import (
    BBox, Color, Document, ImageEvidence, Page, PageKind, PathSegment, PatternColor,
    TextFragment, TextStyle, VectorEvidence, VectorKind,
)

if TYPE_CHECKING:
    from ._native import GlyphBatch
    from ._native_extraction import NativePageAggregator

_GLYPH_BATCH = 1024
_LINE_BATCH = 1024


class _ExtractionPage(PDFPage):
    """Project the fields this extractor uses during pdfplumber's layout walk."""

    _project_lines = False

    def process_object(self, obj: LTItem) -> dict[str, Any]:
        if type(obj) is not LTChar or not isinstance(obj.fontname, str):
            if type(obj) is LTLine and self._project_lines and obj.original_path is not None:
                return self._line_object(obj)
            return super().process_object(obj)

        media_x, media_top = self.mediabox[:2]
        height = self.height
        text = obj.get_text()
        if self.pdf.unicode_norm is not None:
            text = normalize(self.pdf.unicode_norm, text)
        stroke, fill = obj.graphicstate.scolor, obj.graphicstate.ncolor
        # Match Page.process_object's arithmetic order before _bbox rebases the result.
        return {
            "object_type": "char",
            "text": text,
            "fontname": obj.fontname,
            "size": obj.size,
            "x0": obj.x0 + media_x if media_x != 0 else obj.x0,
            "x1": obj.x1 + media_x if media_x != 0 else obj.x1,
            "top": (height - obj.y1) + media_top,
            "bottom": (height - obj.y0) + media_top,
            "stroking_color": stroke if isinstance(stroke, tuple) else (stroke,),
            "non_stroking_color": fill if isinstance(fill, tuple) else (fill,),
            "matrix": obj.matrix,
            "adv": obj.adv,
            "upright": obj.upright,
        }

    def _line_object(self, obj: LTLine) -> dict[str, Any]:
        media_x, media_top = self.mediabox[:2]
        height = self.height
        # pdfplumber's path contains nested points despite the LTLine annotation.
        path = cast(list[tuple[str, *tuple[Point, ...]]], obj.original_path)
        point2coord = self.point2coord
        return {
            "object_type": "line",
            "x0": obj.x0 + media_x if media_x != 0 else obj.x0,
            "x1": obj.x1 + media_x if media_x != 0 else obj.x1,
            "top": (height - obj.y1) + media_top,
            "bottom": (height - obj.y0) + media_top,
            "pts": list(map(point2coord, obj.pts)),
            "path": [(command, *map(point2coord, points)) for command, *points in path],
            "linewidth": obj.linewidth,
            "stroke": obj.stroke,
            "fill": obj.fill,
            "evenodd": obj.evenodd,
            # The audited interpreter supplies only numbers, pattern names,
            # and tuples here. Dash is taken verbatim by pdfplumber.
            "stroking_color": obj.stroking_color,
            "non_stroking_color": obj.non_stroking_color,
            "dash": obj.dashing_style,
        }


class _NativePage(_ExtractionPage):
    _project_lines = True

    def _source_lines(
        self, items: Sequence[LTItem], page_id: str,
        geometry: tuple[float, float, float, float, float],
    ) -> list[VectorEvidence] | None:
        try:
            from ._native import assemble_lines
        except ImportError:
            return None

        constructors = (BBox, PathSegment, VectorEvidence, PatternColor)
        lines: list[VectorEvidence] = []
        batch: list[LTLine] = []

        def flush() -> bool:
            try:
                records = assemble_lines(
                    batch, page_id, self.page_number, len(lines), geometry, constructors,
                )
            except (AttributeError, IndexError, TypeError, OverflowError, ValueError):
                return False
            if records is None:
                return False
            lines.extend(records)
            batch.clear()
            return True

        for item in items:
            if type(item) is LTLine:
                batch.append(item)
                if len(batch) == _LINE_BATCH and not flush():
                    # Discard prior line batches before projecting stock objects.
                    return None
        if batch and not flush():
            return None
        return lines

    def _source_objects(
        self, page_id: str, origin: tuple[float, float],
        glyph_batch: "type[GlyphBatch] | None" = None,
    ) -> tuple[tuple[TextFragment, ...], dict[str, list[dict[str, Any]]], list[VectorEvidence]] | None:
        if (settings.STRICT or self.pdf.laparams is not None
                or self.pdf.unicode_norm is not None or hasattr(self, "_objects")):
            return None
        try:
            from ._native import assemble_glyphs
        except ImportError:
            return None

        geometry = (*self.mediabox[:2], self.height, *origin)
        constructors = (BBox, TextStyle, TextFragment, PatternColor)
        remaining = []
        fragments: list[TextFragment] = []
        batch: list[LTChar] = []
        objects: dict[str, list[dict[str, Any]]] = {}

        def project(char: dict[str, Any]) -> None:
            fragments.append(_fragment(char, page_id, self.page_number, len(fragments), origin))

        def flush() -> bool:
            try:
                records = assemble_glyphs(
                    batch, page_id, self.page_number, len(fragments), geometry, constructors,
                )
            except (AttributeError, TypeError, OverflowError):
                records = None
            if records is None:
                if glyph_batch is None:
                    return False
                for char in batch:
                    project(self.process_object(char))
            else:
                fragments.extend(records)
            batch.clear()
            return True

        for item in _layout_leaves(self.layout._objs):
            if type(item) is LTChar:
                batch.append(item)
                if len(batch) == _GLYPH_BATCH and not flush():
                    return None
            elif glyph_batch is not None and isinstance(item, glyph_batch):
                if batch:
                    flush()
                records = item.assemble(page_id, self.page_number, len(fragments), geometry, constructors)
                if records is None:
                    for char in _restore_glyphs(item):
                        project(self.process_object(char))
                else:
                    fragments.extend(records)
            elif isinstance(item, LTChar):
                if glyph_batch is None:
                    return None
                if batch:
                    flush()
                project(self.process_object(item))
            elif glyph_batch is not None and type(item) is not LTLine:
                # In the mixed walk never replay previous fragments even if a
                # custom projection classifies this leaf as another char.
                obj = self.process_object(item)
                kind = obj["object_type"]
                if kind == "char":
                    if batch:
                        flush()
                    project(obj)
                elif kind != "anno":
                    objects.setdefault(kind, []).append(obj)
            else:
                remaining.append(item)
        if batch and not flush():
            return None

        # Delay stock object projection until every glyph batch was accepted.
        # An unsupported glyph replays the page through the existing path.
        lines = self._source_lines(remaining, page_id, geometry)
        for item in remaining:
            if lines is not None and type(item) is LTLine:
                continue
            obj = self.process_object(item)
            kind = obj["object_type"]
            if kind == "char" or (lines is not None and kind == "line"):
                return None
            if kind != "anno":
                objects.setdefault(kind, []).append(obj)
        return tuple(fragments), objects, lines if lines is not None else []

    @property
    def layout(self) -> LTPage:
        if not hasattr(self, "_layout"):
            from ._native_extraction import NativeInterpreter

            _NativePage._build_layout(self, NativeInterpreter)
        return self._layout

    def _build_layout(
        self, interpreter_type: type[PDFPageInterpreter],
        device_type: "type[NativePageAggregator] | None" = None,
    ) -> None:
        # Match pdfplumber's Page.layout with the audited interpreter adapter.
        from pdfplumber.utils.exceptions import PdfminerException

        from ._native_extraction import NativePageAggregator

        device = (device_type or NativePageAggregator)(
            self.pdf.rsrcmgr, pageno=self.page_number, laparams=self.pdf.laparams,
        )
        interpreter = interpreter_type(self.pdf.rsrcmgr, device)
        try:
            interpreter.process_page(self.page_obj)
        except Exception as error:
            raise PdfminerException(error)
        self._layout: LTPage = device.get_result()


def _color(value: Any) -> Color:
    if value is None:
        return None
    if isinstance(value, str):
        return PatternColor(value)

    pattern_name: str | None = None
    if isinstance(value, (tuple, list)):
        # pdfplumber wraps a character's pattern name in a one-element tuple.
        if len(value) == 1 and isinstance(value[0], str):
            return PatternColor(value[0])
        if (len(value) == 2 and isinstance(value[1], str)
                and isinstance(value[0], (int, float, tuple, list))):
            value, pattern_name = value

    components: tuple[float, ...]
    if isinstance(value, (int, float)):
        components = (float(value),)
    else:
        components = tuple(float(component) for component in value)
    return PatternColor(pattern_name, components) if pattern_name is not None else components


def _bbox(obj: dict[str, Any], origin: tuple[float, float]) -> BBox:
    x, y = origin
    return BBox(
        float(obj["x0"]) - x, float(obj["top"]) - y,
        float(obj["x1"]) - x, float(obj["bottom"]) - y,
    )


def _points(points: Any, origin: tuple[float, float]) -> tuple[tuple[float, float], ...]:
    x, y = origin
    return tuple((float(px) - x, float(py) - y) for px, py in points)


def _layout_leaves(items: Sequence[LTItem]) -> Iterator[LTItem]:
    # The audited pdfplumber walk skips containers when LAParams are absent.
    for item in items:
        if isinstance(item, LTContainer):
            yield from _layout_leaves(item._objs)
        else:
            yield item


class _GlyphSnapshot:
    pass


def _restore_glyphs(batch: "GlyphBatch") -> Iterator[LTChar]:
    # The run was already positioned while the old construction hooks were
    # active. Reconstitute its fields without invoking newly installed hooks.
    for snapshot in batch.materialize(_GlyphSnapshot):
        char = object.__new__(LTChar)
        object.__getattribute__(char, "__dict__").update(vars(snapshot))
        yield char


def _fragment(
    char: dict[str, Any], page_id: str, number: int, index: int, origin: tuple[float, float],
) -> TextFragment:
    return TextFragment(
        id=f"{page_id}:c{index:08d}", page_id=page_id,
        page_number=number, source_index=index, text=char["text"],
        bbox=_bbox(char, origin),
        style=TextStyle(
            font_name=char["fontname"], size=float(char["size"]),
            upright=bool(char["upright"]),
            stroking_color=_color(char.get("stroking_color")),
            non_stroking_color=_color(char.get("non_stroking_color")),
        ),
        source_matrix=tuple(float(value) for value in char["matrix"]),
        advance=float(char["adv"]),
    )


def _extract_page(source: PDFPage, document_id: str) -> Page:
    number = source.page_number
    page_id = f"{document_id}:p{number:06d}"
    origin = (source.bbox[0], source.bbox[1])
    native = source._source_objects(page_id, origin) if isinstance(source, _NativePage) else None
    if native is None:
        fragments = tuple(
            _fragment(char, page_id, number, index, origin)
            for index, char in enumerate(source.chars)
        )
        objects = source.objects
        vectors: list[VectorEvidence] = []
    else:
        fragments, objects, vectors = native
    # Keep native shapes once: page.edges would duplicate rect/curve geometry.
    object_groups: tuple[tuple[VectorKind, list[dict[str, Any]]], ...] = (
        ("line", objects.get("line", [])), ("rect", objects.get("rect", [])),
        ("curve", objects.get("curve", [])),
    )
    for kind, shapes in object_groups:
        for index, obj in enumerate(shapes):
            dash = obj.get("dash")
            vectors.append(VectorEvidence(
                id=f"{page_id}:{kind}{index:08d}", page_id=page_id,
                page_number=number, source_index=index, kind=kind,
                bbox=_bbox(obj, origin), points=_points(obj.get("pts", ()), origin),
                path=tuple(
                    PathSegment(segment[0], _points(segment[1:], origin))
                    for segment in obj.get("path", ())
                ),
                line_width=float(obj.get("linewidth", 0)),
                stroke=bool(obj.get("stroke", False)),
                fill=bool(obj.get("fill", False)),
                even_odd=bool(obj.get("evenodd", False)),
                stroking_color=_color(obj.get("stroking_color")),
                non_stroking_color=_color(obj.get("non_stroking_color")),
                dash=None if dash is None else (tuple(float(n) for n in dash[0]), float(dash[1])),
            ))
    images = tuple(
        ImageEvidence(
            id=f"{page_id}:image{index:08d}", page_id=page_id,
            page_number=number, source_index=index, bbox=_bbox(obj, origin),
            source_size=(int(obj["srcsize"][0]), int(obj["srcsize"][1])),
            bits=obj.get("bits"), image_mask=bool(obj.get("imagemask", False)),
        )
        for index, obj in enumerate(objects.get("image", []))
    )
    if fragments:
        page_kind = PageKind.TEXT
    elif images:
        page_kind = PageKind.IMAGE_ONLY
    elif vectors:
        page_kind = PageKind.VECTOR_ONLY
    else:
        page_kind = PageKind.BLANK
    return Page(
        id=page_id, page_number=number, width=float(source.width),
        height=float(source.height), rotation=int(source.rotation),
        source_bbox=BBox(*(float(n) for n in source.bbox)), kind=page_kind,
        fragments=fragments, vectors=tuple(vectors), images=images,
    )


class _PDFOpener(Protocol):
    def __call__(self, stream: BufferedReader, *, password: str | None) -> PDF: ...


def extract_pdf(path: str | Path, *, password: str | None = None) -> Document:
    """Read all pages; propagate I/O/password/parser errors rather than invent blank pages.

    IDs use file SHA-256 + schema namespace + page/type/source index. Native char
    order and original text are retained, without sorting, filtering, deduplication,
    word extraction or Unicode normalization. This order is NOT reading order.

    """
    return _extract_pdf(path, password=password)


def _extract_pdf(
    path: str | Path, *, password: str | None, opener: _PDFOpener | None = None,
    native_page: type[_NativePage] | None = None,
) -> Document:
    # Hash and parse the same open file, without loading the whole file into memory.
    with Path(path).open("rb") as stream:
        digest = sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        checksum = digest.hexdigest()
        document_id = f"pdfgyeol:v1:{checksum}"
        stream.seek(0)
        plumber_version = version("pdfplumber")
        miner_version = version("pdfminer.six")
        # Use stock pdfplumber object processing until dependency upgrades
        # have been audited for the projected fields and native extraction.
        project_chars = (plumber_version, miner_version) == ("0.11.11", "20260107")
        page_class = _ExtractionPage
        if project_chars:
            from ._native_extraction import native_available

            if native_available():
                page_class = native_page or _NativePage
        open_pdf = opener if opener is not None and project_chars else pdfplumber.open
        with open_pdf(stream, password=password) as pdf:
            pages = []
            for source in pdf.pages:
                if project_chars and (native_page is None or type(source) is not page_class):
                    source = page_class(
                        pdf, source.page_obj, source.page_number, source.initial_doctop,
                    )
                try:
                    pages.append(_extract_page(source, document_id))
                finally:
                    source.close()
    return Document(
        id=document_id, sha256=checksum, schema_version="1",
        extractor_version=f"pdfplumber/{plumber_version};pdfminer.six/{miner_version}",
        pages=tuple(pages),
    )
