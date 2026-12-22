"""ICAO address -> country of registration (countries.py)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__),
                                "..", "globalmap"))
import countries  # noqa: E402


class CountryTest(unittest.TestCase):
    def test_known_addresses(self):
        for hex_id, name in (("a00001", "United States"),
                             ("400000", "United Kingdom"),
                             ("3c6444", "Germany"),
                             ("3C6444", "Germany"),
                             ("899001", "Taiwan"),
                             ("004000", "Zimbabwe"),     # first range
                             ("e94fff", "Bolivia")):     # last address
            self.assertEqual(countries.country_for_hex(hex_id), name)

    def test_no_country(self):
        for hex_id in ("~a00001", "zzz", "", None, 0xa00001, "a0001",
                       "+a0001", "a000011",
                       "000001", "004400", "ffffff"):    # unassigned
            self.assertIsNone(countries.country_for_hex(hex_id), hex_id)

    def test_table(self):
        self.assertEqual(len(countries.RANGES), 188)
        for start, end, name in countries.RANGES:
            self.assertLess(start, end, name)
        for a, b in zip(countries.RANGES, countries.RANGES[1:]):
            self.assertLess(a[1], b[0], (a, b))


if __name__ == "__main__":
    unittest.main()
