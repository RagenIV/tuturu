"""Узел целиком (Москва): станции из справочника направлений, остановки поездов — из расписаний станций.

Пилот открывал страницу каждого поезда, чтобы узнать его остановки. Для узла это тысячи страниц, но
они не нужны: в недельном расписании станции есть и отправления, и прибытия, поэтому остановки поезда —
это все станции, где он встретился, по порядку времени. Сверка на пилоте: у 649 поездов из 649 порядок
остановок совпал со страницей, все 8117 времён совпали до минуты. Лишними бывают только станции с
пометкой «закрыта»: поезд в их расписании есть, но не останавливается — такие станции не берём.

Страница нужна одна на пару концов маршрута: с неё берём перевозчика и станции, которых нет в справочнике.
"""

from __future__ import annotations

import html
import re
import sqlite3
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable, Iterable

from . import db as storage
from .crawl import STATION_API, TRAIN_PAGE
from .fetch import BlockedError, FetchError, Fetcher
from .parse import (
    EXCLUDED_TYPES, ParseError, StationDeparture, StationTimetable, TrainPage,
    parse_station_api, parse_train_page, trim_train_page,
)
from .timeline import AnchorError, absolute_times
from .weekly import WEEKLY_API, WEEKLY_MAX_AGE

DIRECTION_PAGE = "https://www.tutu.ru/{n:02d}.php"
MOSCOW_DIRECTIONS = range(1, 11)  # 11 (БМО) и 12 (МЦК) списка станций не содержат

_LINK = re.compile(r'station\.php\?nnst=(\d+)"[^>]*>\s*([^<]{2,80})')


def parse_direction(page: str) -> dict[str, str]:
    """Станции направления со страницы вида /01.php: код → название."""
    return {code: " ".join(html.unescape(name).split()) for code, name in _LINK.findall(page)}


def directory(fetcher: Fetcher) -> dict[str, str]:
    stations: dict[str, str] = {}
    for n in MOSCOW_DIRECTIONS:
        for code, name in parse_direction(fetcher.fetch(DIRECTION_PAGE.format(n=n))).items():
            stations.setdefault(code, name)
    return stations


def patiently(step: Callable, wait_hours: float, pause: float = 30 * 60, log: Callable[[str], None] = print):
    """Повторять шаг после капчи, пока не выйдет время ожидания. Капчу не обходим — просто ждём."""
    deadline = time.monotonic() + wait_hours * 3600
    while True:
        try:
            return step()
        except BlockedError as error:
            if time.monotonic() + pause > deadline:
                raise
            log(f"{datetime.now():%H:%M} {error}. Пауза {pause / 60:.0f} мин, потом продолжу.")
            time.sleep(pause)


def fetch_weekly(fetcher: Fetcher, codes: Iterable[str], wait_hours: float = 0,
                 log: Callable[[str], None] = print) -> dict[str, StationTimetable]:
    """Недельные расписания станций (API без даты)."""
    codes = list(codes)
    result: dict[str, StationTimetable] = {}
    for i, code in enumerate(codes, 1):
        try:
            text = patiently(lambda: fetcher.fetch(WEEKLY_API.format(code=code), method="POST",
                                                   max_age=WEEKLY_MAX_AGE), wait_hours, log=log)
            result[code] = parse_station_api(text)
        except BlockedError:
            raise
        except (FetchError, ParseError) as error:
            log(f"  ! станция {code}: {error}")
            continue
        if i % 10 == 0 or i == len(codes):
            log(f"  {i}/{len(codes)} {result[code].name}: поездов {len(result[code].departures)}; "
                f"запросов в сеть {fetcher.stats['network']}")
    return result


# ------------------------------------------------------------ поезда из расписаний станций

SWALLOW_SEAT = 7  # скоростные Ласточки возит другой перевозчик (ДОСС), даже по тем же концам маршрута
_CLOSED = re.compile(r"\([^)]*закрыт[аоы]?\b", re.I)


def is_closed(name: str) -> bool:
    return bool(_CLOSED.search(name))


@dataclass
class Route:
    """Поезд, собранный из недельных расписаний станций."""
    info: StationDeparture                  # номер, тип, концы маршрута; дни недели — у первой остановки
    stops: list[tuple[str, datetime]]       # по порядку; у конечной — прибытие

    @property
    def complete(self) -> bool:
        """Видны ли оба конца маршрута. Если нет — часть пути лежит за пределами скачанных станций."""
        return self.stops[0][0] == self.info.route_from_code and self.stops[-1][0] == self.info.route_to_code

    @property
    def group(self) -> tuple[frozenset[str], bool]:
        """Поезда одной группы возит один перевозчик (на пилоте проверено: 115 групп без исключений)."""
        return (frozenset((self.info.route_from_code, self.info.route_to_code)),
                self.info.type_code == SWALLOW_SEAT)

    @property
    def weekdays(self) -> tuple[int, ...]:
        """Дни недели отправления с первой остановки. У tutu день — сутки перевозок (с 03:00 до 03:00),
        поэтому для отправления после полуночи он сдвигается на следующий."""
        days = self.info.weekdays or tuple(range(1, 8))
        if self.stops[0][1].hour < 3:
            days = tuple(sorted(d % 7 + 1 for d in days))
        return days


def order_stops(seen: list[tuple[datetime, str]], origin: str, dest: str) -> list[tuple[str, datetime]]:
    """Остановки по времени. Ответ станции охватывает сутки с 03:00, поэтому у поезда, идущего через
    03:00, конец маршрута оказывается в начале списка — переносим его на следующие сутки."""
    seen = sorted(seen)
    if len(seen) > 1 and seen[0][1] != origin:
        gap, cut = max((seen[i][0] - seen[i - 1][0], i) for i in range(1, len(seen)))
        if gap > timedelta(hours=6) and (seen[cut][1] == origin or seen[cut - 1][1] == dest):
            seen = seen[cut:] + [(t + timedelta(days=1), code) for t, code in seen[:cut]]
    return [(code, t.replace(second=0, microsecond=0)) for t, code in seen]


def assemble(timetables: Iterable[StationTimetable]) -> dict[str, Route]:
    """Поезда из недельных расписаний станций: hash → Route."""
    seen: dict[str, list[tuple[datetime, str]]] = defaultdict(list)
    info: dict[str, dict[str, StationDeparture]] = defaultdict(dict)
    for timetable in timetables:
        if is_closed(timetable.name):
            continue
        for d in timetable.departures:
            if d.type_code not in EXCLUDED_TYPES:
                seen[d.train_hash].append((d.departure, timetable.code))
                info[d.train_hash][timetable.code] = d
    routes = {}
    for h, moments in seen.items():
        any_info = next(iter(info[h].values()))
        stops = order_stops(moments, any_info.route_from_code, any_info.route_to_code)
        routes[h] = Route(info[h][stops[0][0]], stops)
    return routes


def running_days(route: Route, limit: int = 3) -> list[date]:
    """Ближайшие даты, когда поезд ходит: на странице за другой день расписания нет."""
    start = route.stops[0][1].date()
    days = (start + timedelta(days=i) for i in range(7))
    return [day for day in days if day.isoweekday() in route.weekdays][:limit]


def fill_carriers(routes: dict[str, Route], carriers: dict[tuple, list[str]]) -> dict[tuple, list[str]]:
    """tutu не у всех поездов пишет перевозчика (например, у «Иволг» МЦД-3). Если все остальные поезда этого
    типа возит одна компания, берём её; если компаний несколько — оставляем неизвестным."""
    by_type: dict[int, set[tuple[str, ...]]] = defaultdict(set)
    for r in routes.values():
        if carriers.get(r.group):
            by_type[r.info.type_code].add(tuple(carriers[r.group]))
    filled = dict(carriers)
    for r in routes.values():
        same_type = by_type[r.info.type_code]
        if not filled.get(r.group) and len(same_type) == 1:
            filled[r.group] = list(next(iter(same_type)))
    return filled


def page_stops(page: TrainPage) -> list[tuple[str, str]]:
    """Остановки со страницы поезда: (код, 'ЧЧ:ММ')."""
    return [(s.station_code, s.times[-1]) for s in page.stops if s.stops]


@dataclass
class NodeCrawl:
    """Обход узла. Сеть — все поезда, которые останавливаются хотя бы на одной станции из core."""
    fetcher: Fetcher
    db: sqlite3.Connection
    core: list[str]
    wait_hours: float = 0
    log: Callable[[str], None] = print

    def run(self) -> dict[str, Route]:
        self.pages: dict[tuple, TrainPage] = {}
        self.names: dict[str, str] = {}
        timetables = self._timetables(self.core)
        core = set(self.core)
        while True:
            routes = {h: r for h, r in assemble(timetables.values()).items()
                      if any(code in core for code, _ in r.stops)}
            self._group_pages(routes)
            # Станции, которых нет в справочнике: концы маршрутов и остановки со страниц.
            wanted = {code for p in self.pages.values() for code, _ in page_stops(p)}
            for r in routes.values():
                wanted |= {r.info.route_from_code, r.info.route_to_code}
            missing = sorted(wanted - set(timetables))
            if not missing:
                return routes
            self.log(f"Поездов {len(routes)}; станций не из справочника: {len(missing)}")
            found = self._timetables(missing)
            if not found:
                return routes
            timetables |= found

    def _timetables(self, codes: list[str]) -> dict[str, StationTimetable]:
        found = fetch_weekly(self.fetcher, codes, self.wait_hours, self.log)
        for t in found.values():
            self.names[t.code] = t.name
        return found

    def _group_pages(self, routes: dict[str, Route]) -> None:
        """По одной странице поезда на группу: перевозчик и станции между концами маршрута."""
        longest: dict[tuple, str] = {}
        for h, r in routes.items():
            if r.group not in self.pages:
                best = longest.get(r.group)
                if best is None or len(r.stops) > len(routes[best].stops):
                    longest[r.group] = h
        self.log(f"Поездов {len(routes)}; страниц поездов нужно: {len(longest)}")
        for i, (group, h) in enumerate(longest.items(), 1):
            error = None
            for day in running_days(routes[h]):
                url = TRAIN_PAGE.format(hash=h, date=day.strftime("%d.%m.%Y"))
                try:
                    self.pages[group] = parse_train_page(patiently(
                        lambda: self.fetcher.fetch(url, trim=trim_train_page), self.wait_hours, log=self.log))
                    break
                except BlockedError:
                    raise
                except (FetchError, ParseError) as e:
                    error = e
            else:
                self.log(f"  ! поезд {routes[h].info.number} ({h}): {error}")
                continue
            if i % 20 == 0 or i == len(longest):
                self.log(f"  страница {i}/{len(longest)}; запросов в сеть {self.fetcher.stats['network']}")

    def probe(self, routes: dict[str, Route], days: list[date], min_trains: int = 20) -> int:
        """Поезда, которых недельное расписание ещё не знает (например, нового графика в декабре): спросить
        крупные конечные станции по датам и добавить незнакомые поезда без пометки об изменениях."""
        ends = Counter(code for r in routes.values() for code in (r.info.route_from_code, r.info.route_to_code))
        stations = sorted(code for code, n in ends.items() if n >= min_trains)
        self.log(f"Проверка по датам {', '.join(map(str, days))}: станций {len(stations)}")
        added = 0
        for code in stations:
            for day in days:
                url = STATION_API.format(code=code, date=day.isoformat())
                try:
                    timetable = parse_station_api(patiently(
                        lambda: self.fetcher.fetch(url, method="POST"), self.wait_hours, log=self.log))
                except BlockedError:
                    raise
                except (FetchError, ParseError) as error:
                    self.log(f"  ! станция {code} на {day}: {error}")
                    continue
                for d in timetable.departures:
                    if d.train_hash in routes or d.warning or d.type_code in EXCLUDED_TYPES:
                        continue
                    route = self._route_from_page(d, code)
                    if route:
                        routes[d.train_hash] = route
                        added += 1
                        self.log(f"  + {d.number} {d.route_from_name} → {d.route_to_name}, {timetable.name}, {day}")
        return added

    def _route_from_page(self, d: StationDeparture, code: str) -> Route | None:
        url = TRAIN_PAGE.format(hash=d.train_hash, date=d.departure.strftime("%d.%m.%Y"))
        try:
            page = parse_train_page(patiently(
                lambda: self.fetcher.fetch(url, trim=trim_train_page), self.wait_hours, log=self.log))
            times = absolute_times(page.stops, code, d.departure)
        except BlockedError:
            raise
        except (FetchError, ParseError, AnchorError) as error:
            self.log(f"  ! поезд {d.number} ({d.train_hash}): {error}")
            return None
        stops = [(s.station_code, (dep or arr).replace(second=0, microsecond=0))
                 for s, (arr, dep) in zip(page.stops, times) if dep or arr]
        route = Route(d, stops)
        self.pages.setdefault(route.group, page)
        return route

    def check_pages(self, routes: dict[str, Route]) -> list[str]:
        """Сверить собранные поезда со скачанными страницами: остановки и время."""
        problems = []
        for group, page in self.pages.items():
            same = [r for r in routes.values() if r.group == group]
            theirs = page_stops(page)
            if not any([(c, f"{t:%H:%M}") for c, t in r.stops] == theirs for r in same):
                best = max(same, key=lambda r: len(set(r.stops and [c for c, _ in r.stops]) & {c for c, _ in theirs}))
                mine = [c for c, _ in best.stops]
                name = lambda c: self.names.get(c, c)  # noqa: E731
                times = dict(theirs)
                problems.append(
                    f"{page.number} {page.origin_name} → {page.destination_name} (у нас {best.info.number}): "
                    f"нет {[name(c) for c, _ in theirs if c not in mine][:5]}, "
                    f"лишние {[name(c) for c in mine if c not in times][:5]}, другое время "
                    f"{[f'{name(c)} {t:%H:%M}≠{times[c]}' for c, t in best.stops if times.get(c, f'{t:%H:%M}') != f'{t:%H:%M}'][:5]}")
        return problems

    def save(self, routes: dict[str, Route]) -> dict[str, int]:
        carriers = fill_carriers(routes, {g: p.carriers for g, p in self.pages.items()})
        for page in self.pages.values():
            for stop in page.stops:
                self.db.execute(
                    "INSERT INTO stations (code, name, region) VALUES (?, ?, ?) ON CONFLICT(code) DO UPDATE"
                    " SET region = COALESCE(stations.region, excluded.region)",
                    (stop.station_code, stop.name, stop.region))
        for code, name in self.names.items():
            self.db.execute("INSERT INTO stations (code, name) VALUES (?, ?)"
                            " ON CONFLICT(code) DO UPDATE SET name = excluded.name", (code, name))
        stats = {"saved": 0, "incomplete": 0, "short": 0}
        storage.clear_regular_trains(self.db)
        for h, r in routes.items():
            if len(r.stops) < 2:
                stats["short"] += 1
                continue
            stats["incomplete"] += not r.complete
            storage.save_regular_train(self.db, r.info, carriers.get(r.group, []), r.stops, r.weekdays)
            stats["saved"] += 1
        self.db.commit()
        return stats
