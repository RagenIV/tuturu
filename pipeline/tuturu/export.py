"""Выгрузка сети в компактный JSON для поиска маршрутов в браузере.

Формат (version 2):
  meta:      дата, базовый момент времени, подписи источников
  stations:  [[код, название, широта, долгота, приблизительно?], ...] — индекс в списке = id станции
  trips:     [[номер, категория, перевозчик, [[id станции, прибытие, отправление], ...],
               ценовой класс | null, код начальной станции, код конечной станции], ...]
             времена — минуты от базового момента (полночь даты по Москве), могут быть < 0 и > 1440;
             начальная и конечная — настоящие концы маршрута (нужны для расчёта цены, см. fares.py)
  footpaths: [[id станции, id станции, минуты пешком без запаса, метры], ...] — в обе стороны одной записью
  fares:     {min: {класс: копейки}, pairs: [[класс, код станции, код станции, копейки], ...]} —
             цены tutu по неупорядоченным парам; цену участка движок считает по формуле из fares.py
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .fares import load_fares, trip_class
from .geo import distance_km

# Ценовые категории tutu. Раскладка типов предварительная — уточним по полному обходу (PLAN.md, 3.1).
CATEGORY_BY_TYPE = {
    **dict.fromkeys([0, 1, 2, 3, 12, 13, 16, 17, 18, 19, 20, 21, 22, 23], "electric"),
    **dict.fromkeys([4, 6, 9, 10, 11, 14], "electric_seat"),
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


def export_network(db: sqlite3.Connection, service_date: str, out: Path) -> dict:
    base = datetime.fromisoformat(service_date).replace(tzinfo=MSK)

    def minutes(iso: str | None) -> int | None:
        if not iso:
            return None
        return round((datetime.fromisoformat(iso) - base).total_seconds() / 60)

    stations = db.execute(
        "SELECT code, name, lat, lon, geo_method FROM stations"
        " WHERE lat IS NOT NULL AND code IN (SELECT station_code FROM stop_times"
        "   WHERE service_date = ? AND departure IS NOT NULL)"
        " ORDER BY code",
        (service_date,),
    ).fetchall()
    station_id = {code: i for i, (code, *_rest) in enumerate(stations)}

    fare_table = load_fares(db, service_date)
    ends: dict[str, list[str]] = defaultdict(list)  # все остановки поезда, в том числе без координат
    stops_by_trip: dict[str, list] = defaultdict(list)
    for train, code, arr, dep in db.execute(
        "SELECT train_hash, station_code, arrival, departure FROM stop_times"
        " WHERE service_date = ? AND departure IS NOT NULL ORDER BY train_hash, seq",
        (service_date,),
    ):
        ends[train].append(code)
        if code in station_id:
            stops_by_trip[train].append([station_id[code], minutes(arr), minutes(dep)])

    trips = []
    skipped = 0
    for train, number, type_code, carriers in db.execute(
        "SELECT train_hash, number, type_code, carriers FROM trains WHERE service_date = ?",
        (service_date,),
    ):
        stops = stops_by_trip.get(train, [])
        if len(stops) < 2:
            skipped += 1
            continue
        carrier = "/".join(json.loads(carriers or "[]")) or INFERRED_CARRIER_BY_TYPE.get(type_code, "")
        trips.append([number, CATEGORY_BY_TYPE.get(type_code, "electric"), carrier, stops,
                      trip_class(fare_table, number, type_code), ends[train][0], ends[train][-1]])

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
        "version": 2,
        "meta": {
            "serviceDate": service_date,
            "base": base.isoformat(),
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
    return {"stations": len(stations), "trips": len(trips), "footpaths": len(footpaths),
            "fare_pairs": len(fares["pairs"]), "trips_without_price_class": sum(1 for t in trips if t[4] is None),
            "skipped_trips": skipped, "bytes": out.stat().st_size}
