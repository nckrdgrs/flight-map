"""Source checks of the report pages: pages.html, pages.css and
js/pages/. The rules shared with the map's scripts (scope headers,
strict mode, function size) are in the test_frontend_*.py files."""
import pathlib
import re
import unittest

from test_frontend_colors import HEX
from test_frontend_plumbing import _DECL_LINE
from test_frontend_scope import _parse

GM = pathlib.Path(__file__).parent.parent / "globalmap"
PAGES = (GM / "pages.html").read_text()
INDEX = (GM / "index.html").read_text()
TAGS = re.findall(r'<script src="/(js/[^"]+)"></script>', PAGES)
SCRIPTS = {p.relative_to(GM).as_posix(): p.read_text()
           for p in sorted((GM / "js" / "pages").glob("*.js"))}


class PageScriptsTest(unittest.TestCase):
    def test_no_timers_fetches_or_html_strings(self):
        for rel, src in SCRIPTS.items():
            self.assertNotIn("setInterval", src, rel)
            self.assertNotRegex(src, r"(?<![\w.])fetch\(", rel)
            self.assertNotIn("innerHTML", src, rel)

    def test_router_is_last(self):
        self.assertEqual(TAGS[-1], "js/pages/router.js")

    def test_only_the_router_runs_at_load(self):
        for rel, src in SCRIPTS.items():
            if rel == "js/pages/router.js":
                continue
            for n, line in enumerate(src.split("\n"), 1):
                self.assertRegex(line, _DECL_LINE, "%s:%d" % (rel, n))

    def test_imports_come_from_loaded_scripts(self):
        # A name shared by a map-only script would pass the scope
        # tests and still be undefined on these pages.
        files = {rel: _parse(rel) for rel in TAGS}
        shared = {n for f in files.values()
                  for n in f["exported"] + f["given"]}
        for rel in SCRIPTS:
            self.assertLessEqual(set(files[rel]["imports"]), shared, rel)


class ShellTest(unittest.TestCase):
    def test_no_new_colours(self):
        self.assertEqual(HEX.findall((GM / "pages.css").read_text()), [])

    def test_image_ships_the_shell(self):
        copied = re.search(r"^COPY .*\*\.py .*$",
                           (GM / "Dockerfile").read_text(), re.M).group(0)
        self.assertIn(" pages.html ", copied)
        self.assertIn(" pages.css ", copied)

    def test_map_links_to_the_pages(self):
        rail = INDEX.split('id="menuRail"')[1].split("</nav>")[0]
        self.assertIn('id="railPages" href="/report"', rail)

    def test_leaflet_hashes_match_the_map(self):
        tag = r'(?:href|src)="/?(leaflet/[^"]+)"\s+integrity="([^"]+)"'
        self.assertEqual(len(re.findall(tag, PAGES)), 2)
        self.assertEqual(re.findall(tag, PAGES), re.findall(tag, INDEX))


if __name__ == "__main__":
    unittest.main()
