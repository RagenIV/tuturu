import unittest

from tuturu.geo import Match, match_stations, misplaced, name_variants, names_match


class NamesTest(unittest.TestCase):
    def test_km_halts(self):
        self.assertEqual(name_variants("о.п. 284 км"), {"284 км"})
        self.assertEqual(name_variants("Пл. 256 км"), {"256 км"})
        self.assertEqual(name_variants("платформа 284-й км"), {"284 км"})
        self.assertEqual(name_variants("232 км"), {"232 км"})

    def test_brackets_give_second_variant(self):
        self.assertEqual(
            name_variants("Иван Маньковский (Пл. 322 км)"), {"иван маньковский", "322 км"}
        )
        self.assertEqual(name_variants("Нарезка (55 км)"), {"нарезка", "55 км"})

    def test_notes_are_dropped(self):
        self.assertEqual(name_variants("265 км (по треб.)"), {"265 км"})
        self.assertEqual(name_variants("Пл. 337 км (закрыта)"), {"337 км"})

    def test_yo_and_hyphens(self):
        self.assertEqual(name_variants("Грачёвская"), {"грачевская"})
        self.assertEqual(name_variants("Тосно-2"), {"тосно 2"})

    def test_roman_numerals_and_imeni(self):
        self.assertEqual(name_variants("Бабино II"), name_variants("Бабино-2"))
        self.assertEqual(
            name_variants("Сортировочная им. В.Н. Морозова"),
            name_variants("Сортировочная имени В.Н.Морозова"),
        )

    def test_bracket_qualifier_joins_base_name(self):
        self.assertIn("чудово московское", name_variants("Чудово-1 (Московское)"))

    def test_moscow_terminal_aliases(self):
        self.assertIn("москва пассажирская курская", name_variants("Москва Курская"))
        self.assertIn("москва пассажирская курская", name_variants("Москва-Пассажирская-Курская"))

    def test_abbreviations(self):
        self.assertTrue(names_match("санкт петербург главн", "санкт петербург главный"))
        self.assertTrue(names_match("бологое моск туристическое", "бологое московское туристическое"))
        self.assertFalse(names_match("тосно", "тосно 2"))


def osm(i, name, lat, lon):
    return {"osm_id": i, "name": name, "lat": lat, "lon": lon}


class MatchTest(unittest.TestCase):
    def test_namesake_resolved_by_neighbors(self):
        # Линия A — B — C; «Берёзки» есть в двух местах, нужная — рядом с A и C.
        names = {"a": "Альфа", "b": "Берёзки", "c": "Гамма"}
        adjacency = {"a": {"b"}, "b": {"a", "c"}, "c": {"b"}}
        stations = [
            osm(1, "Альфа", 57.00, 34.00),
            osm(2, "Березки", 57.03, 34.05),
            osm(3, "Березки", 59.90, 30.30),
            osm(4, "Гамма", 57.06, 34.10),
        ]
        result = match_stations(names, adjacency, stations)
        self.assertEqual(result["b"].osm_id, 2)
        self.assertEqual(result["b"].method, "neighbors")
        self.assertEqual(result["a"].method, "unique")

    def test_far_unique_anchor_is_dropped_and_unknown_interpolated(self):
        names = {"a": "Альфа", "b": "Нет В Osm", "c": "Гамма", "d": "Дельта", "x": "Икс"}
        adjacency = {"a": {"b"}, "b": {"a", "c"}, "c": {"b", "x"}, "x": {"c", "d"}, "d": {"x"}}
        stations = [
            osm(1, "Альфа", 57.00, 34.00),
            osm(2, "Гамма", 57.04, 34.04),
            osm(3, "Дельта", 57.10, 34.10),
            osm(4, "Икс", 45.00, 40.00),  # однофамилец за тысячу километров
        ]
        result = match_stations(names, adjacency, stations)
        self.assertEqual(result["b"].method, "interpolated")
        self.assertAlmostEqual(result["b"].lat, 57.02)
        self.assertEqual(result["x"].method, "interpolated")

    def test_distant_express_stop_is_kept_when_travel_time_agrees(self):
        # У концов есть свои близкие соседи, а средняя остановка — в 111 км от обоих.
        names = {"a0": "Омега", "a": "Альфа", "b": "Бета-Пасс", "c": "Гамма", "c0": "Сигма"}
        adjacency = {"a0": {"a"}, "a": {"a0", "b"}, "b": {"a", "c"}, "c": {"b", "c0"}, "c0": {"c"}}
        stations = [osm(1, "Альфа", 57.0, 34.0), osm(2, "Бета", 58.0, 34.0), osm(3, "Гамма", 59.0, 34.0),
                    osm(4, "Омега", 56.9, 34.0), osm(5, "Сигма", 59.1, 34.0)]
        reach = {("a", "b"): 160.0, ("b", "c"): 160.0}  # час пути, по карте ~111 км
        self.assertNotIn("b", match_stations(names, adjacency, stations))
        self.assertEqual(match_stations(names, adjacency, stations, reach_km=reach)["b"].osm_id, 2)
        too_fast = {("a", "b"): 60.0, ("b", "c"): 60.0}
        self.assertNotIn("b", match_stations(names, adjacency, stations, reach_km=too_fast))

    def test_similar_name_nearby_beats_exact_namesake_far_away(self):
        names = {"a": "Альфа", "b": "Тасино", "c": "Гамма", "d": "Славск-Новый"}
        adjacency = {"a": {"b"}, "b": {"a", "c"}, "c": {"b", "d"}, "d": {"c"}}
        stations = [osm(1, "Альфа", 55.0, 40.0), osm(2, "Тасин", 55.05, 40.0), osm(3, "Гамма", 55.1, 40.0),
                    osm(4, "Тасино", 55.4, 83.7), osm(5, "Славск", 55.15, 40.0)]
        result = match_stations(names, adjacency, stations)
        self.assertEqual((result["b"].osm_id, result["d"].osm_id), (2, 5))

    def test_misplaced_station_is_found_across_unknown_stops(self):
        matches = {c: Match(c, lat, 34.0, "unique") for c, lat in [("a", 57.0), ("b", 57.1), ("d", 50.0)]}
        trains = [[("a", 0), ("b", 10), ("нет координат", 15), ("d", 60)]]
        self.assertEqual(misplaced(matches, trains, 160), ["d"])


if __name__ == "__main__":
    unittest.main()
