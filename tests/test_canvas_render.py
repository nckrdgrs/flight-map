"""Canvas rendering wiring: aircraft, playback and airports are
drawn on canvas layers (no per-marker DOM), clicks are hit-tested,
trails/METAR use Leaflet's canvas renderer. Rendering itself was
checked in a real browser (Playwright, 12k synthetic aircraft);
these guard the wiring against regressions."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).parent.parent
HTML = (ROOT / "globalmap" / "index.html").read_text()
CSS = (ROOT / "globalmap" / "style.css").read_text()


class CanvasWiringTest(unittest.TestCase):
    def test_no_per_aircraft_dom_markers(self):
        self.assertNotIn("L.marker([ac.lat", HTML)
        self.assertNotIn("L.marker([best.lat", HTML)    # playback
        self.assertNotIn("L.marker([ap.lat", HTML)      # airports
        self.assertIn("marker: new CanvasPoint(ac.lat, ac.lon)", HTML)
        self.assertNotIn(".plane-wrap", CSS)
        self.assertNotIn(".airport-glyph", CSS)

    def test_layers_built_on_leaflet_renderer(self):
        self.assertIn("const CanvasMarkerLayer = L.Renderer.extend({", HTML)
        self.assertIn('new CanvasMarkerLayer({pane: "markerPane",', HTML)
        self.assertIn('new CanvasMarkerLayer({pane: "airports",', HTML)
        # added in init(), after every global the draw reads exists
        init = HTML[HTML.index("async function init() {"):]
        self.assertLess(init.index("aircraftCanvas.addTo(map)"),
                        init.index("loadIcons()"))

    def test_click_hit_testing(self):
        # capture phase on the map container, so a hit beats map
        # click handlers like a DOM marker click did
        hits = HTML[HTML.index("function installCanvasHits()"):
                    HTML.index("async function init() {")]
        self.assertIn('el.addEventListener("click", ev => {', hits)
        self.assertIn("}, true);", hits)
        self.assertIn("ev.stopPropagation()", hits)
        self.assertIn("map.dragging.moved()", hits)      # drag != click
        self.assertIn("!!fenceMode", hits)               # drawing untouched
        # aircraft checked before airports
        self.assertLess(hits.index("aircraftCanvas.hitTest"),
                        hits.index("airportCanvas.hitTest"))
        self.assertIn("openPlaybackDetail(hit.item)", hits)

    def test_sprites_prerotated_in_5_degree_steps(self):
        self.assertIn("Math.round((isFinite(track) ? track : 0) / 5) % 72",
                      HTML)
        self.assertNotIn("ctx.setTransform(cs, sn", HTML)

    def test_redraw_rate_follows_on_screen_motion(self):
        self.assertIn("function canvasTickMs()", HTML)
        self.assertIn("aircraftCanvas.lastDrawMs * 6", HTML)
        self.assertIn("if (tickState.emergency) ms = Math.min(ms, 66);",
                      HTML)

    def test_whole_world_fits_one_poll(self):
        self.assertIn('"&limit=20000"', HTML)

    def test_trails_and_metar_on_canvas_renderer(self):
        self.assertIn("const trailRenderer = L.canvas(", HTML)
        self.assertEqual(len(re.findall(r"renderer: trailRenderer", HTML)), 2)
        self.assertIn("const metarRenderer = L.canvas(", HTML)
        self.assertIn("renderer: metarRenderer", HTML)


if __name__ == "__main__":
    unittest.main()
