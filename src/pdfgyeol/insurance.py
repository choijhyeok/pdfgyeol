"""Offline, line-level structure annotations for Korean insurance terms."""

import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from .layout_models import Region, TextLine, _ordered_line_ids
from .models import BBox, TextFragment, VectorEvidence

if TYPE_CHECKING:
    from .api import ParsedPage


@dataclass(frozen=True, slots=True)
class InsuranceSpan:
    """A consecutive run of resolved lines within one existing region."""

    page_id: str
    region_id: str
    line_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class InsuranceSection:
    """A heading and its direct body spans in resolved document order."""

    kind: Literal["article", "rider", "appendix"]
    heading: InsuranceSpan
    rider_heading_line_id: str | None
    spans: tuple[InsuranceSpan, ...]
    outline_heading_line_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class InsuranceOutline:
    """A structural heading and its nearest enclosing outline heading."""

    kind: Literal["part", "chapter", "section", "subsection"]
    number: int
    heading: InsuranceSpan
    parent_heading_line_id: str | None


@dataclass(frozen=True, slots=True)
class InsuranceTableRow:
    """The existing cells that start in this row, in layout order."""

    index: int
    cell_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class InsuranceTable:
    """A table with one unambiguous article or appendix owner."""

    page_id: str
    table_id: str
    section_heading_line_id: str
    rows: tuple[InsuranceTableRow, ...]


@dataclass(frozen=True, slots=True)
class InsuranceAnnotations:
    sections: tuple[InsuranceSection, ...]
    outline: tuple[InsuranceOutline, ...] = ()
    tables: tuple[InsuranceTable, ...] = ()


_ARTICLE = re.compile(r"제\s*([0-9]{1,4})\s*조(?:\s*의\s*([0-9]{1,4}))?\s*([（(\[【〔])")
_ARTICLE_PREFIX = re.compile(r"제\s*([0-9]{1,4})\s*조(?:\s*의\s*([0-9]{1,4})(?![0-9]))?")
_NUMBERED_TITLE = re.compile(r"([0-9]{1,4})\.\s*")
_BARE, _NUMBERED, _BRACKETED = 1, 2, 3
_FIRST_OUTLINE = 4
_STATUTE = 8
_OUTLINE_MARKERS = "편장절관"
_OUTLINE_KINDS: tuple[Literal["part", "chapter", "section", "subsection"], ...] = (
    "part", "chapter", "section", "subsection",
)
_CITATION = re.compile(
    r"^(?:[에의와과을를은는](?:\s|$)|에서|에는|에도|으로|참조|및\s|또는\s|"
    r"제\s*[0-9]+\s*(?:조|항|호|목))"
)
_APPENDIX = re.compile(
    r"(?:(?P<open>[\[【(〈（〔])\s*)?(?:(?:별|부)\s*표"
    r"(?:\s*(?P<number>[0-9]{1,4}|[①-⑳])(?:\s*[-의]\s*[0-9]{1,4})?)?"
    r"|(?P<appendix>부\s*록)(?=\s|[\]】)〉）〕]|$))"
)
_APPENDIX_REFERENCE = re.compile(r"(?:에\s*따라|에서\s*정한|참조|(?:의|을|를|에|이|가|은|는|와|과)(?:\s|$))")
_CLOSE = {"[": "]", "【": "】", "(": ")", "〈": "〉", "（": "）", "〔": "〕"}
_RIDER_END = re.compile(r"(?:특별약관|특약)(?:\([^()]+\))?$")
_RIDER_CODE = re.compile(r"^([0-9]{1,4}(?:[-.][0-9]{1,4})*)(?:[.)]\s*|\s+)")
_RIDER_START = re.compile(r"^(?:[0-9]+(?:[-.][0-9]+)*[.)]?\s*|[①-⑳]\s*)")
_RIDER_REFERENCE = re.compile(
    r"^(?:(?:이|본|해당|다른|위|아래)(?:특별약관|특약)|(?:회사|계약자|피보험자|보험수익자)는)"
)
_POLICY_CONTEXT = re.compile(
    r"보험(?:금|료|수익자|증권|계약|기간)|피보험자|보통약관|"
    r"(?:손해|생명|상해|화재|종합|운전자|실손|치아)보험"
)
_CONTENTS = re.compile(r"(?:(?:.{0,60}약관)?(?:상세)?(?:목차|차례)|특약목록(?:\(가나다순\))?)")
_LEADER = re.compile(r"(?:[.·…⋯ㆍ‧]\s*){3,}(?:[0-9]+\s*)?$")
_LOCATOR = re.compile(r"\s{2,}[0-9]+$")
_INSET = re.compile(r"(?:예시(?:안내)?|사례|용어해설|관련법규)")
_BOX_LABEL = re.compile(r"(?:[【\[〔].{1,80}[】\]〕]|[“‘].{1,60}[”’]\s*(?:이?란)\?)")
_STATUTE_LABEL = re.compile(r"[【\[〔].{1,70}(?:법|법률|령|규정|규칙|조례)[】\]〕]")
_STATUTE_NAME = re.compile(r"[가-힣A-Za-z][가-힣A-Za-z0-9·ㆍ ]{0,67}(?:법률|법|령|규정|규칙|조례)")
_GROUP = re.compile(r"제\s*([0-9]{1,4})\s*([편장절관])(?:\s*\S.*)?")
_SENTENCE_END = re.compile(r"[.!?。]|(?:합니다|따릅니다|같습니다|입니다|있습니다|됩니다)$")
_PAGE_NUMBER = re.compile(r"(?:[-–]\s*)?[0-9]{1,6}(?:\s*(?:/\s*[0-9]{1,6}|[-–]))?")
_NUMBER = re.compile(r"[0-9]+")
_CONTROLS = str.maketrans({code: " " for code in (*range(32), *range(127, 160), 0x200B, 0xFEFF)})
_FONT_SUBSET = re.compile(r"^[A-Z]{6}\+")
_MarginGroups = dict[tuple[str, int, int], dict[int, list[str]]]
_native_margins: tuple[object, Callable[[_MarginGroups, object], set[str] | None]] | None = None
_HeadingPrefix = tuple[int, int, int, int, int]
_native_heading_prefixes: tuple[object, Callable[[list[str]], list[_HeadingPrefix] | None]] | None = None
_native_table_owners: tuple[
    object, Callable[[list[tuple[str, ...]], dict[str, int]], list[int | None]]
] | None = None
_LAW_NAME, _LAW_LABEL, _LAW_DIVIDER = 1, 2, 3
_ArticleNumber = tuple[int, int]
# Root, column, x, font size, article, law marker, policy boundary, policy wording.
_StatuteLine = tuple[bool, tuple[int, ...], float, float, _ArticleNumber | None, int, bool, bool]
# Column, x, policy x, policy article, dedicated, last cited article.
_QuoteState = tuple[tuple[int, ...], float, float, _ArticleNumber | None, bool, _ArticleNumber | None]
_StatuteQuote = tuple[int, _QuoteState]
_StatuteResult = tuple[list[int], list[int], _QuoteState | None]
_native_statutes: tuple[object, Callable[[list[_StatuteLine], _QuoteState | None], _StatuteResult]] | None = None
_OUTLINE_RESET, _OUTLINE_RIDER, _OUTLINE_RESTORE, _OUTLINE_BASE_POLICY = -1, -2, -3, -4
_native_outline: tuple[object, Callable[[list[int]], list[list[int]]]] | None = None


@dataclass(frozen=True, slots=True)
class _Line:
    line: TextLine
    text: str
    region: Region
    root: bool


@dataclass(frozen=True, slots=True)
class _Article:
    number: tuple[int, int]
    bracket: str
    inline: bool
    needs_context: bool = False


_Style = tuple[str, bool, str, int]
_Code = tuple[int, ...]


@dataclass(frozen=True, slots=True)
class _Candidate:
    article: _Article
    style: _Style
    separate: bool
    aligned: bool
    continuation: str | None = None


@dataclass(slots=True)
class _Page:
    page: "ParsedPage"
    lines: list[tuple[int, _Line]]
    candidates: dict[str, _Candidate] = field(default_factory=dict)
    boundaries: set[str] = field(default_factory=set)
    uncertain_insets: set[str] = field(default_factory=set)
    outline: dict[str, tuple[int, int]] = field(default_factory=dict)
    table_line_owners: dict[str, int] = field(default_factory=dict)
    contents: bool = False


@dataclass(slots=True)
class _Section:
    kind: Literal["article", "rider", "appendix"]
    heading: InsuranceSpan
    index: int
    rider_heading_line_id: str | None = None
    outline_event: int = 0
    # Each item retains its position so separated runs in one core region stay separate.
    body: list[tuple[str, int, str, str]] = field(default_factory=list)

    def freeze(self, outline_paths: list[tuple[str, ...]]) -> InsuranceSection:
        spans: list[InsuranceSpan] = []
        line_ids: list[str] = []
        page_id, region_id, previous = "", "", -1
        for page, position, region, line_id in self.body:
            if line_ids and (page != page_id or region != region_id or position != previous + 1):
                spans.append(InsuranceSpan(page_id, region_id, tuple(line_ids)))
                line_ids.clear()
            page_id, region_id, previous = page, region, position
            line_ids.append(line_id)
        if line_ids:
            spans.append(InsuranceSpan(page_id, region_id, tuple(line_ids)))
        return InsuranceSection(self.kind, self.heading, self.rider_heading_line_id,
                                tuple(spans), outline_paths[self.outline_event])


def _compact(text: str) -> str:
    return "".join(text.split())


def _label(text: str) -> str:
    return _compact(text).strip("[]【】()〈〉（）〔〕<>:：")


def _article(text: str) -> _Article | None:
    match = _ARTICLE.match(text)
    if match is None:
        return None
    opening = match[3]
    closing = _CLOSE[opening]
    depth = 1
    for end in range(match.end(), len(text)):
        char = text[end]
        depth += (char == opening) - (char == closing)
        if depth == 0:
            tail = text[end + 1:]
            # The particle in a mid-paragraph reference may follow a space
            # produced by the PDF. A body on the same line needs a separator.
            if (not text[match.end():end].strip()
                    or tail and (not tail[0].isspace() or _CITATION.match(tail.lstrip()))):
                return None
            return _Article((int(match[1]), int(match[2] or 0)), opening, bool(tail.strip()))
    return None


def _python_heading_prefixes(texts: list[str]) -> list[_HeadingPrefix]:
    prefixes: list[_HeadingPrefix] = []
    for index, text in enumerate(texts):
        if text.startswith("제"):
            if group := _GROUP.fullmatch(text):
                rank = _OUTLINE_MARKERS.index(group[2])
                prefixes.append((index, int(group[1]), 0, _FIRST_OUTLINE + rank, 0))
                continue
            match = _ARTICLE_PREFIX.match(text)
            if match:
                tail = text[match.end():].lstrip()
                if tail:
                    start = len(text) - len(tail)
                    kind = _BRACKETED if tail[0] in "（([【〔" else _BARE
                    if kind == _BRACKETED or (int(match[1]) and start > match.end()):
                        prefixes.append((index, int(match[1]), int(match[2] or 0), kind, start))
        elif text and "0" <= text[0] <= "9":
            match = _NUMBERED_TITLE.match(text)
            if (match and int(match[1]) and match.end() < len(text)
                    and text[match.end()] in "（([【〔"):
                prefixes.append((index, int(match[1]), 0, _NUMBERED, match.end()))
        elif text.startswith(("[", "【", "〔")) and _STATUTE_LABEL.fullmatch(text):
            prefixes.append((index, 0, 0, _STATUTE, 0))
    return prefixes


def _heading_prefixes(lines: list[tuple[int, _Line]]) -> dict[int, tuple[int, int, int, int]]:
    texts = [item.text if item.root else "" for _, item in lines]
    native = _native_heading_prefixes
    result = native[1](texts) if native is not None and native[0] else None
    if result is None:
        result = _python_heading_prefixes(texts)
    return {lines[index][0]: (number, sub, kind, start)
            for index, number, sub, kind, start in result}


def _recover_article(
    prefix: tuple[int, int, int, int],
    lines: list[tuple[int, _Line]],
    index: int,
    fragments: dict[str, TextFragment],
) -> tuple[_Article | None, str | None]:
    number, sub, kind, start = prefix
    position, item = lines[index]
    tail = item.text[start:]
    if _LOCATOR.search(item.text):
        return None, None
    if kind == _BARE:
        if (len(tail) <= 80 and re.search(r"[가-힣A-Za-z]", tail)
                and not _CITATION.match(tail) and not _SENTENCE_END.search(tail)):
            return _Article((number, sub), "", False, needs_context=True), None
    elif kind == _NUMBERED:
        parsed = _article(f"제{number}조{tail}")
        if parsed is not None and not parsed.inline and not _SENTENCE_END.search(tail):
            return _Article(parsed.number, parsed.bracket, False, needs_context=True), None
    elif index + 1 < len(lines):
        next_position, following = lines[index + 1]
        box, next_box = item.line.bbox, following.line.bbox
        size = item.line.font_size
        if (next_position == position + 1 and following.region.id == item.region.id
                and abs(next_box.x0 - box.x0) <= size
                and -.2 * size <= next_box.top - box.bottom <= size
                and abs(following.line.font_size - size) < .5
                and _font(following, fragments) == _font(item, fragments)):
            parsed = _article(f"{item.text} {following.text}")
            if parsed is not None:
                return parsed, following.line.id
    return None, None


def _appendix_label(text: str) -> re.Match[str] | None:
    match = _APPENDIX.match(text)
    if match is None:
        return None
    tail = text[match.end():]
    opener = match["open"]
    if opener is not None:
        tail = tail.lstrip()
        if not tail.startswith(_CLOSE[opener]):
            return None
        tail = tail[1:]
    elif ((match["number"] is None and match["appendix"] is None)
          or tail and not tail[0].isspace()):
        return None
    title = tail.strip()
    if _APPENDIX_REFERENCE.match(title) or _SENTENCE_END.search(title):
        return None
    return match


def _rider_title(text: str) -> bool:
    if "특" not in text or (text.startswith("제") and _ARTICLE_PREFIX.match(text)):
        return False
    name = _RIDER_START.sub("", text).strip("[]【】").strip()
    compact = _compact(name)
    match = _RIDER_END.search(compact)
    return bool(
        match and 2 <= match.start() <= 70 and re.search(r"[가-힣]", compact[:match.start()])
        and name.count("(") == name.count(")")
        and not _RIDER_REFERENCE.match(compact)
        and not re.search(r"[.!?。;:“”‘’/]|(?:에따른|에서정한|에정한|에서말하는)", compact[:match.start()])
    )


def _rider_code(text: str) -> _Code:
    match = _RIDER_CODE.match(text)
    return tuple(int(part) for part in re.split(r"[-.]", match[1])) if match else ()


def _descends(code: _Code, parent: _Code) -> bool:
    return bool(parent) and len(code) > len(parent) and code[:len(parent)] == parent


def _lines(page: "ParsedPage") -> list[tuple[int, _Line]]:
    owners = {line_id: region for region in page.layout.regions for line_id in region.line_ids}
    roots = set(page.layout.reading_order)
    return [
        (position, _Line(line, clean, owners[line.id], owners[line.id].id in roots))
        for position, (line, text) in enumerate(page._ordered_lines())
        if (clean := unicodedata.normalize("NFC", text.translate(_CONTROLS)).strip())
    ]


def _has_policy_context(pages: list[_Page]) -> bool:
    weak_signal = rider_title = False
    for page in pages:
        for _, item in page.lines:
            if not item.root:
                continue
            compact = _compact(item.text)
            for cue in _POLICY_CONTEXT.finditer(compact):
                # A generic article can mention a premium without being policy text.
                if cue[0] not in {"보험금", "보험료"} or _article(item.text) is not None:
                    return True
                weak_signal = True
            rider_title = rider_title or _rider_title(item.text)
            if weak_signal and rider_title:
                return True
    return False


def _contains(outer: BBox, inner: BBox, tolerance: float = 0) -> bool:
    return (outer.x0 - tolerance <= inner.x0 and inner.x1 <= outer.x1 + tolerance
            and outer.top - tolerance <= inner.top and inner.bottom <= outer.bottom + tolerance)


def _inside_inset(box: BBox, item: _Line, fragments: dict[str, TextFragment]) -> bool:
    if _contains(box, item.line.bbox, 2):
        return True
    if item.line.bbox.top < box.top - 2 or item.line.bbox.bottom > box.bottom + 2:
        return False
    # Indentation spaces may begin outside the border while all printed glyphs
    # are inside it. Keep the original line ID and use ink only for this check.
    return all(_contains(box, fragment.bbox, 2) for fragment_id in item.line.fragment_ids
               if (fragment := fragments[fragment_id]).text.translate(_CONTROLS).strip())


def _inset_box(shapes: list[VectorEvidence], marker: _Line) -> BBox | None:
    bounds = marker.line.bbox
    size = marker.line.font_size
    boxes = [
        vector.bbox for vector in shapes
        if (vector.kind == "rect" or (vector.kind == "curve" and vector.path
                                     and vector.path[-1].operator == "h"))
        and _contains(vector.bbox, bounds, size / 4)
        and bounds.top - vector.bbox.top <= size * 3
        and vector.bbox.bottom - bounds.bottom > size * 2
    ]
    # A label can sit just below the top rule or in an opening in it.
    # The two sides and their shared bottom rule bound either version.
    top = bounds.top - size
    sides = {
        vector.bbox for vector in shapes
        if vector.kind == "line" and vector.bbox.x1 - vector.bbox.x0 <= 1
        and top <= vector.bbox.top <= bounds.bottom
        and vector.bbox.bottom - bounds.bottom > size * 2
    }
    for vector in shapes:
        border = vector.bbox
        if (vector.kind != "line" or border.bottom - border.top > 1
                or border.top - bounds.bottom <= size * 2
                or border.x0 > bounds.x0 or border.x1 < bounds.x1):
            continue
        left = BBox(border.x0 - 2, top, border.x0 + 2, border.bottom + 2)
        right = BBox(border.x1 - 2, top, border.x1 + 2, border.bottom + 2)
        if (any(_contains(left, side) and abs(side.bottom - border.bottom) <= 2 for side in sides)
                and any(_contains(right, side) and abs(side.bottom - border.bottom) <= 2 for side in sides)):
            boxes.append(BBox(border.x0, bounds.top, border.x1, border.bottom))
    return min(boxes, key=lambda box: (box.x1 - box.x0) * (box.bottom - box.top), default=None)


def _running_margins(pages: list[_Page]) -> set[str]:
    groups: _MarginGroups = {}
    for data in pages:
        source = data.page.source
        if source.width <= 0 or source.height <= 0:
            continue
        for _, item in data.lines:
            box = item.line.bbox
            if not item.root:
                continue
            width = box.x1 - box.x0
            side = width < source.width * .07 and (box.x0 >= source.width * .88 or box.x1 <= source.width * .12)
            horizontal = box.bottom <= source.height * .08 or box.top >= source.height * .88
            if horizontal and _PAGE_NUMBER.fullmatch(item.text):
                number = _NUMBER.search(item.text)
                assert number is not None
                signature = str(int(number[0]) - source.page_number)
            elif horizontal and width <= source.width * .5 and len(re.findall(r"[가-힣A-Za-z]", item.text)) >= 4:
                signature = _NUMBER.sub("#", _compact(item.text))
            elif side and re.fullmatch(r"[가-힣·ㆍ ]{1,8}", item.text):
                signature = _compact(item.text)
            else:
                continue
            key = (signature, round((box.x0 + box.x1) / source.width * 12), round(box.top / source.height * 50))
            groups.setdefault(key, {}).setdefault(source.page_number, []).append(item.line.id)
    # Running furniture returns at the same position on adjacent pages or on
    # alternating sides. Equal number offsets alone can also describe amounts.
    native = _native_margins
    if groups and native is not None and native[0]:
        repeated = native[1](groups, any)
        if repeated is not None:
            return repeated
    return {
        line_id for group in groups.values() for number, line_ids in group.items()
        if any(number + shift in group for shift in (-2, -1, 1, 2))
        for line_id in line_ids
    }


def _font(item: _Line, fragments: dict[str, TextFragment]) -> str:
    font = next((fragment.style.font_name for fragment_id in item.line.fragment_ids
                 if (fragment := fragments[fragment_id]).text.translate(_CONTROLS).strip()), "")
    return _FONT_SUBSET.sub("", font)


def _visually_separate(item: _Line, previous: _Line | None, following: _Line | None,
                       fragments: dict[str, TextFragment], inset_boxes: list[BBox]) -> bool:
    if item.region.kind == "heading":
        return True
    box, size = item.line.bbox, item.line.font_size
    if previous is not None and previous.region.column_path == item.region.column_path:
        if box.top - previous.line.bbox.bottom >= size * .9:
            return True
    else:
        center = (box.x0 + box.x1) / 2
        if any(inset.x0 <= center <= inset.x1 and box.top - inset.bottom >= size * .9
               for inset in inset_boxes):
            return True
    if following is None or following.region.column_path != item.region.column_path:
        return False
    gap = following.line.bbox.top - box.bottom
    if gap < -size * .2:
        return False
    if gap >= size * .9:
        return True

    return (abs(size - following.line.font_size) >= .5
            or _font(item, fragments) != _font(following, fragments))


def _listed_heading(text: str) -> bool:
    if _LEADER.search(text):
        return True
    locator = _LOCATOR.search(text)
    if locator is None:
        return False
    title = text[:locator.start()]
    article = _article(title)
    return bool((article and not article.inline) or _appendix_label(title) or _rider_title(title))


def _next_article(article: _ArticleNumber, previous: _ArticleNumber) -> bool:
    number, sub = previous
    return article in ((number + 1, 0), (number, sub + 1))


def _statute_contains(quote: _QuoteState, line: _StatuteLine) -> bool:
    column, left, policy_x, policy_number, _, last_cited = quote
    _, line_column, x, size, article, _, boundary, policy_wording = line
    tolerance = size * .45
    if line_column != column or x < left - tolerance or boundary:
        return False
    if (article is not None and policy_number is not None and last_cited is not None
            and abs(x - policy_x) <= max(3, tolerance) and _next_article(article, policy_number)):
        return _next_article(article, last_cited) and not policy_wording
    return True


def _statute_article(item: _Line, prefix: tuple[int, int, int, int] | None) -> _Article | None:
    if prefix is None:
        return None
    number, sub, kind, start = prefix
    if kind == _BRACKETED:
        return _article(item.text)
    if kind == _BARE:
        tail = item.text[start:]
        if not _CITATION.match(tail) and not _SENTENCE_END.search(tail):
            return _Article((number, sub), "", False)
    return None


def _starts_statute(lines: list[_StatuteLine], index: int) -> bool:
    _, column, x, size, _, marker, _, _ = lines[index]
    left = x - size * .45
    for offset, (root, other_column, x, _, article, next_marker, _, _) in enumerate(lines[index + 1:index + 3]):
        if not root or other_column != column or x < left:
            break
        if article is not None:
            return True
        if marker != _LAW_DIVIDER or offset or next_marker not in (_LAW_NAME, _LAW_LABEL):
            break
    return False


def _python_statutes(lines: list[_StatuteLine], carry: _QuoteState | None) -> _StatuteResult:
    quote = None
    if carry is not None and lines:
        root, _, _, size, article, marker, _, _ = lines[0]
        _, x, policy_x, _, dedicated, _ = carry
        if (root and (article is not None or marker == _LAW_LABEL or x - policy_x >= size * .7 or dedicated)
                and _statute_contains(carry, lines[0])):
            quote = carry
    previous_x = None
    policy_article = None
    policy_x = 0.0
    removed: list[int] = []
    uncertain: list[int] = []
    for index, line in enumerate(lines):
        root, column, x, _, article, marker, _, _ = line
        if quote is not None:
            if _statute_contains(quote, line):
                if article is not None:
                    quote = (*quote[:5], article)
                removed.append(index)
                continue
            quote = None
        dedicated = marker == _LAW_DIVIDER
        if (marker == _LAW_LABEL or dedicated) and _starts_statute(lines, index):
            left = policy_x if policy_article is not None else (previous_x if previous_x is not None else x)
            quote = (column, x, left, policy_article, dedicated, None)
            removed.append(index)
            continue
        if dedicated:
            uncertain.append(index)
        if root:
            previous_x = x
            if article is not None:
                policy_article = article
                policy_x = x
    return removed, uncertain, quote


def _without_statutes(
    data: _Page, prefixes: dict[int, tuple[int, int, int, int]], previous_quote: _StatuteQuote | None,
) -> _StatuteQuote | None:
    number = data.page.source.page_number
    carry = previous_quote[1] if previous_quote and previous_quote[0] == number - 1 else None
    facts: list[_StatuteLine] = []
    after_divider = False
    for position, item in data.lines:
        prefix = prefixes.get(position)
        text = item.text
        article = _statute_article(item, prefix) if item.root else None
        marker = 0
        if prefix is not None and prefix[2] == _STATUTE:
            marker = _LAW_LABEL
        elif item.root and "관련" in text and _label(text) == "관련법규":
            marker = _LAW_DIVIDER
        elif after_divider and _STATUTE_NAME.fullmatch(text):
            marker = _LAW_NAME
        after_divider = marker == _LAW_DIVIDER
        boundary = bool(_appendix_label(text) or _rider_title(text)
                        or ("보" in text and _label(text).endswith("보통약관")))
        wording = article is not None and _POLICY_CONTEXT.search(_compact(text)) is not None
        facts.append((item.root, item.region.column_path, item.line.bbox.x0, item.line.font_size,
                      article.number if article else None, marker, boundary, wording))

    native = _native_statutes
    removed, uncertain, quote = (native[1](facts, carry) if native is not None and native[0]
                                  else _python_statutes(facts, carry))
    data.uncertain_insets.update(data.lines[index][1].line.id for index in uncertain)
    if removed:
        excluded = set(removed)
        data.lines = [line for index, line in enumerate(data.lines) if index not in excluded]
    return (number, quote) if quote is not None else None


def _prepare_page(data: _Page, margins: set[str], styles: Counter[_Style],
                  previous_quote: _StatuteQuote | None) -> _StatuteQuote | None:
    page, lines = data.page, data.lines
    if (not lines or any(_CONTENTS.fullmatch(_label(line.text)) for _, line in lines[:8])
            or sum(bool(_LEADER.search(line.text)) for _, line in lines if line.root) >= 2):
        data.contents = True
        return None

    fragments = {fragment.id: fragment for fragment in page.source.fragments}
    shapes = [vector for vector in page.source.vectors if vector.stroke or vector.fill]
    inset_boxes: list[BBox] = []
    has_law_heading = False
    for _, item in lines:
        label = _label(item.text)
        explicit = _INSET.fullmatch(label)
        if not explicit and not (item.root and _BOX_LABEL.fullmatch(item.text)
                                 and _appendix_label(item.text) is None):
            continue
        box = _inset_box(shapes, item)
        if box is not None:
            inset_boxes.append(box)
        elif explicit and item.root:
            if label == "관련법규":
                has_law_heading = True
            else:
                data.uncertain_insets.add(item.line.id)

    width = page.source.width
    margin_tabs = [
        v.bbox for v in shapes if v.kind == "rect"
        and (v.bbox.x0 >= width * .88 and v.bbox.x1 >= width
             or v.bbox.x1 <= width * .12 and v.bbox.x0 <= 0)
    ]
    data.lines = [
        (position, item) for position, item in lines
        if item.line.id not in margins
        and not any(_inside_inset(box, item, fragments) for box in inset_boxes)
        and not any(_contains(box, item.line.bbox, 2) for box in margin_tabs)
        and not (item.root and _listed_heading(item.text))
    ]
    prefixes = _heading_prefixes(data.lines)
    quote = (_without_statutes(data, prefixes, previous_quote)
             if previous_quote or has_law_heading or any(p[2] == _STATUTE for p in prefixes.values()) else None)
    previous: _Line | None = None
    blocked_columns: set[tuple[int, ...]] = set()
    for index, (position, item) in enumerate(data.lines):
        column = item.region.column_path
        if item.line.id in data.uncertain_insets:
            blocked_columns.add(column)
        if not item.root or column in blocked_columns:
            continue
        following = data.lines[index + 1][1] if index + 1 < len(data.lines) else None
        line_id = item.line.id
        prefix = prefixes.get(position)
        kind = prefix[2] if prefix is not None else 0
        article = _article(item.text) if kind == _BRACKETED else None
        continuation = None
        if article is None and prefix is not None and kind <= _BRACKETED:
            article, continuation = _recover_article(prefix, data.lines, index, fragments)
        appendix = _appendix_label(item.text)
        outline = prefix is not None and _FIRST_OUTLINE <= kind < _STATUTE
        separate = False
        if article or appendix or outline or _structural_title(item.text):
            separate = _visually_separate(item, previous, following, fragments, inset_boxes)
            appendix_at_top = (appendix is not None and previous is None
                               and bool(appendix["open"]) and item.line.bbox.top <= page.source.height * .18)
            if separate or appendix_at_top:
                data.boundaries.add(line_id)
                if outline and prefix is not None and not _SENTENCE_END.search(item.text):
                    data.outline[line_id] = (kind - _FIRST_OUTLINE, prefix[0])
        if article is not None:
            box, size = item.line.bbox, item.line.font_size
            neighbors = [
                neighbor for neighbor in (previous, following)
                if neighbor is not None and neighbor.root and neighbor.region.column_path == column
            ]
            hanging = any(neighbor.line.bbox.x0 - box.x0 >= size * .5 for neighbor in neighbors)
            aligned = any(box.x0 <= neighbor.line.bbox.x0 + size * .4
                          and abs(neighbor.line.bbox.top - box.top) >= size * .8
                          for neighbor in neighbors)
            font = _font(item, fragments)
            distinctive = any(font != _font(neighbor, fragments)
                              or abs(size - neighbor.line.font_size) >= .5 for neighbor in neighbors)
            strong = separate if not article.inline else hanging or (separate and distinctive)
            style = (article.bracket, article.inline, font, round(size * 2))
            data.candidates[line_id] = _Candidate(article, style, strong, aligned, continuation)
            if strong and (hanging or distinctive):
                styles[style] += 1
        previous = item
    return quote


def _structural_title(text: str) -> bool:
    return bool(_rider_title(text) or _RIDER_CODE.match(text)
                or ("보" in text and _label(text).endswith("보통약관")))


def _numbered_dividers(data: _Page) -> set[str]:
    """Find chapter-like titles that introduce a smaller, numbered rider."""
    dividers: set[str] = set()
    following: tuple[_Line, _Code] | None = None
    for _, item in reversed(data.lines):
        line_id = item.line.id
        if line_id in data.candidates or line_id in data.uncertain_insets:
            following = None
        if line_id not in data.boundaries or not _rider_title(item.text):
            continue
        code = _rider_code(item.text)
        if following is not None:
            child, child_code = following
            if (_descends(child_code, code) and item.region.column_path == child.region.column_path
                    and item.line.font_size >= child.line.font_size * 1.2):
                dividers.add(line_id)
        following = (item, code)
    return dividers


def _first_article_follows(data: _Page, index: int, styles: Counter[_Style]) -> bool:
    for _, item in data.lines[index + 1:index + 4]:
        candidate = data.candidates.get(item.line.id)
        if candidate is not None:
            return candidate.article.number == (1, 0) and styles[candidate.style] >= 2
    return False


def _heading_aligned(item: _Line, x: float) -> bool:
    return abs(item.line.bbox.x0 - x) <= max(3, item.line.font_size * .45)


def _confirmed_article_number(
    data: _Page, index: int, candidate: _Candidate,
    last_number: tuple[int, int] | None, last_x: float,
) -> bool:
    if not candidate.separate:
        return False
    number, sub = candidate.article.number
    item = data.lines[index][1]
    if last_number is not None:
        return _heading_aligned(item, last_x) and _next_article((number, sub), last_number)
    if (number, sub) != (1, 0):
        return False
    # With no known article in this scope, require an aligned second title.
    for _, following in data.lines[index + 1:index + 13]:
        line_id = following.line.id
        if following.region.column_path != item.region.column_path:
            break
        if next_candidate := data.candidates.get(line_id):
            return (next_candidate.separate and next_candidate.article.number == (2, 0)
                    and _heading_aligned(following, item.line.bbox.x0))
        if line_id in data.boundaries or line_id in data.uncertain_insets:
            break
    return False


def _python_table_owners(
    table_lines: list[tuple[str, ...]], owners: dict[str, int],
) -> list[int | None]:
    claims = []
    for lines in table_lines:
        first = owners.get(lines[0]) if lines else None
        claims.append(first if first is not None and all(owners.get(line) == first for line in lines) else None)
    return claims


def _insurance_tables(data: _Page, sections: list[_Section]) -> list[InsuranceTable]:
    owners = data.table_line_owners
    if not owners:
        return []
    layout = data.page.layout
    regions = {region.id: region for region in layout.regions}
    tables = {table.id: table for table in layout.tables}
    table_ids: list[str] = []
    table_lines: list[tuple[str, ...]] = []

    def visit(region_ids: tuple[str, ...]) -> None:
        for region_id in region_ids:
            table_id = regions[region_id].table_id
            if table_id is None:
                continue
            table_ids.append(table_id)
            table_lines.append(_ordered_line_ids((region_id,), regions, tables))
            for row in tables[table_id].rows:
                for cell in row.cells:
                    visit(cell.region_ids)

    visit(layout.reading_order)
    native = _native_table_owners
    claims = (native[1](table_lines, owners) if native is not None and native[0]
              else _python_table_owners(table_lines, owners))
    return [
        InsuranceTable(data.page.source.id, table_id, sections[index].heading.line_ids[0], tuple(
            InsuranceTableRow(row.index, tuple(cell.id for cell in row.cells)) for row in tables[table_id].rows
        ))
        for table_id, index in zip(table_ids, claims) if index is not None
    ]


def _python_outline(events: list[int]) -> list[list[int]]:
    stack: list[tuple[int, int]] = []
    saved: list[tuple[int, int]] | None = None
    heading = 0
    paths: list[list[int]] = [[]]
    for event in events:
        if event == _OUTLINE_RESET:
            stack.clear()
            saved = None
        elif event == _OUTLINE_RIDER:
            if saved is not None:
                stack = saved.copy()
            saved = stack.copy()
        elif event in (_OUTLINE_RESTORE, _OUTLINE_BASE_POLICY):
            if saved is not None:
                stack, saved = saved, None
            if event == _OUTLINE_BASE_POLICY:
                stack = [node for node in stack if node[0] == 0]
        else:
            if event == 0:
                saved = None
            while stack and stack[-1][0] >= event:
                stack.pop()
            stack.append((event, heading))
            heading += 1
        paths.append([index for _, index in stack])
    return paths


def annotate_insurance(pages: tuple["ParsedPage", ...]) -> InsuranceAnnotations:
    """Profile the resolved document and attach section references to its existing lines."""
    document = [_Page(page, _lines(page)) for page in pages]
    if not _has_policy_context(document):
        return InsuranceAnnotations(())

    margins = _running_margins(document)
    styles: Counter[_Style] = Counter()
    quote = None
    for data in document:
        quote = _prepare_page(data, margins, styles, quote)

    sections: list[_Section] = []
    outline_headings: list[tuple[int, int, InsuranceSpan, int]] = []
    outline_events: list[int] = []
    active: _Section | None = None
    rider: _Section | None = None
    rider_code: _Code = ()
    last_article: tuple[int, int] | None = None
    last_article_x = 0.0
    for data in document:
        if data.contents:
            active = rider = None
            rider_code = ()
            last_article = None
            outline_events.append(_OUTLINE_RESET)
            continue
        page_id = data.page.source.id
        blocked_columns: set[tuple[int, ...]] = set()
        dividers = _numbered_dividers(data)
        has_tables = bool(data.page.layout.tables)
        continuation = None
        for index, (position, item) in enumerate(data.lines):
            line_id, text, column = item.line.id, item.text, item.region.column_path
            if line_id == continuation:
                continue
            if line_id in data.uncertain_insets:
                blocked_columns.add(column)
                active = None
                # A late inset can continue into the next column or page.
                # Wait for the next heading before assigning any body there.
                # Keep its numbered rider only if article numbering continues.
                if not rider_code or last_article is None or item.line.bbox.top < data.page.source.height * .8:
                    rider = None
                    rider_code = ()
                    last_article = None
            if column in blocked_columns or (not item.root and blocked_columns):
                continue

            if line_id in data.boundaries:
                code = _rider_code(text)
                appendix = _appendix_label(text)
                group = data.outline.get(line_id)
                if appendix is not None:
                    outline_events.append(_OUTLINE_RESTORE)
                    heading = InsuranceSpan(page_id, item.region.id, (line_id,))
                    active = _Section("appendix", heading, len(sections), outline_event=len(outline_events))
                    sections.append(active)
                    rider = None
                    rider_code = ()
                    last_article = None
                    continue
                if group and group[0] == 0:
                    outline_events.append(0)
                    heading = InsuranceSpan(page_id, item.region.id, (line_id,))
                    outline_headings.append((0, group[1], heading, len(outline_events)))
                    active = rider = None
                    rider_code = ()
                    last_article = None
                    continue
                if line_id in dividers or _label(text).endswith("보통약관"):
                    outline_events.append(_OUTLINE_RESTORE if line_id in dividers else _OUTLINE_BASE_POLICY)
                    active = rider = None
                    rider_code = ()
                    last_article = None
                    continue
                if _descends(code, rider_code) and not _SENTENCE_END.search(_RIDER_START.sub("", text)):
                    # Coverage divisions can restart article numbering. Keep
                    # the actual enclosing rider heading through each child.
                    active = rider
                    last_article = None
                    continue
                if _rider_title(text):
                    outline_events.append(_OUTLINE_RIDER)
                    heading = InsuranceSpan(page_id, item.region.id, (line_id,))
                    active = rider = _Section("rider", heading, len(sections), outline_event=len(outline_events))
                    sections.append(active)
                    rider_code = code
                    last_article = None
                    continue
                if (group and (active is None or active.kind != "appendix"
                         or (group == (3, 1)
                             and _first_article_follows(data, index, styles)))):
                    rank, number = group
                    outline_events.append(rank)
                    heading = InsuranceSpan(page_id, item.region.id, (line_id,))
                    outline_headings.append((rank, number, heading, len(outline_events)))
                    active = rider
                    last_article = None
                    continue

            candidate = data.candidates.get(line_id)
            if (candidate is not None and candidate.article.needs_context
                    and not _confirmed_article_number(data, index, candidate, last_article, last_article_x)):
                candidate = None
            if candidate is not None and (active is None or active.kind != "appendix"):
                article = candidate.article
                if candidate.separate or (candidate.aligned and styles[candidate.style] >= 2):
                    if last_article is not None and article.number <= last_article:
                        rider = None
                        rider_code = ()
                    last_article = article.number
                    last_article_x = item.line.bbox.x0
                    rider_id = rider.heading.line_ids[0] if rider else None
                    continuation = candidate.continuation
                    heading_ids = (line_id,) if continuation is None else (line_id, continuation)
                    heading = InsuranceSpan(page_id, item.region.id, heading_ids)
                    active = _Section("article", heading, len(sections), rider_id, len(outline_events))
                    sections.append(active)
                    continue
                if not article.inline:
                    # An ambiguous isolated title leaves following ownership uncertain.
                    active = None
                    continue
            if active is not None:
                active.body.append((page_id, position, item.region.id, line_id))
                if has_tables and not item.root and active.kind != "rider":
                    data.table_line_owners[line_id] = active.index

    tables = tuple(table for data in document for table in _insurance_tables(data, sections))
    if outline_headings:
        native = _native_outline
        paths = (native[1](outline_events) if native is not None and native[0]
                 else _python_outline(outline_events))
        heading_ids = [heading.line_ids[0] for _, _, heading, _ in outline_headings]
        outline_paths = [tuple(heading_ids[index] for index in path) for path in paths]
    else:
        outline_paths = [()] * (len(outline_events) + 1)
    outline = [
        InsuranceOutline(_OUTLINE_KINDS[rank], number, heading,
                         outline_paths[event][-2] if len(outline_paths[event]) > 1 else None)
        for rank, number, heading, event in outline_headings
    ]
    return InsuranceAnnotations(tuple(section.freeze(outline_paths) for section in sections), tuple(outline), tables)
