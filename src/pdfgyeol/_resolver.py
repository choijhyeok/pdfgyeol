"""Private direct-object resolution on the binary container.

An accepted record has a separate, positional byte reader. The existing
file parser stays at its prior cursor and handles the first and only stock
body parse on a decline. Direct parser methods may be skipped by the
experiment. Page traversal and Form execution still use their live Python
consumers with the same document and object cache.
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BufferedReader, FileIO
from pathlib import Path
from types import BuiltinFunctionType
from typing import TYPE_CHECKING, Any, Callable

from pdfminer import pdfparser, psparser, settings
from pdfminer.pdfdocument import PDFXRefStream
from pdfminer.pdfparser import PDFParser
from pdfminer.pdftypes import PDFStream
from pdfplumber.pdf import PDF

from ._container import _ContainerDocument, _NativeXRef, open_container

if TYPE_CHECKING:
    from ._native import BinaryXRef
    from .api import ParsedDocument
    from .decision import DecisionConfig, DecisionProvider
    from .layout_models import LayoutConfig
    from .models import Document

_decode_direct: Callable[
    [bytes, tuple[int, int], Callable[[str], object], Callable[[bytes], object],
     Callable[[int], object], Callable[[dict[str, Any], bytes], object]],
    tuple[object] | None,
] | None
try:
    from ._native import decode_direct_object
except ImportError:
    _decode_direct = None
else:
    _decode_direct = decode_direct_object

_pread: Callable[[int, int, int], bytes] | None
try:
    from posix import pread as _posix_pread
except ImportError:
    _pread = None
else:
    _pread = _posix_pread

_DIRECT_BYTES = 4096
_FILE_OVERRIDES = ("read", "read1", "readall", "readinto", "readinto1", "seek", "tell")
_PARSER_OVERRIDES = ("seek", "nexttoken", "nextobject", "do_keyword", "nextline", "fillbuf")


@dataclass(slots=True)
class _DirectLocation:
    current: tuple[int, int, int] | None = None

    def note(self, objid: int, position: tuple[int | None, int, int]) -> None:
        stream, offset, generation = position
        if stream is None and type(objid) is int:
            self.current = (objid, offset, generation)


class _ResolverXRef(_NativeXRef):
    def __init__(self, stock: PDFXRefStream, plan: BinaryXRef, location: _DirectLocation) -> None:
        super().__init__(stock, plan)
        self._location = location

    def get_pos(self, objid: int) -> tuple[int | None, int, int]:
        self._location.current = None
        position = super().get_pos(objid)
        self._location.note(objid, position)
        return position


class _ResolverDocument(_ContainerDocument):
    def __init__(self, parser: PDFParser) -> None:
        self._direct_location = _DirectLocation()
        super().__init__(parser)

    def _native_xref(self, stock: PDFXRefStream, plan: BinaryXRef) -> _NativeXRef:
        return _ResolverXRef(stock, plan, self._direct_location)

    def _direct_stream(self, attrs: dict[str, Any], data: bytes) -> PDFStream:
        factory: Callable[[dict[str, Any], bytes, None], PDFStream] = getattr(pdfparser, "PDFStream")
        return factory(attrs, data, None)

    def _read_direct_window(self, pos: int) -> bytes | None:
        pread = _pread
        parser = self._parser
        if pread is None or type(pread) is not BuiltinFunctionType or type(parser) is not PDFParser:
            return None
        fields = vars(parser)
        if fields.get("fallback") is not False or any(name in fields for name in _PARSER_OVERRIDES):
            return None
        source = parser.fp
        if type(source) is not BufferedReader or any(name in vars(source) for name in _FILE_OVERRIDES):
            return None
        raw = source.raw
        if type(raw) is not FileIO or any(name in vars(raw) for name in _FILE_OVERRIDES):
            return None
        try:
            # The built-in descriptor reads the exact FileIO object's own
            # descriptor. Neither file's instance fileno is called.
            data: bytes = pread(FileIO.fileno(raw), _DIRECT_BYTES, pos)
            return data
        except (OSError, ValueError, OverflowError):
            return None

    def _getobj_parse(self, pos: int, objid: int) -> object:
        location = self._direct_location.current
        self._direct_location.current = None
        decode = _decode_direct
        if (
            location is not None and decode is not None and self.decipher is None and not settings.STRICT
            and location[:2] == (objid, pos) and 0 < objid < 1 << 32
            and 0 <= location[2] < 1 << 16 and 0 <= pos < 1 << 63
        ):
            data = self._read_direct_window(pos)
            if data:
                value = decode(data, (objid, location[2]), psparser.LIT, psparser.KWD,
                               self._member_ref, self._direct_stream)
                if value is not None:
                    return value[0]
        return super()._getobj_parse(pos, objid)


def _open_resolver(stream: BufferedReader, *, password: str | None) -> PDF:
    return open_container(stream, password=password, document_type=_ResolverDocument)


def _extract_resolved(path: str | Path, *, password: str | None = None) -> Document:
    from .extraction import _extract_pdf

    return _extract_pdf(path, password=password, opener=_open_resolver)


def _parse_resolved(
    path: str | Path, *, password: str | None = None, layout_config: LayoutConfig | None = None,
    decision_config: DecisionConfig | None = None, provider: DecisionProvider | None = None,
    insurance: bool = False,
) -> ParsedDocument:
    from .api import _parse_pdf

    return _parse_pdf(path, password=password, layout_config=layout_config,
                      decision_config=decision_config, provider=provider, insurance=insurance,
                      extractor=_extract_resolved)
