import unittest

from tokyo_coordinates import add_venue_coordinates


class VenueCoordinatesTests(unittest.TestCase):
    def test_pin_requires_the_named_venue_at_its_published_address(self):
        examples = [
            ("東京都立産業貿易センター 台東館", "東京都台東区花川戸2-6-5", True),
            ("東京ビッグサイト 有明GYM-EX", "〒135-0063 東京都江東区有明1丁目10−1", True),
            ("東京ビッグサイト 東展示棟", "〒135-0063 東京都江東区有明3丁目10−1", False),
            ("東京ビッグサイト 有明GYM-EX", "東京都江東区有明1-10-10", False),
            ("Other hall", "東京都台東区花川戸2-6-5", False),
        ]
        for venue, address, matching in examples:
            with self.subTest(venue=venue, address=address):
                row = add_venue_coordinates({"venue": venue, "address": address})
                for key in ("latitude", "longitude", "coordinateSourceURL", "coordinateCredit"):
                    self.assertEqual(key in row, matching)
