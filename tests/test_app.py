"""Tests the app's logic with stand-in widgets.

Starlark is close enough to Python to run this way. The CI workflow also renders
the app with real Pixlet, which is what checks Starlark and widget usage.
"""
import re
import unittest
from pathlib import Path
from types import SimpleNamespace

STAR = Path(__file__).resolve().parents[1] / "enphase_energy.star"


def widget(kind):
    return lambda *args, **kwargs: dict(kwargs, kind=kind, args=args)


SIZES = [(64, 32), (128, 64)]


def load_app(data=None, status=200, width=64, height=32):
    names = "Root Box WrappedText Text Row Column Stack Padding".split()
    response = SimpleNamespace(status_code=status, json=lambda: data)
    app = {
        "struct": SimpleNamespace,
        "canvas": SimpleNamespace(width=lambda: width, height=lambda: height),
        "render": SimpleNamespace(**{name: widget(name) for name in names}),
        "schema": SimpleNamespace(Schema=widget("Schema"), Text=widget("SchemaText")),
        "http": SimpleNamespace(get=lambda *args, **kwargs: response),
    }
    source = re.sub(r"(?m)^load\(.*\)$", "", STAR.read_text())
    exec(compile(source, str(STAR), "exec"), app)
    return app


def walk(node):
    yield node
    for child in node.get("children", []) + ([node["child"]] if "child" in node else []):
        yield from walk(child)


def texts(root):
    return [n["args"][0] for n in walk(root) if n["kind"] == "Text"]


SAMPLE = {"prod": [0, 500, 900], "cons": [300, 200, 1200], "prod_kwh": "1.4",
          "cons_kwh": "1.7", "old": False, "error": None}


def size(width, height):
    return load_app(width=width, height=height)["layout"]()


def width(node):
    """Width in pixels of a laid-out chart or panel."""
    if node["kind"] == "Row":
        return sum(width(child) for child in node["children"])
    if node["kind"] == "Column":
        return max(width(child) for child in node["children"])
    return node["width"]


class LayoutTest(unittest.TestCase):
    def test_sizes(self):
        one, two = size(64, 32), size(128, 64)
        self.assertEqual((one.scale, one.width, one.height, one.half, one.font),
                         (1, 64, 32, 15, "tom-thumb"))
        self.assertEqual((two.scale, two.width, two.height, two.half, two.font),
                         (2, 128, 64, 31, "6x13"))

    def test_other_displays_use_the_largest_layout_that_fits(self):
        self.assertEqual(size(64, 64).scale, 1)   # square
        self.assertEqual(size(128, 32).scale, 1)
        self.assertEqual(size(256, 128).scale, 2)
        self.assertEqual(size(32, 16).scale, 1)


class ColumnTest(unittest.TestCase):
    width, height = SIZES[0]

    def setUp(self):
        self.app = load_app(width=self.width, height=self.height)
        self.size = self.app["layout"]()

    def segments(self, prod, cons, metered=True, top=100.0):
        column = self.app["column"](0, [prod], [cons] if metered else [], metered, top, self.size)
        for box in column["children"]:
            self.assertEqual(box["width"], self.size.scale)
        return [(box["height"], box["color"]) for box in column["children"]]

    def test_scale(self):
        scale, half = self.app["scale"], self.size.half
        self.assertEqual((scale(0, 100.0, half), scale(0.1, 100.0, half), scale(100, 100.0, half)),
                         (0, 1, 15))

    def test_surplus_is_exported_below_the_line(self):
        a = self.app
        self.assertEqual(self.segments(100, 40), [
            (15, a["PROD_COLOR"]), (1, a["AXIS_COLOR"]),
            (6, a["CONS_COLOR"]), (9, a["GRID_COLOR"])])

    def test_shortfall_is_imported_above_the_line(self):
        a = self.app
        self.assertEqual(self.segments(40, 100), [
            (9, a["GRID_COLOR"]), (6, a["PROD_COLOR"]), (1, a["AXIS_COLOR"]),
            (15, a["CONS_COLOR"])])

    def test_without_a_consumption_meter_nothing_is_below_the_line(self):
        self.assertEqual(self.segments(100, 0, metered=False),
                         [(15, self.app["PROD_COLOR"]), (1, self.app["AXIS_COLOR"])])

    def test_every_column_fits_and_has_no_empty_boxes(self):
        for prod in range(0, 101, 7):
            for cons in range(0, 101, 7):
                heights = [h for h, _ in self.segments(prod, cons)]
                self.assertLessEqual(sum(heights), self.height)
                self.assertTrue(all(h > 0 for h in heights))


class ColumnTest2x(ColumnTest):
    width, height = SIZES[1]

    def test_scale(self):
        scale, half = self.app["scale"], self.size.half
        self.assertEqual((scale(0, 100.0, half), scale(0.1, 100.0, half), scale(100, 100.0, half)),
                         (0, 1, 31))

    def test_surplus_is_exported_below_the_line(self):
        a = self.app
        self.assertEqual(self.segments(100, 40), [
            (31, a["PROD_COLOR"]), (2, a["AXIS_COLOR"]),
            (12, a["CONS_COLOR"]), (19, a["GRID_COLOR"])])

    def test_shortfall_is_imported_above_the_line(self):
        a = self.app
        self.assertEqual(self.segments(40, 100), [
            (19, a["GRID_COLOR"]), (12, a["PROD_COLOR"]), (2, a["AXIS_COLOR"]),
            (31, a["CONS_COLOR"])])

    def test_without_a_consumption_meter_nothing_is_below_the_line(self):
        self.assertEqual(self.segments(100, 0, metered=False),
                         [(31, self.app["PROD_COLOR"]), (2, self.app["AXIS_COLOR"])])


class MainTest(unittest.TestCase):
    width, height = SIZES[0]

    def run_app(self, data=SAMPLE, status=200):
        return load_app(data, status, self.width, self.height)["main"]({})

    def test_draws_48_columns_and_both_totals(self):
        root = self.run_app()
        chart = root["child"]["children"][0]
        self.assertEqual(len(chart["children"]), 48)
        self.assertEqual(texts(root), ["1.4", "kWh", "1.7"])

    def test_fills_the_display(self):
        chart, panel = self.run_app()["child"]["children"]
        self.assertEqual(width(chart) + panel["width"], self.width)
        self.assertEqual(panel["height"], self.height)

    def test_text_uses_the_font_for_the_display(self):
        font = "tom-thumb" if self.width == 64 else "6x13"
        root = self.run_app()
        self.assertEqual({n["font"] for n in walk(root) if n["kind"] == "Text"}, {font})
        message = self.run_app(status=500)["child"]["child"]
        self.assertEqual(message["font"], font)

    def test_one_total_without_a_consumption_meter(self):
        root = self.run_app(dict(SAMPLE, cons=None, cons_kwh=None))
        self.assertEqual(texts(root), ["1.4", "kWh"])

    def test_large_totals_drop_the_decimal(self):
        self.assertIn("123", texts(self.run_app(dict(SAMPLE, prod_kwh="123.4"))))

    def test_old_data_is_gray(self):
        root = self.run_app(dict(SAMPLE, old=True))
        self.assertEqual({n["color"] for n in walk(root) if n["kind"] == "Text"}, {"#666"})

    def test_failed_fetch_shows_a_red_dot(self):
        def red(root):
            return [n for n in walk(root) if n.get("color") == "#f00"]
        self.assertEqual(len(red(self.run_app())), 0)
        root = self.run_app(dict(SAMPLE, error="HTTP 500"))
        dots = red(root)
        self.assertEqual(len(dots), 1)
        dot = dots[0]
        pad = [n for n in walk(root) if n["kind"] == "Padding"][0]["pad"]
        self.assertEqual(pad[0] + dot["width"], self.width)  # top right corner
        self.assertEqual((dot["width"], dot["height"]), (self.width // 64,) * 2)

    def test_messages(self):
        def message(root):
            return [n["content"] for n in walk(root) if n["kind"] == "WrappedText"]
        self.assertEqual(message(self.run_app({"error": "HTTP 401"})), ["Enphase: HTTP 401"])
        self.assertEqual(message(self.run_app(status=500)), ["Bridge error 500"])

    def test_default_url_matches_the_bridge(self):
        self.assertEqual(load_app()["DEFAULT_URL"], "http://127.0.0.1:8765/today")


class MainTest2x(MainTest):
    width, height = SIZES[1]


if __name__ == "__main__":
    unittest.main()
