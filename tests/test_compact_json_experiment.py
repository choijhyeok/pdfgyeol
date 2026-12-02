from dataclasses import replace
from functools import cache
import json
import os
import subprocess
import sys
from types import FunctionType, ModuleType, SimpleNamespace

import pytest
from reportlab.pdfgen.canvas import Canvas

from pdfgyeol import parse_pdf
from pdfgyeol import _compact_json_experiment as experiment
from pdfgyeol._compact_json_experiment import _compact_utf8, _compact_utf8_profile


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
def test_experiment_retries_stdlib_after_target_config_is_restored(
    document, monkeypatch, target, missing, remembered,
):
    pytest.importorskip("pdfgyeol._native")
    stock_get_path = experiment.sysconfig.get_path
    expected = document.to_json(indent=None).encode("utf-8")
    setting = "_PYTHON_SYSCONFIGDATA_NAME"
    lookups = []

    def get_path(name):
        lookups.append(name)
        if os.environ.get(setting) == target and target not in sys.modules:
            raise ModuleNotFoundError(name=missing)
        return stock_get_path(name)

    monkeypatch.setattr(experiment, "_stdlib_dumps", cache(experiment._stdlib_dumps.__wrapped__))
    monkeypatch.setattr(experiment, "_missing_target_config", None)
    monkeypatch.setattr(experiment, "sysconfig", SimpleNamespace(get_path=get_path))
    monkeypatch.setenv(setting, target)
    assert _compact_utf8_profile(document, rust=True) == (expected, None)
    if remembered and missing != target:
        monkeypatch.setitem(sys.modules, missing, ModuleType(missing))
    assert _compact_utf8_profile(document, rust=True) == (expected, None)
    assert lookups == ["stdlib"] * (1 if remembered else 2)

    if remembered and missing != target:
        monkeypatch.setitem(sys.modules, target, ModuleType(target))
    else:
        monkeypatch.delenv(setting)
    for _ in range(2):
        actual, profile = _compact_utf8_profile(document, rust=True)
        assert actual == expected and profile is not None
    assert lookups == ["stdlib"] * (2 if remembered else 3)


@pytest.mark.parametrize("binding", ["dumps", "JSONEncoder"])
@pytest.mark.parametrize("order", ["before", "after"])
def test_experiment_encoder_replacement_in_fresh_process(source_pdf, binding, order):
    pytest.importorskip("pdfgyeol._native")
    subprocess.run(
        [sys.executable, "-B", "-c", """
import json
import sys
from unittest.mock import patch
from pdfgyeol import parse_pdf

path, binding, order = sys.argv[1:]
document = parse_pdf(path)
expected = document.to_json(indent=None).encode("utf-8")
assert "pdfgyeol._compact_json_experiment" not in sys.modules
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
    from pdfgyeol._compact_json_experiment import _compact_utf8_profile
with patch.object(json, binding, dumps if binding == "dumps" else Encoder):
    if order == "before":
        from pdfgyeol._compact_json_experiment import _compact_utf8_profile
    assert _compact_utf8_profile(document, rust=True) == ((marker + "\\n").encode(), None)
    assert calls == ["encode"]
    failure = True
    try:
        _compact_utf8_profile(document, rust=True)
    except LookupError as error:
        assert error is sentinel
    else:
        raise AssertionError("replacement encoder did not raise")
    assert calls == ["encode", "encode"]
actual, profile = _compact_utf8_profile(document, rust=True)
assert actual == expected and profile is not None
""", str(source_pdf), binding, order],
        check=True,
    )


def test_experiment_does_not_compare_user_encoder_metadata(document, monkeypatch):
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
    assert _compact_utf8_profile(document, rust=True) == (expected, None)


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
