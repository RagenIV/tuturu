import unittest
from datetime import date, datetime, timedelta, timezone

from tuturu.parse import StationDeparture, StationTimetable, change_dates
from tuturu.weekly import base_day, compare, days_to_fetch, regular_day, spot_check

MSK = timezone(timedelta(hours=3))
BASE = date(2026, 12, 12)  # суббота


def dep(hash_, hh, mm, weekdays=(1, 2, 3, 4, 5, 6, 7), warning="", day=BASE):
    moment = datetime(day.year, day.month, day.day, hh, mm, tzinfo=MSK)
    if hh < 3:  # после полуночи — уже следующие сутки календаря
        moment += timedelta(days=1)
    return StationDeparture(hash_, "1", 1, "Электричка", moment, "A", "A", "B", "B", tuple(weekdays), warning)


def station(*departures):
    return StationTimetable("100", "Станция", 0, [], list(departures))


class ChangeDatesTest(unittest.TestCase):
    def test_lists_ranges_and_new_year(self):
        self.assertEqual(change_dates("Изменения на 14-15, 21 декабря", BASE),
                         {date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 21)})
        self.assertEqual(change_dates("Изменения на 31 декабря - 1 января", BASE),
                         {date(2026, 12, 31), date(2027, 1, 1)})
        self.assertEqual(change_dates("Изменения на 27 декабря; на 6, 9 января", BASE),
                         {date(2026, 12, 27), date(2027, 1, 6), date(2027, 1, 9)})
        self.assertEqual(change_dates("Изменения в ночи 12/13, с 18/19 по 19/20 декабря", BASE),
                         {date(2026, 12, d) for d in (12, 13, 18, 19, 20)})
        self.assertEqual(change_dates("Изменения в ночь с 15 на 16 декабря", BASE),
                         {date(2026, 12, 15), date(2026, 12, 16)})

    def test_unknown_text_is_none(self):
        self.assertEqual(change_dates("", BASE), set())
        self.assertIsNone(change_dates("Отменён", BASE))
        self.assertIsNone(change_dates("Изменения на днях", BASE))


class WeeklyTest(unittest.TestCase):
    def test_regular_day_shifts_and_filters_by_weekday(self):
        weekly = station(dep("daily", 6, 0), dep("weekend", 7, 0, (6, 7)), dep("night", 0, 30))
        self.assertEqual(base_day(weekly), BASE)
        monday = regular_day(weekly, BASE, date(2026, 12, 14))
        got = {d.train_hash: d.departure for d in monday.departures}
        self.assertEqual(set(got), {"daily", "night"})
        self.assertEqual(got["daily"], datetime(2026, 12, 14, 6, 0, tzinfo=MSK))
        self.assertEqual(got["night"], datetime(2026, 12, 15, 0, 30, tzinfo=MSK))  # ночь после понедельника

    def test_days_to_fetch(self):
        days = [BASE + timedelta(days=i) for i in range(7)]
        weekly = station(dep("a", 6, 0, warning="Изменения на 14, 16 декабря"), dep("b", 7, 0))
        self.assertEqual(days_to_fetch(weekly, BASE, days), ({date(2026, 12, 14), date(2026, 12, 16)}, []))
        odd = station(dep("a", 6, 0, warning="Отменён"))
        self.assertEqual(days_to_fetch(odd, BASE, days), (set(days), ["Отменён"]))

    def test_compare_ignores_seconds(self):
        a = station(dep("x", 6, 0))
        b = station(dep("x", 6, 0))
        b.departures[0].departure = b.departures[0].departure.replace(second=30)
        self.assertEqual(compare(a, b), (set(), set()))

    def test_spot_check_is_stable(self):
        self.assertEqual(spot_check("100", BASE, 0.3), spot_check("100", BASE, 0.3))
        self.assertTrue(all(spot_check("100", BASE + timedelta(days=i), 1.0) for i in range(5)))
        self.assertFalse(any(spot_check("100", BASE + timedelta(days=i), 0.0) for i in range(5)))


if __name__ == "__main__":
    unittest.main()
