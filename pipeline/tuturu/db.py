"""Схема и запись данных в SQLite."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from .parse import StationDeparture, StationTimetable, TrainPage

SCHEMA = """
CREATE TABLE IF NOT EXISTS stations (
    code              TEXT PRIMARY KEY,   -- код tutu (nnst)
    name              TEXT NOT NULL,
    region            TEXT,               -- префикс региона tutu: msk, spb, …
    tz_region         INTEGER,            -- timezoneRegionCode из API станции
    utc_offset_min    INTEGER,            -- смещение от UTC по данным API
    lat               REAL,
    lon               REAL,
    timetable_fetched INTEGER NOT NULL DEFAULT 0
);

-- Сырые отправления из API станции: откуда мы узнаём о поездах и берём якорь времени.
CREATE TABLE IF NOT EXISTS station_departures (
    station_code  TEXT NOT NULL,
    service_date  TEXT NOT NULL,          -- дата запроса к API (YYYY-MM-DD)
    train_hash    TEXT NOT NULL,
    departure     TEXT NOT NULL,          -- ISO 8601 с часовым поясом
    number        TEXT,
    type_code     INTEGER,
    type_name     TEXT,
    route_from    TEXT,
    route_to      TEXT,
    weekdays      TEXT,                   -- JSON-список дней недели, 1 = пн
    PRIMARY KEY (station_code, service_date, train_hash, departure)
);

-- Страница поезда (шаблон остановок, обычное расписание); service_date — день отправления с первой
-- остановки. Расписание рейсов по дням с изменениями — в runs/run_stops (runs.py).
CREATE TABLE IF NOT EXISTS trains (
    train_hash    TEXT NOT NULL,
    service_date  TEXT NOT NULL,
    number        TEXT,
    type_code     INTEGER,
    type_name     TEXT,
    carriers      TEXT,                   -- JSON-список перевозчиков (ППК)
    regime        TEXT,                   -- «ежедневно», «по рабочим», …
    origin_code   TEXT,
    dest_code     TEXT,
    PRIMARY KEY (train_hash, service_date)
);

CREATE TABLE IF NOT EXISTS stop_times (
    train_hash    TEXT NOT NULL,
    service_date  TEXT NOT NULL,
    seq           INTEGER NOT NULL,
    station_code  TEXT NOT NULL,
    arrival       TEXT,                   -- ISO 8601; NULL — проезд без остановки
    departure     TEXT,
    note          TEXT,
    PRIMARY KEY (train_hash, service_date, seq)
);
CREATE INDEX IF NOT EXISTS stop_times_station ON stop_times (station_code, departure);

-- Базовая неделя: какие поезда действуют сейчас и по каким дням недели отправляются с первой остановки.
-- Их остановки — в trains/stop_times.
CREATE TABLE IF NOT EXISTS regular_trains (
    train_hash    TEXT PRIMARY KEY,
    weekdays      TEXT NOT NULL           -- JSON-список, 1 = пн … 7 = вс
);

-- Какие пары станций уже спрашивали в поиске tutu (в том числе без поездов).
CREATE TABLE IF NOT EXISTS fare_queries (
    from_code     TEXT NOT NULL,
    to_code       TEXT NOT NULL,
    service_date  TEXT NOT NULL,
    offers        INTEGER NOT NULL,       -- сколько прямых поездов нашлось
    PRIMARY KEY (from_code, to_code, service_date)
);

-- Цена разового билета по паре станций для конкретного поезда (как её показывает tutu).
CREATE TABLE IF NOT EXISTS fares (
    from_code     TEXT NOT NULL,
    to_code       TEXT NOT NULL,
    service_date  TEXT NOT NULL,
    number        TEXT NOT NULL,          -- номер поезда
    vehicle       TEXT NOT NULL,          -- код вида поезда у tutu: simple, swallowBlue, …
    vehicle_name  TEXT,
    departure     TEXT,
    price_kop     INTEGER,                -- NULL — tutu цену не показал
    price_type    TEXT,
    PRIMARY KEY (from_code, to_code, service_date, number, departure)
);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(path))
    connection.executescript(SCHEMA)
    _migrate(connection)
    return connection


def _migrate(connection: sqlite3.Connection) -> None:
    columns = {row[1] for row in connection.execute("PRAGMA table_info(stations)")}
    for name, kind in (("geo_method", "TEXT"), ("osm_id", "INTEGER"), ("osm_name", "TEXT")):
        if name not in columns:
            connection.execute(f"ALTER TABLE stations ADD COLUMN {name} {kind}")
    connection.commit()


def line_adjacency(connection: sqlite3.Connection) -> dict[str, set[str]]:
    """Соседи по линии: станции, идущие подряд в таблице хотя бы одного поезда."""
    adjacency: dict[str, set[str]] = {}
    previous: tuple[str, str] | None = None
    for train, code in connection.execute(
        "SELECT train_hash || service_date, station_code FROM stop_times ORDER BY 1, seq"
    ):
        if previous and previous[0] == train and previous[1] != code:
            adjacency.setdefault(code, set()).add(previous[1])
            adjacency.setdefault(previous[1], set()).add(code)
        previous = (train, code)
    return adjacency


def _offset_minutes(moment: datetime) -> int | None:
    offset = moment.utcoffset()
    return int(offset.total_seconds() // 60) if offset is not None else None


def save_station_timetable(
    db: sqlite3.Connection, timetable: StationTimetable, service_date: str
) -> None:
    offset = _offset_minutes(timetable.departures[0].departure) if timetable.departures else None
    db.execute(
        "INSERT INTO stations (code, name, tz_region, utc_offset_min, timetable_fetched)"
        " VALUES (?, ?, ?, ?, 1)"
        " ON CONFLICT(code) DO UPDATE SET name = excluded.name, tz_region = excluded.tz_region,"
        " utc_offset_min = COALESCE(excluded.utc_offset_min, stations.utc_offset_min),"
        " timetable_fetched = 1",
        (timetable.code, timetable.name, timetable.tz_region, offset),
    )
    # День станции записываем целиком заново: отменённый поезд не должен остаться от прошлого раза.
    db.execute("DELETE FROM station_departures WHERE station_code = ? AND service_date = ?",
               (timetable.code, service_date))
    db.executemany(
        "INSERT OR REPLACE INTO station_departures VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                timetable.code, service_date, d.train_hash, d.departure.isoformat(),
                d.number, d.type_code, d.type_name, d.route_from_code, d.route_to_code,
                json.dumps(list(d.weekdays)),
            )
            for d in timetable.departures
        ],
    )
    db.commit()


def run_start(times: list[tuple[datetime | None, datetime | None]]) -> str:
    """День рейса — дата отправления с первой станции, где поезд останавливается."""
    for arr, dep in times:
        if dep or arr:
            return (dep or arr).date().isoformat()
    raise ValueError("у рейса нет ни одного времени")


def has_train(db: sqlite3.Connection, train_hash: str) -> bool:
    return db.execute("SELECT 1 FROM trains WHERE train_hash = ? LIMIT 1", (train_hash,)).fetchone() is not None


def save_train(
    db: sqlite3.Connection,
    page: TrainPage,
    source: StationDeparture,
    service_date: str,
    times: list[tuple[datetime | None, datetime | None]],
) -> None:
    for stop in page.stops:
        db.execute(
            "INSERT INTO stations (code, name, region) VALUES (?, ?, ?)"
            " ON CONFLICT(code) DO UPDATE SET region = COALESCE(stations.region, excluded.region)",
            (stop.station_code, stop.name, stop.region),
        )
    db.execute(
        "INSERT OR REPLACE INTO trains VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            source.train_hash, service_date, page.number or source.number,
            source.type_code, source.type_name,
            json.dumps(page.carriers, ensure_ascii=False), page.regime,
            page.stops[0].station_code, page.stops[-1].station_code,
        ),
    )
    db.execute(
        "DELETE FROM stop_times WHERE train_hash = ? AND service_date = ?",
        (source.train_hash, service_date),
    )
    db.executemany(
        "INSERT INTO stop_times VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                source.train_hash, service_date, stop.seq, stop.station_code,
                arr.isoformat() if arr else None, dep.isoformat() if dep else None,
                stop.note or None,
            )
            for stop, (arr, dep) in zip(page.stops, times)
        ],
    )
    db.commit()


def clear_regular_trains(db: sqlite3.Connection) -> None:
    db.execute("DELETE FROM regular_trains")


def save_regular_train(
    db: sqlite3.Connection,
    source: StationDeparture,
    carriers: list[str],
    stops: list[tuple[str, datetime]],
    weekdays: tuple[int, ...],
) -> None:
    """Поезд базовой недели, собранный из расписаний станций (node.py). Заменяет прежний шаблон этого поезда."""
    h, service_date = source.train_hash, stops[0][1].date().isoformat()
    db.execute("DELETE FROM trains WHERE train_hash = ?", (h,))
    db.execute("DELETE FROM stop_times WHERE train_hash = ?", (h,))
    db.execute(
        "INSERT INTO trains VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)",
        (h, service_date, source.number, source.type_code, source.type_name,
         json.dumps(carriers, ensure_ascii=False), source.route_from_code, source.route_to_code),
    )
    db.executemany(
        "INSERT INTO stop_times VALUES (?, ?, ?, ?, ?, ?, NULL)",
        [(h, service_date, i, code, t.isoformat(), t.isoformat()) for i, (code, t) in enumerate(stops)],
    )
    db.execute("INSERT OR REPLACE INTO regular_trains VALUES (?, ?)", (h, json.dumps(list(weekdays))))
