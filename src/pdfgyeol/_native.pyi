from collections.abc import Callable
from typing import Any, TypeVar
from pdfminer.layout import LTChar, LTLine
from .models import BBox, PathSegment, PatternColor, TextFragment, TextStyle, VectorEvidence

_GlyphObject = TypeVar("_GlyphObject")

class GlyphBatch:
    def __len__(self) -> int: ...
    def appendable(self) -> bool: ...
    def runs(self) -> int: ...
    def add(
        self, items: list[Any], matrix: tuple[float, ...], pos: tuple[float, float],
        metrics: tuple[float, float, float, float, float, float, float],
        source: tuple[str, object, object, object, object],
    ) -> float | None: ...
    def add_cached(
        self, seq: object, cache: dict[int, tuple[float, str, bool]],
        matrix: tuple[float, ...], pos: tuple[float, float],
        metrics: tuple[float, float, float, float, float, float, float],
        source: tuple[str, object, object, object, object],
    ) -> float | None: ...
    def tag_last(self, mcid: object, tag: object) -> None: ...
    def assemble(
        self, page_id: str, number: int, first_index: int,
        geometry: tuple[float, float, float, float, float],
        constructors: tuple[type[BBox], type[TextStyle], type[TextFragment], type[PatternColor]],
    ) -> list[TextFragment] | None: ...
    def materialize(self, cls: type[_GlyphObject]) -> list[_GlyphObject]: ...

class PageTree:
    def __init__(self, root: object, catalog: dict[str, Any], page_class: type,
                 branch_type: object, leaf_type: object) -> None: ...
    def next_page(
        self, resolve_node: Callable[[object], tuple[int, dict[str, Any]]],
        list_value: Callable[[object], object], strict: bool,
    ) -> tuple[int, dict[str, Any]] | None: ...
    def visits(self) -> int: ...

def execute_xobject(
    interpreter: object, name: str, stream_value: Callable[[object], object], form_type: object,
    mult_matrix: Callable[..., object],
) -> bool: ...

class BinaryXRef:
    def position(self, objid: int) -> tuple[int | None, int, int] | None: ...

def index_binary_xref(
    data: bytes, widths: tuple[int, int, int], sections: list[tuple[int, int]],
) -> BinaryXRef | None: ...

class ObjectStream:
    def member(
        self, index: int, objid: int, literal: Callable[[str], object],
        keyword: Callable[[bytes], object], reference: Callable[[int], object],
    ) -> tuple[object] | None: ...

def index_object_stream(data: bytes, count: int, first: int) -> ObjectStream | None: ...

def decode_direct_object(
    data: bytes, identity: tuple[int, int], literal: Callable[[str], object],
    keyword: Callable[[bytes], object], reference: Callable[[int], object],
    stream: Callable[[dict[str, Any], bytes], object],
) -> tuple[object] | None: ...

def parse_content(
    data: bytes,
    literal: Callable[[str | bytes], Any],
    keyword: Callable[[bytes], Any],
) -> list[tuple[list[Any], str | None]] | None: ...

class ContentDispatch:
    def __len__(self) -> int: ...
    def run(self) -> None: ...

def prepare_dispatch(
    data: bytes,
    literal: Callable[[str | bytes], Any],
    keyword: Callable[[bytes], Any],
    interpreter: object,
    operators: dict[str, tuple[Callable[..., None], int]],
) -> ContentDispatch | None: ...

def horizontal_glyphs(
    items: list[tuple[float, str, bool] | int | float],
    matrix: tuple[float, float, float, float, float, float],
    pos: tuple[float, float],
    fontsize: float,
    scaling: float,
    charspace: float,
    wordspace: float,
    rise: float,
    dxscale: float,
    descent: float,
) -> tuple[
    float, bool,
    list[tuple[str, float, float, float, tuple[float, float, float, float], float, float]],
] | None: ...

def identity_cached_glyphs(
    seq: object,
    cache: dict[int, tuple[float, str, bool]],
    matrix: tuple[float, float, float, float, float, float],
    pos: tuple[float, float],
    fontsize: float,
    scaling: float,
    charspace: float,
    wordspace: float,
    rise: float,
    dxscale: float,
    descent: float,
) -> tuple[
    float, bool,
    list[tuple[str, float, float, float, tuple[float, float, float, float], float, float]],
] | None: ...

def straight_line(
    matrix: tuple[float, float, float, float, float, float],
    start: tuple[str, float, float],
    end: tuple[str, float, float],
) -> tuple[
    tuple[float, float], tuple[float, float],
    tuple[float, float, float, float], float, float,
] | None: ...

def assemble_glyphs(
    glyphs: list[LTChar],
    page_id: str,
    number_on_document: int,
    first_index: int,
    geometry: tuple[float, float, float, float, float],
    constructors: tuple[type[BBox], type[TextStyle], type[TextFragment], type[PatternColor]],
) -> list[TextFragment] | None: ...

def assemble_lines(
    lines: list[LTLine],
    page_id: str,
    number_on_document: int,
    first_index: int,
    geometry: tuple[float, float, float, float, float],
    constructors: tuple[type[BBox], type[PathSegment], type[VectorEvidence], type[PatternColor]],
) -> list[VectorEvidence] | None: ...
