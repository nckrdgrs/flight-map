"""The map's palette is defined once: CSS variables in style.css's
:root for the page, and the COLORS table in js/logic/colors.js for
canvas drawing and Leaflet styles. A colour both use has the same
name in both (pale-blue in CSS is paleBlue in JS)."""
import pathlib
import re
import unittest

GM = pathlib.Path(__file__).parent.parent / "globalmap"
CSS = (GM / "style.css").read_text()
COLORS_JS = (GM / "js" / "logic" / "colors.js").read_text()
HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")

ROOT_M = re.match(r"/\*.*?\*/\n:root \{\n(.*?)\n\}\n", CSS, re.S)
CSS_VARS = dict(re.findall(r"^  --([\w-]+): (#[0-9a-f]+);$",
                           ROOT_M.group(1) if ROOT_M else "", re.M))
JS_COLORS = dict(re.findall(r'^  (\w+): "(#[0-9a-f]+)",', COLORS_JS, re.M))


def camel(name):
    return re.sub(r"-(\w)", lambda m: m.group(1).upper(), name)


class PaletteTest(unittest.TestCase):
    def test_tables_parse(self):
        self.assertTrue(ROOT_M, "style.css must open with the :root palette")
        self.assertGreater(len(CSS_VARS), 20)
        self.assertGreater(len(JS_COLORS), 35)

    def test_each_colour_defined_once(self):
        for table in (CSS_VARS, JS_COLORS):
            values = list(table.values())
            self.assertEqual(len(values), len(set(values)), values)

    def test_no_hex_outside_the_tables(self):
        self.assertEqual(HEX.findall(CSS[ROOT_M.end():]), [])
        for path in sorted((GM / "js").rglob("*.js")):
            if path.name != "colors.js":
                self.assertEqual(HEX.findall(path.read_text()), [], path.name)

    def test_shared_colours_share_a_name(self):
        js_by_value = {v: k for k, v in JS_COLORS.items()}
        for name, value in CSS_VARS.items():
            if value in js_by_value:
                self.assertEqual(js_by_value[value], camel(name), value)
            if camel(name) in JS_COLORS:
                self.assertEqual(JS_COLORS[camel(name)], value, name)

    def test_every_variable_is_used(self):
        body = CSS[ROOT_M.end():]
        for name in CSS_VARS:
            self.assertIn("var(--%s)" % name, body, name)
        js = "\n".join(p.read_text() for p in (GM / "js").rglob("*.js"))
        for name in JS_COLORS:
            self.assertIn("COLORS." + name, js, name)


if __name__ == "__main__":
    unittest.main()
