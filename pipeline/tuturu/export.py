"""Выгрузка сети в компактный JSON для поиска маршрутов в браузере.

Формат (version 3):
  meta:      firstDate…lastDate — дни, на которые есть расписание; calendarStart — день, от которого
             считаются биты календаря (firstDate − 1: рейсы накануне, идущие после полуночи); подписи
  stations:  [[код, название, широта, долгота, приблизительно?], ...] — индекс в списке = id станции
  trips:     [[номер, категория, перевозчик, [[id станции, прибытие, отправление], ...],
               ценовой класс | null, код начальной станции, код конечной станции, дни], ...]
             времена — минуты от полуночи дня рейса (по Москве), могут быть > 1440;
             дни — битовая маска: бит i — рейс выходит в день calendarStart + i;
             одинаковые по расписанию рейсы разных дней — одна запись;
             начальная и конечная — концы, по которым считается цена: настоящие концы маршрута или
             другая пара станций той же линии, накрывающая поезд (см. fares.py и fare_refs.py)
  footpaths: [[id станции, id станции, минуты пешком без запаса, метры], ...] — в обе стороны одной записью
  fares:     {min: {класс: копейки}, pairs: [[класс, код станции, код станции, копейки], ...]} —
             цены tutu по неупорядоченным парам; цену участка движок считает по формуле из fares.py

Базовая неделя (export --weekly): meta.repeatWeekly = true, calendarStart = firstDate, lastDate нет;
биты дней 0…6 — дни недели начиная с calendarStart, расписание повторяется каждую неделю на любую дату.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .fare_refs import EndsPicker
from .fares import load_fares, trip_class
from .geo import distance_km

# Ценовые категории tutu. Раскладка типов предварительная — уточним по полному обходу (PLAN.md, 3.1).
CATEGORY_BY_TYPE = {
    **dict.fromkeys([0, 1, 2, 3, 10, 12, 13, 16, 17, 18, 19, 20, 21, 22, 23], "electric"),
    **dict.fromkeys([4, 6, 9, 11, 14], "electric_seat"),
    **dict.fromkeys([8, 15, 24], "swallow"),
    7: "swallow_seat",
}
CATEGORY_NAMES = {
    "electric": "Электричка",
    "electric_seat": "Электричка с местом",
    "swallow": "Ласточка",
    "swallow_seat": "Ласточка с местом",
}

# tutu не указывает перевозчика у «Иволг» МЦД; МЦД обслуживает ЦППК — подставляем это как вывод, не как данные tutu.
INFERRED_CARRIER_BY_TYPE = dict.fromkeys([18, 19, 20], "ЦППК (МЦД)")

MSK = timezone(timedelta(hours=3))
WALK_MAX_KM = 1.5           # дальше пешком между станциями не предлагаем
WALK_SPEED_KMH = 4.5
WALK_DETOUR = 1.3           # улицы не идут по прямой


def walk_minutes(km: float) -> int:
    """Чистое время пешком; запас на пересадку движок прибавляет сам (его задаёт пользователь)."""
    return round(km * WALK_DETOUR / WALK_SPEED_KMH * 60)


def _minutes(moment: str, day: str) -> int:
    midnight = datetime.fromisoformat(day).replace(tzinfo=MSK)
    return round((datetime.fromisoformat(moment) - midnight).total_seconds() / 60)


def _dated_trips(db: sqlite3.Connection, start: date, window: tuple[str, str]) -> list[tuple]:
    """Рейсы по датам (runs.py)."""
    stops: dict[tuple[str, str], list] = defaultdict(list)
    for train, day, code, moment in db.execute(
        "SELECT train_hash, service_date, station_code, time FROM run_stops"
        " WHERE service_date BETWEEN ? AND ? ORDER BY train_hash, service_date, seq", window):
        stops[(train, day)].append((code, _minutes(moment, day)))
    return [
        (number, type_code, carriers, origin, dest, stops.get((train, day), []),
         1 << (date.fromisoformat(day) - start).days)
        for train, day, number, type_code, carriers, origin, dest in db.execute(
            "SELECT train_hash, service_date, number, type_code, carriers, origin_code, dest_code FROM runs"
            " WHERE service_date BETWEEN ? AND ? ORDER BY service_date, train_hash", window)
    ]


def _regular_trips(db: sqlite3.Connection, start: date) -> list[tuple]:
    """Поезда базовой недели (node.py): бит дня недели считается от start."""
    stops: dict[str, list] = defaultdict(list)
    for train, day, code, moment in db.execute(
        "SELECT train_hash, service_date, station_code, COALESCE(departure, arrival) FROM stop_times"
        " JOIN regular_trains USING (train_hash)"
        " WHERE COALESCE(departure, arrival) IS NOT NULL ORDER BY train_hash, seq"):
        stops[train].append((code, _minutes(moment, day)))
    return [
        (number, type_code, carriers, origin, dest, stops.get(train, []),
         sum(1 << (weekday - start.isoweekday()) % 7 for weekday in json.loads(weekdays)))
        for train, number, type_code, carriers, origin, dest, weekdays in db.execute(
            "SELECT train_hash, number, type_code, carriers, origin_code, dest_code, weekdays"
            " FROM trains JOIN regular_trains USING (train_hash) ORDER BY train_hash")
    ]


def export_network(db: sqlite3.Connection, first_date: str, days: int, out: Path,
                   fare_date: str | None = None, weekly: bool = False) -> dict:
    first = date.fromisoformat(first_date)
    if weekly:
        days = 7  # рейсы накануне не нужны: в повторяющейся неделе это рейсы седьмого дня
    start = first if weekly else first - timedelta(days=1)
    last = first + timedelta(days=days - 1)
    window = (start.isoformat(), last.isoformat())

    # (номер, тип, перевозчики, начальная, конечная, [(станция, минуты от полуночи дня рейса)], маска дней)
    source = _regular_trips(db, start) if weekly else _dated_trips(db, start, window)
    used = {code for *_, stops, _ in source for code, _ in stops}
    stations = [row for row in db.execute(
        "SELECT code, name, lat, lon, geo_method FROM stations WHERE lat IS NOT NULL ORDER BY code") if row[0] in used]
    station_id = {code: i for i, (code, *_rest) in enumerate(stations)}

    fare_table = load_fares(db, fare_date)  # без даты — цены за все дни сбора
    place = {code: (lat, lon) for code, _, lat, lon, _ in stations}
    picker = EndsPicker(fare_table, lambda a, b: distance_km(*place[a], *place[b]) if a in place and b in place
                        else float("inf"))
    grouped: dict[str, int] = {}  # одинаковые по расписанию рейсы → индекс в trips
    trips = []
    skipped = 0
    for number, type_code, carriers, origin, dest, timed, mask in source:
        stops = [[station_id[code], m, m] for code, m in timed if code in station_id]
        if len(stops) < 2:
            skipped += 1
            continue
        carrier = "/".join(json.loads(carriers or "[]")) or INFERRED_CARRIER_BY_TYPE.get(type_code, "")
        cls = trip_class(fare_table, number, type_code)
        ends = picker.pick(cls, tuple(code for code, _ in timed if code in station_id), (origin, dest))
        trip = [number, CATEGORY_BY_TYPE.get(type_code, "electric"), carrier, stops, cls, *ends]
        key = json.dumps(trip, ensure_ascii=False)
        if key in grouped:
            trips[grouped[key]][7] |= mask
        else:
            grouped[key] = len(trips)
            trips.append([*trip, mask])

    footpaths = []
    for i, (_, _, lat1, lon1, method1) in enumerate(stations):
        for j in range(i + 1, len(stations)):
            _, _, lat2, lon2, method2 = stations[j]
            if "interpolated" in (method1, method2):
                continue  # приблизительным координатам пешие переходы не доверяем
            if abs(lat1 - lat2) > 0.02:
                continue
            km = distance_km(lat1, lon1, lat2, lon2)
            if km <= WALK_MAX_KM:
                footpaths.append([i, j, walk_minutes(km), round(km * 1000)])

    fares = {
        "min": fare_table.min_price,
        "pairs": [[cls, a, b, price] for (cls, a, b), price in sorted(fare_table.prices.items())],
    }
    network = {
        "version": 3,
        "meta": {
            "firstDate": first.isoformat(),
            **({"repeatWeekly": True} if weekly else {"lastDate": last.isoformat()}),
            "calendarStart": start.isoformat(),
            "timezone": "Europe/Moscow",
            "categories": CATEGORY_NAMES,
            "attribution": [
                "Расписания и цены: tutu.ru",
                "Координаты станций: © участники OpenStreetMap (ODbL)",
            ],
        },
        "stations": [
            [code, name, round(lat, 6), round(lon, 6), int(method == "interpolated")]
            for code, name, lat, lon, method in stations
        ],
        "trips": trips,
        "footpaths": footpaths,
        "fares": fares,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(network, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    runs = sum(bin(t[7]).count("1") for t in trips)
    return {"stations": len(stations), "trips": len(trips), "runs": runs, "footpaths": len(footpaths),
            "fare_pairs": len(fares["pairs"]), "trips_without_price_class": sum(1 for t in trips if t[4] is None),
            "skipped_trips": skipped, "bytes": out.stat().st_size}
