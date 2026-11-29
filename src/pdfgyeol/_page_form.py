"""Private page-tree and Form program over the existing document resolver.

Public callers keep the existing document, page-tree and interpreter
entrypoints. This mode owns page traversal and Form Do dispatch. Private
class-level replacements of those entrypoints can see different calls.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Sequence
from io import BufferedReader
from itertools import repeat
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, cast

from pdfminer import settings
from pdfminer.layout import LTPage
from pdfminer.pdfdocument import PDFBaseXRef, PDFNoPageLabels, PDFXRef
from pdfminer.pdfexceptions import PDFObjectNotFound
from pdfminer.pdfinterp import LITERAL_FORM, LITERAL_IMAGE, PDFInterpreterError
from pdfminer.pdfpage import LITERAL_PAGE, LITERAL_PAGES, PDFPage
from pdfminer.pdfparser import PDFParser
from pdfminer.pdftypes import PDFObjRef, PDFStream, dict_value, list_value, stream_value
from pdfminer.psparser import literal_name
from pdfminer.utils import MATRIX_IDENTITY, Matrix, mult_matrix
from pdfplumber.pdf import PDF
from pdfplumber.page import Page
from pdfplumber.utils.exceptions import PdfminerException

from ._container import _ContainerPDF, open_container
from ._native_extraction import NativeInterpreter, _LOGGERS, _OPERATORS
from ._resolver import _DirectLocation, _ResolverDocument, _open_resolver
from .extraction import _NativePage

if TYPE_CHECKING:
    from .api import ParsedDocument
    from .decision import DecisionConfig, DecisionProvider
    from .layout_models import LayoutConfig
    from .models import Document
    from ._native import PageTree

_new_tree: type[PageTree] | None
_execute_xobject: Callable[..., bool] | None
try:
    from ._native import PageTree, execute_xobject
except ImportError:
    _new_tree = None
    _execute_xobject = None
else:
    _new_tree = PageTree
    _execute_xobject = execute_xobject

_PAGE_LOG = logging.getLogger("pdfminer.pdfpage")


class _ClassicResolverXRef(PDFBaseXRef):
    """Observe the settled stock position once. The table stays in place."""

    def __init__(self, stock: PDFXRef, location: _DirectLocation) -> None:
        self.stock = stock
        self._location = location

    def get_pos(self, objid: int) -> tuple[int | None, int, int]:
        self._location.current = None
        position = self.stock.get_pos(objid)
        self._location.note(objid, position)
        return position

    def get_trailer(self) -> dict[str, Any]:
        return self.stock.get_trailer()

    def get_objids(self) -> Iterable[int]:
        return self.stock.get_objids()


class _PageDocument(_ResolverDocument):
    def __init__(self, parser: PDFParser) -> None:
        self._owns_pages = False
        super().__init__(parser)

    def _bind_xrefs(self, xrefs: list[PDFBaseXRef]) -> None:
        super()._bind_xrefs(xrefs)
        if self._owns_xrefs:
            self._owns_pages = True
            return
        if settings.STRICT or not 0 < len(xrefs) <= 16:
            return
        classic: list[PDFBaseXRef] = []
        for xref in xrefs:
            if type(xref) is not PDFXRef:
                return
            fields = object.__getattribute__(xref, "__dict__")
            trailer = fields.get("trailer")
            if "get_pos" in fields or type(trailer) is not dict or "Encrypt" in trailer or "XRefStm" in trailer:
                return
            classic.append(_ClassicResolverXRef(xref, self._direct_location))
        xrefs[:] = classic
        self._owns_pages = True


class _FormInterpreter(NativeInterpreter):
    def execute(self, streams: Sequence[object]) -> None:
        if type(self) is _FormInterpreter:
            NativeInterpreter._execute_native(self, streams, _FORM_OPERATORS)
        else:
            super().execute(streams)

    def do_Do(self, operand: Any) -> None:
        run = _execute_xobject
        if run is None or settings.STRICT or any(logger.isEnabledFor(logging.DEBUG) for logger in _LOGGERS):
            super().do_Do(operand)
            return
        run(self, literal_name(operand), stream_value, LITERAL_FORM, mult_matrix)

    def _form_parts(self, stream: PDFStream) -> tuple[object, Matrix, dict[Any, Any]]:
        bbox = list_value(stream["BBox"])
        matrix = cast(Matrix, list_value(stream.get("Matrix", MATRIX_IDENTITY)))
        local = stream.get("Resources")
        return bbox, matrix, dict_value(local) if local else self.resources.copy()

    def _missing_xobject(self, name: str, error: KeyError) -> None:
        if settings.STRICT:
            raise PDFInterpreterError(f"Undefined xobject id: {name!r}") from error

    def _render_other_xobject(self, name: str, stream: PDFStream, subtype: object) -> None:
        if subtype is LITERAL_IMAGE and "Width" in stream and "Height" in stream:
            self.device.begin_figure(name, (0, 0, 1, 1), MATRIX_IDENTITY)
            self.device.render_image(name, stream)
            self.device.end_figure(name)


_FORM_OPERATORS = {**_OPERATORS, "Do": (_FormInterpreter.do_Do, 1)}


class _PageTreePage(_NativePage):
    @property
    def layout(self) -> LTPage:
        if not isinstance(self.pdf, _PageTreePDF) or not self.pdf._using_tree:
            return super().layout
        if not hasattr(self, "_layout"):
            _NativePage._build_layout(self, self.pdf._interpreter_type)
        return self._layout


class _PageTreePDF(_ContainerPDF):
    _interpreter_type: type[_FormInterpreter] = _FormInterpreter
    _started_tree = False
    _using_tree = False

    @property
    def pages(self) -> list[Page]:
        if hasattr(self, "_pages"):
            return self._pages
        start = _new_tree
        doc = self.doc
        if (
            start is None or not isinstance(doc, _PageDocument) or not doc._owns_pages
            or doc.encryption is not None or settings.STRICT or _PAGE_LOG.isEnabledFor(logging.DEBUG)
            or type(PDFPage.INHERITABLE_ATTRS) is not set
            or type(doc.catalog) is not dict or type(doc.catalog.get("Pages")) not in (PDFObjRef, int)
        ):
            return super().pages

        self._started_tree = self._using_tree = True
        self._pages = []
        doctop: int | float = 0
        for number, page in enumerate(self._iterate_pages(doc, start), 1):
            if self.pages_to_parse is not None and number not in self.pages_to_parse:
                continue
            leaf = _PageTreePage(self, page, page_number=number, initial_doctop=doctop)
            self._pages.append(leaf)
            doctop += leaf.height
        return self._pages

    def close(self) -> None:
        if not self._started_tree:
            super().close()
            return
        # PDF.close flushes _pages before closing pages. Retain the
        # constructed leaves through cleanup without calling pages again.
        pages = getattr(self, "_pages", ())
        self.flush_cache()
        for page in pages:
            page.close()
        if not self.stream_is_external:
            self.stream.close()

    def _iterate_pages(self, doc: _PageDocument, start: type[PageTree]) -> Iterator[PDFPage]:
        def resolve(node: object) -> tuple[int, dict[str, Any]]:
            if isinstance(node, int):
                return node, dict_value(doc.getobj(node)).copy()
            reference = cast(PDFObjRef, node)
            return reference.objid, dict_value(reference).copy()

        try:
            labels: Iterator[str | None]
            try:
                labels = doc.get_page_labels()
            except PDFNoPageLabels:
                labels = repeat(None)
            tree = start(doc.catalog["Pages"], doc.catalog, PDFPage, LITERAL_PAGES, LITERAL_PAGE)
            leaves = False
            while (node := tree.next_page(resolve, list_value, settings.STRICT)) is not None:
                objid, attrs = node
                yield PDFPage(doc, objid, attrs, next(labels))
                leaves = True
            if not leaves:
                # Stock's orphan-page scan follows a walk with no leaves.
                # The native walk has finished, so scan without replaying it.
                self._using_tree = False
                yield from self._scan_pages(doc, labels)
        except Exception as error:
            raise PdfminerException(error)

    @staticmethod
    def _scan_pages(doc: _PageDocument, labels: Iterator[str | None]) -> Iterator[PDFPage]:
        for xref in doc.xrefs:
            for objid in xref.get_objids():
                try:
                    value = doc.getobj(objid)
                    if isinstance(value, dict) and value.get("Type") is LITERAL_PAGE:
                        yield PDFPage(doc, objid, value, next(labels))
                except PDFObjectNotFound:
                    pass


def _open_page_form(
    stream: BufferedReader, *, password: str | None, pdf_type: type[_PageTreePDF] = _PageTreePDF,
) -> PDF:
    if _new_tree is None or _execute_xobject is None:
        return _open_resolver(stream, password=password)
    return open_container(stream, password=password, document_type=_PageDocument, pdf_type=pdf_type)


def _extract_page_form(path: str | Path, *, password: str | None = None) -> Document:
    from .extraction import _extract_pdf

    return _extract_pdf(path, password=password, opener=_open_page_form, native_page=_PageTreePage)


def _parse_page_form(
    path: str | Path, *, password: str | None = None, layout_config: LayoutConfig | None = None,
    decision_config: DecisionConfig | None = None, provider: DecisionProvider | None = None,
    insurance: bool = False,
) -> ParsedDocument:
    from .api import _parse_pdf

    return _parse_pdf(path, password=password, layout_config=layout_config,
                      decision_config=decision_config, provider=provider, insurance=insurance,
                      extractor=_extract_page_form)
