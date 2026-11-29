"""Authenticate ordinary page setup before opting into direct glyph leaves."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import make_dataclass
from functools import cache
from hashlib import sha256
from importlib.metadata import distribution
from pathlib import Path
import sys
from types import CodeType, FunctionType
from typing import Any, cast

from pdfminer.layout import LTContainer
from pdfminer.pdfinterp import PDFGraphicState, PDFPageInterpreter, PDFResourceManager, PDFTextState
from pdfminer.pdftypes import PDFStream

from . import extraction, models
from ._native_extraction import NativePageAggregator, _HORIZONTAL_FONTS
from ._page_form import _FormInterpreter, _FORM_OPERATORS

# Hash the audit inputs, rather than trusting functions seen during import.
# Compiling the checked source in this interpreter avoids version-specific
# bytecode fingerprints. The source is never executed.
_MINER = {
    "converter": "93b71e9f52c9cfca170b707ae967c7a7ee42cd3f7514870812dcafbf41354787",
    "layout": "6220916601d441af3c65b1fa57f48f34e319b8e96619c0e3cba228a4e4434f62",
    "pdfdevice": "c54090f155990015c1f9a8fe427b5a235ba1ccda54d7810f730c60197515a423",
    "pdffont": "63f0b1aba582f2faedd9cd67b57054824fa790024a6ac2f942fa61701f6d52f9",
    "pdfinterp": "d416f1d90fd9e45211768eef9ebe6aa3c1a61a10a8ce7eda62467e43034528a0",
    "pdftypes": "940be6fbeff9bc8553923609f21a5e9777705a1c58b852e6f92adbab9ff8c898",
}
_PAGE = "ef423b47ed5a2a467275277f4a672ac2a1b8a1af103aa424248f85d5a0be4bba"
FONT_METHODS = ("decode", "get_descent", "char_width", "to_unichr", "is_vertical", "is_multibyte")
_RESOURCE_METHODS = ("__init__", "get_font", "get_procset", "get_cmap")
_DEVICE_METHODS = (
    "begin_page", "end_page", "begin_figure", "end_figure", "render_char", "render_string",
    "render_string_horizontal", "render_string_vertical", "paint_path", "render_image",
    "begin_tag", "end_tag", "tag_cur_item", "_horizontal_plan", "_prepare_text",
)
_TEXT_FIELDS = ("font", "fontsize", "matrix", "linematrix", "scaling", "charspace", "wordspace", "rise")
_COLOR_FIELDS = ("scolor", "ncolor", "ncs")
_RECORDS = (
    ("BBox", "x0 top x1 bottom"),
    ("TextStyle", "font_name size upright stroking_color non_stroking_color"),
    ("TextFragment", "id page_id page_number source_index text bbox style source_matrix advance"),
    ("PatternColor", "name base_components"),
)


def _codes(code: CodeType) -> Iterator[CodeType]:
    for item in code.co_consts:
        if type(item) is CodeType:
            yield item
            yield from _codes(item)


@cache
def _source_codes() -> dict[str, dict[str, CodeType]]:
    if sys.implementation.name != "cpython":
        return {}
    try:
        miner = distribution("pdfminer.six")
        plumber = distribution("pdfplumber")
        if (miner.version, plumber.version) != ("20260107", "0.11.11"):
            return {}
        sources = [(f"pdfminer.{name}", Path(str(miner.locate_file(f"pdfminer/{name}.py"))), digest)
                   for name, digest in _MINER.items()]
        sources.append(("pdfplumber.page", Path(str(plumber.locate_file("pdfplumber/page.py"))), _PAGE))
        codes: dict[str, dict[str, CodeType]] = {}
        for name, path, digest in sources:
            source = path.read_bytes()
            if sha256(source).hexdigest() != digest:
                return {}
            codes[name] = {code.co_qualname: code for code in _codes(compile(source, str(path), "exec", dont_inherit=True))}
        for name in ("_native_extraction", "_page_form"):
            path = Path(__file__).with_name(f"{name}.py")
            code = compile(path.read_bytes(), str(path), "exec", dont_inherit=True)
            codes[f"pdfgyeol.{name}"] = {part.co_qualname: part for part in _codes(code)}
        return codes
    except (OSError, ImportError, SyntaxError, ValueError):
        return {}


@cache
def _record_initializers() -> dict[str, CodeType]:
    return {
        name: cast(CodeType, vars(make_dataclass(name, names.split(), frozen=True, slots=True))["__init__"].__code__)
        for name, names in _RECORDS
    }


def _stock(codes: dict[str, dict[str, CodeType]], cls: type[Any], name: str) -> bool:
    fn = getattr(cls, name, None)
    if type(fn) is not FunctionType:
        return False
    for owner in cls.__mro__:
        expected = codes.get(owner.__module__, {}).get(f"{owner.__qualname__}.{name}")
        if expected is None:
            continue
        module = sys.modules.get(owner.__module__)
        if module is None or fn.__globals__ is not vars(module) or fn.__code__ != expected:
            return False
        closure = fn.__closure__
        return closure is None or (
            expected.co_freevars == ("__class__",) and closure[0].cell_contents is owner
        )
    return False


def admits(manager: object) -> bool:
    codes = _source_codes()
    if not codes or type(manager) is not PDFResourceManager:
        return False
    if any(name in vars(manager) for name in _RESOURCE_METHODS):
        return False
    if (any(name in vars(PDFTextState) for name in _TEXT_FIELDS)
            or any(name in vars(PDFGraphicState) for name in _COLOR_FIELDS)):
        return False
    for name, init in _record_initializers().items():
        cls = getattr(models, name)
        if getattr(extraction, name) is not cls or type(cls) is not type:
            return False
        constructor: Any = vars(cls).get("__init__")
        if (getattr(cls, "__new__") is not object.__new__ or type(constructor) is not FunctionType
                or constructor.__code__ != init):
            return False
    owners: tuple[tuple[type[Any], tuple[str, ...]], ...] = (
        (LTContainer, ("add", "extend")),
        (PDFResourceManager, _RESOURCE_METHODS),
        (NativePageAggregator, _DEVICE_METHODS),
        (PDFPageInterpreter, ("process_page", "render_contents", "init_resources", "init_state", "subinterp", "dup")),
        (_FormInterpreter, ("execute", "do_Do", "_form_parts")),
        (PDFTextState, ("__init__", "copy", "reset")),
        (PDFGraphicState, ("__init__", "copy")),
        (PDFStream, ("get_data", "decode")),
        *((font, FONT_METHODS) for font in _HORIZONTAL_FONTS),
    )
    if any(not _stock(codes, cls, name) for cls, names in owners for name in names):
        return False
    for operator, (fn, _) in _FORM_OPERATORS.items():
        if operator == "Do":
            if fn is not _FormInterpreter.do_Do:
                return False
        else:
            name = "do_" + operator.replace("*", "_a").replace('"', "_w").replace("'", "_q")
            if getattr(PDFPageInterpreter, name, None) is not fn or not _stock(codes, PDFPageInterpreter, name):
                return False
    return True
