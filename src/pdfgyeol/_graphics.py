"""Private resource and graphics program on the page/Form document resolver."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from io import BufferedReader
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, cast

from pdfminer import pdfinterp, settings
from pdfminer.pdfcolor import PDFColorSpace
from pdfminer.pdfinterp import PDFPageInterpreter
from pdfplumber.pdf import PDF

from ._native_extraction import _LOGGERS, _DispatchFactory, _Operator
from ._page_form import _FORM_OPERATORS, _FormInterpreter, _PageTreePDF, _PageTreePage, _open_page_form

if TYPE_CHECKING:
    from ._native import ContentDispatch
    from .api import ParsedDocument
    from .decision import DecisionConfig, DecisionProvider
    from .layout_models import LayoutConfig
    from .models import Document

upstream: Any = pdfinterp

try:
    from ._native import prepare_graphics_dispatch, register_resources
except ImportError:
    _prepare_graphics = _register = None
else:
    _prepare_graphics = prepare_graphics_dispatch
    _register = register_resources


def _colorspace(spec: Any) -> PDFColorSpace | None:
    name = upstream.literal_name(spec[0] if isinstance(spec, list) else spec)
    if name == "ICCBased" and isinstance(spec, list) and len(spec) >= 2:
        return cast(PDFColorSpace, upstream.PDFColorSpace(name, upstream.stream_value(spec[1])["N"]))
    if name == "DeviceN" and isinstance(spec, list) and len(spec) >= 2:
        return cast(PDFColorSpace, upstream.PDFColorSpace(name, len(upstream.list_value(spec[1]))))
    return cast("PDFColorSpace | None", upstream.PREDEFINED_COLORSPACE.get(name))


class _GraphicsInterpreter(_FormInterpreter):
    """Own only the selected operators. Other handlers keep the prior program."""

    _xobjects: dict[Any, Any] | None = None

    @property
    def xobjmap(self) -> dict[Any, Any]:
        if self._xobjects is None:
            self._xobjects = {}
        return self._xobjects

    @xobjmap.setter
    def xobjmap(self, value: dict[Any, Any]) -> None:
        self._xobjects = value

    def init_resources(self, resources: dict[object, object]) -> None:
        if (_register is None or type(self) is not _GraphicsInterpreter
                or type(resources) is not dict or settings.STRICT
                or vars(_GraphicsInterpreter).get("xobjmap") is not _XOBJECT_SLOT
                or any(logger.isEnabledFor(logging.DEBUG) for logger in _LOGGERS)):
            super().init_resources(resources)
            return
        _register(self, resources, upstream, _colorspace)

    def execute(self, streams: Sequence[object]) -> None:
        if _prepare_graphics is None or type(self) is not _GraphicsInterpreter:
            super().execute(streams)
            return
        self._execute_native(streams, _GRAPHICS_OPERATORS, _prepare, _LIVE_OPS)

    # These slots belong to this program. A replaced slot runs through its
    # current binding. A declined instruction reaches the upstream method live.
    def do_q(self) -> None:
        super().do_q()

    def do_Q(self) -> None:
        super().do_Q()

    def do_cm(self, a: Any, b: Any, c: Any, d: Any, e: Any, f: Any) -> None:
        super().do_cm(a, b, c, d, e, f)

    def do_Tf(self, fontid: Any, fontsize: Any) -> None:
        super().do_Tf(fontid, fontsize)

    def do_Tm(self, a: Any, b: Any, c: Any, d: Any, e: Any, f: Any) -> None:
        super().do_Tm(a, b, c, d, e, f)

    def do_Td(self, tx: Any, ty: Any) -> None:
        super().do_Td(tx, ty)

    def do_TJ(self, seq: Any) -> None:
        super().do_TJ(seq)


_LIVE_OPS = {key: f"do_{key}" for key in ("q", "Q", "cm", "Tf", "Tm", "Td", "TJ")}
_XOBJECT_SLOT = vars(_GraphicsInterpreter)["xobjmap"]
_OWNED: dict[str, Callable[..., None]] = {
    name: vars(_GraphicsInterpreter)[name] for name in _LIVE_OPS.values()
}
_BINDINGS = vars(_GraphicsInterpreter), _OWNED, upstream
_GRAPHICS_OPERATORS: dict[str, _Operator] = {
    **_FORM_OPERATORS,
    **{key: (_OWNED[name], _FORM_OPERATORS[key][1]) for key, name in _LIVE_OPS.items()},
}


def _prepare(
    data: bytes, literal: Callable[[str | bytes], Any], keyword: Callable[[bytes], Any],
    interpreter: PDFPageInterpreter, operators: dict[str, _Operator],
) -> ContentDispatch | None:
    prepare = _prepare_graphics
    assert prepare is not None
    return prepare(data, (literal, keyword), interpreter, operators, _BINDINGS)


class _GraphicsPDF(_PageTreePDF):
    _interpreter_type = _GraphicsInterpreter


def _open_graphics(stream: BufferedReader, *, password: str | None) -> PDF:
    return _open_page_form(stream, password=password, pdf_type=_GraphicsPDF)


def _extract_graphics(path: str | Path, *, password: str | None = None) -> Document:
    from .extraction import _extract_pdf

    return _extract_pdf(path, password=password, opener=_open_graphics, native_page=_PageTreePage)


def _parse_graphics(
    path: str | Path, *, password: str | None = None, layout_config: LayoutConfig | None = None,
    decision_config: DecisionConfig | None = None, provider: DecisionProvider | None = None,
    insurance: bool = False,
) -> ParsedDocument:
    from .api import _parse_pdf

    return _parse_pdf(path, password=password, layout_config=layout_config,
                      decision_config=decision_config, provider=provider, insurance=insurance,
                      extractor=_extract_graphics)
