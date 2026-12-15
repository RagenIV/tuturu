import unittest

from tuturu.fares import FareTable, normalize_number, price_class

# Линия O … X … D: до границы X — зонный тариф ЦППК (61 ₽ за первую зону, +39 за каждую следующую),
# после X — тариф по километрам, как в Тверской области. Цена через границу — сумма двух частей.
ZONE = {"O": 0, "s1": 3, "s2": 4, "s2b": 4, "s3": 5, "s4": 10, "X": 11}
KM_AFTER_X = {"X": 0, "t1": 1.5, "t2": 4.0, "D": 21.7}   # «рубли» тарифа по км от границы
LINE = ["O", "s1", "s2", "s2b", "s3", "s4", "X", "t1", "t2", "D"]


def zonal(a, b):
    if a == b:
        return 0
    n = max(1, abs(ZONE[b] - ZONE[a]))  # в пределах одной зоны — как за одну
    return 6100 + 3900 * (n - 1)


def true_fare(a, b):
    i, j = sorted((LINE.index(a), LINE.index(b)))
    a, b = LINE[i], LINE[j]
    if b in ZONE:
        return zonal(a, b)
    km = round((KM_AFTER_X[b] - KM_AFTER_X.get(a, 0)) * 1000)
    return km if a in KM_AFTER_X else zonal(a, "X") + km


class FareModelTest(unittest.TestCase):
    def setUp(self):
        self.table = FareTable()
        for s in LINE[1:]:
            self.table.prices[FareTable.key("simple", "O", s)] = true_fare("O", s)
        for s in LINE[:-1]:
            self.table.prices[FareTable.key("simple", s, "D")] = true_fare(s, "D")
        self.table.min_price["simple"] = 6100

    def test_every_pair_from_end_fares(self):
        for i in range(len(LINE)):
            for j in range(i + 1, len(LINE)):
                fare, _ = self.table.estimate("simple", LINE, i, j)
                self.assertEqual(fare, true_fare(LINE[i], LINE[j]), (LINE[i], LINE[j]))

    def test_exact_pair_wins(self):
        self.table.prices[FareTable.key("simple", "s1", "s2")] = 7000
        self.assertEqual(self.table.estimate("simple", LINE, 1, 2), (7000, True))
        self.assertEqual(self.table.estimate("simple", LINE, 1, 4), (true_fare("s1", "s3"), False))

    def test_same_zone_costs_one_zone(self):
        self.assertEqual(self.table.estimate("simple", LINE, 2, 3), (6100, False))

    def test_missing_end_fare(self):
        self.assertIsNone(self.table.estimate("swallowBlue", LINE, 1, 3))


class HelpersTest(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(normalize_number("724В"), "724")
        self.assertEqual(normalize_number("6407 Р"), "6407")
        self.assertEqual(normalize_number("7960/7962"), "7960/7962")

    def test_classes(self):
        self.assertEqual(price_class("comfort"), "simple")
        self.assertEqual(price_class("swallowBlue"), "swallowBlue")
        self.assertIsNone(price_class("sapsan"))


if __name__ == "__main__":
    unittest.main()


class LoadFaresTest(unittest.TestCase):
    def make(self):
        import tempfile
        from pathlib import Path
        from tuturu import db
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        connection = db.connect(Path(tmp.name) / "t.sqlite")
        self.addCleanup(connection.close)
        return connection

    def offer(self, number, vehicle, price, a="A", b="B", dep="08:17", arr="10:20"):
        from tuturu.prices import Offer
        return Offer(number, vehicle, "", f"2026-12-15T{dep}:00+03:00", f"2026-12-15T{arr}:00+03:00",
                     a, b, price, "exact", "ALLOWED")

    def test_dynamic_price_is_the_lowest_and_glitch_is_dropped(self):
        from tuturu.fares import load_fares
        from tuturu.prices import save_fares
        c = self.make()
        save_fares(c, "2026-12-15", "A", "B", [
            self.offer("712", "swallow", 64723), self.offer("714", "swallow", 529595),
            self.offer("716", "swallow", 529595), self.offer("6013", "simple", 1693000)])
        table = load_fares(c, "2026-12-15")
        self.assertEqual(table.get("swallow", "A", "B"), 64723)
        self.assertIsNone(table.get("simple", "A", "B"))

    def test_offer_without_station_code_needs_matching_time(self):
        from tuturu.prices import save_fares
        c = self.make()
        c.execute("INSERT INTO stop_times VALUES ('h', '2026-12-12', 0, 'A', NULL, '2026-12-12T08:17:00+03:00', NULL)")
        offers = [self.offer("712", "swallow", 81567, a="None"),
                  self.offer("702", "swallow", 1, a="None", dep="12:26"), self.offer("1", "simple", 1, a="C")]
        self.assertEqual(save_fares(c, "2026-12-15", "A", "B", offers), 1)


class PairDaysTest(LoadFaresTest):
    def test_pair_is_asked_on_a_day_its_train_runs(self):
        from datetime import date
        from tuturu.prices import next_date, pair_weekdays
        c = self.make()
        # Поезд по субботам из A в 23:50, в B и C — уже в воскресенье.
        c.execute("INSERT INTO regular_trains VALUES ('h', '[6]')")
        for seq, code, moment in [(0, "A", "2026-12-19T23:50"), (1, "B", "2026-12-20T00:20"), (2, "C", "2026-12-20T01:00")]:
            c.execute("INSERT INTO stop_times VALUES ('h', '2026-12-19', ?, ?, NULL, ?, NULL)", (seq, code, moment))
        days = pair_weekdays(c, [("A", "C"), ("B", "C"), ("C", "A"), ("A", "X")])
        self.assertEqual(days, {("A", "C"): {6}, ("B", "C"): {7}, ("C", "A"): set(), ("A", "X"): set()})
        self.assertEqual(next_date({6}, date(2026, 12, 16)), date(2026, 12, 19))
        self.assertEqual(next_date(set(), date(2026, 12, 16)), date(2026, 12, 16))


class AbsentPriceTest(unittest.TestCase):
    def test_absent_price_is_unknown_not_free(self):
        import json
        from tuturu.prices import parse_search
        row = ["6754/6753", "simple", "Электричка", "2026-12-15T15:42:00+03:00", "2026-12-15T16:30:00+03:00",
               "83010", "69810"]
        trimmed = json.dumps({"v": 1, "offers": [row + [0, "absent", ""], row + [21700, "approximate", ""]]})
        absent, known = parse_search(trimmed)
        self.assertIsNone(absent.price_kop)
        self.assertEqual(known.price_kop, 21700)
