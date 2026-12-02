"""Private opt-in compact output for unmodified models from parse_pdf.

Choosing rust=True requests a closed schema and a separate encoder. Use the
default here when a custom encoder, model hook, or original observation order
is required. There is no connection to the public API or CLI.
"""

from dataclasses import fields
import json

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

_DUMPS = json.dumps
_RECORDS = (
    ParsedDocument, ParsedPage, DecisionRecord, InsuranceAnnotations,
    InsuranceSection, InsuranceSpan, PageLayout, ReadingAlternative,
    ReadingCandidate, Region, Table, TableCell, TableRow, TextLine, BBox,
    ImageEvidence, Page, PathSegment, PatternColor, TextFragment, TextStyle,
    VectorEvidence,
)


def _compact_utf8(
    document: ParsedDocument, *, rust: bool = False, indent: int | None = None,
) -> bytes:
    return _compact_utf8_profile(document, rust=rust, indent=indent)[0]


def _compact_utf8_profile(
    document: ParsedDocument, *, rust: bool = False, indent: int | None = None,
) -> tuple[bytes, tuple[int, int, int] | None]:
    if (not rust or indent is not None or type(document) is not ParsedDocument
            or json.dumps is not _DUMPS
            or json.JSONEncoder is not type(vars(json).get("_default_encoder"))):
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
