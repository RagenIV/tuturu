"""Обход расписаний «по неделе»: один запрос на станцию вместо запроса на каждый день.

API станции без даты отдаёт обычное расписание сразу на все дни недели: у каждого отправления есть дни
недели (`schedule`) и предупреждение вида «Изменения на 14-18, 21-25 декабря». Отсюда:

1. день без предупреждений считаем по недельному расписанию — сдвигаем время на нужную дату;
2. по дате спрашиваем только те дни, на которые tutu предупреждает об изменениях (или текст не разобран);
3. небольшую долю остальных дней всё равно спрашиваем по дате и сверяем с расчётом — так видно, если
   у tutu появятся поезда, о которых недельное расписание не предупреждает (например, разовые).

Результат пишется в station_departures так же, как при обходе по дням, — runs.py работает без изменений.
"""

from __future__ import annotations

import sqlite3
import statistics
import zlib
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Callable, Iterable

from . import db as storage
from .crawl import Crawler
from .fetch import BlockedError, FetchError, Fetcher
from .parse import ParseError, StationDeparture, StationTimetable, change_dates, parse_station_api
from .runs import transport_day

WEEKLY_API = "https://www.tutu.ru/station.php/api/station?stationCode={code}&directionCode=all"
# Ответ без даты зависит от «сегодня» у tutu, поэтому из кэша берём только свежий.
WEEKLY_MAX_AGE = 12 * 3600


def base_day(timetable: StationTimetable) -> date:
    """Транспортные сутки, на которые tutu построил недельный ответ («сегодня»)."""
    days = sorted(transport_day(d.departure) for d in timetable.departures)
    return days[len(days) // 2]


def runs_on(departure: StationDeparture, day: date) -> bool:
    """Ходит ли поезд в эти транспортные сутки по дням недели. Без списка дней — ежедневно."""
    return not departure.weekdays or day.isoweekday() in departure.weekdays


def regular_day(timetable: StationTimetable, base: date, day: date) -> StationTimetable:
    """Отправления станции в транспортные сутки day по недельному расписанию."""
    shift = timedelta(days=(day - base).days)
    return replace(
        timetable,
        departures=[replace(d, departure=d.departure + shift) for d in timetable.departures if runs_on(d, day)],
    )


def days_to_fetch(timetable: StationTimetable, base: date, days: Iterable[date]) -> tuple[set[date], list[str]]:
    """Дни, которые нужно спросить по дате, и тексты предупреждений, которые не удалось разобрать."""
    wanted = set(days)
    result: set[date] = set()
    unknown: list[str] = []
    for d in timetable.departures:
        dates = change_dates(d.warning, base)
        if dates is None:
            unknown.append(d.warning)
            return wanted, unknown  # не понимаем, что меняется, — спрашиваем каждый день
        result |= dates & wanted
    return result, unknown


def merge_regular(dated: StationTimetable, regular: StationTimetable) -> StationTimetable:
    """Обычное расписание дня: недельное, плюс поезда из ответа по дате, которых в недельном нет и у которых
    нет пометки об изменениях (так попадают поезда нового графика, если неделя снята на его стыке)."""
    known = {d.train_hash for d in regular.departures}
    extra = [d for d in dated.departures if d.train_hash not in known and not d.warning]
    return replace(regular, departures=regular.departures + extra)


def spot_check(code: str, day: date, share: float) -> bool:
    """Выбрать день для сверки. Детерминированно: повторный запуск выбирает те же дни и берёт их из кэша."""
    return zlib.crc32(f"{code}:{day.isoformat()}".encode()) % 10_000 < share * 10_000


def compare(expected: StationTimetable, actual: StationTimetable) -> tuple[set, set]:
    """Чем расчёт по неделе отличается от ответа по дате: (лишние, недостающие) пары (поезд, минута)."""
    key = lambda d: (d.train_hash, d.departure.replace(second=0).isoformat())  # noqa: E731
    mine = {key(d) for d in expected.departures}
    theirs = {key(d) for d in actual.departures}
    return mine - theirs, theirs - mine


@dataclass
class WeeklyCrawl:
    fetcher: Fetcher
    db: sqlite3.Connection
    days: list[date]
    check_share: float = 0.05
    # True — базовая неделя: изменения на даты не записываем, только обычное расписание (merge_regular).
    regular_only: bool = False
    log: Callable[[str], None] = print
    stats: Counter = field(default_factory=Counter)
    mismatches: list[str] = field(default_factory=list)

    def station(self, code: str) -> None:
        url = WEEKLY_API.format(code=code)
        try:
            weekly = parse_station_api(self.fetcher.fetch(url, method="POST", max_age=WEEKLY_MAX_AGE))
        except BlockedError:
            raise
        except (FetchError, ParseError) as error:
            self.stats["errors"] += 1
            self.log(f"  ! станция {code}: {error}")
            return
        self.stats["weekly"] += 1
        if not weekly.departures:
            for day in self.days:
                storage.save_station_timetable(self.db, weekly, day.isoformat())
            return
        base = base_day(weekly)
        changed, unknown = days_to_fetch(weekly, base, self.days)
        for text in unknown:
            self.log(f"  ? {weekly.name} ({code}): не разобрал «{text}» — спрашиваю каждый день")
        templates = Crawler(self.fetcher, self.db, base, log=self.log)
        for day in self.days:
            expected = regular_day(weekly, base, day)
            checking = day not in changed and spot_check(code, day, self.check_share)
            if day in changed or checking:
                actual = Crawler(self.fetcher, self.db, day, log=self.log).station(code)  # сохраняет сам
                if actual is None:
                    self.stats["errors"] += 1
                    continue
                self.stats["dated" if day in changed else "checked"] += 1
                if checking:
                    extra, missing = compare(expected, actual)
                    if extra or missing:
                        self.stats["check_mismatch"] += 1
                        self.mismatches.append(
                            f"{weekly.name} ({code}) {day}: лишних {len(extra)}, недостающих {len(missing)}")
                if self.regular_only:
                    actual = merge_regular(actual, expected)
                    storage.save_station_timetable(self.db, actual, day.isoformat())
                departures = actual.departures
            else:
                storage.save_station_timetable(self.db, expected, day.isoformat())
                self.stats["computed"] += 1
                departures = expected.departures
            for d in departures:
                self.stats["templates_" + templates.ensure_template(d, code)] += 1
        self.log(f"  {weekly.name} ({code}): база {base}, по дате {len(changed)} дн.; {self.summary()}")

    def summary(self) -> str:
        s = self.stats
        return (f"недель {s['weekly']}, дней по расчёту {s['computed']}, по дате {s['dated']}, "
                f"сверено {s['checked']} (расхождений {s['check_mismatch']}), новых поездов {s['templates_fetched']}; "
                f"запросов в сеть {self.fetcher.stats['network']}")
