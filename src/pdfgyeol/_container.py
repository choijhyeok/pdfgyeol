"""Private resolver experiment for differential tests and measurement.

The experiment owns binary position queries and selected member decoding.
Class-level get_pos, PDFStreamParser and pdfplumber.open hooks may not run,
reference-factory calls can differ, and parsing errors in unused members
may occur later. Importing this module is also visible to a cold audit
observer. Public extraction uses the existing parser and its live hooks.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from io import BufferedReader
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

import pdfplumber
from pdfminer import pdfdocument, pdfparser, psparser, settings
from pdfminer.pdfdocument import LITERAL_OBJSTM, PDFBaseXRef, PDFDocument, PDFXRefStream
from pdfminer.pdfexceptions import PDFKeyError
from pdfminer.pdfinterp import PDFResourceManager
from pdfminer.pdfparser import PDFParser, PDFStreamParser, PDFSyntaxError
from pdfminer.pdftypes import PDFObjRef, PDFStream
from pdfminer.psparser import PSEOF
from pdfplumber.pdf import PDF
from pdfplumber.utils.exceptions import PdfminerException

if TYPE_CHECKING:
    from .api import ParsedDocument
    from .decision import DecisionConfig, DecisionProvider
    from .layout_models import LayoutConfig
    from .models import Document
    from ._native import BinaryXRef, ObjectStream

_index_xref: Callable[
    [bytes, tuple[int, int, int], list[tuple[int, int]]], "BinaryXRef | None",
] | None
_index_members: Callable[[bytes, int, int], "ObjectStream | None"] | None
try:
    from ._native import index_binary_xref, index_object_stream
except ImportError:
    _index_xref = None
    _index_members = None
else:
    _index_xref = index_binary_xref
    _index_members = index_object_stream

_LOGGERS = tuple(logging.getLogger(name) for name in (
    "pdfminer.pdfdocument", "pdfminer.pdfparser", "pdfminer.psparser",
))
_METADATA_LOG = logging.getLogger("pdfplumber.pdf")
_MAX_STREAMS = 32
_MAX_DECODED_BYTES = 4 * 1024 * 1024
_MAX_ID = (1 << 32) - 1
_MAX_SECTIONS = 256
_MAX_REVISIONS = 16


class _NativeXRef(PDFBaseXRef):
    """Serve consumed positions while keeping the original trailer and enumeration."""

    def __init__(self, stock: PDFXRefStream, plan: "BinaryXRef"):
        self.stock = stock
        self.plan = plan

    def get_trailer(self) -> dict[str, Any]:
        return self.stock.get_trailer()

    def get_objids(self) -> Iterable[int]:
        return self.stock.get_objids()

    def get_pos(self, objid: int) -> tuple[int | None, int, int]:
        if type(objid) is not int or not 0 <= objid <= _MAX_ID:
            return self.stock.get_pos(objid)
        position = self.plan.position(objid)
        if position is None:
            raise PDFKeyError(objid)
        return position


class _ContainerDocument(PDFDocument):
    def __init__(self, parser: PDFParser) -> None:
        self._reading_xref = False
        self._opening = True
        self._owns_xrefs = False
        self._member_bytes = 0
        self._member_plans: dict[int, tuple[PDFStream, bytes, int, ObjectStream]] = {}
        try:
            super().__init__(parser)
        finally:
            self._opening = False

    def read_xref_from(self, parser: PDFParser, start: int, xrefs: list[PDFBaseXRef]) -> None:
        # Let the live reader discover and decode the full revision chain.
        if self._reading_xref or not self._opening:
            super().read_xref_from(parser, start, xrefs)
            return
        self._reading_xref = True
        try:
            super().read_xref_from(parser, start, xrefs)
        finally:
            self._reading_xref = False
        self._bind_xrefs(xrefs)

    def _bind_xrefs(self, xrefs: list[PDFBaseXRef]) -> None:
        index_xref = _index_xref
        if index_xref is None or settings.STRICT or not 0 < len(xrefs) <= _MAX_REVISIONS:
            return
        replacements: list[PDFBaseXRef] = []
        for xref in xrefs:
            if type(xref) is not PDFXRefStream:
                # Classic/repair/hybrid chains and explicit instance lookup
                # overrides keep their live objects and ordinary callbacks.
                return
            fields = object.__getattribute__(xref, "__dict__")
            if "get_pos" in fields:
                return
            trailer, data, ranges = fields.get("trailer"), fields.get("data"), fields.get("ranges")
            widths = (fields.get("fl1"), fields.get("fl2"), fields.get("fl3"))
            if (
                type(trailer) is not dict or "Encrypt" in trailer or "XRefStm" in trailer
                or type(data) is not bytes
                or type(ranges) is not list or len(ranges) > _MAX_SECTIONS
            ):
                return
            a, b, c = widths
            if not (type(a) is int and type(b) is int and type(c) is int):
                return
            if any(not 0 <= w <= 8 for w in (a, b, c)) or fields.get("entlen") != a + b + c:
                return
            if any(
                type(section) is not tuple or len(section) != 2
                or any(type(n) is not int or not 0 <= n <= _MAX_ID for n in section)
                for section in ranges
            ):
                return
            plan = index_xref(data, (a, b, c), ranges)
            if plan is None:
                return
            replacements.append(self._native_xref(xref, plan))
        xrefs[:] = replacements
        self._owns_xrefs = True

    def _native_xref(self, stock: PDFXRefStream, plan: BinaryXRef) -> _NativeXRef:
        return _NativeXRef(stock, plan)

    def _member_ref(self, objid: int) -> PDFObjRef:
        factory: Callable[[_ContainerDocument, int], PDFObjRef] = getattr(pdfparser, "PDFObjRef")
        return factory(self, objid)

    def _getobj_objstm(self, stream: PDFStream, index: int, objid: int) -> object:
        if (
            not self._owns_xrefs or not self.caching or settings.STRICT or self.decipher is not None
            or type(stream) is not PDFStream or type(index) is not int or not 0 <= index <= _MAX_ID
            or type(objid) is not int or not 0 < objid <= _MAX_ID
        ):
            return super()._getobj_objstm(stream, index, objid)
        stream_id = stream.objid
        if type(stream_id) is not int or stream_id in self._parsed_objs:
            return super()._getobj_objstm(stream, index, objid)

        entry = self._member_plans.get(stream_id)
        if entry is None:
            prepare = _index_members
            attrs = stream.attrs
            if (
                prepare is None or len(self._member_plans) >= _MAX_STREAMS
                or self._member_bytes >= _MAX_DECODED_BYTES
                or type(attrs) is not dict or attrs.get("Type") is not LITERAL_OBJSTM
            ):
                return super()._getobj_objstm(stream, index, objid)
            count, first = attrs.get("N"), attrs.get("First")
            if (
                type(count) is not int or type(first) is not int
                or not 0 <= index < count <= 4096 or not 0 < first <= 65536
            ):
                return super()._getobj_objstm(stream, index, objid)
            data = stream.get_data()
            plan = (
                prepare(data, count, first)
                if type(data) is bytes and len(data) <= _MAX_DECODED_BYTES - self._member_bytes
                else None
            )
            if plan is None:
                return self._stock_member(data, stream_id, count, index)
        else:
            current_stream, data, count, plan = entry
            if current_stream is not stream:
                return super()._getobj_objstm(stream, index, objid)

        result = plan.member(index, objid, psparser.LIT, psparser.KWD, self._member_ref)
        if result is not None:
            if entry is None:
                self._member_plans[stream_id] = (stream, data, count, plan)
                self._member_bytes += len(data)
            # Stock getobj places the actual value and type-2 generation in
            # its normal document cache, including references and identity.
            return result[0]
        if entry is not None:
            del self._member_plans[stream_id]
            self._member_bytes -= len(data)
        return self._stock_member(data, stream_id, count, index)

    def _stock_member(self, data: bytes, stream_id: int, count: int, index: int) -> object:
        # The fallback takes the same decoded bytes, so a stream filter
        # callback is called once even when a member declines native decoding.
        factory: Callable[[bytes], PDFStreamParser] = getattr(pdfdocument, "PDFStreamParser")
        parser = factory(data)
        parser.set_document(self)
        objects: list[object] = []
        try:
            while True:
                _, value = parser.nextobject()
                objects.append(value)
        except PSEOF:
            pass
        self._parsed_objs[stream_id] = (objects, count)
        try:
            return objects[count * 2 + index]
        except IndexError as error:
            raise PDFSyntaxError(f"index too big: {index!r}") from error


class _ContainerPDF(PDF):
    """Own the document factory, then use pdfplumber's live page interface."""

    def __init__(
        self, stream: BufferedReader, pages: list[int] | None = None,
        document_type: type[_ContainerDocument] = _ContainerDocument,
    ) -> None:
        self.stream = stream
        self.stream_is_external = True
        self.path = None
        self.pages_to_parse = pages
        self.laparams = None
        self.password = None
        self.unicode_norm = None
        self.raise_unicode_errors = True
        try:
            self.doc = document_type(PDFParser(stream))
        except Exception as error:
            raise PdfminerException(error)
        self.rsrcmgr = PDFResourceManager()
        self.metadata = {}
        for info in self.doc.info:
            self.metadata.update(info)
        for key, value in self.metadata.items():
            try:
                decode: Callable[[object], object] = getattr(pdfplumber.pdf, "resolve_and_decode")
                self.metadata[key] = decode(value)
            except Exception as error:
                _METADATA_LOG.warning(
                    "[WARNING] Metadata key %s could not be parsed due to exception: %s",
                    key, error,
                )


def open_container(
    stream: BufferedReader, *, password: str | None,
    document_type: type[_ContainerDocument] = _ContainerDocument,
    pdf_type: type[_ContainerPDF] = _ContainerPDF,
) -> PDF:
    if (
        password is not None or type(stream) is not BufferedReader
        or _index_xref is None or _index_members is None or settings.STRICT
        or getattr(pdfplumber.pdf, "PDFDocument") is not PDFDocument
        or getattr(pdfplumber.pdf, "PDFParser") is not PDFParser
        or getattr(pdfplumber.pdf, "PDFResourceManager") is not PDFResourceManager
        or any(logger.isEnabledFor(logging.DEBUG) for logger in _LOGGERS)
    ):
        return pdfplumber.open(stream, password=password)
    return pdf_type(stream, document_type=document_type)


def _extract_owned(path: str | Path, *, password: str | None = None) -> Document:
    from .extraction import _extract_pdf

    return _extract_pdf(path, password=password, opener=open_container)


def _parse_owned(
    path: str | Path, *, password: str | None = None, layout_config: LayoutConfig | None = None,
    decision_config: DecisionConfig | None = None, provider: DecisionProvider | None = None,
    insurance: bool = False,
) -> ParsedDocument:
    from .api import _parse_pdf

    return _parse_pdf(path, password=password, layout_config=layout_config,
                      decision_config=decision_config, provider=provider, insurance=insurance,
                      extractor=_extract_owned)
