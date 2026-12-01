"""Admission checks for the optional direct rectangle geometry experiment."""

from __future__ import annotations

import builtins
import sys
from hashlib import sha256
from types import BuiltinFunctionType, CodeType, FunctionType, ModuleType
from typing import TYPE_CHECKING, Any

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


_TYPE: Any = ().__class__.__class__
_TUPLE: type[tuple[Any, ...]] = ().__class__
_DICT: type[dict[Any, Any]] = {}.__class__
_LIST: type[list[Any]] = [].__class__
_INT = (0).__class__
_STR = "".__class__
_CODE_VALUE_ERROR = ValueError


def _code_shape(value: Any, order: BuiltinFunctionType, set_type: type, slice_type: type) -> object:
    kind = _TYPE(value)
    if kind is CodeType:
        return (
            "code", value.co_code, value.co_exceptiontable, value.co_flags, value.co_argcount,
            value.co_posonlyargcount, value.co_kwonlyargcount, value.co_nlocals,
            value.co_stacksize, value.co_names, value.co_varnames, value.co_freevars,
            value.co_cellvars, _code_shape(value.co_consts, order, set_type, slice_type),
        )
    if kind is _TUPLE:
        return "tuple", _TUPLE(_code_shape(item, order, set_type, slice_type) for item in value)
    if kind is set_type:
        for item in value:
            if _TYPE(item) is not _STR:
                raise _CODE_VALUE_ERROR("unsupported code constant")
        return "set", _TUPLE(order(value))
    if kind is slice_type:
        return "slice", _code_shape((value.start, value.stop, value.step), order, set_type, slice_type)
    if value is None or kind is _STR or kind is _INT or kind is b"".__class__ or kind is True.__class__:
        return value
    raise _CODE_VALUE_ERROR("unsupported code constant")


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
# The first four entries are the audited roots, followed by their nested code.
_codes: tuple[CodeType, ...] = ()
_PLAIN_BUILTINS = {"str": _STR, "float": (0.0).__class__}


def _builtin_type(value: Any, name: str) -> bool:
    if _TYPE(value) is not _TYPE or value.__flags__ & (1 << 9):
        return False
    module, actual_name = value.__module__, value.__name__
    return (_TYPE(module) is _STR and _TYPE(actual_name) is _STR
            and module == "builtins" and actual_name == name)


def _builtin_function(value: Any, owner: ModuleType, name: str) -> bool:
    return (_TYPE(value) is BuiltinFunctionType and value.__self__ is owner
            and value.__name__ == name)


def _tracing_active() -> bool:
    profile: Any = sys.__dict__.get("getprofile")
    trace: Any = sys.__dict__.get("gettrace")
    return (not _builtin_function(profile, sys, "getprofile")
            or not _builtin_function(trace, sys, "gettrace")
            or profile() is not None or trace() is not None)


def _monitoring_active(codes: tuple[object, ...]) -> bool:
    monitoring: Any = sys.__dict__.get("monitoring")
    if monitoring is None and sys.version_info[:2] == (3, 11):
        return False
    if _TYPE(monitoring) is not ModuleType:
        return True
    events = monitoring.__dict__.get("get_events")
    local = monitoring.__dict__.get("get_local_events")
    if (not _builtin_function(events, monitoring, "get_events")
            or not _builtin_function(local, monitoring, "get_local_events")):
        return True
    # CPython 3.12 can still deliver local events after free_tool_id().
    for tool in (0, 1, 2, 3, 4, 5):
        if events(tool):
            return True
        for code in codes:
            if local(tool, code):
                return True
    return False


def _dependencies_are_stock(wrapper: Any, analyzer: Any) -> bool:
    global _codes
    sigs = _SIGNATURES.get(sys.version_info[:2])
    if (sigs is None or paint_codes is None or _TYPE(wrapper) is not FunctionType
            or _TYPE(analyzer) is not FunctionType or not wrapper.__closure__
            or analyzer.__globals__ is not converter.__dict__):
        return False
    try:
        if wrapper.__closure__[0].cell_contents is not PDFPageAggregatorWithMarkedContent:
            return False
    except ValueError:
        return False
    names = analyzer.__globals__
    intrinsics = analyzer.__builtins__
    wrapper_builtins = wrapper.__builtins__
    if (_TYPE(intrinsics) is not _DICT or _TYPE(wrapper_builtins) is not _DICT
            or "super" in wrapper.__globals__ or not _builtin_type(wrapper_builtins.get("super"), "super")
            or names.get("LTRect") is not LTRect or _TYPE(LTRect) is not _TYPE
            or "Point" not in names or "PathSegment" not in names):
        return False
    for name, original in _PLAIN_BUILTINS.items():
        if name in names or intrinsics.get(name) is not original:
            return False
    length = intrinsics.get("len")
    if ("len" in names or not _builtin_function(length, builtins, "len")
            or "zip" in names or not _builtin_type(intrinsics.get("zip"), "zip")):
        return False
    codes = paint_codes((wrapper, analyzer, names.get("apply_matrix_pt"), names.get("cast")), FunctionType, CodeType)
    if codes is None:
        return False
    cached = _codes
    if (cached and cached[0] is codes[0] and cached[1] is codes[1]
            and cached[2] is codes[2] and cached[3] is codes[3]):
        return not _monitoring_active(cached)
    if _monitoring_active(codes):
        return False
    # These operations see only exact primitive code constants. A replaced
    # builtin must never run as part of checking the dependency's signature.
    scope = builtins.__dict__
    order: Any = scope.get("sorted")
    represent: Any = scope.get("repr")
    set_type: Any = scope.get("frozenset")
    slice_type: Any = scope.get("slice")
    if (not _builtin_function(order, builtins, "sorted")
            or not _builtin_function(represent, builtins, "repr")
            or not _builtin_type(set_type, "frozenset") or not _builtin_type(slice_type, "slice")):
        return False
    try:
        digests = _TUPLE(
            sha256(represent(_code_shape(code, order, set_type, slice_type)).encode()).hexdigest()
            for code in codes
        )
        if digests != sigs:
            return False
    except _CODE_VALUE_ERROR:
        return False
    tree: list[Any] = [*codes]
    for code in tree:
        for constant in code.co_consts:
            if _TYPE(constant) is CodeType:
                tree.append(constant)
    current = _TUPLE(tree)
    _codes = current
    # A cached tree does not capture the live local event masks.
    return not _monitoring_active(current)


def prepare_rectangle(
    device: NativePageAggregator, path: list[PathSegment],
) -> tuple[type[LTRect], Rect, list[PathSegment]] | None:
    if closed_rectangle is None or _tracing_active() or _TYPE(converter) is not ModuleType:
        return None
    cls = _TYPE(device)
    if _TYPE(cls) is not _TYPE:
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
