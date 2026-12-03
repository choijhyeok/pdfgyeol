"""Insurance annotations over generated PDFs via the public API and CLI."""

from collections import Counter
import sys

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

from pdfgyeol import DecisionConfig, cli, decision, insurance, parse_pdf, to_compact_json_bytes
from pdfgyeol.insurance import annotate_insurance

_FONT = "HYSMyeongJo-Medium"  # Predefined PDF CID font. No external font fixture.


def _pdf(path):
    pdfmetrics.registerFont(UnicodeCIDFont(_FONT))
    return Canvas(str(path), pagesize=(600, 800), invariant=1)


def _put(canvas, y, text, *, x=40, size=11):
    canvas.setFont(_FONT, size)
    canvas.drawString(x, y, text)


def _references(document):
    """Resolve every annotation and check ownership and order against the core."""
    assert document.insurance is not None
    text = {}
    order = {}
    owners = {}
    for page in document.pages:
        for line, value in page._ordered_lines():
            order[line.id] = len(order)
            text[line.id] = value.strip()
        for region in page.layout.regions:
            owners.update({line_id: (page.source.id, region.id) for line_id in region.line_ids})
        assert Counter(page.ordered_fragments()) == Counter(page.source.fragments)

    seen: set[str] = set()
    sections = []
    rider_ids: set[str] = set()
    heading_positions = []
    for section in document.insurance.sections:
        key = section.heading.line_ids[0]
        heading_positions.append(order[key])
        if section.rider_heading_line_id:
            assert section.kind == "article"
            assert section.rider_heading_line_id in rider_ids
        if section.kind == "rider":
            rider_ids.add(key)
        body = []
        last_position = order[section.heading.line_ids[-1]]
        for span in (section.heading, *section.spans):
            assert span.line_ids and not seen.intersection(span.line_ids)
            seen.update(span.line_ids)
            for line_id in span.line_ids:
                assert owners[line_id] == (span.page_id, span.region_id)
                if span is not section.heading:
                    assert order[line_id] > last_position
                    last_position = order[line_id]
                    body.append(text[line_id])
        heading = " ".join(text[line_id] for line_id in section.heading.line_ids)
        sections.append((section.kind, heading, text.get(section.rider_heading_line_id), tuple(body)))
    assert heading_positions == sorted(heading_positions)
    return sections


def test_riders_articles_appendices_and_insets_reuse_core_lines(tmp_path, monkeypatch, capsysbinary):
    path = tmp_path / "신규 약관.pdf"
    canvas = _pdf(path)
    _put(canvas, 730, "목 차", size=18)
    _put(canvas, 680, "교통안전 특별약관 ········ 2")
    _put(canvas, 655, "제1조(보험금의 지급)")
    _put(canvas, 630, "【별표 1】 표 목록")
    canvas.showPage()

    _put(canvas, 700, "교통안전 특별약관", size=16)
    _put(canvas, 670, "제1조(보험금의 지급)")
    _put(canvas, 656, "보험계약에 관한 기록을 작성합니다.")
    _put(canvas, 642, "제9조(기록 확인)에 따라 서식을 작성합니다.")
    _put(canvas, 628, "[별표 3]에 따릅니다.")
    _put(canvas, 614, "회사는 다음 특별약관")
    canvas.showPage()

    canvas.roundRect(46, 645, 260, 105, 5)
    _put(canvas, 730, "【사례】", x=58)
    _put(canvas, 709, "제2조(모의 사례)", x=58, size=16)
    _put(canvas, 687, "가상 특별약관", x=58, size=16)
    _put(canvas, 665, "【별표 9】 예시 표", x=58, size=16)
    _put(canvas, 626, "② 앞 조항의 보충 자료를 첨부합니다.")
    _put(canvas, 593, "① 추가기록 특별약관", size=16)
    _put(canvas, 568, "별도의 보충 자료를 첨부합니다.")
    _put(canvas, 530, "2. 운송기록 특별약관", size=16)
    _put(canvas, 501, "제 1 조 의 2 (기록의 방법(공통))")
    _put(canvas, 487, "① 운송 기록을 작성합니다.")
    _put(canvas, 444, "【 별표 1 】 분류표", size=16)
    _put(canvas, 417, "분류 기준을 따릅니다.")
    canvas.showPage()
    _put(canvas, 710, "세부 항목", x=45)
    for x in (40, 150, 280):
        canvas.line(x, 655, x, 692)
    for y in (655, 692):
        canvas.line(40, y, 280, y)
    _put(canvas, 670, "분류", x=48)
    _put(canvas, 670, "기록", x=159)
    canvas.save()

    def unavailable(*args, **kwargs):
        raise AssertionError("insurance option used the Decision client")

    monkeypatch.setattr(decision.DecisionClient, "from_env", unavailable)
    monkeypatch.setattr(decision, "build_opener", unavailable)
    plain = parse_pdf(path)
    document = parse_pdf(path, insurance=True, provider=object())
    assert document.pages == plain.pages and document.text == plain.text
    assert not document.decision_enabled
    assert plain.insurance is None
    data = document.to_dict()
    assert data.pop("insurance")["sections"]
    assert data == plain.to_dict()
    assert list(plain.to_dict()) == [
        "id", "sha256", "source_schema_version", "extractor_version", "decision_enabled", "pages",
        "schema_version",
    ]
    assert _references(document) == [
        ("rider", "교통안전 특별약관", None, ()),
        ("article", "제1조(보험금의 지급)", "교통안전 특별약관", (
            "보험계약에 관한 기록을 작성합니다.", "제9조(기록 확인)에 따라 서식을 작성합니다.",
            "[별표 3]에 따릅니다.", "회사는 다음 특별약관", "② 앞 조항의 보충 자료를 첨부합니다.",
        )),
        ("rider", "① 추가기록 특별약관", None, ("별도의 보충 자료를 첨부합니다.",)),
        ("rider", "2. 운송기록 특별약관", None, ()),
        ("article", "제 1 조 의 2 (기록의 방법(공통))", "2. 운송기록 특별약관", ("① 운송 기록을 작성합니다.",)),
        ("appendix", "【 별표 1 】 분류표", None, ("분류 기준을 따릅니다.", "세부 항목", "분류", "기록")),
    ]
    article = document.insurance.sections[1]
    assert article.heading.region_id == article.spans[0].region_id
    assert article.heading.page_id != article.spans[-1].page_id
    assert document.pages[3].layout.tables
    assert cli.main([str(path), "--insurance"]) == 0
    assert capsysbinary.readouterr() == (document.to_json().encode("utf-8"), b"")


def test_ambiguous_headings_and_unbounded_insets_leave_text_unassigned(tmp_path):
    path = tmp_path / "uncertain.pdf"
    canvas = _pdf(path)
    _put(canvas, 725, "가상운송 특별약관", size=16)
    _put(canvas, 690, "제1조(보험금의 지급)")
    _put(canvas, 676, "기록을 작성합니다.")
    _put(canvas, 662, "제2조(참고)")
    _put(canvas, 648, "이 줄의 소속은 불명확합니다.")
    _put(canvas, 607, "제3조(서식)")
    _put(canvas, 593, "서식을 작성합니다.")
    _put(canvas, 568, "【사례】")
    _put(canvas, 537, "제4조(예시)")
    _put(canvas, 523, "사례 속 문장입니다.")
    canvas.showPage()
    _put(canvas, 725, "앞쪽을 이어 쓰는 이 줄은 보류합니다.")
    _put(canvas, 670, "제5조(별도 서식)")
    _put(canvas, 656, "별도의 서식을 작성합니다.")
    canvas.save()

    assert _references(parse_pdf(path, insurance=True)) == [
        ("rider", "가상운송 특별약관", None, ()),
        ("article", "제1조(보험금의 지급)", "가상운송 특별약관", ("기록을 작성합니다.",)),
        ("article", "제3조(서식)", "가상운송 특별약관", ("서식을 작성합니다.",)),
        ("article", "제5조(별도 서식)", None, ("별도의 서식을 작성합니다.",)),
    ]


def test_first_article_below_bounded_example_uses_inset_boundary(tmp_path):
    path = tmp_path / "inset-first.pdf"
    canvas = _pdf(path)
    for x in (48, 293):
        canvas.line(x, 660, x, 740)
    for y in (660, 740):
        canvas.line(48, y, 293, y)
    _put(canvas, 723, "【예시안내】", x=60)
    _put(canvas, 700, "제1조(가상 예시)", x=60)
    _put(canvas, 676, "참고용 문구입니다.", x=60)
    _put(canvas, 631, "제2조(보험계약 기록)")
    _put(canvas, 617, "이 자료를 별도로 보관합니다.")
    canvas.save()
    assert _references(parse_pdf(path, insurance=True)) == [
        ("article", "제2조(보험계약 기록)", None, ("이 자료를 별도로 보관합니다.",)),
    ]


def test_profile_recognizes_bracket_styles_and_inline_body_on_source_lines(tmp_path):
    path = tmp_path / "profile.pdf"
    canvas = _pdf(path)
    _put(canvas, 730, "가상기록 보통약관", size=16)
    _put(canvas, 694, "제1조【보험계약의 기록】")
    _put(canvas, 680, "보험계약 정보를 작성합니다.", x=50)
    _put(canvas, 645, "제2조【기록의 확인】")
    _put(canvas, 631, "제1조(보험계약의 기록)에서 정한 정보를 확인합니다.", x=50)
    canvas.showPage()
    _put(canvas, 730, "제3조【기록의 수정】")
    _put(canvas, 716, "수정한 내역을 보관합니다.", x=50)
    _put(canvas, 675, "제4조(기록의 보관) 이 보험계약의 사본을")
    _put(canvas, 661, "별도의 장소에 보관합니다.", x=50)
    _put(canvas, 624, "제5조(준용) 이 보험계약에 공통 기준을 적용합니다.")
    canvas.save()

    document = parse_pdf(path, insurance=True)
    assert document.insurance == annotate_insurance(document.pages)
    assert _references(document) == [
        ("article", "제1조【보험계약의 기록】", None, ("보험계약 정보를 작성합니다.",)),
        ("article", "제2조【기록의 확인】", None, ("제1조(보험계약의 기록)에서 정한 정보를 확인합니다.",)),
        ("article", "제3조【기록의 수정】", None, ("수정한 내역을 보관합니다.",)),
        ("article", "제4조(기록의 보관) 이 보험계약의 사본을", None, ("별도의 장소에 보관합니다.",)),
        ("article", "제5조(준용) 이 보험계약에 공통 기준을 적용합니다.", None, ()),
    ]


@pytest.mark.parametrize("title", [
    ("제2조 기록의 확인",),
    ("2. (기록의 확인)",),
    ("제2조(기록의", "확인)"),
])
def test_recovers_alternative_article_titles_without_stealing_body(tmp_path, monkeypatch, title):
    path = tmp_path / "alternate-title.pdf"
    canvas = _pdf(path)
    _put(canvas, 750, "가상기록 보통약관", size=16)
    _put(canvas, 716, "제1조(보험계약의 기록)", size=12)
    _put(canvas, 700, "보험계약 정보를 작성합니다.", x=50)
    _put(canvas, 682, "제2조 에 따라 기록을 확인합니다.", x=65)
    _put(canvas, 644, "2. (본문 목록)", x=70, size=12)
    for index, text in enumerate(title):
        _put(canvas, 599 - 14 * index, text, size=12)
    _put(canvas, 565, "해당 기록을 확인합니다.", x=50)
    canvas.save()

    document = parse_pdf(path, insurance=True, decision_config=DecisionConfig(enabled=False))
    expected = [
        ("article", "제1조(보험계약의 기록)", None, (
            "보험계약 정보를 작성합니다.", "제2조 에 따라 기록을 확인합니다.", "2. (본문 목록)",
        )),
        ("article", " ".join(title), None, ("해당 기록을 확인합니다.",)),
    ]
    assert _references(document) == expected
    assert document.insurance is not None
    assert len(document.insurance.sections[-1].heading.line_ids) == len(title)

    native = insurance._native_heading_prefixes
    if native is not None:
        texts = [value for page in document.pages for _, value in page._ordered_lines()]
        assert native[1](texts) == insurance._python_heading_prefixes(texts)
    monkeypatch.setattr(insurance, "_native_heading_prefixes", None)
    fallback = parse_pdf(path, insurance=True, decision_config=DecisionConfig(enabled=False))
    assert fallback.to_json(indent=None) == document.to_json(indent=None)


def test_numbered_article_run_requires_a_confirming_heading(tmp_path):
    path = tmp_path / "numbered-titles.pdf"
    canvas = _pdf(path)
    _put(canvas, 750, "가상기록 보통약관", size=16)
    _put(canvas, 714, "1. (보험계약의 기록)", size=12)
    _put(canvas, 698, "보험계약 정보를 작성합니다.", x=52)
    _put(canvas, 650, "2. (기록의 확인)", size=12)
    _put(canvas, 632, "해당 기록을 확인합니다.", x=52)
    _put(canvas, 590, "4. (별도 목록)", size=12)
    canvas.save()

    sections = _references(parse_pdf(path, insurance=True))
    assert sections == [
        ("article", "1. (보험계약의 기록)", None, ("보험계약 정보를 작성합니다.",)),
        ("article", "2. (기록의 확인)", None, ("해당 기록을 확인합니다.", "4. (별도 목록)")),
    ]


def test_heading_prefixes_match_on_numeric_and_whitespace_boundaries():
    texts = [
        "제0000조(제목)", "제0000조 제목", "제 9999 조 의 9999 [제목]",
        "제10000조(제목)", "제2조의 10000 (제목)", "0. (제목)", "10000. (제목)",
        "제\x1c2조\u00a0제목", "2.\u3000(제목)", "제1편\n제목", "제1장 제목\n본문",
        "제1절 ", "제1관", "【가상 규정】", "【가상\n규정】", "【" + "가" * 71 + "법】",
    ]
    expected = [(0, 0, 0, 3, 6), (2, 9999, 9999, 3, 16), (7, 2, 0, 1, 5), (8, 2, 0, 2, 3),
                (9, 1, 0, 4, 0), (12, 1, 0, 7, 0), (13, 0, 0, 8, 0)]
    assert insurance._python_heading_prefixes(texts) == expected
    native = insurance._native_heading_prefixes
    if native is not None:
        assert native[1](texts) == expected


def test_numbered_rider_survives_child_chapter_and_late_example(tmp_path):
    path = tmp_path / "rider.pdf"
    canvas = _pdf(path)
    rider = "2-4. 가상기록 특별약관"
    _put(canvas, 736, "2. 기록 관련 특별약관", size=20)
    _put(canvas, 698, rider, size=15)
    _put(canvas, 667, "2-4-1. 공통 보장", size=15)
    _put(canvas, 635, "제1관 기록의 처리", size=14)
    _put(canvas, 603, "제1조[보험금의 기록]")
    _put(canvas, 589, "보험금 지급 기록을 작성합니다.")
    _put(canvas, 115, "【예시안내】")
    canvas.showPage()
    _put(canvas, 740, "이 줄에는 예시가 이어집니다.")
    _put(canvas, 704, "제2조[열람 절차]")
    _put(canvas, 690, "해당 기록을 열람할 수 있습니다.")
    _put(canvas, 652, "2-4-2. 별도 보호 특별약관", size=15)
    _put(canvas, 620, "제1조[별도 기록]")
    _put(canvas, 606, "다른 기록을 확인합니다.")
    _put(canvas, 562, "제2편 기본 계약", size=16)
    _put(canvas, 530, "제1조[보험계약의 변경]")
    _put(canvas, 516, "기본 계약의 변경 내용을 확인합니다.")
    canvas.save()

    assert _references(parse_pdf(path, insurance=True)) == [
        ("rider", rider, None, ()),
        ("article", "제1조[보험금의 기록]", rider, ("보험금 지급 기록을 작성합니다.",)),
        ("article", "제2조[열람 절차]", rider, ("해당 기록을 열람할 수 있습니다.",)),
        ("article", "제1조[별도 기록]", rider, ("다른 기록을 확인합니다.",)),
        ("article", "제1조[보험계약의 변경]", None, ("기본 계약의 변경 내용을 확인합니다.",)),
    ]


def test_statutory_excerpt_and_appendix_are_separate_from_articles(tmp_path):
    path = tmp_path / "appendix.pdf"
    canvas = _pdf(path)
    _put(canvas, 730, "제1조[보험계약의 기록]", size=14)
    _put(canvas, 702, "보험계약의 내용을 확인합니다.")
    _put(canvas, 680, "【가상기록 관리 규정】", x=70)
    _put(canvas, 661, "제7조(인용 규정)", x=70)
    _put(canvas, 647, "규정의 인용문입니다.", x=70)
    _put(canvas, 620, "보험계약의 변경 내역도 확인합니다.")
    canvas.showPage()
    _put(canvas, 728, "(부표 1)", size=14)
    _put(canvas, 699, "제12조(별표의 인용 규정)", size=14)
    _put(canvas, 680, "별표의 인용문입니다.")
    canvas.save()

    assert _references(parse_pdf(path, insurance=True)) == [
        ("article", "제1조[보험계약의 기록]", None, (
            "보험계약의 내용을 확인합니다.", "보험계약의 변경 내역도 확인합니다.",
        )),
        ("appendix", "(부표 1)", None, ("제12조(별표의 인용 규정)", "별표의 인용문입니다.")),
    ]


def test_outline_tracks_parent_headings_across_pages_and_resets_lower_levels(tmp_path, monkeypatch):
    path = tmp_path / "outline.pdf"
    canvas = _pdf(path)
    for y, title in [(750, "제1편 보험계약"), (700, "제1장 계약의 성립"),
                     (650, "제1절 계약 절차"), (600, "제1관 청약")]:
        _put(canvas, y, title, size=16)
    _put(canvas, 555, "제1조(보험계약의 청약)", size=14)
    _put(canvas, 530, "보험계약의 청약을 확인합니다.")
    canvas.showPage()
    _put(canvas, 750, "제2장 계약의 변경", size=16)
    _put(canvas, 690, "제1조(보험계약의 변경)", size=14)
    _put(canvas, 662, "보험계약의 변경 사항을 확인합니다.")
    canvas.save()

    document = parse_pdf(path, insurance=True)
    annotations = document.insurance
    assert annotations is not None
    outline = annotations.outline
    ids = [node.heading.line_ids[0] for node in outline]
    assert [(node.kind, node.number) for node in outline] == [
        ("part", 1), ("chapter", 1), ("section", 1), ("subsection", 1), ("chapter", 2),
    ]
    assert [node.parent_heading_line_id for node in outline] == [None, ids[0], ids[1], ids[2], ids[0]]
    assert [section.outline_heading_line_ids for section in annotations.sections] == [
        tuple(ids[:4]), (ids[0], ids[4]),
    ]
    assert [node.heading.page_id for node in outline] == [document.pages[0].source.id] * 4 + [
        document.pages[1].source.id,
    ]
    assert to_compact_json_bytes(document, rust=True) == to_compact_json_bytes(document)
    monkeypatch.setattr(insurance, "_native_outline", None)
    assert annotate_insurance(document.pages) == annotations


def test_outline_restores_rider_paths_and_resets_at_contents():
    reset, rider, restore, base = (insurance._OUTLINE_RESET, insurance._OUTLINE_RIDER,
                                   insurance._OUTLINE_RESTORE, insurance._OUTLINE_BASE_POLICY)
    events = [0, 1, rider, 2, rider, 3, restore, 2, base, rider, 0, restore, reset, 3]
    expected = [[], [0], [0, 1], [0, 1], [0, 1, 2], [0, 1], [0, 1, 3], [0, 1],
                [0, 1, 4], [0], [0], [5], [5], [], [6]]
    assert insurance._python_outline(events) == expected
    native = insurance._native_outline
    if native is not None:
        assert native[1](events) == expected


@pytest.mark.parametrize("dedicated", [False, True])
def test_statute_continues_across_pages_and_reenters_policy_at_next_article(tmp_path, monkeypatch, dedicated):
    path = tmp_path / "statute.pdf"
    canvas = _pdf(path)
    left = 40 if dedicated else 70
    _put(canvas, 740, "제1조(보험계약의 기록)", size=15)
    _put(canvas, 715, "보험계약을 기록합니다.")
    if dedicated:
        _put(canvas, 180, "관련 법규", size=14)
        _put(canvas, 150, "가상기록 관리 규정", size=14)
    else:
        _put(canvas, 150, "【가상기록 관리 규정】", x=left, size=14)
    _put(canvas, 115, "제7조 인용 규정", x=left)
    _put(canvas, 95, "인용 규정의 첫 문장입니다.", x=left)
    canvas.showPage()
    _put(canvas, 745, "인용 규정이 다음 쪽에도 이어집니다.", x=left)
    _put(canvas, 700, "제8조(별도 인용 규정)", x=left, size=14)
    _put(canvas, 675, "다른 인용 문장입니다.", x=left)
    canvas.showPage()
    _put(canvas, 745, "제9조(마지막 인용 규정)", x=left, size=14)
    _put(canvas, 715, "마지막 인용 문장입니다.", x=left)
    _put(canvas, 650, "제2조(보험계약의 변경)", size=15)
    _put(canvas, 625, "보험계약을 변경합니다.")
    canvas.save()

    document = parse_pdf(path, insurance=True)
    assert _references(document) == [
        ("article", "제1조(보험계약의 기록)", None, ("보험계약을 기록합니다.",)),
        ("article", "제2조(보험계약의 변경)", None, ("보험계약을 변경합니다.",)),
    ]
    assert "마지막 인용 문장" in document.text
    monkeypatch.setattr(insurance, "_native_statutes", None)
    assert annotate_insurance(document.pages) == document.insurance


def test_statutes_require_continuity_and_resume_policy_numbering():
    label, divider = insurance._LAW_LABEL, insurance._LAW_DIVIDER
    carry = ((0,), 40.0, 40.0, (3, 1), True, (3, 1))
    following = [
        (True, (0,), 40.0, 10.0, (3, 2), 0, False, False),  # Consecutive citation.
        (True, (0,), 40.0, 10.0, (4, 0), 0, False, True),  # Policy resumes even with consecutive numbering.
        (True, (0,), 40.0, 10.0, None, divider, False, False),
        (False, (0,), 40.0, 10.0, None, 0, False, False),  # A table cell cannot confirm a divider.
        (True, (0,), 40.0, 10.0, (5, 0), 0, False, False),
        (True, (0,), 40.0, 10.0, None, label, False, False),
        (True, (1,), 40.0, 10.0, (1, 0), 0, False, False),  # Another column cannot confirm a label.
    ]
    expected = ([0], [2], None)
    assert insurance._python_statutes(following, carry) == expected
    native = insurance._native_statutes
    if native is not None:
        assert native[1](following, carry) == expected


def test_article_and_appendix_table_evidence_reuses_cells_and_serializes(tmp_path, monkeypatch):
    path = tmp_path / "insurance-tables.pdf"
    canvas = _pdf(path)

    def table() -> None:
        for x in (40, 142, 250):
            canvas.line(x, 600, x, 660)
        for y in (600, 630, 660):
            canvas.line(40, y, 250, y)
        _put(canvas, 640, "구분", x=50)
        _put(canvas, 640, "지급률", x=152)
        _put(canvas, 610, "기록", x=50)
        _put(canvas, 610, "10%", x=152)

    _put(canvas, 740, "가상기록 특별약관", size=16)
    table()  # Only a rider owns the first table.
    canvas.showPage()
    _put(canvas, 740, "제1조(보험금의 지급)", size=14)
    table()
    canvas.showPage()
    _put(canvas, 740, "【별표 1】 지급률표", size=14)
    table()
    canvas.save()

    document = parse_pdf(path, insurance=True)
    annotations = document.insurance
    assert annotations is not None
    _references(document)
    assert [section.kind for section in annotations.sections] == ["rider", "article", "appendix"]
    assert len(annotations.tables) == 2
    for evidence, page, section in zip(annotations.tables, document.pages[1:], annotations.sections[1:]):
        assert evidence.page_id == page.source.id
        assert evidence.section_heading_line_id == section.heading.line_ids[0]
        (source_table,) = page.layout.tables
        assert evidence.table_id == source_table.id
        assert [(row.index, row.cell_ids) for row in evidence.rows] == [
            (row.index, tuple(cell.id for cell in row.cells)) for row in source_table.rows
        ]
        assert page.cell_text(evidence.rows[1].cell_ids[1]) == "10%"
    assert to_compact_json_bytes(document, rust=True) == to_compact_json_bytes(document)

    native = insurance._native_table_owners
    lines = [("left", "right"), ("left", "outside"), ("left", "missing"), ()]
    owners = {"left": 0, "right": 0, "outside": 1}
    expected = [0, None, None, None]
    assert insurance._python_table_owners(lines, owners) == expected
    if native is not None:
        assert native[1](lines, owners) == expected
    monkeypatch.setattr(insurance, "_native_table_owners", None)
    monkeypatch.setattr(insurance, "_native_heading_prefixes", None)
    assert parse_pdf(path, insurance=True).insurance == annotations


def test_running_page_numbers_exclude_aligned_sequence_but_keep_body_amounts(tmp_path, monkeypatch):
    path = tmp_path / "counters.pdf"
    canvas = _pdf(path)
    amounts = {1: (70, "101"), 3: (140, "103"), 5: (210, "105")}
    for page in range(1, 6):
        if page == 1:
            _put(canvas, 720, "제1조(보험금의 기준)", size=14)
        _put(canvas, 678, "보험금 산정 자료입니다.")
        if page in amounts:
            x, amount = amounts[page]
            _put(canvas, 70, amount, x=x)
        _put(canvas, 35, str(page), x=300)
        canvas.showPage()
    canvas.save()

    sections = _references(parse_pdf(path, insurance=True))
    assert len(sections) == 1
    assert [line for line in sections[0][3] if line.isdigit()] == ["101", "103", "105"]

    error = LookupError("custom margin test")
    calls = []
    margin_code = insurance._running_margins.__code__

    def custom_any(items):
        caller = sys._getframe(1)
        if caller.f_code is margin_code or (
            caller.f_back is not None and caller.f_back.f_code is margin_code
        ):
            calls.append("margin")
            raise error
        return any(items)

    monkeypatch.setattr(insurance, "any", custom_any, raising=False)
    with pytest.raises(LookupError) as raised:
        parse_pdf(path, insurance=True)
    assert raised.value is error and calls == ["margin"]


def test_generic_korean_document_has_no_insurance_annotations(tmp_path):
    path = tmp_path / "minutes.pdf"
    canvas = _pdf(path)
    _put(canvas, 730, "동아리 회칙", size=16)
    _put(canvas, 685, "제1조(목적)", size=14)
    _put(canvas, 664, "모임 보험료는 운영비에 포함합니다.")
    _put(canvas, 618, "【별표 1】 활동분류", size=14)
    _put(canvas, 597, "모임과 현장 조사")
    canvas.save()
    parsed = parse_pdf(path, insurance=True)
    assert _references(parsed) == []
    assert parsed.pages == parse_pdf(path).pages
    assert parsed.to_dict()["insurance"] == {"sections": [], "outline": [], "tables": []}


def test_decision_resolved_order_precedes_insurance(tmp_path, monkeypatch, capsysbinary):
    path = tmp_path / "resolved.pdf"
    canvas = _pdf(path)
    _put(canvas, 730, "분류기록 특별약관", size=16)
    _put(canvas, 690, "제1조(보험금의 지급)")
    _put(canvas, 676, "분류 자료는 다음 쪽에 있습니다.")
    canvas.showPage()
    for x, y, text in [(40, 700, "분류"), (340, 700, "설명"), (40, 670, "항목"), (340, 670, "기록")]:
        _put(canvas, y, text, x=x)
    canvas.save()

    class Provider:
        model = "offline test"

        def __init__(self):
            self.requests = []

        def score(self, state, questions):
            self.requests.append((state, questions))
            return {"candidate_0": 0.1, "candidate_1": 0.9}

    provider = Provider()
    config = DecisionConfig(enabled=True)
    local = parse_pdf(path, insurance=True)
    plain = parse_pdf(path, decision_config=config, provider=provider)
    annotated = parse_pdf(path, insurance=True, decision_config=config, provider=provider)
    assert len(provider.requests) == 2 and provider.requests[0] == provider.requests[1]
    assert plain.pages == annotated.pages
    assert annotated.pages[1].decisions[0].outcome == "applied"
    assert _references(local)[1][3][-4:] == ("분류", "항목", "설명", "기록")
    assert _references(annotated)[1][3][-4:] == ("분류", "설명", "항목", "기록")
    monkeypatch.setattr(decision.DecisionClient, "from_env", lambda: provider)
    assert cli.main([str(path), "--insurance", "--decision"]) == 0
    assert capsysbinary.readouterr() == (annotated.to_json().encode("utf-8"), b"")
    assert provider.requests[0] == provider.requests[2]
