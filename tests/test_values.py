import math, os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "globalmap"))
import values


class ValuesTest(unittest.TestCase):
    def test_finite_number(self):
        for ok in (0, -3, 1.5):
            self.assertTrue(values.finite_number(ok), ok)
        for bad in (True, False, math.nan, math.inf, "1", None):
            self.assertFalse(values.finite_number(bad), bad)

    def test_valid_lat_lon(self):
        self.assertTrue(values.valid_lat_lon(90, -180))
        self.assertFalse(values.valid_lat_lon(90.1, 0))
        self.assertFalse(values.valid_lat_lon(0, 180.5))
        self.assertFalse(values.valid_lat_lon(math.nan, 0))
        self.assertFalse(values.valid_lat_lon(True, 0))


if __name__ == "__main__":
    unittest.main()
