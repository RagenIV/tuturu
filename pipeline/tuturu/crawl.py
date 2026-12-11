"""Обход сети: станция → поезда → их остановки → новые станции."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from collections import Counter
from datetime import date
from typing import Callable, Iterable

from . import db as storage
from .fetch import BlockedError, FetchError, Fetcher
from .parse import (
    EXCLUDED_TYPES,
    ParseError,
    StationDeparture,
    StationTimetable,
    TrainPage,
    parse_station_api,
    parse_train_page,
    trim_train_page,
)
from .timeline import AnchorError, absolute_times

STATION_API = (
    "https://www.tutu.ru/station.php/api/station"
    "?stationCode={code}&date={date}&directionCode=all"
)
TRAIN_PAGE = "https://www.tutu.ru/view.php?np={hash}&date={date}"


@dataclass
class Crawler:
    fetcher: Fetcher
    db: sqlite3.Connection
    service_date: date
    log: Callable[[str], None] = print
    stations_done: set[str] = field(default_factory=set)
    pages: dict[str, TrainPage] = field(default_factory=dict)  # hash → страница поезда
    errors: list[str] = field(default_factory=list)

    @property
    def date_key(self) -> str:
        return self.service_date.isoformat()

    def station(self, code: str) -> StationTimetable | None:
        """Скачать расписание станции (все направления) и сохранить его."""
        if code in self.stations_done:
            return None
        self.stations_done.add(code)
        url = STATION_API.format(code=code, date=self.date_key)
        try:
            timetable = parse_station_api(self.fetcher.fetch(url, method="POST"))
        except BlockedError:
            self.stations_done.discard(code)  # не скачали — при следующем запуске попробуем снова
            raise
        except (FetchError, ParseError) as error:
            self._error(f"станция {code}: {error}")
            return None
        storage.save_station_timetable(self.db, timetable, self.date_key)
        return timetable

    def train(self, departure: StationDeparture, station_code: str) -> TrainPage | None:
        """Скачать страницу поезда, привязать времена к датам и сохранить."""
        if departure.train_hash in self.pages or departure.type_code in EXCLUDED_TYPES:
            return None
        url = TRAIN_PAGE.format(
            hash=departure.train_hash, date=departure.departure.strftime("%d.%m.%Y")
        )
        try:
            page = parse_train_page(self.fetcher.fetch(url, trim=trim_train_page))
            times = absolute_times(page.stops, station_code, departure.departure)
        except BlockedError:
            raise
        except (FetchError, ParseError, AnchorError) as error:
            self._error(f"поезд {departure.number} ({departure.train_hash}): {error}")
            return None
        self.pages[departure.train_hash] = page
        storage.save_train(self.db, page, departure, storage.run_start(times), times)
        return page

    def ensure_template(self, departure: StationDeparture, station_code: str) -> str:
        """Страница поезда нужна один раз — как шаблон остановок (время по дням берём из API станций, runs.py)."""
        if departure.type_code in EXCLUDED_TYPES:
            return "skipped"
        if departure.train_hash in self.pages or storage.has_train(self.db, departure.train_hash):
            return "known"
        return "fetched" if self.train(departure, station_code) else "failed"

    def station_with_trains(self, code: str) -> None:
        timetable = self.station(code)
        if not timetable:
            return
        for departure in timetable.departures:
            self.train(departure, timetable.code)
        self.log(
            f"  {timetable.name} ({code}): отправлений {len(timetable.departures)}; "
            f"всего станций {len(self.stations_done)}, поездов {len(self.pages)}, "
            f"запросов в сеть {self.fetcher.stats['network']}"
        )

    def _error(self, message: str) -> None:
        self.errors.append(message)
        self.log(f"  ! {message}")


def crawl_corridor(crawler: Crawler, anchors: Iterable[str]) -> set[str]:
    """Пилотный обход коридора между опорными станциями.

    1. Берём все поезда опорных станций.
    2. Коридор — все станции поездов, которые останавливаются хотя бы на двух опорных.
    3. Скачиваем расписания всех станций коридора и их поезда. Дальше не расширяемся:
       станции ответвлений попадают в базу как остановки, но их расписания не качаем.
    """
    anchor_set = set(anchors)
    crawler.log("Шаг 1: опорные станции")
    for code in anchor_set:
        crawler.station_with_trains(code)

    corridor: set[str] = set()
    for page in crawler.pages.values():
        stopping = {s.station_code for s in page.stops if s.stops}
        if len(stopping & anchor_set) >= 2:
            corridor.update(s.station_code for s in page.stops)

    todo = sorted(corridor - crawler.stations_done)
    crawler.log(f"Шаг 2: станции коридора — {len(corridor)}, осталось скачать {len(todo)}")
    for code in todo:
        crawler.station_with_trains(code)
    return corridor


def crawl_day(crawler: Crawler, stations: Iterable[str]) -> Counter:
    """Расписания станций на день crawler.service_date и шаблоны новых поездов, которые в них встретились."""
    outcome: Counter = Counter()
    for code in stations:
        timetable = crawler.station(code)
        if not timetable:
            continue
        for departure in timetable.departures:
            outcome[crawler.ensure_template(departure, timetable.code)] += 1
        crawler.log(
            f"  {crawler.date_key} {timetable.name} ({code}): отправлений {len(timetable.departures)}; "
            f"{dict(outcome)}; запросов в сеть {crawler.fetcher.stats['network']}"
        )
    return outcome
