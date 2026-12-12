"""Опорные концы для модели цен: меньше запросов к tutu при той же формуле.

Модель (fares.py) считает цену участка A → B по ценам от концов маршрута O и D. Концы не обязаны быть
концами самого поезда: годится любая пара станций той же линии, между которыми лежат все его остановки.
Поезд Москва — Голицыно можно оценить по ценам от Москвы и от Можайска. Поэтому из всех концов маршрутов
жадно выбираем немногие пары, которые накрывают все поезда обычного тарифа.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Callable, Iterable

if TYPE_CHECKING:
    from .fares import FareTable

Distance = Callable[[str, str], float]
Ends = tuple[str, str]

MAX_DETOUR = 1.25   # остановка лежит «между» концами: крюк через неё не длиннее
SLACK_KM = 4.0


def encloses(ends: Ends, stops: tuple[str, ...], distance: Distance) -> bool:
    """Лежат ли остановки между концами по порядку (от O к D или от D к O)."""
    o, d = ends
    limit = distance(o, d) * MAX_DETOUR + SLACK_KM
    if any(distance(o, s) + distance(s, d) > limit for s in stops):
        return False
    along = [distance(o, s) - distance(s, d) for s in stops]
    if along[0] > along[-1]:
        along.reverse()
    return all(b > a - SLACK_KM for a, b in zip(along, along[1:]))


def needed(ends: Ends, stops: Iterable[str]) -> set[frozenset[str]]:
    """Пары, цены которых нужны, чтобы считать поезд по этим концам."""
    o, d = ends
    pairs = {frozenset((o, s)) for s in stops} | {frozenset((s, d)) for s in stops} | {frozenset((o, d))}
    return {p for p in pairs if len(p) == 2}


def plan_pairs(routes: Iterable[tuple[str, ...]], known: set[frozenset[str]], distance: Distance,
               log: Callable[[str], None] = lambda m: None) -> list[Ends]:
    """Какие пары спросить у tutu, чтобы хватило на все поезда. known — уже спрошенные пары."""
    routes = sorted(set(routes), key=lambda r: (-len(r), r))
    direct: set[frozenset[str]] = set()
    for r in routes:
        for i, a in enumerate(r):
            direct.update(frozenset((a, b)) for b in r[i + 1:])
    by_stop: dict[str, set[int]] = defaultdict(set)
    for i, r in enumerate(routes):
        for s in r:
            by_stop[s].add(i)

    # Чем накрывается каждый поезд: свои концы есть всегда, поэтому решение существует.
    covers: dict[Ends, dict[int, set[frozenset[str]]]] = {}
    for ends in {tuple(sorted((r[0], r[-1]))) for r in routes if r[0] != r[-1]}:
        o, d = ends
        reach = {s for p in direct if o in p for s in p} & {s for p in direct if d in p for s in p}
        found = {}
        for i, r in enumerate(routes):
            # Свои концы годятся всегда, даже если линия петляет и проверка по расстояниям не проходит.
            if ends == tuple(sorted((r[0], r[-1]))) or (reach.issuperset(r) and encloses(ends, r, distance)):
                found[i] = needed(ends, r)
        covers[ends] = found

    left = {i for i, r in enumerate(routes) if r[0] != r[-1]}
    have = set(known)
    chosen: list[Ends] = []
    while left:
        best, score = None, None
        for ends, found in covers.items():
            mine = [i for i in found if i in left]
            if not mine:
                continue
            new = set().union(*(found[i] for i in mine)) - have
            value = len(mine) / (len(new) + 1)
            if score is None or value > score:
                best, score = ends, value
        if best is None:
            break
        done = [i for i in covers[best] if i in left]
        new = set().union(*(covers[best][i] for i in done)) - have
        chosen.extend(sorted(tuple(sorted(p)) for p in new))
        have |= new
        left -= set(done)
    log(f"маршрутов {len(routes)}, не накрыто {len(left)}, новых пар {len(chosen)}")
    return chosen


def orient(pairs: Iterable[Ends], routes: Iterable[tuple[str, ...]]) -> list[Ends]:
    """Развернуть пары так, как ходит больше поездов: поиск tutu отвечает только по ходу поезда."""
    pairs = list(pairs)
    wanted = {frozenset(p) for p in pairs}
    count: dict[Ends, int] = defaultdict(int)
    for r in routes:
        for i, a in enumerate(r):
            for b in r[i + 1:]:
                if frozenset((a, b)) in wanted:
                    count[(a, b)] += 1
    return [(b, a) if count[(b, a)] > count[(a, b)] else (a, b) for a, b in pairs]


class EndsPicker:
    """По каким концам считать цену поезда, исходя из уже собранных цен."""

    def __init__(self, table: FareTable, distance: Distance) -> None:
        self.distance = distance
        self.known: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        for cls, a, b in table.prices:
            self.known[cls][a].add(b)
            self.known[cls][b].add(a)
        self.cache: dict[tuple, Ends] = {}

    def pick(self, cls: str | None, stops: tuple[str, ...], own: Ends) -> Ends:
        """own, если по ним всё известно; иначе ближайшие друг к другу концы, накрывающие поезд; нет таких — own."""
        key = (cls, stops, own)
        if key not in self.cache:
            self.cache[key] = self._pick(self.known.get(cls or "", {}), stops, own)
        return self.cache[key]

    def _pick(self, known: dict[str, set[str]], stops: tuple[str, ...], own: Ends) -> Ends:
        inside = set(stops)

        def covers(end: str) -> bool:
            return inside <= known.get(end, set()) | {end}

        if covers(own[0]) and covers(own[1]):
            return own
        ends = [s for s in known if covers(s)]
        candidates = [(o, d) for o in ends for d in ends if o < d and d in known[o]]
        for o, d in sorted(candidates, key=lambda e: self.distance(*e)):
            if encloses((o, d), stops, self.distance):
                # O — со стороны первой остановки: так цену одной зоны ищут по ходу поезда.
                return (o, d) if self.distance(o, stops[0]) <= self.distance(o, stops[-1]) else (d, o)
        return own
