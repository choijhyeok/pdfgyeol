"""Private opt-in compact output for unmodified models from parse_pdf.

Choosing rust=True requests a closed schema and a separate encoder. Use the
default here when a custom encoder, model hook, or original observation order
is required. There is no connection to the public API or CLI.
"""

from collections.abc import Callable
from dataclasses import fields
from functools import cache
from gc import get_referents
import json
from json import encoder
import os
from pathlib import Path
import sys
import sysconfig
from types import CodeType, FunctionType, ModuleType

from .api import ParsedDocument, ParsedPage
from .decision import DecisionRecord
from .insurance import InsuranceAnnotations, InsuranceSection, InsuranceSpan
from .layout_models import (
    PageLayout, ReadingAlternative, ReadingCandidate, Region, Table, TableCell,
    TableRow, TextLine,
)
from .models import (
    BBox, ImageEvidence, Page, PageKind, PathSegment, PatternColor, TextFragment,
    TextStyle, VectorEvidence,
)

_RECORDS = (
    ParsedDocument, ParsedPage, DecisionRecord, InsuranceAnnotations,
    InsuranceSection, InsuranceSpan, PageLayout, ReadingAlternative,
    ReadingCandidate, Region, Table, TableCell, TableRow, TextLine, BBox,
    ImageEvidence, Page, PathSegment, PatternColor, TextFragment, TextStyle,
    VectorEvidence,
)
_DUMPS_DEFAULTS = {
    "skipkeys": False, "ensure_ascii": True, "check_circular": True,
    "allow_nan": True, "cls": None, "indent": None, "separators": None,
    "default": None, "sort_keys": False,
}
_CODE_FIELDS = (
    "co_code", "co_consts", "co_names", "co_varnames", "co_freevars",
    "co_cellvars", "co_flags", "co_argcount", "co_posonlyargcount",
    "co_kwonlyargcount", "co_nlocals", "co_stacksize", "co_exceptiontable",
)
_SYSCONFIG_OVERRIDE = "_PYTHON_SYSCONFIGDATA_NAME"
_missing_target_config: tuple[Callable[[str], str], str | None, str] | None = None


class _UnavailableStdlibConfig(Exception):
    """The target config is missing, so the stdlib path cannot be verified."""


@cache
def _stdlib_dumps() -> tuple[CodeType, tuple[str, str]] | None:
    global _missing_target_config
    # Compile the interpreter's stdlib source without executing it or
    # treating the callable installed at import time as a reference.
    get_path = sysconfig.get_path
    override = os.environ.get(_SYSCONFIG_OVERRIDE)
    if _missing_target_config is not None:
        failed_get_path, failed_override, failed_target = _missing_target_config
        # CPython can leave partially initialized sysconfig data after an
        # import failure. Wait for a change to the failed target or lookup.
        if (get_path is failed_get_path and override == failed_override
                and sys.modules.get(failed_target) is None):
            raise _UnavailableStdlibConfig
    _missing_target_config = None
    try:
        stdlib = get_path("stdlib")
    except ModuleNotFoundError as error:
        if type(error) is ModuleNotFoundError:
            missing = error.name
            if type(missing) is str:
                target = override
                if target is None and missing.startswith("_sysconfigdata"):
                    target = missing
                if missing and target is not None and (target == missing or target.startswith(missing + ".")):
                    # A dotted target can fail while importing a parent.
                    # Loading only that parent does not restore the target.
                    _missing_target_config = get_path, override, target
        # functools.cache records return values only. Other reference
        # failures keep their existing cache behavior below.
        raise _UnavailableStdlibConfig from error
    source = Path(stdlib) / "json" / "__init__.py"
    try:
        real_source = source.resolve(strict=True)
        module = compile(real_source.read_bytes(), str(real_source), "exec", dont_inherit=True)
    except (OSError, SyntaxError):
        return None
    for code in module.co_consts:
        if type(code) is CodeType and code.co_name == "dumps":
            return code, (str(source), str(real_source))
    return None


def _same_code_value(value: object, expected: object) -> bool:
    # A replacement function can carry a hand-built code object with
    # arbitrary constants. Only compare exact built-in values.
    if type(value) is not type(expected):
        return False
    if type(value) is tuple and type(expected) is tuple:
        return len(value) == len(expected) and all(
            _same_code_value(left, right) for left, right in zip(value, expected)
        )
    return (
        expected is None
        or (type(expected) is bytes or type(expected) is str or type(expected) is int)
        and value == expected
    )


def _stock_json_encoder() -> bool:
    if (sys.implementation.name != "cpython" or type(json) is not ModuleType
            or type(encoder) is not ModuleType):
        return False
    namespace = vars(json)
    dumps = namespace.get("dumps")
    cls = namespace.get("JSONEncoder")
    if (type(dumps) is not FunctionType or dumps.__globals__ is not namespace
            or type(cls) is not type or cls is not vars(encoder).get("JSONEncoder")
            or cls is not type(namespace.get("_default_encoder"))):
        return False
    # Read the exact function's code without an audited __code__ lookup.
    codes = [value for value in get_referents(dumps) if type(value) is CodeType]
    if len(codes) != 1:
        return False
    try:
        reference = _stdlib_dumps()
    except _UnavailableStdlibConfig:
        return False
    if reference is None:
        return False
    code = codes[0]
    stock, filenames = reference
    if (type(code.co_filename) is not str or code.co_filename not in filenames
            or not all(_same_code_value(getattr(code, field), getattr(stock, field))
                       for field in _CODE_FIELDS)):
        return False
    defaults = dumps.__kwdefaults__
    return (
        dumps.__defaults__ is None and dumps.__closure__ is None
        and type(defaults) is dict and len(defaults) == len(_DUMPS_DEFAULTS)
        and all(type(key) is str and key in _DUMPS_DEFAULTS
                and value is _DUMPS_DEFAULTS[key] for key, value in defaults.items())
    )


def _compact_utf8(
    document: ParsedDocument, *, rust: bool = False, indent: int | None = None,
) -> bytes:
    return _compact_utf8_profile(document, rust=rust, indent=indent)[0]


def _compact_utf8_profile(
    document: ParsedDocument, *, rust: bool = False, indent: int | None = None,
) -> tuple[bytes, tuple[int, int, int] | None]:
    if (not rust or indent is not None or type(document) is not ParsedDocument
            or not _stock_json_encoder()):
        return document.to_json(indent=indent).encode("utf-8"), None
    try:
        from ._native import _write_compact_json
    except ImportError:
        return document.to_json(indent=indent).encode("utf-8"), None

    # Prepare schema names only. The Rust writer reads values once as it
    # writes. If a late unsupported value fails, do not replay model getters.
    records: list[tuple[type, tuple[str, ...], bool]] = [
        (cls, tuple(field.name for field in fields(cls))
         + (("text",) if cls is ParsedPage else ()), cls is ParsedDocument)
        for cls in _RECORDS
    ]
    return _write_compact_json(document, records, PageKind)
