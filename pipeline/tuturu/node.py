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
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, tzinfo
from typing import Callable, Iterable

from . import db as storage
from .crawl import STATION_API, TRAIN_PAGE
from .fetch import BlockedError, FetchError, Fetcher
from .parse import (
    EXCLUDED_TYPES, ParseError, StationDeparture, StationTimetable, TrainPage,
    parse_station_api, parse_train_page, trim_train_page,
)
from .timeline import AnchorError
from .weekly import WEEKLY_API, WEEKLY_MAX_AGE

NO_PAGE_DAYS = 3  # сколько дней не просить снова страницу поезда, которая не открылась (обычно HTTP 404)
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
                 log: Callable[[str], None] = print, max_age: float = WEEKLY_MAX_AGE) -> dict[str, StationTimetable]:
    """Недельные расписания станций (API без даты)."""
    codes = list(codes)
    result: dict[str, StationTimetable] = {}
    for i, code in enumerate(codes, 1):
        try:
            text = patiently(lambda: fetcher.fetch(WEEKLY_API.format(code=code), method="POST",
                                                   max_age=max_age), wait_hours, log=log)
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


def overlapping(routes: dict[str, Route]) -> set[str]:
    """Поезда, у которых часть остановок могла достаться другой записи. Один поезд бывает у tutu в нескольких
    вариантах с тем же номером (Калининград — Светлогорск и Зеленоградск — Светлогорск), а станция показывает
    только один из них. Признак: тот же номер, общий день недели и общая станция почти в то же время (номера
    повторяются по стране, поэтому одного номера мало)."""
    by_number: dict[str, list[str]] = defaultdict(list)
    for h, r in routes.items():
        for number in r.info.number.split("/"):
            by_number[number].append(h)
    found = set()
    for same in by_number.values():
        for i, a in enumerate(same):
            for b in same[i + 1:]:
                x, y = routes[a], routes[b]
                if not set(x.weekdays) & set(y.weekdays):
                    continue
                times = dict(x.stops)
                if any(code in times and abs(times[code] - t) <= timedelta(minutes=30) for code, t in y.stops):
                    found |= {a, b}
    return found


def drop_nested(routes: dict[str, Route], suspects: set[str]) -> dict[str, Route]:
    """Убрать варианты, которые целиком входят в другой поезд с тем же номером: те же остановки в то же время."""
    nested = set()
    order = sorted(suspects & set(routes), key=lambda h: (-len(routes[h].stops), h))
    for i, big in enumerate(order):
        if big in nested:
            continue
        stops, numbers = set(routes[big].stops), set(routes[big].info.number.split("/"))
        for small in order[i + 1:]:
            r = routes[small]
            if (small not in nested and numbers & set(r.info.number.split("/")) and set(r.stops) <= stops
                    and set(r.weekdays) <= set(routes[big].weekdays)):
                nested.add(small)
    return {h: r for h, r in routes.items() if h not in nested}


def city_stations(routes: dict[str, Route], real: set[str]) -> set[str]:
    """«Станции», которые на самом деле город целиком («Калининград» рядом с «Калининград Пасс Южный»): каждый поезд
    стоит там в ту же минуту, что и на настоящей станции. real — станции, которые видели на страницах поездов."""
    total: Counter = Counter()
    doubled: Counter = Counter()
    for r in routes.values():
        at = defaultdict(set)
        for code, t in r.stops:
            at[t].add(code)
        for code, t in r.stops:
            if code not in real:
                total[code] += 1
                doubled[code] += bool(at[t] & real)
    return {code for code, n in total.items() if doubled[code] >= 0.9 * n}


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


def align_day(timetable: StationTimetable, base: date) -> StationTimetable:
    """Перенести недельное расписание на сутки base. В ответе стоит дата запроса, а обход страны идёт несколько
    дней: без переноса остановки одного поезда разошлись бы по разным датам."""
    if not timetable.departures:
        return timetable
    # Сутки ответа — с 03:00; редкие отправления чуть раньше трёх не должны сдвинуть всю станцию.
    days = Counter((d.departure - timedelta(hours=3)).date() for d in timetable.departures)
    shift = timedelta(days=(base - days.most_common(1)[0][0]).days)
    return replace(timetable, departures=[replace(d, departure=d.departure + shift) for d in timetable.departures])


def page_times(page: TrainPage, anchor: str, moment: datetime, zones: dict[str, tzinfo]) -> list[tuple[str, datetime]]:
    """Остановки со страницы поезда с полными датами, отсчитанными от известного отправления со станции anchor.
    На странице — местное время каждой станции; zones — часовые пояса станций."""
    stops = [(s.station_code, s.times[-1]) for s in page.stops if s.times]
    near = [i for i, (code, _) in enumerate(stops) if code == anchor]
    if not near:
        raise AnchorError(f"станции {anchor} нет среди остановок поезда")

    def at(i: int, reference: datetime, nearest: bool = False, back: bool = False) -> datetime:
        """Время остановки i: ближайшее к reference, первое не раньше или последнее не позже него."""
        hh, mm = map(int, stops[i][1].split(":"))
        zone = zones.get(stops[i][0], moment.tzinfo)
        local = reference.astimezone(zone).replace(hour=hh, minute=mm, second=0, microsecond=0)
        days = [local + timedelta(days=d) for d in (-1, 0, 1)]
        if nearest:
            return min(days, key=lambda t: abs(t - reference))
        return max(t for t in days if t <= reference) if back else min(t for t in days if t >= reference)

    start = min(near, key=lambda i: abs(at(i, moment, nearest=True) - moment))
    result = {start: at(start, moment, nearest=True)}
    for i in range(start + 1, len(stops)):
        result[i] = at(i, result[i - 1])
    for i in range(start - 1, -1, -1):
        result[i] = at(i, result[i + 1], back=True)
    return [(stops[i][0], result[i]) for i in range(len(stops))]


@dataclass
class NodeCrawl:
    """Обход узла. Сеть — все поезда, которые останавливаются хотя бы на одной станции из core.

    С expand=True сеть не ограничена: найденные станции тоже дают новые поезда, и обход идёт, пока есть куда.
    """
    fetcher: Fetcher
    db: sqlite3.Connection
    core: list[str]
    wait_hours: float = 0
    log: Callable[[str], None] = print
    expand: bool = False
    base: date | None = None                # к каким суткам приводить расписания, скачанные в разные дни
    weekly_age: float = WEEKLY_MAX_AGE      # насколько старым расписаниям станций из кэша верить, секунд

    def run(self) -> dict[str, Route]:
        self.pages: dict[tuple, TrainPage] = {}
        self.names: dict[str, str] = {}
        self.own_pages: dict[str, TrainPage | None] = {}  # страницы поездов, чьи остановки берём с них (_refine)
        self.zones: dict[str, tzinfo] = {}
        self.no_page = self._failed_pages()  # поезда, чья страница не открылась: снова не просим
        unknown: set[str] = set()           # станции, расписание которых tutu не отдаёт
        timetables = self._timetables(self.core)
        core = set(self.core)
        while True:
            routes = {h: r for h, r in assemble(timetables.values()).items()
                      if self.expand or any(code in core for code, _ in r.stops)}
            self._group_pages(routes)
            # Станции, которых нет в справочнике: концы маршрутов и остановки со страниц.
            wanted = {code for p in self.pages.values() for code, _ in page_stops(p)}
            for r in routes.values():
                wanted |= {r.info.route_from_code, r.info.route_to_code}
            missing = sorted(wanted - set(timetables) - unknown)
            if not missing and self.expand:
                routes = self._refine(routes, wanted)
                missing = sorted({code for r in routes.values() for code, _ in r.stops}
                                 - set(timetables) - unknown)
            if not missing:
                return routes
            self.log(f"Поездов {len(routes)}; станций не из справочника: {len(missing)}")
            found = self._timetables(missing)
            unknown |= set(missing) - set(found)
            timetables |= found

    def _timetables(self, codes: list[str]) -> dict[str, StationTimetable]:
        found = fetch_weekly(self.fetcher, codes, self.wait_hours, self.log, self.weekly_age)
        if self.base:
            found = {code: align_day(t, self.base) for code, t in found.items()}
        for t in found.values():
            self.names[t.code] = t.name
            if t.departures:
                self.zones[t.code] = t.departures[0].departure.tzinfo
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
            page = None if h in self.no_page else self._cached_page(h) or self._fetch_page(routes[h])
            if page:
                self.pages[group] = page
            else:
                self.no_page.add(h)
            if i % 20 == 0 or i == len(longest):
                self.log(f"  страница {i}/{len(longest)}; запросов в сеть {self.fetcher.stats['network']}")

    def _refine(self, routes: dict[str, Route], real: set[str]) -> dict[str, Route]:
        """Исправить то, что по расписаниям станций не собрать: убрать города-«станции», а остановки поездов,
        разбитых на варианты или без конца маршрута, взять со страниц этих поездов."""
        cities = city_stations(routes, real)
        if cities:
            self.log(f"Город вместо станции: {', '.join(sorted(self.names.get(c, c) for c in cities))}")
        routes = {h: replace(r, stops=[s for s in r.stops if s[0] not in cities]) for h, r in routes.items()}
        routes = {h: r for h, r in routes.items() if r.stops}
        suspects = overlapping(routes) | {h for h, r in routes.items() if not r.complete}
        self.log(f"Поездов, которым нужна своя страница: {len(suspects)}")
        for i, h in enumerate(sorted(suspects), 1):
            route = routes[h]
            if h not in self.own_pages:
                self.own_pages[h] = (None if h in self.no_page
                                     else self._cached_page(h) or self._fetch_page(route))
            if self.own_pages[h]:
                try:
                    routes[h] = replace(route, stops=page_times(self.own_pages[h], *route.stops[0], self.zones))
                except AnchorError as error:
                    self.log(f"  ! поезд {route.info.number} ({h}): {error}")
            if i % 50 == 0 or i == len(suspects):
                self.log(f"  своя страница {i}/{len(suspects)}; запросов в сеть {self.fetcher.stats['network']}")
        return drop_nested(routes, suspects)

    def _fetch_page(self, route: Route) -> TrainPage | None:
        """Страница поезда на ближайший день, когда он ходит."""
        error = None
        for day in running_days(route):
            url = TRAIN_PAGE.format(hash=route.info.train_hash, date=day.strftime("%d.%m.%Y"))
            try:
                return parse_train_page(patiently(
                    lambda: self.fetcher.fetch(url, trim=trim_train_page), self.wait_hours, log=self.log))
            except BlockedError:
                raise
            except (FetchError, ParseError) as e:
                error = e
        self.log(f"  ! поезд {route.info.number} ({route.info.train_hash}): {error}")
        self.fetcher.db.execute("INSERT OR REPLACE INTO failed_pages VALUES (?, ?)",
                                (route.info.train_hash, time.time()))
        self.fetcher.db.commit()
        return None

    def _failed_pages(self) -> set[str]:
        """Страницы, которые не открылись за последние дни: после перезапуска обхода не тратим на них запросы."""
        db = self.fetcher.db
        db.execute("CREATE TABLE IF NOT EXISTS failed_pages (train_hash TEXT PRIMARY KEY, failed_at REAL)")
        rows = db.execute("SELECT train_hash FROM failed_pages WHERE failed_at > ?",
                          (time.time() - NO_PAGE_DAYS * 86400,))
        return {h for (h,) in rows}

    def _cached_page(self, train_hash: str) -> TrainPage | None:
        """Страница поезда, скачанная раньше на любую дату: перевозчик и остановки от даты не зависят."""
        for text in self.fetcher.cached(TRAIN_PAGE.split("{hash}")[0] + f"{train_hash}&"):
            try:
                return parse_train_page(text)
            except ParseError:
                continue
        return None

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
            stops = page_times(page, code, d.departure, self.zones)
        except BlockedError:
            raise
        except (FetchError, ParseError, AnchorError) as error:
            self.log(f"  ! поезд {d.number} ({d.train_hash}): {error}")
            return None
        route = Route(d, stops)
        self.pages.setdefault(route.group, page)
        return route

    def check_pages(self, routes: dict[str, Route]) -> list[str]:
        """Сверить собранные поезда со скачанными страницами: остановки и время."""
        problems = []
        whole: dict[str, list[tuple]] = defaultdict(list)
        for r in routes.values():
            whole[r.info.number].append((r.group, {(c, f"{t:%H:%M}") for c, t in r.stops}))
        for group, page in self.pages.items():
            same = [r for r in routes.values() if r.group == group]
            theirs = page_stops(page)
            if not same or any(g != group and set(theirs) <= stops for g, stops in whole[page.number]):
                continue  # вариант маршрута целиком вошёл в другой поезд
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
