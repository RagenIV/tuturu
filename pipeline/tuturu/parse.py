"""Разбор ответов tutu.ru: JSON-API станции и HTML-страница поезда (view.php)."""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

# Коды типов поездов из перечисления на фронтенде tutu (station.php).
TRAIN_TYPES = {
    0: "UNKNOWN", 1: "SIMPLE", 2: "SPUTNIK", 3: "CONCEPT", 4: "EXPRESS",
    5: "AEROEXPRESS", 6: "REGIONEXPRESS", 7: "SWALLOW", 8: "SWALLOWBLUE",
    9: "DISTANT", 10: "STANDARDPLUS", 11: "FIRMEXPRESS", 12: "COMFORT",
    13: "ACCELERATED", 14: "DISTANTEXPRESS", 15: "SUBURBANSWALLOW",
    16: "SIMPLEPATCH1", 17: "SIMPLEPATCH2", 18: "IVOLGA",
    19: "IVOLGASIXCARRIAGES", 20: "IVOLGASEVENCARRIAGES",
    21: "SIMPLESIXCARRIAGES", 22: "COMFORTSPB", 23: "RETROSELIGER",
    24: "SWALLOWFINIST",
}
EXCLUDED_TYPES = {5}  # Аэроэкспресс — решено не учитывать


class ParseError(ValueError):
    """Ответ tutu не похож на ожидаемый: вёрстка или формат могли измениться."""


# ---------------------------------------------------------------- станция (JSON)

@dataclass
class StationDeparture:
    train_hash: str
    number: str
    type_code: int
    type_name: str
    departure: datetime  # с часовым поясом станции
    route_from_code: str
    route_from_name: str
    route_to_code: str
    route_to_name: str
    weekdays: tuple[int, ...]  # 1 = пн … 7 = вс
    warning: str = ""  # «Изменения на 14-18, 21-25 декабря» и т. п.


@dataclass
class StationTimetable:
    code: str
    name: str
    tz_region: int
    directions: list[tuple[str, str]]
    departures: list[StationDeparture] = field(default_factory=list)


def parse_station_api(text: str) -> StationTimetable:
    """Ответ POST /station.php/api/station?stationCode=…&date=…&directionCode=…"""
    try:
        data = json.loads(text)
        station = data["station"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise ParseError(f"не похоже на ответ API станции: {text[:200]!r}") from error

    result = StationTimetable(
        code=str(station["code"]),
        name=station["name"],
        tz_region=int(data.get("timezoneRegionCode") or 0),
        directions=[(d["code"], d["name"]) for d in data.get("directions") or []],
    )
    for item in data.get("timetable") or []:
        train = item.get("train")
        if not train or not train.get("hash"):
            continue
        route = train.get("route") or {}
        start = route.get("departure") or {}
        end = route.get("arrival") or {}
        result.departures.append(
            StationDeparture(
                train_hash=train["hash"],
                number=train.get("number", ""),
                type_code=int(train.get("type") or 0),
                type_name=train.get("name", ""),
                departure=datetime.fromisoformat(item["departureDateTime"]),
                route_from_code=str(start.get("code", "")),
                route_from_name=start.get("name", ""),
                route_to_code=str(end.get("code", "")),
                route_to_name=end.get("name", ""),
                weekdays=tuple(item.get("schedule") or ()),
                warning=((item.get("warning") or {}).get("text") or "").strip(),
            )
        )
    return result


_MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}


def change_dates(text: str, base: date) -> set[date] | None:
    """Даты из предупреждения tutu: «Изменения на 12-13, 19-20 декабря», «Изменения на 30 декабря - 3 января»,
    «Изменения в ночь с 15 на 16 декабря». Пустой текст — пустое множество. None — текст не разобран:
    тогда надёжнее считать, что меняется любой день. Год — ближайший к base."""
    text = text.strip()
    if not text:
        return set()
    night = re.fullmatch(r"Изменения в ночь с (\d+) на (\d+) ([а-я]+)", text)
    if night:
        text = f"Изменения на {night[1]}-{night[2]} {night[3]}"
    if text.startswith("Изменения в ночи "):
        # «в ночи 12/13, с 18/19 по 19/20 декабря»: ночь N/M задевает оба дня, «с A/B по C/D» — дни A…D.
        body = text[len("Изменения в ночи "):]
        body = re.sub(r"с (\d+)/\d+ по \d+/(\d+)", r"\1-\2", body)
        body = re.sub(r"(\d+)/(\d+)", r"\1-\2", body)
        text = "Изменения на " + body
    match = re.fullmatch(r"Изменения на (.+)", text)
    if not match:
        return None
    # Пункты: [день, месяц, последний день, его месяц]; месяц пишется после группы дней.
    items: list[list[int | None]] = []
    expect_end = False
    for token in re.findall(r"\d+|[-–—]|,|[а-я]+|\S", match[1]):
        if token.isdigit():
            if expect_end and items:
                items[-1][2] = int(token)
            else:
                items.append([int(token), None, None, None])
            expect_end = False
        elif token in "-–—":
            if not items:
                return None
            expect_end = True
        elif token in (",", ";", "на", "и"):  # «…декабря; на 6, 9 января»
            expect_end = False
        elif token in _MONTHS:
            month = _MONTHS[token]
            for item in items:
                if item[1] is None:
                    item[1] = month
                if item[2] is not None and item[3] is None:
                    item[3] = month
        else:
            return None
    if not items or any(i[1] is None or (i[2] is not None and i[3] is None) for i in items):
        return None
    result: set[date] = set()
    for start_day, start_month, end_day, end_month in items:
        try:
            first = _nearest(base, start_month, start_day)
            last = _nearest(first, end_month, end_day) if end_day is not None else first
        except ValueError:
            return None
        if last < first or (last - first).days > 120:
            return None
        while first <= last:
            result.add(first)
            first += timedelta(days=1)
    return result


def _nearest(base: date, month: int, day: int) -> date:
    """Дата с таким днём и месяцем, ближайшая к base (через Новый год — в соседнем году)."""
    candidates = [date(base.year + k, month, day) for k in (-1, 0, 1)]
    return min(candidates, key=lambda d: abs((d - base).days))


# ------------------------------------------------------------ поезд (view.php)

@dataclass
class TrainStop:
    seq: int
    station_code: str
    name: str
    region: str | None  # префикс региона tutu из ссылки: msk, spb, … (None — без префикса)
    times: tuple[str, ...]  # 'HH:MM'; пусто — поезд проходит без остановки
    note: str  # пометка после названия, например «(закрыта с 01.01 по 31.12)»

    @property
    def stops(self) -> bool:
        return bool(self.times)


@dataclass
class TrainPage:
    number: str
    origin_name: str
    destination_name: str
    date_text: str
    carriers: list[str]
    regime: str
    stops: list[TrainStop]


_TRIM_START = "breadcrumbs_top"
_TABLE_ID = 'id="schedule_table"'


def trim_train_page(page: str) -> str:
    """Оставить от view.php только нужный кусок (шапку и таблицу) — так кэш в ~10 раз меньше."""
    start = page.find(_TRIM_START)
    table = page.find(_TABLE_ID)
    if start < 0 or table < 0:
        return page  # не узнали страницу — сохраняем целиком, парсер сообщит об ошибке
    end = page.find("</table>", table)
    if end < 0:
        return page
    return page[start : end + len("</table>")]


_ROW = re.compile(r"<tr id=\"\d+\"[^>]*>(.*?)</tr>", re.S)
# Станции других регионов tutu ставит полным адресом: https://www.tutu.ru/station.php?…, https://tula.tutu.ru/…
_STATION = re.compile(
    r'href="(?:https?://[a-z.-]+)?(?:/(?P<region>[a-z]+))?/station\.php\?nnst=(?P<code>\d+)[^"]*"[^>]*>'
    r"(?P<name>.*?)</a>(?P<note>.*?)</td>",
    re.S,
)
_CELLS = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_TIME = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_TAGS = re.compile(r"<[^>]+>")
_LEGAL_FORM = re.compile(r"^(?:АО|ОАО|ЗАО|ООО|ПАО)\s+", re.I)


def _text(fragment: str) -> str:
    return " ".join(html.unescape(_TAGS.sub(" ", fragment)).split())


def normalize_carrier(name: str) -> str:
    """'АО "Московско-Тверская ППК"' → 'Московско-Тверская ППК'."""
    name = _LEGAL_FORM.sub("", name.strip()).strip()
    if len(name) >= 2 and name[0] in '"«' and name[-1] in '"»':
        name = name[1:-1].strip()  # снимаем только кавычки, обрамляющие всё название
    return name


def parse_train_page(page: str) -> TrainPage:
    table_at = page.find(_TABLE_ID)
    if table_at < 0:
        raise ParseError("на странице поезда нет таблицы schedule_table")
    header, table = page[:table_at], page[table_at:]

    h1 = re.search(r"<h1>(.*?)</h1>", header, re.S)
    if not h1:
        raise ParseError("на странице поезда нет заголовка h1")
    bold = re.search(r"<b>(.*?)</b>", h1.group(1), re.S)
    route = _text(bold.group(1)) if bold else ""
    origin, _, destination = route.partition("→")
    before_bold = _text(h1.group(1).split("<b>")[0])
    number = before_bold.split()[-1] if before_bold else ""

    def block(label: str) -> str:
        found = re.search(label + r"\s*(.*?)</div>", header, re.S)
        return _text(found.group(1)) if found else ""

    carriers_text = block("Перевозчик:")
    carriers = [normalize_carrier(c) for c in carriers_text.split("/") if c.strip()]
    date_found = re.search(r'class="center_block date_block">(.*?)</div>', header, re.S)

    stops: list[TrainStop] = []
    for row in _ROW.finditer(table):
        body = row.group(1)
        station = _STATION.search(body)
        if not station:
            continue
        cells = _CELLS.findall(body)
        time_cell = cells[-1] if cells else ""
        times = tuple(f"{int(h):02d}:{m}" for h, m in _TIME.findall(_text(time_cell)))
        stops.append(
            TrainStop(
                seq=len(stops),
                station_code=station.group("code"),
                name=_text(station.group("name")),
                region=station.group("region"),
                times=times,
                note=_text(station.group("note")),
            )
        )
    if len(stops) < 2:
        raise ParseError(f"в таблице поезда найдено остановок: {len(stops)}")

    return TrainPage(
        number=number,
        origin_name=origin.strip(),
        destination_name=destination.strip(),
        date_text=_text(date_found.group(1)) if date_found else "",
        carriers=carriers,
        regime=block("Режим движения:"),
        stops=stops,
    )
