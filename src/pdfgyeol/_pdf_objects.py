"""Optional object-body reader for the audited pdfminer container."""

import builtins
import contextlib
import inspect
import io
import logging
import marshal
import os
import re
import stat
import sys
from functools import lru_cache
from hashlib import sha256
from types import BuiltinFunctionType, CodeType, FunctionType, MethodType
from typing import Callable, Mapping, cast

from pdfminer import casting, pdfdocument, pdfparser, pdftypes, psparser, settings, utils
from pdfminer.pdfdocument import PDFDocument, PDFXRef, PDFXRefStream
from pdfminer.pdfparser import PDFParser

try:
    from ._native import parse_indirect
except ImportError:
    parse_indirect = None  # type: ignore[assignment]

_BLOCK = 4096
_WINDOW = 2 * _BLOCK
_LOGS = tuple(logging.getLogger(m.__name__) for m in (psparser, pdfparser, pdfdocument))
_MONITORING = getattr(sys, "monitoring", None)

# Semantic code fingerprints for the audited pdfminer.six 20260107 and
# contextlib/logging methods. Unsupported interpreters use the stock path.
_CODE_PINS: dict[tuple[int, int], str] = {
    (3, 11): "9a185c374d8b9d554b76a61bffa7e6591534930cf77f932c5d3936335dd2d0d1",
    (3, 12): "de888e3841b62f2ce29e57e928e7217a6db64d5d1fdf98b0fe72d4a130ae777a",
}

_PARSER_METHODS = (
    "seek", "fillbuf", "nextline", "nexttoken", "_add_token", "_parse_main",
    "_parse_comment", "_parse_literal", "_parse_number", "_parse_float",
    "_parse_keyword", "_parse_string", "_parse_wopen", "_parse_wclose", "_parse_hexstring",
    "reset", "push", "pop", "add_results", "start_type", "end_type", "flush",
    "nextobject", "do_keyword",
)
_FUNCTIONS = (
    (pdfdocument, PDFDocument, ("_getobj_parse",)),
    (pdfparser, PDFParser, ("do_keyword",)),
    (psparser, PDFParser, _PARSER_METHODS[:-1]),
    (psparser, psparser.PSBaseParser, ("seek",)),
    (psparser, psparser.PSLiteral, ("__init__",)),
    (psparser, psparser.PSKeyword, ("__init__",)),
    (psparser, psparser.PSSymbolTable, ("intern",)),
    (psparser, psparser, ("literal_name",)),
    (pdftypes, pdftypes.PDFStream, ("__init__",)),
    (pdftypes, pdftypes.PDFObjRef, ("__init__",)),
    (pdftypes, pdftypes, ("resolve1", "dict_value", "int_value")),
    (casting, casting, ("safe_int",)),
    (utils, utils, ("choplist",)),
    (contextlib, contextlib.suppress, ("__init__", "__enter__", "__exit__")),
    (logging, logging.Logger, ("debug", "isEnabledFor", "getEffectiveLevel")),
)
_REGEX = {
    "EOL": rb"[\r\n]", "SPC": rb"\s", "NONSPC": rb"\S",
    "END_LITERAL": rb"[#/%\[\]()<>{}\s]", "END_HEX_STRING": rb"[^\s0-9a-fA-F]",
    "HEX_PAIR": rb"[0-9a-fA-F]{2}|.", "END_NUMBER": rb"[^0-9]",
    "END_KEYWORD": rb"[#/%\[\]()<>{}\s]", "END_STRING": rb"[()\134]",
}
_BUILTINS = ("bool", "bytes", "bytearray", "dict", "float", "int", "isinstance",
             "len", "str", "tuple", "type", "Exception", "KeyError", "ValueError", "TypeError")


def _shape(code: CodeType) -> tuple[object, ...]:
    # Omit file and line metadata. Include nested code, constants and the
    # exception table so replacing just the body or a constant fails closed.
    constants: tuple[object, ...] = tuple(
        _shape(item) if type(item) is CodeType else item for item in code.co_consts
    )
    return (
        code.co_code, code.co_exceptiontable, code.co_names, code.co_varnames,
        code.co_freevars, code.co_cellvars, code.co_argcount, code.co_posonlyargcount,
        code.co_kwonlyargcount, code.co_nlocals, code.co_stacksize, code.co_flags,
        constants,
    )


@lru_cache(maxsize=1)
def _audit() -> Callable[[], bool] | None:
    allowed = _CODE_PINS.get(sys.version_info[:2])
    if sys.implementation.name != "cpython" or not allowed:
        return None

    checks: list[tuple[object, str, object]] = []
    functions: list[tuple[FunctionType, CodeType]] = []
    defaults: dict[str, tuple[object, ...]] = {
        "PDFObjRef.__init__": (pdftypes._DEFAULT,), "PDFStream.__init__": (None,),
        "resolve1": (None,),
    }
    for module, owner, names in _FUNCTIONS:
        for name in names:
            method = inspect.getattr_static(owner, name, None)
            if (type(method) is not FunctionType or method.__globals__ is not vars(module)
                    or getattr(method, "__builtins__", None) is not vars(builtins)
                    or not _same_defaults(method.__defaults__, defaults.get(method.__qualname__))
                    or method.__kwdefaults__ is not None or method.__closure__ is not None):
                return None
            checks.extend(((owner, name, method), (method, "__defaults__", method.__defaults__)))
            functions.append((method, method.__code__))
    shapes = tuple(_shape(code) for _, code in functions)
    try:
        fingerprint = sha256(marshal.dumps(shapes, 2)).hexdigest()  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if fingerprint != allowed:
        return None

    for name, pattern in _REGEX.items():
        value = getattr(psparser, name, None)
        if type(value) is not re.Pattern or value.pattern != pattern or value.flags != 0:
            return None
        checks.append((psparser, name, value))

    for cls in (PDFDocument, PDFParser, psparser.PSLiteral, psparser.PSKeyword,
                psparser.PSSymbolTable, pdftypes.PDFObjRef, pdftypes.PDFStream,
                contextlib.suppress, logging.Logger, logging.RootLogger, logging.Manager):
        for name in ("__getattribute__", "__setattr__", "__new__", "__eq__"):
            value = getattr(object, name)
            if inspect.getattr_static(cls, name) is not value:
                return None
            checks.append((cls, name, value))

    for name, table, cls in (("LIT", psparser.PSLiteralTable, psparser.PSLiteral),
                             ("KWD", psparser.PSKeywordTable, psparser.PSKeyword)):
        factory = getattr(psparser, name, None)
        if (type(factory) is not MethodType or type(table) is not psparser.PSSymbolTable
                or factory.__func__ is not psparser.PSSymbolTable.intern or factory.__self__ is not table
                or table.klass is not cls or type(table.dict) is not dict):
            return None
        checks.extend(((psparser, name, factory), (table, "klass", cls), (table, "dict", table.dict)))

    keyword_table = psparser.PSKeywordTable.dict
    words = tuple((word, keyword_table.get(word))
                  for word in (b"obj", b"endobj", b"stream", b"endstream", b"R", b"null", b"xref",
                               b"startxref",
                               b"[", b"]", b"<<", b">>", b"{", b"}"))
    # endstream is interned on its first stock use. Others used by the
    # grammar must be the singletons that the stock parser compares.
    for word, symbol in words:
        if symbol is None and word == b"endstream":
            continue
        if type(symbol) is not psparser.PSKeyword or type(symbol.name) is not bytes or symbol.name != word:
            return None
    aliases = (
        (pdfdocument, "KWD", psparser.KWD), (pdfparser, "KWD", psparser.KWD),
        (pdfparser, "PDFObjRef", pdftypes.PDFObjRef), (pdfparser, "PDFStream", pdftypes.PDFStream),
        (pdfparser, "dict_value", pdftypes.dict_value), (pdfparser, "int_value", pdftypes.int_value),
        (pdfparser, "safe_int", casting.safe_int), (psparser, "choplist", utils.choplist),
        (psparser, "PSLiteral", psparser.PSLiteral), (psparser, "PSKeyword", psparser.PSKeyword),
        (psparser, "PSBaseParser", psparser.PSBaseParser),
        (pdftypes, "PDFObjRef", pdftypes.PDFObjRef),
        (psparser, "contextlib", contextlib), (pdftypes, "_DEFAULT", pdftypes._DEFAULT),
        (contextlib, "suppress", contextlib.suppress),
        (psparser, "log", _LOGS[0]), (pdfparser, "log", _LOGS[1]),
        (PDFDocument, "KEYWORD_OBJ", keyword_table[b"obj"]),
        (PDFParser, "KEYWORD_ENDOBJ", keyword_table[b"endobj"]),
        (PDFParser, "KEYWORD_STREAM", keyword_table[b"stream"]),
        (PDFParser, "KEYWORD_R", keyword_table[b"R"]),
        (PDFParser, "KEYWORD_NULL", keyword_table[b"null"]),
        (PDFParser, "KEYWORD_XREF", keyword_table[b"xref"]),
        (PDFParser, "KEYWORD_STARTXREF", keyword_table[b"startxref"]),
        *((psparser, f"KEYWORD_{name}", keyword_table[key]) for name, key in
          (("ARRAY_BEGIN", b"["), ("ARRAY_END", b"]"), ("DICT_BEGIN", b"<<"), ("DICT_END", b">>"),
           ("PROC_BEGIN", b"{"), ("PROC_END", b"}"))),
        *((module, "settings", settings) for module in (pdfparser, pdftypes, psparser)),
    )
    if any(inspect.getattr_static(owner, name, None) is not value for owner, name, value in aliases):
        return None
    checks.extend(aliases)

    # Parser numeric conversion must still use real builtins. Any module
    # shadow of their names defers, even if installed before this import.
    builtin_types: tuple[object, ...] = (
        type(True), type(b""), bytearray, type({}), type(0.0), type(0),
        isinstance, len, type(""), type(()), type,
    )
    if not all(getattr(builtins, name) is value for name, value in zip(_BUILTINS, builtin_types)):
        return None
    if (type(len) is not BuiltinFunctionType or len.__name__ != "len" or len.__module__ != "builtins"
            or type(isinstance) is not BuiltinFunctionType or isinstance.__name__ != "isinstance"
            or isinstance.__module__ != "builtins"):
        return None
    checks.extend((builtins, name, getattr(builtins, name)) for name in _BUILTINS)
    namespaces = tuple(vars(module) for module in {entry[0] for entry in _FUNCTIONS} - {logging, contextlib})
    keyword_checks = tuple((word, symbol) for word, symbol in words if symbol is not None)
    # Inspect raw class namespaces, so a newly installed descriptor is never
    # invoked by a guard. Capture inherited lookup order as well as the slot.
    mros: dict[type, tuple[type, ...]] = {}
    slots: list[tuple[Mapping[str, object], str, object]] = []
    instance_checks: list[tuple[object, str, object]] = []
    absent: dict[type, set[str]] = {}
    missing = object()
    for target, name, expected in checks:
        if isinstance(target, type):
            mro = target.__mro__
            mros[target] = mro
            for base in mro:
                namespace = vars(base)
                value = namespace.get(name, missing)
                if value is not missing:
                    if value is not expected:
                        return None
                    slots.append((namespace, name, value))
                    break
                absent.setdefault(base, set()).add(name)
        elif (target is psparser.PSLiteralTable or target is psparser.PSKeywordTable
              or type(target) is FunctionType):
            instance_checks.append((target, name, expected))
        else:
            slots.append((vars(target), name, expected))
    for cls, fields in (
        (PDFDocument, ("_parser", "encryption", "decipher", "xrefs")),
        (PDFParser, ("bufpos", "buf", "charpos", "_curtokenpos", "_curtoken", "_parse1",
                     "_tokens", "eof", "context", "curtype", "curstack", "results", "paren",
                     "doc", "fallback", "fp")),
        (psparser.PSLiteral, ("name",)), (psparser.PSKeyword, ("name",)),
        (pdftypes.PDFObjRef, ("doc", "objid")),
        (pdftypes.PDFStream, ("attrs", "rawdata", "decipher", "data", "objid", "genno")),
    ):
        for base in cls.__mro__:
            absent.setdefault(base, set()).update(fields)
    empty_slots = tuple((vars(cls), names) for cls, names in absent.items())

    def unchanged() -> bool:
        endstream = keyword_table.get(b"endstream")
        return (not settings.STRICT and PDFParser.BUFSIZ == _BLOCK and logging.DEBUG == 10
                and sys.gettrace() is None and sys.getprofile() is None
                and (_MONITORING is None or all(_MONITORING.get_tool(i) is None for i in range(6)))
                and all(_BUILTIN_NAMES.isdisjoint(namespace) for namespace in namespaces)
                and all(cls.__mro__ is mro for cls, mro in mros.items())
                and all(names.isdisjoint(namespace) for namespace, names in empty_slots)
                and all(namespace.get(name, missing) is value for namespace, name, value in slots)
                and all(getattr(owner, name, None) is value for owner, name, value in instance_checks)
                and all(fn.__code__ is code and fn.__kwdefaults__ is None for fn, code in functions)
                and all(keyword_table.get(word) is symbol
                        and type(symbol.name) is bytes and symbol.name == word
                        for word, symbol in keyword_checks)
                and (endstream is None or
                     (type(endstream) is psparser.PSKeyword and type(endstream.name) is bytes
                      and endstream.name == b"endstream"))
                and all(_quiet(log) for log in _LOGS))

    return unchanged if unchanged() else None


_BUILTIN_NAMES = frozenset(_BUILTINS)
_LOGGER_OVERRIDES = frozenset(("debug", "isEnabledFor", "getEffectiveLevel"))
_PARSER_OVERRIDES = frozenset((*_PARSER_METHODS, "BUFSIZ", "KEYWORD_STREAM", "KEYWORD_NULL",
                              "KEYWORD_ENDOBJ", "KEYWORD_R", "KEYWORD_STARTXREF", "KEYWORD_XREF"))
_IO_OVERRIDES = frozenset(("seek", "read", "readinto", "fileno", "tell"))


def _same_defaults(actual: tuple[object, ...] | None, expected: tuple[object, ...] | None) -> bool:
    if actual is None or expected is None:
        return actual is expected
    return len(actual) == len(expected) and all(a is b for a, b in zip(actual, expected))


def _quiet(log: logging.Logger) -> bool:
    cache = vars(log).get("_cache")
    if (type(log) is not logging.Logger or type(log.manager) is not logging.Manager
            or not _LOGGER_OVERRIDES.isdisjoint(vars(log)) or type(cache) is not dict
            or type(log.disabled) is not bool):
        return False
    if log.disabled is True:
        return True
    level = cache.get(logging.DEBUG)
    if level is not None:
        return level is False
    if type(log.manager.disable) is not int:
        return False
    if log.manager.disable >= logging.DEBUG:
        return True
    current: logging.Logger | None = log
    for _ in range(16):
        if (current is None or type(current) not in (logging.Logger, logging.RootLogger)
                or type(current.level) is not int):
            return False
        if current.level:
            return current.level > logging.DEBUG
        current = current.parent
    return False


def enable_object_reader(doc: PDFDocument, stream: io.BufferedReader) -> None:
    """Attach to this document after stock xref and encryption handling."""
    reader = parse_indirect
    pread = getattr(os, "pread", None)
    if (reader is None or type(pread) is not BuiltinFunctionType
            or pread.__name__ != "pread" or pread.__module__ != "posix"
            or type(doc) is not PDFDocument or type(stream) is not io.BufferedReader
            or type(stream.raw) is not io.FileIO):
        return
    raw = stream.raw
    # Reading instance state for eligibility must not invoke a user
    # __getattribute__ hook before the stock reader gets its turn.
    owner = object.__getattribute__(doc, "__dict__")
    parser = cast(PDFParser | None, owner.get("_parser"))
    xrefs = owner.get("xrefs")
    if ("_getobj_parse" in owner or owner.get("encryption") is not None
            or owner.get("decipher") is not None or type(parser) is not PDFParser
            or type(xrefs) is not list or not xrefs
            or any(type(xref) not in (PDFXRef, PDFXRefStream)
                   or type(trailer := vars(xref).get("trailer")) is not dict
                   or "Encrypt" in trailer for xref in xrefs)):
        return
    parser_fields = object.__getattribute__(parser, "__dict__")
    if parser_fields.get("fp") is not stream or parser_fields.get("fallback") is not False:
        return
    if not _IO_OVERRIDES.isdisjoint(vars(stream)) or not _IO_OVERRIDES.isdisjoint(vars(raw)):
        return
    try:
        fd = stream.fileno()
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return
    except (OSError, ValueError):
        return
    unchanged = _audit()
    if unchanged is None or not unchanged():
        return
    stock = PDFDocument._getobj_parse
    factories = (doc, psparser.LIT, psparser.literal_name, pdftypes.PDFObjRef, pdftypes.PDFStream,
                 psparser.PSLiteralTable.dict, psparser.PSLiteral, bytearray)

    def read(pos: int, objid: int) -> object:
        current = vars(PDFDocument).get("_getobj_parse")
        owner = object.__getattribute__(doc, "__dict__")
        fields = object.__getattribute__(parser, "__dict__")
        if (current is stock and type(doc) is PDFDocument and type(parser) is PDFParser
                and type(pos) is int and type(objid) is int
                and 0 <= pos < (1 << 63) and 0 < objid < (1 << 63)
                and owner.get("_parser") is parser and owner.get("encryption") is None
                and owner.get("decipher") is None and fields.get("doc") is doc
                and fields.get("fallback") is False and fields.get("fp") is stream
                and stream.raw is raw and _PARSER_OVERRIDES.isdisjoint(fields)
                and _IO_OVERRIDES.isdisjoint(vars(stream)) and _IO_OVERRIDES.isdisjoint(vars(raw))):
            try:
                data = pread(fd, _WINDOW, pos)
            except OSError:
                pass
            else:
                result = reader(data, objid, factories, unchanged)
                if result is not None:
                    value, buffer, start, cursor, endobj, endstream, string = result
                    leftovers = [] if endstream is None else [(pos + endstream, psparser.KWD(b"endstream"))]
                    stream.seek(pos + start + len(buffer))
                    parser.bufpos, parser.buf, parser.charpos = pos + start, buffer, cursor - start
                    parser._curtokenpos, parser._curtoken = pos + endobj, b"endobj"
                    parser._parse1, parser._tokens, parser.eof = parser._parse_main, [], False
                    parser.context, parser.curtype, parser.curstack = [], None, []
                    parser.results = []
                    parser.results.extend(leftovers)
                    if string:
                        parser.paren = 0
                    return value
        if current is stock and type(doc) is PDFDocument:
            return stock(doc, pos, objid)
        # Binding with the live descriptor preserves late class hooks.
        descriptor = inspect.getattr_static(type(doc), "_getobj_parse")
        bind = getattr(descriptor, "__get__", None)
        method = descriptor if bind is None else bind(doc, type(doc))
        return method(pos, objid)

    doc._getobj_parse = read  # type: ignore[method-assign]
