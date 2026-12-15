"""Сопоставление станций tutu со станциями OpenStreetMap: координаты для каждой станции.

Идея:
1. Нормализуем названия с обеих сторон и получаем для станции tutu список кандидатов из OSM.
2. «Якоря» — станции, у которых ровно один кандидат. Якорь проверяем соседями:
   если он далеко от остальных станций линии, это однофамилец, якорь снимаем.
3. Остальные станции итеративно: среди кандидатов выбираем ближайшего к уже найденным
   соседям по линии (соседи — станции, идущие подряд в расписаниях поездов).
4. Станции без кандидатов ставим на линию между найденными соседями (интерполяция),
   помечая координаты как приблизительные.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass

# ------------------------------------------------------------------ названия

_PREFIXES = re.compile(
    r"^(?:о\s*п|оп|ост\s*пункт|остановочный\s*пункт|пл|платф|платформа|ст|станция|рзд|разъезд|"
    r"п\s*п|путевой\s*пост|блокпост)\s+"
)
_KM = re.compile(r"\b(\d+)\s*(?:-?\s*й)?\s*км\b")
_NOTE = re.compile(r"по\s*треб|закрыт|тех\s*стоянк|тех$|боковые\s*пути|временно")
_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5"}
_NEW = re.compile(r" нов(ый|ая|ое|ые)$")
_PASSENGER = re.compile(r"\s+пасс(?:ажирск\w+)?$")
_TRAILING_NUMBER = re.compile(r"\s+\d+$")

# Названия, которые на tutu и в OSM расходятся не по правилам (в основном вокзалы Москвы).
# Ключ — нормализованное название tutu, значение — нормализованные названия в OSM.
ALIASES = {
    "москва ленинградская": {"москва пассажирская", "москва октябрьская"},
    "москва белорусская": {"москва пассажирская смоленская"},
    "москва курская": {"москва пассажирская курская"},
    "москва ярославская": {"москва пассажирская ярославская"},
    "москва казанская": {"москва пассажирская казанская"},
    "москва киевская": {"москва пассажирская киевская"},
    "москва павелецкая": {"москва пассажирская павелецкая"},
    "москва савеловская": {"москва бутырская", "москва савеловская"},
    "москва рижская": {"москва рижская"},
    "москва вк восточный": {"восточный вокзал"},
}


def _clean(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[\"'«»().,№]", " ", text)
    text = re.sub(r"[-–—/]", " ", text)
    words = [_ROMAN.get(w, w) for w in text.split()]
    words = ["имени" if w == "им" else w for w in words]
    text = " ".join(words)
    text = _KM.sub(lambda m: f"{m.group(1)} км", text)
    for _ in range(2):  # «о.п. пл. 284 км» и подобное
        text = _PREFIXES.sub("", text)
    return text.strip()


def name_variants(name: str) -> set[str]:
    """Варианты нормализованного названия: основное, содержимое скобок, «N км» из названия."""
    variants: set[str] = set()
    outside = re.sub(r"\([^)]*\)", " ", name)
    for part in [outside, *re.findall(r"\(([^)]*)\)", name)]:
        if _NOTE.search(part.lower()):
            continue
        cleaned = _clean(part)
        if cleaned:
            variants.add(cleaned)
    for km in _KM.finditer(_clean(name)):
        variants.add(f"{km.group(1)} км")
    # «Чудово-1 (Московское)» → ещё и «чудово московское».
    base = _TRAILING_NUMBER.sub("", _clean(outside))
    for inside in re.findall(r"\(([^)]*)\)", name):
        extra = _clean(inside)
        if base and extra and not _NOTE.search(inside.lower()) and not _KM.search(extra):
            variants.add(f"{base} {extra}")
    for variant in list(variants):
        variants |= ALIASES.get(variant, set())
    return variants


def tokens_match(a: str, b: str) -> bool:
    """Слова совпадают, если одно — сокращение другого: «главн» ~ «главный», «моск» ~ «московское»."""
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 4 and long_.startswith(short)


def names_match(a: str, b: str) -> bool:
    ta, tb = a.split(), b.split()
    return len(ta) == len(tb) and all(tokens_match(x, y) for x, y in zip(ta, tb))


# --------------------------------------------------------------- геометрия

def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


# ----------------------------------------------------------- сопоставление

@dataclass
class Match:
    code: str
    lat: float
    lon: float
    method: str  # unique | neighbors | interpolated
    osm_id: int | None = None
    osm_name: str | None = None


class OsmIndex:
    def __init__(self, osm_stations: list[dict]):
        self.stations = osm_stations
        self.by_variant: dict[str, list[int]] = defaultdict(list)
        self.by_first_token: dict[str, set[str]] = defaultdict(set)
        for i, station in enumerate(osm_stations):
            names = {station.get(k) for k in ("name", "name:ru", "official_name", "alt_name", "old_name", "short_name")}
            variants: set[str] = set()
            for name in filter(None, names):
                for single in name.split(";"):
                    variants |= name_variants(single)
            for variant in variants:
                self.by_variant[variant].append(i)
                self.by_first_token[variant.split()[0][:4]].add(variant)

    def candidates(self, tutu_name: str) -> list[int]:
        variants = name_variants(tutu_name)
        # «Петрозаводск-Пасс» в OSM — просто «Петрозаводск»; пробуем, только если полного названия нет.
        # Только точное совпадение: иначе «Минск» нашёлся бы как московская «Минская».
        short = {_PASSENGER.sub("", v) for v in variants} - variants
        return self._find(variants) or sorted({i for v in short for i in self.by_variant.get(v, ())})

    def similar(self, tutu_name: str) -> list[int]:
        """Все похожие станции, даже если есть точный тёзка; «Славск-Новый» — это и «Славск» в OSM."""
        variants = name_variants(tutu_name)
        variants |= {short for v in variants for short in (_PASSENGER.sub("", v), _NEW.sub("", v)) if short}
        return sorted({i for v in variants for other in self.by_first_token.get(v.split()[0][:4], ())
                       if names_match(v, other) for i in self.by_variant[other]})

    def _find(self, variants: set[str]) -> list[int]:
        found: set[int] = set()
        for variant in variants:
            exact = self.by_variant.get(variant)
            if exact:
                found.update(exact)
                continue
            for other in self.by_first_token.get(variant.split()[0][:4], ()):
                if names_match(variant, other):
                    found.update(self.by_variant[other])
        return sorted(found)


def match_stations(
    tutu_names: dict[str, str],
    adjacency: dict[str, set[str]],
    osm_stations: list[dict],
    max_neighbor_km: float = 25.0,
    reach_km: dict[tuple[str, str], float] | None = None,
) -> dict[str, Match]:
    """Вернуть координаты для станций tutu. adjacency — соседи по линии (в обе стороны).
    reach_km — сколько поезд может проехать между соседями за время по расписанию: у экспрессов соседние
    остановки бывают в 100 км друг от друга, и это не однофамильцы."""
    reach_km = reach_km or {}

    def plausible(code: str, lat: float, lon: float) -> bool:
        """Расстояния до соседей по линии согласуются со временем в пути."""
        near = [(n, distance_km(lat, lon, result[n].lat, result[n].lon))
                for n in adjacency.get(code, ()) if n in result and n != code]
        limits = [(km, reach_km.get((code, n)) or reach_km.get((n, code)) or 0) for n, km in near]
        return bool(limits) and all(0.2 * limit <= km <= limit for km, limit in limits)

    index = OsmIndex(osm_stations)
    candidates = {code: index.candidates(name) for code, name in tutu_names.items()}
    result: dict[str, Match] = {}

    def place(code: str, i: int, method: str) -> None:
        s = osm_stations[i]
        result[code] = Match(code, s["lat"], s["lon"], method, s["osm_id"], s.get("name"))

    def preferred(cands: list[int]) -> int:
        # Точка самой станции или платформы лучше «точки остановки» конкретного пути.
        return min(cands, key=lambda i: osm_stations[i].get("railway") == "stop")

    for code, cands in candidates.items():
        if cands and _spread_km(osm_stations, cands) <= 3.0:  # все точки — одно место
            place(code, preferred(cands), "unique")

    # Снимаем якоря-однофамильцев: далеко от всех найденных соседей в радиусе двух шагов.
    for code in list(result):
        near = [result[n] for n in _within_hops(adjacency, code, 2) if n in result and n != code]
        if len(near) >= 2:
            closest = min(distance_km(result[code].lat, result[code].lon, m.lat, m.lon) for m in near)
            if closest > 2 * max_neighbor_km and not plausible(code, result[code].lat, result[code].lon):
                del result[code]

    def choose_near_neighbors() -> None:
        """Итеративно выбираем среди кандидатов ближайшего к найденным соседям."""
        changed = True
        while changed:
            changed = False
            for code, cands in candidates.items():
                if code in result or not cands:
                    continue
                near = [result[n] for n in _within_hops(adjacency, code, 2) if n in result]
                if not near:
                    continue
                best = min(
                    cands,
                    key=lambda i: min(
                        distance_km(osm_stations[i]["lat"], osm_stations[i]["lon"], m.lat, m.lon)
                        for m in near
                    ),
                )
                gap = min(
                    distance_km(osm_stations[best]["lat"], osm_stations[best]["lon"], m.lat, m.lon)
                    for m in near
                )
                if gap <= max_neighbor_km or plausible(code, osm_stations[best]["lat"], osm_stations[best]["lon"]):
                    same_place = [i for i in cands if distance_km(
                        osm_stations[i]["lat"], osm_stations[i]["lon"],
                        osm_stations[best]["lat"], osm_stations[best]["lon"]) <= 3.0]
                    place(code, preferred(same_place), "neighbors")
                    changed = True

    choose_near_neighbors()
    # Точный тёзка на другом конце страны закрывает похожее название рядом — пробуем и похожие, но только возле соседей.
    for code, name in tutu_names.items():
        if code not in result:
            candidates[code] = index.similar(name)
    choose_near_neighbors()

    # Однофамильцев выбирали, когда была найдена лишь часть соседей, — перепроверяем по всем: место должно быть
    # рядом с двумя ближайшими соседями по линии, а не с одним («Пионерская» у Одинцова — и она же в метро).
    for _ in range(5):
        moved = False
        for code, match in list(result.items()):
            if match.method != "neighbors":
                continue
            near = [result[n] for n in adjacency.get(code, ()) if n in result and n != code]
            if len(near) < 2:
                continue

            def off_line(i: int) -> float:
                s = osm_stations[i]
                return sum(sorted(distance_km(s["lat"], s["lon"], m.lat, m.lon) for m in near)[:2])

            cands = candidates[code]
            best = min(cands, key=off_line)
            s = osm_stations[best]
            if distance_km(s["lat"], s["lon"], match.lat, match.lon) > 3.0:
                place(code, preferred([i for i in cands if distance_km(
                    osm_stations[i]["lat"], osm_stations[i]["lon"], s["lat"], s["lon"]) <= 3.0]), "neighbors")
                moved = True
        if not moved:
            break

    interpolate(result, tutu_names, adjacency, max_neighbor_km)
    return result


def interpolate(result: dict[str, Match], codes, adjacency: dict[str, set[str]], max_neighbor_km: float = 25.0) -> None:
    """Станции без координат — в середину между найденными соседями по линии (если те рядом друг с другом)."""
    changed = True
    while changed:
        changed = False
        for code in codes:
            if code in result:
                continue
            near = [result[n] for n in adjacency.get(code, ()) if n in result]
            spread = max(
                (distance_km(a.lat, a.lon, b.lat, b.lon) for a in near for b in near), default=0
            )
            if len(near) >= 2 and spread <= 2 * max_neighbor_km:
                lat = sum(m.lat for m in near) / len(near)
                lon = sum(m.lon for m in near) / len(near)
                result[code] = Match(code, lat, lon, "interpolated")
                changed = True
    # Несколько безымянных подряд («2224 км», «2236 км»): равномерно по линии между известными концами.
    for code in codes:
        if code in result or len(adjacency.get(code, ())) != 2:
            continue
        chain, ends = [code], []
        for start in adjacency[code]:
            prev, cur, part = code, start, []
            while cur not in result and len(adjacency.get(cur, ())) == 2 and cur not in chain and len(part) < 10:
                part.append(cur)
                prev, cur = cur, next(n for n in adjacency[cur] if n != prev)
            if cur not in result:
                break
            ends.append(result[cur])
            chain = (part[::-1] + chain) if not ends[1:] else chain + part
        if len(ends) != 2:
            continue
        a, b = ends
        if distance_km(a.lat, a.lon, b.lat, b.lon) > (len(chain) + 1) * max_neighbor_km:
            continue
        for k, c in enumerate(chain, 1):
            t = k / (len(chain) + 1)
            result[c] = Match(c, a.lat + (b.lat - a.lat) * t, a.lon + (b.lon - a.lon) * t, "interpolated")


def misplaced(matches: dict[str, Match], trains: list[list[tuple[str, float]]], max_speed: float) -> list[str]:
    """Станции, куда поезд не успел бы доехать: однофамильцы, которых не с кем было сверить, потому что
    у соседей нет координат. trains — остановки поездов с минутами. Сравниваем соседние остановки с известными
    местами, снимаем самую противоречивую станцию и повторяем."""
    pairs: dict[tuple[str, str], float] = {}
    for stops in trains:
        known = [(c, t) for c, t in stops if c in matches]
        for (a, ta), (b, tb) in zip(known, known[1:]):
            if a != b:
                pairs[(a, b)] = min(pairs.get((a, b), math.inf), tb - ta)
    graph: dict[str, set[str]] = defaultdict(set)
    for a, b in pairs:
        graph[a].add(b)
        graph[b].add(a)

    def remoteness(code: str) -> float:
        """Насколько станция далеко от остальной линии: медиана расстояний до станций в 4 шагах. Из двух
        концов невозможного перегона снимаем того, кто дальше от своих: однофамилец за тысячи километров."""
        km = sorted(distance_km(matches[code].lat, matches[code].lon, matches[n].lat, matches[n].lon)
                    for n in _within_hops(graph, code, 4) if n not in dropped)
        return km[(len(km) - 1) // 2] if km else 0.0

    dropped: list[str] = []
    while True:
        bad: dict[str, int] = defaultdict(int)
        total: dict[str, int] = defaultdict(int)
        for (a, b), minutes in pairs.items():
            if a in dropped or b in dropped:
                continue
            km = distance_km(matches[a].lat, matches[a].lon, matches[b].lat, matches[b].lon)
            wrong = km > 3 and km > max(minutes, 1) / 60 * max_speed
            for code in (a, b):
                total[code] += 1
                bad[code] += wrong
        # Из станций с невозможными перегонами — самую далёкую от своей линии.
        worst = max((c for c in bad if bad[c]), key=lambda c: (remoteness(c), bad[c] / total[c]), default=None)
        if worst is None:
            return dropped
        dropped.append(worst)


def _within_hops(adjacency: dict[str, set[str]], start: str, hops: int) -> set[str]:
    seen, frontier = {start}, {start}
    for _ in range(hops):
        frontier = {n for f in frontier for n in adjacency.get(f, ())} - seen
        seen |= frontier
    return seen - {start}


def _spread_km(osm_stations: list[dict], ids: list[int]) -> float:
    points = [(osm_stations[i]["lat"], osm_stations[i]["lon"]) for i in ids]
    return max((distance_km(*a, *b) for a in points for b in points), default=0.0)
