"""Observe callbacks at the table builder's live call sites."""

from collections import defaultdict
import sys

import pytest
from reportlab.pdfgen.canvas import Canvas

from pdfgyeol import _native_layout, layout, parse_pdf
from pdfgyeol.models import BBox


def _table(path):
    canvas = Canvas(str(path), pagesize=(220, 240), invariant=1)
    for x in (10, 40, 200):
        canvas.line(x, 40, x, 190)
    for y in (40, 190):
        canvas.line(10, y, 200, y)
    for i, y in enumerate((160, 120, 80)):
        canvas.drawString(15, y, f"A{i}")
        canvas.drawString(60, y, f"row {i}")
    canvas.save()


@pytest.mark.parametrize("case", ["box-class-read", "assigned-read"])
def test_group_arguments_preserve_observation_order(tmp_path, monkeypatch, case):
    path = tmp_path / "lines.pdf"
    canvas = Canvas(str(path), pagesize=(200, 220), invariant=1)
    for y, text in [(160, "First"), (120, "Second"), (80, "Third")]:
        canvas.drawString(18, y, text)
    canvas.save()
    with monkeypatch.context() as hooks:
        hooks.setattr(_native_layout, "_prepare_line_page", None)
        expected = parse_pdf(path).to_json(indent=None)
    reads = []

    def stop(*args):
        pytest.fail("group function changed after it was bound")

    class BoxReads:
        def __get__(self, instance, owner):
            if instance is None:
                pytest.fail("eligibility must not read the class descriptor")
            return object.__getattribute__.__get__(instance, owner)

    def assigned(builder):
        if sys._getframe(1).f_code.co_name == "content":
            reads.append("assigned")
            monkeypatch.setattr(layout, "_line_groups", stop)
        return builder.__dict__["observed_assigned"]

    if case == "box-class-read":
        monkeypatch.setattr(BBox, "__getattribute__", BoxReads())
    else:
        monkeypatch.setattr(layout._Builder, "assigned", property(
            assigned, lambda builder, value: builder.__dict__.__setitem__("observed_assigned", value),
        ), raising=False)
    assert parse_pdf(path).to_json(indent=None) == expected
    assert reads == (["assigned"] if case == "assigned-read" else [])


@pytest.mark.parametrize("case", [
    "split", "split-stop", "builder", "builder-stop", "builder-init", "eq", "eq-class-stop",
    "eq-instance-stop", "ne-instance-stop", "median", "median-stop", "floor", "floor-stop",
])
def test_table_callbacks_match_stock(tmp_path, monkeypatch, case):
    path = tmp_path / "table.pdf"
    _table(path)
    edge, split, factory = layout._edges, layout._split_unruled_rows, layout._Builder
    equal, initializer = BBox.__eq__, factory.__init__
    sentinel = RuntimeError("stop table")

    def run(enabled):
        events = []

        class Comparison:
            def __get__(self, instance, owner):
                if instance is None:
                    events.append("comparison-class")
                    if case == "eq-class-stop":
                        raise sentinel
                    return equal

                def compare(other):
                    events.append("comparison-instance")
                    if case.endswith("instance-stop"):
                        raise sentinel
                    return equal(instance, other)

                return compare

        def new_split(cells, fragments, config):
            events.append("split")
            if case == "split-stop":
                raise sentinel
            return split(cells, fragments, config)

        def new_factory(page, config):
            events.append("factory")
            if case == "builder-stop":
                raise sentinel
            return factory(page, config)

        def new_init(self, page, config):
            events.append("init")
            return initializer(self, page, config)

        def after_edges(*args):
            result = edge(*args)
            events.append("edges")
            if case.startswith("split"):
                hooks.setattr(layout, "_split_unruled_rows", new_split)
            else:
                hooks.setattr(BBox, "__ne__" if case.startswith("ne") else "__eq__", Comparison())
            return result

        with monkeypatch.context() as hooks:
            if not enabled:
                hooks.setattr(_native_layout, "_prepare_line_page", None)
            if case == "builder-init":
                hooks.setattr(factory, "__init__", new_init)
            elif case.startswith("builder"):
                hooks.setattr(layout, "_Builder", new_factory)
            elif case.startswith(("floor", "median")):
                name = case.split("-")[0]
                compute = getattr(layout, name)

                def observed(value):
                    events.append(name)
                    if case.endswith("stop"):
                        raise sentinel
                    return compute(value)

                hooks.setattr(layout, name, observed)
            else:
                hooks.setattr(layout, "_edges", after_edges)
            try:
                parsed = parse_pdf(path)
            except RuntimeError as error:
                assert error is sentinel
                return events, error
            assert sum(len(row.cells) for row in parsed.pages[0].layout.tables[0].rows) == 6
            return events, parsed.to_json(indent=None)

    expected = run(False)
    assert run(True) == expected
    if case in {"eq", "eq-class-stop"}:
        assert expected[0] == ["edges", *["comparison-instance"] * 42]


def test_replaced_line_bucket_factory_raises_once(tmp_path, monkeypatch):
    path = tmp_path / "bucket.pdf"
    canvas = Canvas(str(path), invariant=1)
    canvas.drawString(20, 100, "Line")
    canvas.save()
    failure = RuntimeError("stop group bucket")
    seen = []

    def buckets(*args):
        if sys._getframe(1).f_code.co_name == "_line_groups":
            seen.append(args)
            raise failure
        return defaultdict(*args)

    monkeypatch.setattr(layout, "defaultdict", buckets)
    with pytest.raises(RuntimeError) as caught:
        parse_pdf(path)
    assert caught.value is failure and seen == [(list,)]


@pytest.mark.parametrize("native, owners", [(False, True), (True, True), (True, False)])
def test_builder_reads_live_bucket_on_each_assignment(tmp_path, monkeypatch, native, owners):
    path = tmp_path / "assigned.pdf"
    canvas = Canvas(str(path), invariant=1)
    canvas.drawString(20, 100, "ABC")
    canvas.save()
    failure = RuntimeError("stop after the first append")
    lengths = []

    def get(builder):
        mapping = vars(builder)["test_mapping"]
        lengths.append(len(mapping.get(None, ())))
        if lengths[-1] == 1:
            raise failure
        return mapping

    def put(builder, value):
        vars(builder)["test_mapping"] = value

    monkeypatch.setattr(layout._Builder, "assigned", property(get, put), raising=False)
    monkeypatch.setattr(_native_layout, "_assign_cells", owners)
    if not native:
        monkeypatch.setattr(_native_layout, "_prepare_line_page", None)
    with pytest.raises(RuntimeError) as caught:
        parse_pdf(path)
    assert caught.value is failure and lengths == [0, 1]
