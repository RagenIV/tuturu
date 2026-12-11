"""Сборка рейсов по дням: шаблон со страницы поезда + время из расписаний станций (runs.py)."""

import sqlite3
import unittest
from datetime import date, datetime, timedelta, timezone

from tuturu import db as storage
from tuturu.runs import build_runs

MSK = timezone(timedelta(hours=3))


def at(day: int, hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime(2026, 12, day, hh, mm, ss, tzinfo=MSK)


class BuildRunsTest(unittest.TestCase):
    """Поезд A → B → X → C: A, B, C — станции коридора (их расписания качаем), X — ответвление (не качаем)."""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.executescript(storage.SCHEMA)
        for code in "ABC":
            self.db.execute("INSERT INTO stations (code, name, timetable_fetched) VALUES (?, ?, 1)", (code, code))
        self.db.execute("INSERT INTO stations (code, name) VALUES ('X', 'X')")
        # Шаблон: отправление с A в 23:50 15-го, B +30, X +45, C +60 мин.
        self.db.execute("INSERT INTO trains VALUES ('h', '2026-12-15', '6001', 1, 'Пригородный', '[]',"
                        " 'ежедневно', 'A', 'C')")
        for seq, (code, minutes) in enumerate([("A", 0), ("B", 30), ("X", 45), ("C", 60)]):
            t = (at(15, 23, 50) + timedelta(minutes=minutes)).isoformat()
            self.db.execute("INSERT INTO stop_times VALUES ('h', '2026-12-15', ?, ?, ?, ?, NULL)", (seq, code, t, t))

    def observe(self, query_day: int, code: str, moment: datetime) -> None:
        self.db.execute("INSERT INTO station_departures (station_code, service_date, train_hash, departure)"
                        " VALUES (?, ?, 'h', ?)", (code, f"2026-12-{query_day}", moment.isoformat()))

    def run_stops(self, service_date: str) -> list[tuple[str, str, int]]:
        return [(code, datetime.fromisoformat(t).strftime("%d %H:%M"), obs) for code, t, obs in self.db.execute(
            "SELECT station_code, time, observed FROM run_stops WHERE service_date = ? ORDER BY seq", (service_date,))]

    def test_run_across_midnight_and_seconds(self):
        self.observe(15, "A", at(15, 23, 50, 30))
        self.observe(16, "B", at(16, 0, 20))
        self.observe(16, "C", at(16, 0, 50))
        stats = build_runs(self.db, date(2026, 12, 15), date(2026, 12, 16))
        self.assertEqual(stats["runs"], 1)
        self.assertEqual(self.run_stops("2026-12-15"),
                         [("A", "15 23:50", 1), ("B", "16 00:20", 1), ("X", "16 00:35", 0), ("C", "16 00:50", 1)])

    def test_changed_day_uses_station_times(self):
        # 16-го поезд идёт на 3 часа позже и не останавливается на B.
        self.observe(16, "A", at(17, 2, 50) - timedelta(days=1))  # 16-го в 02:50 — рейс 16-го
        self.observe(16, "C", at(16, 3, 50))
        build_runs(self.db, date(2026, 12, 16), date(2026, 12, 16))
        # X — по шаблону от ближайшей наблюдённой остановки (C): за 15 мин до неё.
        self.assertEqual(self.run_stops("2026-12-16"), [("A", "16 02:50", 1), ("X", "16 03:35", 0), ("C", "16 03:50", 1)])

    def test_unqueried_day_keeps_template_stops(self):
        # Расписания станций качали только на 16-е: это сутки перевозок с 03:00 16-го до 03:00 17-го.
        # Рейс отправляется с A 17-го в 02:50 (ещё сутки 16-го), до B и C доходит после 03:00 — их не проверить.
        self.observe(16, "A", at(17, 2, 50))
        build_runs(self.db, date(2026, 12, 16), date(2026, 12, 16))
        self.assertEqual(self.run_stops("2026-12-17"),
                         [("A", "17 02:50", 1), ("B", "17 03:20", 0), ("X", "17 03:35", 0), ("C", "17 03:50", 0)])

    def test_each_day_is_own_run(self):
        for day in (15, 16):
            self.observe(day, "A", at(day, 23, 50))
            self.observe(day + 1, "C", at(day + 1, 0, 50))
        stats = build_runs(self.db, date(2026, 12, 15), date(2026, 12, 17))
        self.assertEqual(stats["runs"], 2)
        self.assertEqual([d for (d,) in self.db.execute("SELECT service_date FROM runs ORDER BY 1")],
                         ["2026-12-15", "2026-12-16"])
        # B на 16-е и 17-е запрошена, а поезда в её расписании нет — не останавливается.
        self.assertEqual([c for c, *_ in self.run_stops("2026-12-16")], ["A", "X", "C"])


if __name__ == "__main__":
    unittest.main()
