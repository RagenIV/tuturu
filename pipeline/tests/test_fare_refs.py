import unittest

from tuturu.fare_refs import EndsPicker, encloses, orient, plan_pairs
from tuturu.fares import FareTable

# Линия A–B–C–D–E через 10 км; X — в стороне.
X = {"A": 0, "B": 10, "C": 20, "D": 30, "E": 40}


def distance(a, b):
    if "X" in (a, b):
        return 0 if a == b else 100
    return abs(X[a] - X[b])


class FareRefsTest(unittest.TestCase):
    def test_encloses(self):
        self.assertTrue(encloses(("A", "E"), ("B", "C", "D"), distance))
        self.assertTrue(encloses(("A", "E"), ("D", "C", "B"), distance))
        self.assertFalse(encloses(("A", "C"), ("B", "E"), distance))
        self.assertFalse(encloses(("A", "E"), ("B", "X"), distance))

    def test_short_trains_reuse_long_ones(self):
        routes = [("A", "B", "C", "D", "E"), ("A", "B", "C"), ("D", "C", "B")]
        pairs = plan_pairs(routes, set(), distance)
        # Семь пар от A и E; свои концы коротких поездов ничего не добавляют.
        self.assertEqual(len(pairs), 7)
        self.assertEqual(plan_pairs(routes, {frozenset(p) for p in pairs}, distance), [])

    def test_orient_follows_trains(self):
        self.assertEqual(orient([("A", "B"), ("A", "C")], [("C", "B", "A"), ("A", "C")]), [("B", "A"), ("A", "C")])

    def test_picker_prefers_own_ends_then_enclosing(self):
        table = FareTable()
        for a, b in plan_pairs([("A", "B", "C", "D", "E")], set(), distance):
            table.prices[table.key("simple", a, b)] = 100
        picker = EndsPicker(table, distance)
        self.assertEqual(picker.pick("simple", ("A", "C", "E"), ("A", "E")), ("A", "E"))
        self.assertEqual(picker.pick("simple", ("B", "C", "D"), ("B", "D")), ("A", "E"))
        self.assertEqual(picker.pick("simple", ("D", "C", "B"), ("D", "B")), ("E", "A"))
        self.assertEqual(picker.pick("sputnik", ("B", "D"), ("B", "D")), ("B", "D"))


if __name__ == "__main__":
    unittest.main()
