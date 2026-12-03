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


def load_app(data=None, status=200):
    names = "Root Box WrappedText Text Row Column Stack Padding".split()
    response = SimpleNamespace(status_code=status, json=lambda: data)
    app = {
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


class ColumnTest(unittest.TestCase):
    def setUp(self):
        self.app = load_app()

    def segments(self, prod, cons, metered=True, top=100.0):
        column = self.app["column"](0, [prod], [cons] if metered else [], metered, top)
        return [(box["height"], box["color"]) for box in column["children"]]

    def test_scale(self):
        scale = self.app["scale"]
        self.assertEqual((scale(0, 100.0), scale(0.1, 100.0), scale(100, 100.0)), (0, 1, 15))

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
                self.assertLessEqual(sum(heights), 32)
                self.assertTrue(all(h > 0 for h in heights))


class MainTest(unittest.TestCase):
    def run_app(self, data=SAMPLE, status=200):
        return load_app(data, status)["main"]({})

    def test_draws_48_columns_and_both_totals(self):
        root = self.run_app()
        chart = root["child"]["children"][0]
        self.assertEqual(len(chart["children"]), 48)
        self.assertEqual(texts(root), ["1.4", "kWh", "1.7"])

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
        self.assertEqual(len(red(self.run_app(dict(SAMPLE, error="HTTP 500")))), 1)

    def test_messages(self):
        def message(root):
            return [n["content"] for n in walk(root) if n["kind"] == "WrappedText"]
        self.assertEqual(message(self.run_app({"error": "HTTP 401"})), ["Enphase: HTTP 401"])
        self.assertEqual(message(self.run_app(status=500)), ["Bridge error 500"])

    def test_default_url_matches_the_bridge(self):
        self.assertEqual(load_app()["DEFAULT_URL"], "http://127.0.0.1:8765/today")


if __name__ == "__main__":
    unittest.main()
