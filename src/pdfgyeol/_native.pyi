from collections.abc import Callable, Iterator
from types import CodeType, FunctionType
from typing import Any, SupportsIndex
from pdfminer.layout import LTChar, LTItem, LTLine
from .layout import _Item
from .models import BBox, PathSegment, PatternColor, TextFragment, TextStyle, VectorEvidence

class LinePage:
    def groups(self, subset: list[TextFragment] | tuple[TextFragment, ...]) -> list[list[int]] | None: ...
    def label_groups(self, label: BBox, bbox_type: type[BBox]) -> list[list[int]] | None: ...
    def neighbor_indices(self, band: list[BBox], label: BBox, bbox_type: type[BBox]) -> list[int] | None: ...
    def owners(self, grids: list[list[BBox]], bbox_type: type[BBox]) -> tuple[list[tuple[int, int]], list[int]] | None: ...
    def profile_owners(self, grids: list[list[BBox]], bbox_type: type[BBox],
                       ) -> tuple[tuple[list[tuple[int, int]], list[int]], tuple[int, int, int, int]] | None: ...
    def profile_groups(
        self, subset: list[TextFragment] | tuple[TextFragment, ...], clock: Callable[[], int],
    ) -> tuple[list[list[int]], int, int] | None: ...

class LayoutMedian:
    def __init__(self, reference: object, function_type: type[FunctionType],
                 code_type: type[CodeType]) -> None: ...
    def matches(self, median: FunctionType) -> bool: ...

def prepare_line_page(
    fragments: tuple[TextFragment, ...], tolerance: float,
    types: tuple[type[TextFragment], type[BBox], type[TextStyle]],
) -> LinePage | None: ...

def gutter_cut(items: list[_Item], minimum: int, item_type: type[_Item],
               bbox_type: type[BBox]) -> tuple[float | None] | None: ...

def parse_content(
    data: bytes,
    literal: Callable[[str | bytes], Any],
    keyword: Callable[[bytes], Any],
) -> list[tuple[list[Any], str | None]] | None: ...

_content_list_parser = parse_content

class ContentCursor:
    def __iter__(self) -> ContentCursor: ...
    def __next__(self) -> tuple[list[Any], str | None]: ...

class ContentBatches:
    def __iter__(self) -> ContentCursor: ...
    def __len__(self) -> int: ...
    def __getitem__(self, index: SupportsIndex, /) -> tuple[list[Any], str | None]: ...

_content_cursor_unobserved: object

def prepare_content(
    data: bytes, literal: Callable[[str | bytes], Any], keyword: Callable[[bytes], Any],
) -> ContentBatches | None: ...

class ContentDispatch:
    @property
    def _uses_short_calls(self) -> bool: ...
    def __len__(self) -> int: ...
    def run(self) -> None: ...
    def _run_with_tuples(self) -> None: ...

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

_batch_glyph_assembler: Callable[..., list[TextFragment] | None]

def assemble_page_glyphs(
    leaves: Iterator[LTItem],
    glyph_type: type[LTChar],
    page: object,
    page_id: str,
    geometry: tuple[float, float, float, float, float],
    constructors: tuple[type[BBox], type[TextStyle], type[TextFragment], type[PatternColor]],
) -> tuple[list[TextFragment], list[LTItem]] | None: ...

def assemble_lines(
    lines: list[LTLine],
    page_id: str,
    number_on_document: int,
    first_index: int,
    geometry: tuple[float, float, float, float, float],
    constructors: tuple[type[BBox], type[PathSegment], type[VectorEvidence], type[PatternColor]],
) -> list[VectorEvidence] | None: ...
def _write_compact_json(document: object, records: list[tuple[type, tuple[str, ...], bool]],
                        page_kind: type) -> tuple[bytes, tuple[int, int, int]]: ...
