from dataclasses import replace
import json

import pytest
from reportlab.pdfgen.canvas import Canvas

from pdfgyeol import parse_pdf
from pdfgyeol._compact_json_experiment import _compact_utf8, _compact_utf8_profile


@pytest.fixture
def document(tmp_path):
    source = tmp_path / "utf8.pdf"
    canvas = Canvas(str(source), pagesize=(210, 230), invariant=1)
    canvas.drawString(25, 170, "Café naïf")
    canvas.save()
    return parse_pdf(source)


def test_experiment_delegates_standard_requests(document, monkeypatch):
    original = json.dumps
    calls = []

    def dumps(*args, **options):
        calls.append(options["indent"])
        return original(*args, **options)

    monkeypatch.setattr(json, "dumps", dumps)
    for rust, indent in ((False, None), (True, None), (True, 2)):
        output, profile = _compact_utf8_profile(document, rust=rust, indent=indent)
        assert profile is None and output.endswith(b"\n")
    assert calls == [None, None, 2]


def test_experiment_matches_real_model_and_json_edges(document):
    native = pytest.importorskip("pdfgyeol._native")
    assert hasattr(native, "_write_compact_json")
    expected = document.to_json(indent=None).encode("utf-8")
    actual, profile = _compact_utf8_profile(document, rust=True)
    assert profile is not None and actual == expected

    parsed = document.pages[0]
    source = parsed.source
    first, *others = source.fragments
    changed = replace(
        first, text='"\\é🙂\x7f\u2028' + "".join(chr(n) for n in range(32)),
        bbox=replace(first.bbox, x0=-0.0, top=1e-6, x1=1e21, bottom=1e-323),
    )
    edge_source = replace(source, page_number=(2**255)+1, fragments=(changed, *others))
    edge = replace(document, pages=(replace(parsed, source=edge_source),))
    actual = _compact_utf8(edge, rust=True)
    assert actual == edge.to_json(indent=None).encode("utf-8")
    assert b"-0.0" in actual and actual.endswith(b"\n")


def test_experiment_unsupported_child_does_not_replay(document, monkeypatch):
    pytest.importorskip("pdfgyeol._native")
    child = replace(document, pages=(object(),))

    def unexpected(*args, **kwargs):
        pytest.fail("late rejection replayed the Python encoder")

    monkeypatch.setattr(type(document), "to_json", unexpected)
    with pytest.raises(TypeError, match="unsupported experimental compact JSON value"):
        _compact_utf8(child, rust=True)
