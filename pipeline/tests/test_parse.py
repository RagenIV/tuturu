import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tuturu.parse import (
    ParseError,
    TrainStop,
    normalize_carrier,
    parse_station_api,
    parse_train_page,
    trim_train_page,
)
from tuturu.timeline import AnchorError, absolute_times

FIXTURES = Path(__file__).parent / "fixtures"
MSK = timezone(timedelta(hours=3))


def read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class StationApiTest(unittest.TestCase):
    def test_direction_d2(self):
        timetable = parse_station_api(read("station_api_69510_d2.json"))
        self.assertEqual(timetable.code, "69510")
        self.assertEqual(timetable.name, "Бологое-Московское")
        self.assertEqual(len(timetable.departures), 5)
        first = timetable.departures[0]
        self.assertEqual(first.train_hash, "ad20adaecc")
        self.assertEqual(first.number, "6630/6680")
        self.assertEqual(first.type_code, 1)
        self.assertEqual(first.departure, datetime(2026, 12, 14, 5, 58, tzinfo=MSK))
        self.assertEqual(first.route_to_code, "42204")
        self.assertEqual(first.weekdays, (1, 2, 3, 4, 5))

    def test_all_directions_include_arrivals(self):
        timetable = parse_station_api(read("station_api_69510_all.json"))
        self.assertEqual(len(timetable.departures), 30)
        self.assertIn("d1", [code for code, _ in timetable.directions])

    def test_garbage_raises(self):
        with self.assertRaises(ParseError):
            parse_station_api("<html>не JSON</html>")


class TrainPageTest(unittest.TestCase):
    def setUp(self):
        self.page = parse_train_page(read("view_ad20adaecc.html"))

    def test_header(self):
        self.assertEqual(self.page.number, "6630/6680")
        self.assertEqual(self.page.origin_name, "Бологое-Московское")
        self.assertEqual(self.page.destination_name, "Окуловка")
        self.assertEqual(self.page.carriers, ["Московско-Тверская ППК", "Северо-Западная ППК"])
        self.assertEqual(self.page.regime, "по рабочим")

    def test_stops(self):
        stops = self.page.stops
        self.assertEqual(len(stops), 20)
        self.assertEqual((stops[0].station_code, stops[0].times), ("69510", ("05:58",)))
        self.assertEqual(stops[1].name, "Бологое-Моск. Туристическое")
        self.assertFalse(stops[1].stops)  # «-» — проезжает без остановки
        self.assertEqual((stops[-1].station_code, stops[-1].times), ("42204", ("07:14",)))
        self.assertEqual(stops[-1].region, "spb")
        self.assertIsNone(stops[0].region)

    def test_absolute_station_links(self):
        """Станции других регионов tutu ставит полным адресом — они не должны теряться."""
        page = read("view_ad20adaecc.html").replace('href="/station.php', 'href="https://www.tutu.ru/station.php')
        page = page.replace('href="/spb/station.php', 'href="https://www.tutu.ru/spb/station.php')
        self.assertEqual(parse_train_page(page).stops, self.page.stops)
        page = page.replace("https://www.tutu.ru/station", "https://tula.tutu.ru/station")
        self.assertEqual(parse_train_page(page).stops, self.page.stops)

    def test_trim_keeps_page_parseable(self):
        raw = read("view_ad20adaecc.html")
        trimmed = trim_train_page(raw)
        self.assertLess(len(trimmed), len(raw) // 4)
        self.assertEqual(parse_train_page(trimmed).stops, self.page.stops)

    def test_page_without_table_raises(self):
        with self.assertRaises(ParseError):
            parse_train_page("<html><h1>Ошибка</h1></html>")

    def test_normalize_carrier(self):
        self.assertEqual(normalize_carrier('АО "Московско-Тверская ППК"'), "Московско-Тверская ППК")
        self.assertEqual(normalize_carrier("«ЦППК»"), "ЦППК")
        self.assertEqual(
            normalize_carrier('Дирекция скоростного сообщения ОАО "РЖД"'),
            'Дирекция скоростного сообщения ОАО "РЖД"',
        )


def stop(seq, code, *times):
    return TrainStop(seq=seq, station_code=code, name=code, region=None, times=times, note="")


class TimelineTest(unittest.TestCase):
    def test_rolls_over_midnight_forward_and_backward(self):
        stops = [
            stop(0, "A", "23:40"),
            stop(1, "B"),  # без остановки
            stop(2, "C", "23:58"),
            stop(3, "D", "00:15"),
            stop(4, "E", "01:02"),
        ]
        anchor = datetime(2026, 12, 15, 0, 15, tzinfo=MSK)
        times = absolute_times(stops, "D", anchor)
        self.assertEqual(times[0][1], datetime(2026, 12, 14, 23, 40, tzinfo=MSK))
        self.assertEqual(times[1], (None, None))
        self.assertEqual(times[2][0], datetime(2026, 12, 14, 23, 58, tzinfo=MSK))
        self.assertEqual(times[3][1], anchor)
        self.assertEqual(times[4][0], datetime(2026, 12, 15, 1, 2, tzinfo=MSK))

    def test_arrival_and_departure_pair(self):
        stops = [stop(0, "A", "10:00"), stop(1, "B", "10:30", "10:45"), stop(2, "C", "11:00")]
        times = absolute_times(stops, "A", datetime(2026, 12, 15, 10, 0, tzinfo=MSK))
        self.assertEqual(times[1][0].strftime("%H:%M"), "10:30")
        self.assertEqual(times[1][1].strftime("%H:%M"), "10:45")

    def test_ring_route_picks_nearest_occurrence(self):
        stops = [stop(0, "A", "08:00"), stop(1, "B", "08:30"), stop(2, "A", "09:00")]
        times = absolute_times(stops, "A", datetime(2026, 12, 15, 9, 0, tzinfo=MSK))
        self.assertEqual(times[0][1].strftime("%H:%M"), "08:00")
        self.assertEqual(times[2][1].strftime("%H:%M"), "09:00")

    def test_missing_anchor_raises(self):
        with self.assertRaises(AnchorError):
            absolute_times([stop(0, "A", "10:00")], "Z", datetime(2026, 12, 15, tzinfo=MSK))


if __name__ == "__main__":
    unittest.main()
