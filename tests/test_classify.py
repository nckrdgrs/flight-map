"""Tests for globalmap/classify.py."""
import pathlib
import sys
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import airspace  # noqa: E402
import app  # noqa: E402
import classify  # noqa: E402
import views  # noqa: E402


def rec(hex_id="abc123", ts=1000.0, lat=40.0, lon=-74.0, **kw):
    base = {"hex": hex_id, "lat": lat, "lon": lon, "alt_baro": 10000,
            "flight": "UAL123", "_source": "local", "_pos_time": ts}
    base.update(kw)
    return base


class Audit20261216Tests(unittest.TestCase):
    """Regressions from the 2026-12-16 post-ship audit."""

    def test_freighter_type_beats_passenger_callsign(self):
        # Emirates/Qatar/Turkish/KLM cargo fly B77F/A332F/B744F
        # under the passenger callsign prefix.
        for t, flight in (("B77F", "UAE123"), ("B77F", "QTR123"),
                          ("A332F", "THY123"), ("B744F", "KLM123"),
                          ("AT72F", "WJA1")):
            self.assertEqual(
                classify.classify_aircraft({"hex": "abc123", "t": t,
                                       "flight": flight, "category": ""}),
                "cargo", (t, flight))
        # The ambiguous B77L keeps the passenger-prefix override.
        self.assertEqual(
            classify.classify_aircraft({"hex": "abc123", "t": "B77L",
                                   "flight": "UAE123", "category": ""}),
            "passenger")


class ClassifierTest(unittest.TestCase):
    def cls(self, **kw):
        base = {"hex": "abc123", "flight": "", "t": "", "category": ""}
        base.update(kw)
        return classify.classify_aircraft(base)

    def test_passenger_vs_cargo(self):
        self.assertEqual(self.cls(t="B738", flight="UAL123"), "passenger")
        self.assertEqual(self.cls(t="B744F", flight="GTI123"), "cargo")
        self.assertEqual(self.cls(t="B763", flight="FDX123"), "cargo")
        self.assertEqual(self.cls(t="B77L", flight="FDX9"), "cargo")
        # passenger callsign beats the B77L freighter heuristic
        self.assertEqual(self.cls(t="B77L", flight="UAL9"), "passenger")
        self.assertEqual(self.cls(t="AT72", flight="FDX9"), "cargo")
        self.assertEqual(self.cls(t="AT72", flight="WJA9"), "passenger")
        self.assertEqual(self.cls(t="A124"), "cargo")

    def test_special_classes(self):
        self.assertEqual(self.cls(t="H145"), "helicopter")
        self.assertEqual(self.cls(category="A7"), "helicopter")
        self.assertEqual(self.cls(t="MQ9"), "uav")
        self.assertEqual(self.cls(category="B6"), "uav")
        self.assertEqual(self.cls(category="B2"), "balloon")
        self.assertEqual(self.cls(category="B3"), "parachutist")
        self.assertEqual(self.cls(category="C2"), "ground")
        self.assertEqual(self.cls(t="ASW20"), "glider")
        self.assertEqual(self.cls(t="DHC2"), "seaplane")
        self.assertEqual(self.cls(t="GLF5"), "bizjet")
        self.assertEqual(self.cls(t="C172"), "civilian")
        self.assertEqual(self.cls(t="PC12"), "civilian")

    def test_military_override_and_heli(self):
        self.assertEqual(self.cls(t="B738", dbFlags=1), "military")
        self.assertEqual(self.cls(t="F16"), "military")
        # military helicopter stays helicopter primary; the frontend
        # military flag filter still catches it via dbFlags
        self.assertEqual(self.cls(t="UH60", dbFlags=1), "helicopter")

    def test_unknown_and_emitter_fallback(self):
        self.assertEqual(self.cls(), "unknown")
        self.assertEqual(self.cls(category="A5"), "passenger")
        self.assertEqual(self.cls(category="A1"), "civilian")
        self.assertEqual(self.cls(t="ZZZZ"), "unknown")

    def test_snapshot_carries_cls(self):
        saved = dict(airspace.aircraft)
        airspace.aircraft.clear()
        airspace.aircraft["abc123"] = rec(ts=time.time(), t="B738", flight="UAL1",
                                     lat=40.0, lon=-74.0)
        try:
            out = views.snapshot()
        finally:
            airspace.aircraft.clear()
            airspace.aircraft.update(saved)
        self.assertEqual(out["aircraft"][0]["cls"], "passenger")


if __name__ == "__main__":
    unittest.main()
