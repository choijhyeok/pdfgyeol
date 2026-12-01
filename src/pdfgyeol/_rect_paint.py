"""Admission checks for the optional direct rectangle geometry experiment."""

from __future__ import annotations

import builtins
import sys
from hashlib import sha256
from types import BuiltinFunctionType, CodeType, FunctionType, ModuleType
from typing import TYPE_CHECKING

from pdfminer import converter
from pdfminer.layout import LTRect
from pdfminer.utils import PathSegment, Rect
from pdfplumber.page import PDFPageAggregatorWithMarkedContent

if TYPE_CHECKING:
    from ._native_extraction import NativePageAggregator

try:
    from ._native import closed_rectangle, paint_codes
except ImportError:
    closed_rectangle = paint_codes = None  # type: ignore[assignment]


def _code_shape(value: object) -> object:
    if type(value) is CodeType:
        return (
            "code", value.co_code, value.co_exceptiontable, value.co_flags, value.co_argcount,
            value.co_posonlyargcount, value.co_kwonlyargcount, value.co_nlocals,
            value.co_stacksize, value.co_names, value.co_varnames, value.co_freevars,
            value.co_cellvars, _code_shape(value.co_consts),
        )
    if type(value) is tuple:
        return "tuple", tuple(_code_shape(item) for item in value)
    if type(value) is frozenset and all(type(item) is str for item in value):
        return "set", tuple(sorted(value))
    if type(value) is slice:
        return "slice", _code_shape((value.start, value.stop, value.step))
    if value is None or type(value) in (str, int, bytes, bool):
        return value
    raise ValueError("unsupported code constant")


def _code_digest(code: object) -> str:
    return sha256(repr(_code_shape(code)).encode()).hexdigest()


# Instruction/constant signatures of the audited dependency's wrapper,
# analyzer, matrix transform and typing.cast. Version or origin alone cannot
# establish the function that actually occupies a binding.
_SIGNATURES = {
    (3, 11): (
        "a70e8dacd48be8f9b2194bce3d30cd01867098d42ff75bf53a23e32035bce9bb",
        "fb0e7f8e53a9f4786a948182de1571f6e6dd513f2f2b1ae7694c493d9df15758",
        "87e816e421aeedf381564ecaa69d40554e71430de1fe7e5860e399e4e1e94981",
        "2f52f959e0c9e98346d8d05956371c60c83a35a47483deea125d8f31c7f7f369",
    ),
    (3, 12): (
        "b21947492732a1a47db0441270ff2b96ef50eec578529258da058f5bb2261177",
        "519b173edb376559675492623055d6d3bffa49478fc1290b9575efb455a1570a",
        "87e816e421aeedf381564ecaa69d40554e71430de1fe7e5860e399e4e1e94981",
        "2f52f959e0c9e98346d8d05956371c60c83a35a47483deea125d8f31c7f7f369",
    ),
    (3, 13): (
        "14cdbb5fd0edb24dcdf1a0c62ab82ab5a8adadbe5d373e36fdcb947cf1cc89e8",
        "d866f83165f18e305fa1517b033babb4af4b7b9b7c3ce809f988d15eeff891b3",
        "9121164c580df0e4ec3ba595cd9198323a7761e0a8591d744767719ee114ad10",
        "63ea723e0b3750fc0368ad4cdf298bd8bf53a390dec8e92037809b452b6a66b9",
    ),
    (3, 14): (
        "35577aeb89f65260131a69ad8e320130a5466761570eba710a3759f065c91439",
        "4889016e067d9e842424bf5f47f3dcc5c4fb2c54f8b9b615903647cc3408c8c1",
        "e982db876b4e9a322081598fc1a470faf4dcb7d1313f56419b5d4d2fd5b9d7cd",
        "34f6009b6b81061fda20dc1df44ee8aa8baa462f7a0ba93a134584dd69da4707",
    ),
}
_codes: tuple[object, ...] = ()
_PLAIN_BUILTINS = {"str": type(""), "float": type(0.0)}


def _builtin_type(value: object, name: str) -> bool:
    return (type(value) is type and value.__module__ == "builtins"
            and value.__name__ == name and not (value.__flags__ & (1 << 9)))


def _dependencies_are_stock(wrapper: object, analyzer: object) -> bool:
    global _codes
    sigs = _SIGNATURES.get(sys.version_info[:2])
    if (sigs is None or paint_codes is None or type(wrapper) is not FunctionType
            or type(analyzer) is not FunctionType or not wrapper.__closure__
            or analyzer.__globals__ is not converter.__dict__):
        return False
    try:
        if wrapper.__closure__[0].cell_contents is not PDFPageAggregatorWithMarkedContent:
            return False
    except ValueError:
        return False
    names = analyzer.__globals__
    intrinsics = analyzer.__builtins__  # type: ignore[attr-defined, unused-ignore]
    wrapper_builtins = wrapper.__builtins__  # type: ignore[attr-defined, unused-ignore]
    if (type(intrinsics) is not dict or type(wrapper_builtins) is not dict
            or "super" in wrapper.__globals__ or not _builtin_type(wrapper_builtins.get("super"), "super")
            or names.get("LTRect") is not LTRect or type(LTRect) is not type
            or "Point" not in names or "PathSegment" not in names):
        return False
    for name, original in _PLAIN_BUILTINS.items():
        if name in names or intrinsics.get(name) is not original:
            return False
    length = intrinsics.get("len")
    if ("len" in names or type(length) is not BuiltinFunctionType
            or length.__self__ is not builtins or length.__name__ != "len"
            or "zip" in names or not _builtin_type(intrinsics.get("zip"), "zip")):
        return False
    codes = paint_codes((wrapper, analyzer, names.get("apply_matrix_pt"), names.get("cast")), FunctionType, CodeType)
    if codes is None:
        return False
    if _codes and all(previous is current for previous, current in zip(_codes, codes, strict=True)):
        return True
    try:
        if tuple(_code_digest(code) for code in codes) != sigs:
            return False
    except ValueError:
        return False
    _codes = codes
    return True


def prepare_rectangle(
    device: NativePageAggregator, path: list[PathSegment],
) -> tuple[type[LTRect], Rect, list[PathSegment]] | None:
    cls = type(device)
    if closed_rectangle is None or type(converter) is not ModuleType or type(cls) is not type:
        return None
    scope = converter.__dict__
    mro = cls.__mro__
    if (mro.__len__() < 4 or mro[1] is not PDFPageAggregatorWithMarkedContent
            or mro[2] is not scope.get("PDFPageAggregator") or mro[3] is not scope.get("PDFLayoutAnalyzer")):
        return None
    if "paint_path" in mro[2].__dict__:
        return None
    for base in mro[:-1]:
        namespace = base.__dict__
        if "__getattribute__" in namespace or "__getattr__" in namespace or "ctm" in namespace:
            return None
    wrapper = mro[1].__dict__.get("paint_path")
    analyzer = mro[3].__dict__.get("paint_path")
    if not _dependencies_are_stock(wrapper, analyzer):
        return None
    plan = closed_rectangle(device.ctm, path)
    factory = scope.get("LTRect")
    if plan is None or factory is not LTRect:
        return None
    return factory, *plan
