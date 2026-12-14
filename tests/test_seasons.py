import unittest
from data_access.season_chain import SUNRISE


class SunriseTest(unittest.TestCase):
    def test_sunrise_topic(self):
        self.assertEqual(SUNRISE, "0xb360bcf4b60112f485fd94b599df45181250ef0e80538be7b334728ab0990b1a")
