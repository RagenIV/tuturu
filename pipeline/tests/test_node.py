import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from tuturu import db as storage
from tuturu.export import export_network
from tuturu.node import NodeCrawl, align_day, assemble, city_stations, drop_nested, overlapping, page_times, fill_carriers, is_closed, parse_direction, running_days
from tuturu.parse import StationDeparture, StationTimetable, TrainPage, TrainStop

MSK = timezone(timedelta(hours=3))


def station(code, *departures, name=None):
    """departures: (hash, 'ЧЧ:ММ', дни, откуда, куда); время раньше 03:00 — следующие сутки, как у tutu."""
    items = []
    for hash_, hhmm, days, a, b in departures:
        hh, mm = map(int, hhmm.split(":"))
        moment = datetime(2026, 12, 12, hh, mm, tzinfo=MSK) + timedelta(days=hh < 3)
        items.append(StationDeparture(hash_, "1", 1, "Электричка", moment, a, a, b, b, tuple(days)))
    return StationTimetable(code, name or code, 1, [], items)


class AssembleTest(unittest.TestCase):
    def test_stops_follow_time_and_closed_stations_are_skipped(self):
        routes = assemble([
            station("C", ("t", "06:20", [6, 7], "A", "C")),
            station("A", ("t", "06:00", [6, 7], "A", "C")),
            station("X", ("t", "06:05", [6, 7], "A", "C"), name="Икс (временно закрыта)"),
            station("B", ("t", "06:10", [6, 7], "A", "C")),
        ])
        self.assertEqual([c for c, _ in routes["t"].stops], ["A", "B", "C"])
        self.assertTrue(routes["t"].complete)
        self.assertEqual(routes["t"].weekdays, (6, 7))

    def test_train_crossing_three_in_the_morning(self):
        # Ответ охватывает 03:00–03:00: хвост маршрута tutu отдаёт в начале тех же суток.
        routes = assemble([
            station("A", ("t", "02:30", [5], "A", "C")),
            station("B", ("t", "02:50", [5], "A", "C")),
            station("C", ("t", "03:10", [6], "A", "C")),
        ])
        stops = routes["t"].stops
        self.assertEqual([c for c, _ in stops], ["A", "B", "C"])
        self.assertEqual(stops[2][1] - stops[0][1], timedelta(minutes=40))
        # 02:30 «суток пятницы» — это уже календарная суббота.
        self.assertEqual(routes["t"].weekdays, (6,))

    def test_timetables_fetched_on_different_days(self):
        later = station("B", ("t", "06:10", [1], "A", "B"), ("u", "02:10", [1], "A", "B"))
        later = replace(later, departures=[replace(d, departure=d.departure + timedelta(days=3)) for d in later.departures])
        base = date(2026, 12, 14)
        aligned = [align_day(t, base) for t in (station("A", ("t", "06:00", [1], "A", "B"), ("u", "02:00", [1], "A", "B")), later)]
        routes = assemble(aligned)
        self.assertEqual([(c, t.day) for c, t in routes["t"].stops], [("A", 14), ("B", 14)])
        self.assertEqual([(c, t.day) for c, t in routes["u"].stops], [("A", 15), ("B", 15)])

    def test_train_split_into_variants(self):
        routes = assemble([
            station("A", ("full", "06:00", [1, 2], "A", "D")),
            station("B", ("full", "06:20", [1, 2], "A", "D"), ("part", "06:20", [1, 2], "B", "D")),
            station("C", ("part", "06:30", [1, 2], "B", "D")),
            station("D", ("full", "06:40", [1, 2], "A", "D"), ("far", "16:40", [1, 2], "D", "E")),
        ])
        self.assertEqual(overlapping(routes), {"full", "part"})
        routes["full"].stops.insert(2, routes["part"].stops[1])  # остановка со страницы поезда
        self.assertEqual(set(drop_nested(routes, {"full", "part"})), {"full", "far"})

    def test_whole_city_is_not_a_station(self):
        routes = assemble([station("Город", ("t", "06:00", [], "Город-1", "B")),
                           station("Город-1", ("t", "06:00", [], "Город-1", "B")),
                           station("X", ("t", "06:05", [], "Город-1", "B")),
                           station("B", ("t", "06:10", [], "Город-1", "B"))])
        self.assertEqual(city_stations(routes, {"Город-1", "B"}), {"Город"})

    def test_page_times_across_time_zones(self):
        ural = timezone(timedelta(hours=5))
        stops = [TrainStop(i, c, c, None, (t,), "") for i, (c, t) in enumerate ((("A", "23:50"), ("B", "02:10"), ("C", "00:30")))]
        page = TrainPage("1", "A", "C", "", [], "", stops)
        times = page_times(page, "B", datetime(2026, 12, 15, 2, 10, tzinfo=ural), {"B": ural, "C": MSK, "A": ural})
        self.assertEqual([t.isoformat() for _, t in times],
                         ["2026-12-14T23:50:00+05:00", "2026-12-15T02:10:00+05:00", "2026-12-15T00:30:00+03:00"])

    def test_incomplete_when_end_is_unknown(self):
        routes = assemble([station("A", ("t", "06:00", [], "A", "Z")), station("B", ("t", "06:10", [], "A", "Z"))])
        self.assertFalse(routes["t"].complete)
        self.assertEqual(routes["t"].weekdays, (1, 2, 3, 4, 5, 6, 7))

    def test_unavailable_station_does_not_skip_refining(self):
        # Расписание Z tutu не отдаёт: обход всё равно должен дойти до страниц неполных поездов.
        known = {"A": station("A", ("t", "06:00", [], "A", "Z")), "B": station("B", ("t", "06:10", [], "A", "Z"))}
        asked, refined = [], []

        class Crawl(NodeCrawl):
            def _timetables(self, codes):
                asked.append(list(codes))
                return {c: known[c] for c in codes if c in known}

            def _group_pages(self, routes):
                pass

            def _failed_pages(self):
                return set()

            def _refine(self, routes, real):
                refined.append(set(routes))
                return routes

        routes = Crawl(None, None, ["A"], log=lambda m: None, expand=True).run()
        self.assertEqual(set(routes), {"t"})
        self.assertEqual(asked, [["A"], ["Z"]])  # второй раз Z не спрашиваем
        self.assertEqual(refined, [{"t"}])

    def test_page_is_asked_for_a_day_the_train_runs(self):
        route = assemble([station("A", ("t", "06:00", [1, 2], "A", "B")),
                          station("B", ("t", "06:10", [1, 2], "A", "B"))])["t"]
        self.assertEqual(running_days(route), [date(2026, 12, 14), date(2026, 12, 15)])  # сегодня суббота

    def test_carrier_is_filled_only_when_the_type_has_one(self):
        routes = assemble([station("A", ("t", "06:00", [], "A", "B"), ("u", "07:00", [], "A", "C"), ("v", "08:00", [], "A", "D"))])
        group = {h: r.group for h, r in routes.items()}
        filled = fill_carriers(routes, {group["t"]: ["ЦППК"], group["u"]: []})
        self.assertEqual((filled[group["u"]], filled[group["v"]]), (["ЦППК"], ["ЦППК"]))
        mixed = fill_carriers(routes, {group["t"]: ["ЦППК"], group["u"]: ["СЗППК"]})
        self.assertNotIn(group["v"], mixed)

    def test_direction_page_and_closed(self):
        page = '<a href="/station.php?nnst=101">Беговая</a> <a class="x" href="/msk/station.php?nnst=7" >Пл. &quot;7&quot;</a>'
        self.assertEqual(parse_direction(page), {"101": "Беговая", "7": 'Пл. "7"'})
        self.assertTrue(is_closed("Малино (временно закрыта)"))
        self.assertFalse(is_closed("Хлебниково (бывш. Закрытая)"))


class ExportWeekTest(unittest.TestCase):
    def test_weekday_bits_count_from_first_date(self):
        with tempfile.TemporaryDirectory() as folder:
            db = storage.connect(":memory:")
            db.executemany("INSERT INTO stations (code, name, lat, lon, geo_method) VALUES (?, ?, ?, ?, 'unique')",
                           [("A", "А", 55.0, 37.0), ("B", "Б", 55.5, 37.5)])
            for r in assemble([station("A", ("t", "23:50", [2, 1], "A", "B")),
                               station("B", ("t", "00:20", [2, 1], "A", "B"))]).values():
                storage.save_regular_train(db, r.info, ["ЦППК"], r.stops, r.weekdays)
            out = Path(folder) / "n.json"
            export_network(db, "2026-12-15", 7, out, weekly=True)  # вторник
            trip = json.loads(out.read_text(encoding="utf-8"))["trips"][0]
            self.assertEqual(trip[3], [[0, 1430, 1430], [1, 1460, 1460]])
            self.assertEqual(trip[7], 1 | 1 << 6)  # вторник — бит 0, понедельник — бит 6


if __name__ == "__main__":
    unittest.main()
