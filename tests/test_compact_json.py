from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import cache
import json
import os
import subprocess
import sys
from types import FunctionType, ModuleType, SimpleNamespace

import pytest
from reportlab.pdfgen.canvas import Canvas

from pdfgyeol import parse_pdf, to_compact_json_bytes
from pdfgyeol import _compact_json as compact_json
from pdfgyeol._compact_json import _compact_utf8_profile


@pytest.fixture
def source_pdf(tmp_path):
    source = tmp_path / "utf8.pdf"
    canvas = Canvas(str(source), pagesize=(210, 230), invariant=1)
    canvas.drawString(25, 170, "Café naïf")
    canvas.save()
    return source


@pytest.fixture
def document(source_pdf):
    return parse_pdf(source_pdf)


def test_compact_delegates_standard_requests(document, monkeypatch):
    original = json.dumps
    calls = []

    def dumps(*args, **options):
        calls.append(options["indent"])
        return original(*args, **options)

    monkeypatch.setattr(json, "dumps", dumps)
    for rust in (False, True):
        output = to_compact_json_bytes(document, rust=rust)
        assert type(output) is bytes and output.endswith(b"\n")
    assert calls == [None, None]


def test_default_compact_does_not_import_native_admission(source_pdf):
    subprocess.run(
        [sys.executable, "-B", "-c", """
import sys
from pdfgyeol import parse_pdf, to_compact_json_bytes
from pdfgyeol.cli import main

path = sys.argv[1]
document = parse_pdf(path)
expected = document.to_json(indent=None).encode("utf-8")
assert to_compact_json_bytes(document) == expected
assert main([path]) == 0
assert "pdfgyeol._compact_json" not in sys.modules
""", str(source_pdf)],
        stdout=subprocess.DEVNULL,
        check=True,
    )


def test_compact_delegates_without_native_writer(document, monkeypatch):
    sentinel = LookupError("Python encoder")
    calls = []

    def to_json(self, *, indent):
        assert self is document
        calls.append(indent)
        raise sentinel

    def forbid_lookup():
        pytest.fail("stdlib admission ran without a native writer")

    monkeypatch.setitem(sys.modules, "pdfgyeol._native", None)
    monkeypatch.setattr(compact_json, "_stock_json_encoder", forbid_lookup)
    monkeypatch.setattr(type(document), "to_json", to_json)
    with pytest.raises(LookupError) as caught:
        to_compact_json_bytes(document, rust=True)
    assert caught.value is sentinel and calls == [None]


@pytest.mark.parametrize(
    ("target", "missing", "remembered"),
    [
        ("missing_target_config", "missing_target_config", True),
        ("missing_target_config.settings", "missing_target_config", True),
        ("missing_target_config.platform.settings", "missing_target_config", True),
        ("missing_target_config.platform.settings", "missing_target_config.platform", True),
        ("missing_target_config.settings", "missing_target", False),
        ("missing_target_config.settings", "unrelated_dependency", False),
        ("missing_target_config.settings", "_sysconfigdata_unrelated", False),
    ],
)
def test_compact_retries_stdlib_after_target_config_is_restored(
    document, monkeypatch, target, missing, remembered,
):
    pytest.importorskip("pdfgyeol._native")
    stock_get_path = compact_json.sysconfig.get_path
    expected = document.to_json(indent=None).encode("utf-8")
    setting = "_PYTHON_SYSCONFIGDATA_NAME"
    lookups = []

    def get_path(name):
        lookups.append(name)
        if os.environ.get(setting) == target and target not in sys.modules:
            raise ModuleNotFoundError(name=missing)
        return stock_get_path(name)

    monkeypatch.setattr(compact_json, "_stdlib_dumps", cache(compact_json._stdlib_dumps.__wrapped__))
    monkeypatch.setattr(compact_json, "_missing_target_config", None)
    monkeypatch.setattr(compact_json, "sysconfig", SimpleNamespace(get_path=get_path))
    monkeypatch.setenv(setting, target)
    assert _compact_utf8_profile(document) == (expected, None)
    if remembered and missing != target:
        monkeypatch.setitem(sys.modules, missing, ModuleType(missing))
    assert to_compact_json_bytes(document, rust=True) == expected
    assert lookups == ["stdlib"] * (1 if remembered else 2)

    if remembered and missing != target:
        monkeypatch.setitem(sys.modules, target, ModuleType(target))
    else:
        monkeypatch.delenv(setting)
    for _ in range(2):
        actual, profile = _compact_utf8_profile(document)
        assert actual == expected and profile is not None
    assert lookups == ["stdlib"] * (2 if remembered else 3)


@pytest.mark.parametrize("binding", ["dumps", "JSONEncoder"])
@pytest.mark.parametrize("order", ["before", "after"])
def test_compact_encoder_replacement_in_fresh_process(source_pdf, binding, order):
    pytest.importorskip("pdfgyeol._native")
    subprocess.run(
        [sys.executable, "-B", "-c", """
import json
import sys
from unittest.mock import patch
from pdfgyeol import parse_pdf, to_compact_json_bytes

path, binding, order = sys.argv[1:]
document = parse_pdf(path)
expected = document.to_json(indent=None).encode("utf-8")
assert "pdfgyeol._compact_json" not in sys.modules
sentinel = LookupError("custom encoder")
marker = '{"custom":"☘"}'
calls = []
failure = False

def dumps(*args, **kwargs):
    calls.append("encode")
    if failure:
        raise sentinel
    return marker

class Encoder(json.JSONEncoder):
    def encode(self, value):
        return dumps(value)

if order == "after":
    from pdfgyeol import _compact_json
with patch.object(json, binding, dumps if binding == "dumps" else Encoder):
    assert to_compact_json_bytes(document, rust=True) == (marker + "\\n").encode()
    assert calls == ["encode"]
    failure = True
    try:
        to_compact_json_bytes(document, rust=True)
    except LookupError as error:
        assert error is sentinel
    else:
        raise AssertionError("replacement encoder did not raise")
    assert calls == ["encode", "encode"]
from pdfgyeol._compact_json import _compact_utf8_profile
actual, profile = _compact_utf8_profile(document)
assert actual == expected and profile is not None
""", str(source_pdf), binding, order],
        check=True,
    )


def test_compact_does_not_compare_user_encoder_metadata(document, monkeypatch):
    class Metadata:
        def __eq__(self, other):
            pytest.fail("inspected encoder metadata with user equality")

    stock = json.dumps
    code = stock.__code__
    replacement = FunctionType(
        code.replace(co_consts=(Metadata(), *code.co_consts[1:])), vars(json),
    )
    replacement.__kwdefaults__ = stock.__kwdefaults__
    replacement.__module__ = Metadata()
    expected = document.to_json(indent=None).encode("utf-8")
    monkeypatch.setattr(json, "dumps", replacement)
    assert _compact_utf8_profile(document) == (expected, None)


def test_compact_matches_real_model_and_json_edges(document):
    native = pytest.importorskip("pdfgyeol._native")
    assert hasattr(native, "_write_compact_json")
    expected = document.to_json(indent=None).encode("utf-8")
    actual, profile = _compact_utf8_profile(document)
    assert profile is not None and actual == to_compact_json_bytes(document, rust=True) == expected

    parsed = document.pages[0]
    source = parsed.source
    first, *others = source.fragments
    changed = replace(
        first, text='"\\é🙂\x7f\u2028' + "".join(chr(n) for n in range(32)),
        bbox=replace(first.bbox, x0=-0.0, top=1e-6, x1=1e21, bottom=1e-323),
    )
    edge_source = replace(source, page_number=(2**255)+1, fragments=(changed, *others))
    edge = replace(document, pages=(replace(parsed, source=edge_source),))
    actual = to_compact_json_bytes(edge, rust=True)
    assert actual == edge.to_json(indent=None).encode("utf-8")
    assert b"-0.0" in actual and actual.endswith(b"\n")


def test_compact_unsupported_child_does_not_replay(document, monkeypatch):
    pytest.importorskip("pdfgyeol._native")
    child = replace(document, pages=(object(),))

    def unexpected(*args, **kwargs):
        pytest.fail("late rejection replayed the Python encoder")

    monkeypatch.setattr(type(document), "to_json", unexpected)
    with pytest.raises(TypeError, match="unsupported Rust compact JSON value"):
        to_compact_json_bytes(child, rust=True)


@pytest.mark.parametrize(
    ("value", "error"),
    [(float("inf"), ValueError), ("\ud800", UnicodeEncodeError)],
)
def test_compact_invalid_value_does_not_replay(document, monkeypatch, value, error):
    pytest.importorskip("pdfgyeol._native")

    def unexpected(*args, **kwargs):
        pytest.fail("late invalid value replayed the Python encoder")

    # Supply an unsupported value at an existing field in the stream.
    monkeypatch.setattr(type(document), "to_json", unexpected)
    with pytest.raises(error):
        to_compact_json_bytes(replace(document, id=value), rust=True)


def test_compact_passes_through_getter_failure(document, monkeypatch):
    pytest.importorskip("pdfgyeol._native")
    sentinel = LookupError("text getter")
    calls = []

    def text(page):
        calls.append(page)
        raise sentinel

    def unexpected(*args, **kwargs):
        pytest.fail("getter failure replayed the Python encoder")

    monkeypatch.setattr(type(document.pages[0]), "text", property(text))
    monkeypatch.setattr(type(document), "to_json", unexpected)
    with pytest.raises(LookupError) as caught:
        to_compact_json_bytes(document, rust=True)
    assert caught.value is sentinel and calls == [document.pages[0]]


def test_compact_concurrent_calls_keep_distinct_results(source_pdf, tmp_path):
    pytest.importorskip("pdfgyeol._native")
    other_pdf = tmp_path / "other.pdf"
    canvas = Canvas(str(other_pdf), pagesize=(280.25, 320), invariant=1)
    canvas.drawString(32.125, 140.25, "A different page")
    canvas.save()
    docs = [parse_pdf(path) for path in (source_pdf, other_pdf)]
    expected = [to_compact_json_bytes(doc) for doc in docs]
    assert expected[0] != expected[1]

    def encode(index):
        output, profile = _compact_utf8_profile(docs[index])
        assert profile is not None
        return output

    order = (0, 1, 1, 0) * 4
    with ThreadPoolExecutor(max_workers=4) as workers:
        assert list(workers.map(encode, order)) == [expected[index] for index in order]
