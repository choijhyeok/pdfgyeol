"""Observe callbacks at the table builder's live call sites."""

import pytest
from reportlab.pdfgen.canvas import Canvas

from pdfgyeol import _native_layout, _page_form, layout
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

    def run(parse):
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
                parsed = parse(path)
            except RuntimeError as error:
                assert error is sentinel
                return events, error
            assert sum(len(row.cells) for row in parsed.pages[0].layout.tables[0].rows) == 6
            return events, parsed.to_json(indent=None)

    expected = run(_page_form._parse_page_form)
    assert run(_native_layout._parse_line_groups) == expected
    if case in {"eq", "eq-class-stop"}:
        assert expected[0] == ["edges", *["comparison-instance"] * 42]
