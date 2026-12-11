"""Командная строка: python -m tuturu <команда> (запускать из папки pipeline)."""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime
from pathlib import Path

from . import db as storage
from .crawl import STATION_API, Crawler, crawl_corridor
from .fetch import BlockedError, Fetcher
from .parse import parse_station_api

RETRY_PAUSE = 30 * 60  # секунд ожидания, если tutu показал капчу
DATA_DIR = Path(__file__).resolve().parents[2] / "data"

# Пилотный коридор Москва — Тверь — Бологое — Санкт-Петербург (коды станций tutu).
# Опорные станции — там, где меняются участки обращения электричек.
PILOT_ANCHORS = {
    "79310": "Москва Ленинградская",
    "83010": "Тверь",
    "69510": "Бологое-Московское",
    "42204": "Окуловка",
    "39204": "Малая Вишера",
    "35004": "Санкт-Петербург-Главн.",
}


def _fetcher(args: argparse.Namespace) -> Fetcher:
    DATA_DIR.mkdir(exist_ok=True)
    return Fetcher(args.cache, min_interval=args.interval)


def cmd_station(args: argparse.Namespace) -> None:
    """Показать отправления станции — удобно, чтобы найти коды соседних станций."""
    fetcher = _fetcher(args)
    url = STATION_API.format(code=args.code, date=args.date.isoformat())
    timetable = parse_station_api(fetcher.fetch(url, method="POST"))
    print(f"{timetable.name} ({timetable.code}), направления: {timetable.directions}")
    for d in timetable.departures:
        print(
            f"  {d.departure:%d.%m %H:%M}  {d.number:>10}  {d.type_name:<12} "
            f"{d.route_from_name} ({d.route_from_code}) → {d.route_to_name} ({d.route_to_code})"
        )


def cmd_pilot(args: argparse.Namespace) -> None:
    fetcher = _fetcher(args)
    connection = storage.connect(args.db)
    print(f"Пилотный обход на {args.date}, опорные станции: {', '.join(PILOT_ANCHORS.values())}")
    deadline = time.monotonic() + args.wait_hours * 3600
    while True:
        # Каждый проход начинается заново, но всё скачанное берётся из кэша.
        crawler = Crawler(fetcher, connection, args.date)
        try:
            corridor = crawl_corridor(crawler, PILOT_ANCHORS)
            break
        except BlockedError as error:
            if time.monotonic() + RETRY_PAUSE > deadline:
                print(f"Остановлено: {error}. Скачанное сохранено в кэше — повторите запуск позже.")
                sys.exit(2)
            print(f"{datetime.now():%H:%M} {error}. Пауза {RETRY_PAUSE // 60} мин, потом продолжу.")
            time.sleep(RETRY_PAUSE)
    print(
        f"Готово: станций коридора {len(corridor)}, скачано расписаний станций "
        f"{len(crawler.stations_done)}, поездов {len(crawler.pages)}, ошибок {len(crawler.errors)}; "
        f"запросов в сеть {fetcher.stats['network']}, из кэша {fetcher.stats['cache']}"
    )


def cmd_stats(args: argparse.Namespace) -> None:
    """Сводка по собранной базе и проверки целостности."""
    con = storage.connect(args.db)
    one = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
    print(f"Станций: {one('SELECT COUNT(*) FROM stations')}, "
          f"из них с расписанием: {one('SELECT COUNT(*) FROM stations WHERE timetable_fetched')}")
    print(f"Поездов: {one('SELECT COUNT(*) FROM trains')}, "
          f"остановок: {one('SELECT COUNT(*) FROM stop_times WHERE departure IS NOT NULL')}")
    print("Типы поездов:")
    for code, name, count in con.execute(
        "SELECT type_code, type_name, COUNT(*) FROM trains GROUP BY 1, 2 ORDER BY 3 DESC"
    ):
        print(f"  {code:>3} {name:<14} {count}")
    print("Перевозчики:")
    for carriers, count in con.execute(
        "SELECT carriers, COUNT(*) FROM trains GROUP BY 1 ORDER BY 2 DESC"
    ):
        print(f"  {carriers}: {count}")
    # Время не должно идти назад вдоль маршрута поезда.
    backwards = one(
        "SELECT COUNT(*) FROM stop_times a JOIN stop_times b"
        " ON a.train_hash = b.train_hash AND a.service_date = b.service_date"
        " WHERE b.seq > a.seq AND a.departure IS NOT NULL AND b.arrival IS NOT NULL"
        " AND julianday(b.arrival) < julianday(a.departure)"
    )
    longest = con.execute(
        "SELECT t.number, (julianday(MAX(s.arrival)) - julianday(MIN(s.departure))) * 24"
        " FROM stop_times s JOIN trains t USING (train_hash, service_date)"
        " GROUP BY s.train_hash ORDER BY 2 DESC LIMIT 1"
    ).fetchone()
    print(f"Проверка: пар остановок с временем назад — {backwards}; "
          f"самый долгий рейс — {longest[0]}, {longest[1]:.1f} ч")


def cmd_osm(args: argparse.Namespace) -> None:
    """Вытащить станции из выгрузок OSM в маленький JSON."""
    from . import osm

    stations = osm.extract_stations(args.pbf)
    osm.save(stations, args.out)
    print(f"Станций и платформ из OSM: {len(stations)} → {args.out}")


def cmd_geocode(args: argparse.Namespace) -> None:
    """Координаты станций tutu по выгрузке OSM."""
    import json
    from collections import Counter

    from .geo import distance_km, match_stations

    con = storage.connect(args.db)
    names = dict(con.execute("SELECT code, name FROM stations"))
    adjacency = storage.line_adjacency(con)
    osm_stations = json.loads(args.osm.read_text(encoding="utf-8"))
    matches = match_stations(names, adjacency, osm_stations)
    con.execute("UPDATE stations SET lat = NULL, lon = NULL, geo_method = NULL, osm_id = NULL, osm_name = NULL")
    con.executemany(
        "UPDATE stations SET lat = ?, lon = ?, geo_method = ?, osm_id = ?, osm_name = ? WHERE code = ?",
        [(m.lat, m.lon, m.method, m.osm_id, m.osm_name, m.code) for m in matches.values()],
    )
    con.commit()

    counts = Counter(m.method for m in matches.values())
    print(f"Станций tutu: {len(names)}; с координатами: {len(matches)} {dict(counts)}")
    missing = sorted(names[c] for c in names if c not in matches)
    print(f"Без координат ({len(missing)}): {', '.join(missing[:60])}")

    # Проверка: скорость между соседними остановками одного поезда.
    rows = con.execute(
        "SELECT a.station_code, b.station_code,"
        " (julianday(b.arrival) - julianday(a.departure)) * 24 * 60"
        " FROM stop_times a JOIN stop_times b ON a.train_hash = b.train_hash"
        " AND a.service_date = b.service_date AND b.seq = ("
        "   SELECT MIN(seq) FROM stop_times c WHERE c.train_hash = a.train_hash"
        "   AND c.service_date = a.service_date AND c.seq > a.seq AND c.arrival IS NOT NULL)"
        " WHERE a.departure IS NOT NULL"
    ).fetchall()
    suspicious = {}
    for a, b, minutes in rows:
        if a in matches and b in matches and minutes and minutes > 0:
            km = distance_km(matches[a].lat, matches[a].lon, matches[b].lat, matches[b].lon)
            speed = km / (minutes / 60)
            if speed > 160 and km > 3:
                suspicious[(a, b)] = (km, speed)
    print(f"Подозрительных перегонов (> 160 км/ч): {len(suspicious)}")
    for (a, b), (km, speed) in sorted(suspicious.items(), key=lambda x: -x[1][1])[:25]:
        print(f"  {names[a]} [{matches[a].method}] → {names[b]} [{matches[b].method}]: "
              f"{km:.0f} км, {speed:.0f} км/ч")


def cmd_export(args: argparse.Namespace) -> None:
    """Сеть в JSON для сайта."""
    from .export import export_network

    summary = export_network(storage.connect(args.db), args.date.isoformat(), args.out)
    print(f"Выгружено в {args.out}: {summary}")


def main(argv: list[str] | None = None) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="tuturu")
    parser.add_argument("--cache", type=Path, default=DATA_DIR / "cache.sqlite")
    parser.add_argument("--db", type=Path, default=DATA_DIR / "tuturu.sqlite")
    parser.add_argument("--interval", type=float, default=5.0, help="секунд между запросами")
    commands = parser.add_subparsers(dest="command", required=True)

    station = commands.add_parser("station", help="отправления одной станции")
    station.add_argument("code")
    station.add_argument("--date", type=date.fromisoformat, default=date.today())
    station.set_defaults(func=cmd_station)

    pilot = commands.add_parser("pilot", help="обход пилотного коридора")
    pilot.add_argument("--date", type=date.fromisoformat, required=True)
    pilot.add_argument("--wait-hours", type=float, default=0,
                       help="сколько часов ждать снятия капчи, проверяя раз в 30 минут")
    pilot.set_defaults(func=cmd_pilot)

    osm_cmd = commands.add_parser("osm-stations", help="станции из выгрузок OSM (.osm.pbf)")
    osm_cmd.add_argument("pbf", type=Path, nargs="+")
    osm_cmd.add_argument("--out", type=Path, default=DATA_DIR / "osm_stations.json")
    osm_cmd.set_defaults(func=cmd_osm)

    geocode = commands.add_parser("geocode", help="координаты станций по OSM")
    geocode.add_argument("--osm", type=Path, default=DATA_DIR / "osm_stations.json")
    geocode.set_defaults(func=cmd_geocode)

    export = commands.add_parser("export", help="сеть в JSON для сайта")
    export.add_argument("--date", type=date.fromisoformat, required=True)
    export.add_argument("--out", type=Path,
                        default=DATA_DIR.parent / "web" / "public" / "data" / "network.json")
    export.set_defaults(func=cmd_export)

    stats = commands.add_parser("stats", help="сводка по собранной базе")
    stats.set_defaults(func=cmd_stats)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
