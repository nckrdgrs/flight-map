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


if __name__ == "__main__":
    unittest.main()
