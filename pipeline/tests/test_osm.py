import unittest

from tuturu.geo import match_stations
from tuturu.osm import merge


class MergeTest(unittest.TestCase):
    def test_new_extract_adds_and_replaces(self):
        old = [{"osm_id": 1, "name": "А"}, {"osm_id": 3, "name": "В"}]
        new = [{"osm_id": 2, "name": "Б"}, {"osm_id": 3, "name": "В новая"}]
        self.assertEqual([s["name"] for s in merge(old, new)], ["А", "Б", "В новая"])

    def test_russian_name_of_foreign_station(self):
        osm = [{"osm_id": 1, "lat": 54.49, "lon": 30.42, "name": "Ворша-Цэнтральная",
                "name:ru": "Орша-Центральная", "railway": "station"}]
        self.assertEqual(match_stations({"1": "Орша-Центральная"}, {}, osm)["1"].osm_id, 1)


if __name__ == "__main__":
    unittest.main()
