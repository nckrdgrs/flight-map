"""Tests for globalmap/geo.py."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402
import geo  # noqa: E402


class BboxTest(unittest.TestCase):
    def test_normal_and_antimeridian(self):
        self.assertTrue(geo.in_bbox(40, -74, (30, -80, 50, -70)))
        self.assertFalse(geo.in_bbox(40, 0, (30, -80, 50, -70)))
        self.assertTrue(geo.in_bbox(0, 179, (-10, 170, 10, -170)))
        self.assertTrue(geo.in_bbox(0, -179, (-10, 170, 10, -170)))
        self.assertFalse(geo.in_bbox(0, 0, (-10, 170, 10, -170)))


class GeoTest(unittest.TestCase):
    def test_bearing_and_destination_roundtrip(self):
        self.assertAlmostEqual(geo.bearing_deg(40, -74, 41, -74), 0, places=3)
        self.assertAlmostEqual(geo.bearing_deg(40, -74, 40, -73), 90, delta=1)
        lat, lon = geo.destination(40, -74, 0, 60)
        self.assertAlmostEqual(lat, 41, delta=0.02)
        self.assertAlmostEqual(geo.haversine_nm(40, -74, lat, lon), 60,
                               delta=0.5)

    def test_closest_approach(self):
        # 60 nm north of receiver, flying south at 240 kt: overhead in 15m
        closest, eta = geo.closest_approach(41, -74, 180, 240, 40, -74)
        self.assertLess(closest, 1)
        self.assertAlmostEqual(eta, 900, delta=60)
        # Flying away: no pass
        self.assertEqual(
            geo.closest_approach(41, -74, 0, 240, 40, -74), (None, None))

    def test_segment_closest(self):
        # 5 nm west to 5 nm east, passing 1 nm north.
        for rlon in (-74.0, 180.0):  # and across the antimeridian
            west = geo.destination(40, rlon, 270, 5)[1]
            east = geo.destination(40, rlon, 90, 5)[1]
            north = 40 + 1 / 60
            nm, t = geo.segment_closest(north, west, north, east, 40, rlon)
            self.assertAlmostEqual(nm, 1, delta=0.05)
            self.assertAlmostEqual(t, 0.5, delta=0.01)
        # Flying away: the first point. Not moving: t is 0.
        self.assertEqual(
            geo.segment_closest(41, -74, 42, -74, 40, -74), (60, 0))
        self.assertEqual(
            geo.segment_closest(41, -74, 41, -74, 40, -74), (60, 0))


if __name__ == "__main__":
    unittest.main()
