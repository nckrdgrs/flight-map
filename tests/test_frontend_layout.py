"""Side-panel layout (webui review Phase 6): both panels group their
sections (Live / Explore / Configure / Help), every section can be
dragged within its group, and Analysis shows its views as tabs.
Behaviour (old saved orders, dragging, tab keys) is in the browser
smoke test; this guards the structure."""
import pathlib
import re
import unittest

GM = pathlib.Path(__file__).parent.parent / "globalmap"
HTML = (GM / "index.html").read_text()
SETTINGS = (GM / "js" / "core" / "settings.js").read_text()

GROUPS = {
    "panelBody": [("live", ["status", "search"]),
                  ("explore", ["playback"]),
                  ("configure", ["watchlist", "geofences", "alerts",
                                 "settings", "views"])],
    "infoBody": [("live", ["nearest", "stats", "recentAlerts"]),
                 ("explore", ["receiver", "analysis", "events"]),
                 ("help", ["legend"])],
}
TABS = ["analysisInteresting", "analysisVisitors", "analysisPasses",
        "analysisDeviations", "analysisPlaneAlert", "analysisIconCoverage"]


def panel_body(body_id):
    start = HTML.index('<div id="%s"' % body_id)
    return HTML[start:HTML.index("\n  </div>\n", start)]


class PanelGroupsTest(unittest.TestCase):
    def test_groups_hold_their_sections_in_order(self):
        for body_id, groups in GROUPS.items():
            body = panel_body(body_id)
            found = re.findall(r'<div class="panel-group" data-group="(\w+)"', body)
            self.assertEqual(found, [g for g, _ in groups], body_id)
            for chunk, (_, cats) in zip(body.split('<div class="panel-group"')[1:],
                                        groups):
                # top-level sections only (6-space indent)
                self.assertEqual(
                    re.findall(r'\n      <details[^>]* data-cat="(\w+)"', chunk),
                    cats)

    def test_every_top_level_section_rearrangeable(self):
        for body_id in GROUPS:
            body = panel_body(body_id)
            tops = re.findall(r"\n      <details([^>]*)>", body)
            self.assertTrue(tops)
            for attrs in tops:
                self.assertIn("data-cat=", attrs, body_id)
        cats = re.findall(r'data-cat="(\w+)"', HTML)
        self.assertEqual(len(cats), len(set(cats)), cats)

    def test_both_orders_persist_within_groups(self):
        self.assertIn('PANEL_BODIES = {leftOrder: "panelBody", '
                      'rightOrder: "infoBody"}', SETTINGS)
        self.assertIn("> .panel-group > details[data-cat]", SETTINGS)
        # a section moves only inside its own group
        self.assertIn("el.parentNode.appendChild(el)", SETTINGS)
        self.assertIn("group.appendChild(el)", SETTINGS)


class AnalysisTabsTest(unittest.TestCase):
    def test_one_tab_per_view_first_selected(self):
        ids = re.findall(r'role="tab" id="(\w+)Tab" aria-controls="(\w+)"', HTML)
        self.assertEqual([a for a, b in ids], TABS)
        self.assertTrue(all(a == b for a, b in ids))
        self.assertIn('id="analysisInterestingTab" aria-controls='
                      '"analysisInteresting" aria-selected="true" tabindex="0"',
                      HTML)
        for tid in TABS:
            m = re.search(r'<div class="analysis-sub" id="%s" role="tabpanel" '
                          r'aria-labelledby="%sTab"( hidden)?>' % (tid, tid), HTML)
            self.assertTrue(m, tid)
            self.assertEqual(bool(m.group(1)), tid != TABS[0], tid)
        self.assertNotIn('<details class="analysis-sub"', HTML)

    def test_old_open_flags_pick_the_tab(self):
        self.assertIn("analysisTab: analysisTab()", SETTINGS)
        self.assertIn("selectAnalysisTab(ANALYSIS_SUB_IDS.find("
                      "id => oldOpen[id] === true))", SETTINGS)


if __name__ == "__main__":
    unittest.main()
