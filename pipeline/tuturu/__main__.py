"""Командная строка: python -m tuturu <команда> (запускать из папки pipeline)."""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from . import db as storage
from .crawl import STATION_API, Crawler, crawl_corridor, crawl_day
from .fetch import BlockedError, FetchError, Fetcher
from .parse import parse_station_api
from .fares import load_fares, load_trips, trip_class
from .node import NodeCrawl, directory, patiently
from .regions import seeds
from .runs import build_runs
from .weekly import WeeklyCrawl
from .prices import (all_stop_pairs, end_pairs, fetch_fares, next_date, pair_weekdays, reference_pairs, resave_fares,
                     week_pairs)

RETRY_PAUSE = 30 * 60  # секунд ожидания, если tutu показал капчу
MAX_FAILED_IN_ROW = 3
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
    # Долгие обходы (--wait-hours) переживают и обрыв связи: ждут её до часа на каждой странице.
    patience = 3600 if getattr(args, "wait_hours", 0) else 0
    return Fetcher(args.cache, min_interval=args.interval, shared_interval=True, patience=patience)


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


def cmd_calendar(args: argparse.Namespace) -> None:
    """Расписания станций коридора на несколько дней подряд: из них — в какие дни идёт каждый рейс."""
    fetcher = _fetcher(args)
    connection = storage.connect(args.db)
    stations = [code for (code,) in connection.execute(
        "SELECT code FROM stations WHERE timetable_fetched ORDER BY code")]
    days = [args.date + timedelta(days=i) for i in range(args.days)]
    print(f"Календарь: {days[0]} — {days[-1]}, станций {len(stations)}, режим {args.mode}")
    deadline = time.monotonic() + args.wait_hours * 3600

    def patiently(step) -> None:
        """Повторять шаг после капчи (всё скачанное берётся из кэша), пока не выйдет время ожидания."""
        while True:
            try:
                return step()
            except BlockedError as error:
                if time.monotonic() + RETRY_PAUSE > deadline:
                    print(f"Остановлено: {error}. Скачанное сохранено в кэше — повторите запуск позже.")
                    sys.exit(2)
                print(f"{datetime.now():%H:%M} {error}. Пауза {RETRY_PAUSE // 60} мин, потом продолжу.", flush=True)
                time.sleep(RETRY_PAUSE)

    if args.mode == "weekly":
        crawl = WeeklyCrawl(fetcher, connection, days, check_share=args.check_share,
                            log=lambda m: print(m, flush=True))
        for code in stations:
            patiently(lambda: crawl.station(code))
        print(f"Готово: {crawl.summary()}, ошибок {crawl.stats['errors']}", flush=True)
        for line in crawl.mismatches:
            print(f"  расхождение при сверке: {line}")
    else:
        for day in days:
            def one_day():
                crawler = Crawler(fetcher, connection, day, log=lambda m: print(m, flush=True))
                return crawler, crawl_day(crawler, stations)
            crawler, outcome = patiently(one_day)
            print(f"{day}: {dict(outcome)}, ошибок {len(crawler.errors)}; "
                  f"запросов в сеть {fetcher.stats['network']}, из кэша {fetcher.stats['cache']}", flush=True)
    stats = build_runs(connection, days[0], days[-1])
    print(f"Рейсы: {stats}")
    runs = connection.execute("SELECT service_date, COUNT(*) FROM runs GROUP BY 1 ORDER BY 1").fetchall()
    print("Рейсов по дням:", ", ".join(f"{d} {n}" for d, n in runs))


def cmd_node(args: argparse.Namespace) -> None:
    """Базовая неделя узла: поезда из недельных расписаний станций (node.py)."""
    fetcher = _fetcher(args)
    connection = storage.connect(args.db)
    log = lambda m: print(m, flush=True)  # noqa: E731
    core = directory(fetcher)
    for (code,) in connection.execute("SELECT code FROM stations WHERE timetable_fetched"):
        core.setdefault(code, "")  # станции пилота за пределами справочника
    print(f"Базовая неделя: станций {len(core)}")
    crawl = NodeCrawl(fetcher, connection, sorted(core), args.wait_hours, log)
    try:
        routes = crawl.run()
        problems = crawl.check_pages(routes)
        if args.probe:
            print(f"Добавлено поездов по датам: {crawl.probe(routes, args.probe)}")
    except BlockedError as error:
        print(f"Остановлено: {error}. Скачанное сохранено в кэше — повторите запуск позже.")
        sys.exit(2)
    print(f"Сверка со страницами: групп {len(crawl.pages)}, расхождений {len(problems)}")
    for line in problems:
        print(f"  {line}")
    print(f"Готово: {crawl.save(routes)}; запросов в сеть {fetcher.stats['network']}")


def cmd_russia(args: argparse.Namespace) -> None:
    """Базовая неделя всей России: от стартовых станций регионов по маршрутам поездов, пока сеть не кончится."""
    fetcher = _fetcher(args)
    connection = storage.connect(args.db)
    log = lambda m: print(m, flush=True)  # noqa: E731
    try:
        core = seeds(fetcher, args.regions, lambda step: patiently(step, args.wait_hours, log=log), log)
        if not args.regions:
            core |= directory(fetcher)
            for (code,) in connection.execute("SELECT code FROM stations"):
                core.setdefault(code, "")  # уже собранное возьмётся из кэша
        log(f"Стартовых станций: {len(core)}")
        crawl = NodeCrawl(fetcher, connection, sorted(core), args.wait_hours, log,
                          expand=True, base=args.base, weekly_age=args.weekly_days * 86400)
        routes = crawl.run()
        problems = crawl.check_pages(routes)
        if args.probe:
            log(f"Добавлено поездов по датам: {crawl.probe(routes, args.probe)}")
    except BlockedError as error:
        print(f"Остановлено: {error}. Скачанное сохранено в кэше — повторите запуск позже.")
        sys.exit(2)
    print(f"Сверка со страницами: групп {len(crawl.pages)}, расхождений {len(problems)}")
    for line in problems:
        print(f"  {line}")
    print(f"Готово: {crawl.save(routes)}; запросов в сеть {fetcher.stats['network']}")


def cmd_runs(args: argparse.Namespace) -> None:
    """Пересобрать рейсы по уже скачанным расписаниям станций (без запросов в сеть)."""
    connection = storage.connect(args.db)
    print(build_runs(connection, args.date, args.date + timedelta(days=args.days - 1)))


def cmd_prices(args: argparse.Namespace) -> None:
    """Собрать цены: от опорных станций до всех станций их поездов и/или заданные пары."""
    fetcher = _fetcher(args)
    connection = storage.connect(args.db)
    if args.date is None and (args.resave or args.refs or args.ends or not args.week):
        sys.exit("--date нужна всем режимам, кроме --week")
    day = args.date.isoformat() if args.date else None
    if args.resave:
        print(f"Разобрано заново пар: {resave_fares(fetcher, connection, day)}")
        return
    pairs = reference_pairs(connection, day, args.refs) if args.refs else []
    if args.week:
        pairs += week_pairs(connection)
    if args.ends:
        # От концов каждого поезда до его остановок — по ним модель считает цену любого участка (fares.py).
        trips = load_trips(connection)
        table = load_fares(connection, day)
        wanted = end_pairs(trips) + all_stop_pairs(trips, lambda n, tc: trip_class(table, n, tc))
        known = {frozenset(p) for p in pairs}
        for p in wanted:
            if frozenset(p) not in known:
                known.add(frozenset(p))
                pairs.append(p)
    pairs += [tuple(p.split(":")) for p in args.pairs]
    # Без --date каждую пару спрашиваем на ближайший день (с завтрашнего), когда через неё идёт поезд.
    weekdays = pair_weekdays(connection, pairs) if day is None else {}
    print(f"Цены на {day or 'дни, когда ходят поезда'}: пар {len(pairs)}")
    deadline = time.monotonic() + args.wait_hours * 3600
    done = 0
    failed: list[str] = []
    failed_in_row = 0
    while done < len(pairs):
        a, b = pairs[done]
        try:
            when = day or next_date(weekdays.get((a, b), set()), date.today() + timedelta(days=1)).isoformat()
            found = fetch_fares(fetcher, connection, when, a, b)
        except BlockedError as error:
            if time.monotonic() + RETRY_PAUSE > deadline:
                print(f"Остановлено: {error}. Готово {done} из {len(pairs)} — повторите запуск позже.")
                sys.exit(2)
            print(f"{datetime.now():%H:%M} {error}. Пауза {RETRY_PAUSE // 60} мин, потом продолжу.", flush=True)
            time.sleep(RETRY_PAUSE)
            continue
        except FetchError as error:
            # Одна битая страница не должна останавливать сбор; несколько подряд — связи нет.
            failed.append(f"{a}→{b}")
            failed_in_row += 1
            print(f"  не загрузилось {a}→{b}: {error}", flush=True)
            if failed_in_row == MAX_FAILED_IN_ROW:
                print(f"Остановлено: {failed_in_row} ошибок подряд. Готово {done} из {len(pairs)} — повторите запуск позже.")
                sys.exit(2)
            done += 1
            continue
        failed_in_row = 0
        done += 1
        if found == 0 or done % 20 == 0:
            print(f"  {done}/{len(pairs)} {a}→{b}: поездов {found}; запросов в сеть {fetcher.stats['network']}", flush=True)
    print(f"Готово: пар {len(pairs)}, запросов в сеть {fetcher.stats['network']}, из кэша {fetcher.stats['cache']}")
    if failed:
        print(f"Не загрузилось пар {len(failed)} (повторите запуск): {', '.join(failed)}")


def cmd_fare_check(args: argparse.Namespace) -> None:
    """Проверить модель цен на случайных участках, которые не начинаются и не кончаются на конечных."""
    import random

    fetcher = _fetcher(args)
    connection = storage.connect(args.db)
    day = args.date.isoformat()
    table = load_fares(connection, day)
    rng = random.Random(args.seed)
    legs = []
    for number, type_code, stops in load_trips(connection):
        cls = trip_class(table, number, type_code)
        if cls is None or len(stops) < 4:
            continue
        i = rng.randrange(1, len(stops) - 2)
        j = rng.randrange(i + 1, len(stops) - 1)
        if table.estimate(cls, stops, i, j, use_exact=False) is not None:
            legs.append((number, cls, stops, i, j))
    rng.shuffle(legs)
    legs = legs[: args.sample]
    print(f"Проверка на {len(legs)} участках")
    for _, _, stops, i, j in legs:
        try:
            fetch_fares(fetcher, connection, day, stops[i], stops[j])
        except BlockedError as error:
            print(f"Остановлено: {error}")
            break
    table = load_fares(connection, day)
    names = dict(connection.execute("SELECT code, name FROM stations"))
    errors = []
    for number, cls, stops, i, j in legs:
        measured = table.get(cls, stops[i], stops[j])
        if measured is None:
            continue
        estimate, _ = table.estimate(cls, stops, i, j, use_exact=False)
        errors.append(estimate - measured)
        mark = "  " if estimate == measured else "!!"
        print(f"{mark} {number:>10} {cls:<12} {names.get(stops[i], stops[i])[:22]:22} → "
              f"{names.get(stops[j], stops[j])[:22]:22} tutu {measured / 100:>7.0f} ₽, модель {estimate / 100:>7.0f} ₽")
    if errors:
        exact = sum(e == 0 for e in errors)
        within = sum(abs(e) <= 2000 for e in errors)
        print(f"Точно: {exact} из {len(errors)}; ошибка не больше 20 ₽: {within}; "
              f"средняя ошибка {sum(abs(e) for e in errors) / len(errors) / 100:.1f} ₽")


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
    import json

    from . import osm

    stations = osm.extract_stations(args.pbf)
    if args.add and args.out.exists():
        print(f"Из новых выгрузок: {len(stations)}")
        stations = osm.merge(json.loads(args.out.read_text(encoding="utf-8")), stations)
    osm.save(stations, args.out)
    print(f"Станций и платформ из OSM: {len(stations)} → {args.out}")


def cmd_osm_rails(args: argparse.Namespace) -> None:
    """Железные дороги из выгрузок OSM — серые линии на карте сайта."""
    from . import osm

    lines = osm.extract_railways(args.pbf)
    size = osm.save_railways(lines, args.out)
    print(f"Линий: {len(lines)}, точек: {sum(map(len, lines))}, {size // 1024} КБ → {args.out}")


MAX_SPEED = 160.0  # км/ч: быстрее пригородные поезда и Ласточки не ходят


def cmd_geocode(args: argparse.Namespace) -> None:
    """Координаты станций tutu по выгрузке OSM."""
    import json
    from collections import Counter

    from .geo import distance_km, interpolate, match_stations, misplaced

    con = storage.connect(args.db)
    names = dict(con.execute("SELECT code, name FROM stations"))
    adjacency = storage.line_adjacency(con)
    osm_stations = json.loads(args.osm.read_text(encoding="utf-8"))
    hops = con.execute(
        "SELECT a.station_code, b.station_code,"
        " (julianday(b.arrival) - julianday(a.departure)) * 24 * 60"
        " FROM stop_times a JOIN stop_times b ON a.train_hash = b.train_hash"
        " AND a.service_date = b.service_date AND b.seq = ("
        "   SELECT MIN(seq) FROM stop_times c WHERE c.train_hash = a.train_hash"
        "   AND c.service_date = a.service_date AND c.seq > a.seq AND c.arrival IS NOT NULL)"
        " WHERE a.departure IS NOT NULL"
    ).fetchall()
    reach: dict[tuple[str, str], float] = {}
    for a, b, minutes in hops:
        if minutes and minutes > 0:
            km = minutes / 60 * MAX_SPEED
            reach[(a, b)] = min(reach.get((a, b), km), km)
    matches = match_stations(names, adjacency, osm_stations, reach_km=reach)
    trains: dict[str, list[tuple[str, float]]] = {}
    for h, code, minutes in con.execute(
            "SELECT train_hash || service_date, station_code, julianday(COALESCE(departure, arrival)) * 24 * 60"
            " FROM stop_times WHERE COALESCE(departure, arrival) IS NOT NULL ORDER BY train_hash, service_date, seq"):
        trains.setdefault(h, []).append((code, minutes))
    for code in misplaced(matches, list(trains.values()), MAX_SPEED):
        m = matches.pop(code)
        print(f"Снята: {names[code]} — по времени поездов не может быть в {m.lat}, {m.lon} ({m.osm_name}, {m.method})")
    interpolate(matches, names, adjacency)  # снятые — на линию между соседями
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
    suspicious = {}
    for a, b, minutes in hops:
        if a in matches and b in matches and minutes and minutes > 0:
            km = distance_km(matches[a].lat, matches[a].lon, matches[b].lat, matches[b].lon)
            speed = km / (minutes / 60)
            if speed > MAX_SPEED and km > 3:
                suspicious[(a, b)] = (km, speed)
    print(f"Подозрительных перегонов (> 160 км/ч): {len(suspicious)}")
    for (a, b), (km, speed) in sorted(suspicious.items(), key=lambda x: -x[1][1])[:25]:
        print(f"  {names[a]} [{matches[a].method}] → {names[b]} [{matches[b].method}]: "
              f"{km:.0f} км, {speed:.0f} км/ч")


def cmd_export(args: argparse.Namespace) -> None:
    """Сеть в JSON для сайта."""
    from .export import export_network

    fare_date = args.fare_date.isoformat() if args.fare_date else None
    summary = export_network(storage.connect(args.db), args.date.isoformat(), args.days, args.out, fare_date,
                             weekly=args.weekly)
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

    calendar = commands.add_parser("calendar", help="расписания коридора на несколько дней (календари рейсов)")
    calendar.add_argument("--date", type=date.fromisoformat, required=True, help="первый день")
    calendar.add_argument("--days", type=int, default=7)
    calendar.add_argument("--wait-hours", type=float, default=0,
                          help="сколько часов ждать снятия капчи (по 30 мин), прежде чем сдаться")
    calendar.add_argument("--mode", choices=["weekly", "daily"], default="weekly",
                          help="weekly — недельное расписание + изменения на даты; daily — каждый день по дате")
    calendar.add_argument("--check-share", type=float, default=0.05,
                          help="доля дней без изменений, которые всё равно спросить по дате для сверки")
    calendar.set_defaults(func=cmd_calendar)

    node = commands.add_parser("node", help="базовая неделя Московского узла и пилота (выгружать с export --weekly)")
    node.add_argument("--wait-hours", type=float, default=0, help="сколько часов ждать снятия капчи")
    node.add_argument("--probe", nargs="*", type=date.fromisoformat, default=[],
                      help="даты, на которые спросить крупные конечные: поезда нового графика, которых нет в неделе")
    node.set_defaults(func=cmd_node)

    russia = commands.add_parser("russia", help="базовая неделя всей России (Москва и уже скачанное — из кэша)")
    russia.add_argument("--base", type=date.fromisoformat, required=True,
                        help="сутки, к которым приводить расписания; при продолжении обхода — те же")
    russia.add_argument("--regions", nargs="+", help="только эти регионы (поддомены tutu), для пробы")
    russia.add_argument("--wait-hours", type=float, default=0, help="сколько часов ждать снятия капчи")
    russia.add_argument("--weekly-days", type=float, default=30, help="сколько дней верить расписаниям из кэша")
    russia.add_argument("--probe", nargs="*", type=date.fromisoformat, default=[],
                        help="даты, на которые спросить крупные конечные (поезда нового графика)")
    russia.set_defaults(func=cmd_russia)

    runs_cmd = commands.add_parser("runs", help="пересобрать рейсы по скачанным расписаниям станций")
    runs_cmd.add_argument("--date", type=date.fromisoformat, required=True, help="первый день")
    runs_cmd.add_argument("--days", type=int, default=7)
    runs_cmd.set_defaults(func=cmd_runs)

    osm_cmd = commands.add_parser("osm-stations", help="станции из выгрузок OSM (.osm.pbf)")
    osm_cmd.add_argument("pbf", type=Path, nargs="+")
    osm_cmd.add_argument("--out", type=Path, default=DATA_DIR / "osm_stations.json")
    osm_cmd.add_argument("--add", action="store_true",
                         help="добавить к уже извлечённым станциям, а не заменить их")
    osm_cmd.set_defaults(func=cmd_osm)

    rails = commands.add_parser("osm-rails", help="железные дороги из выгрузок OSM для карты сайта")
    rails.add_argument("pbf", type=Path, nargs="+")
    rails.add_argument("--out", type=Path, default=DATA_DIR.parent / "web" / "public" / "data" / "rails.json")
    rails.set_defaults(func=cmd_osm_rails)

    geocode = commands.add_parser("geocode", help="координаты станций по OSM")
    geocode.add_argument("--osm", type=Path, default=DATA_DIR / "osm_stations.json")
    geocode.set_defaults(func=cmd_geocode)

    export = commands.add_parser("export", help="сеть в JSON для сайта")
    export.add_argument("--date", type=date.fromisoformat, required=True, help="первый день расписания")
    export.add_argument("--days", type=int, default=7, help="сколько дней (рейсы собирает calendar или runs)")
    export.add_argument("--weekly", action="store_true",
                        help="базовая неделя с --date: расписание повторяется каждую неделю на любую дату")
    export.add_argument("--fare-date", type=date.fromisoformat, help="брать цены только этого дня сбора (по умолчанию — все)")
    export.add_argument("--out", type=Path,
                        default=DATA_DIR.parent / "web" / "public" / "data" / "network.json")
    export.set_defaults(func=cmd_export)

    prices = commands.add_parser("prices", help="цены из поиска tutu")
    prices.add_argument("--date", type=date.fromisoformat,
                        help="на какой день спрашивать; без неё (только с --week) — для каждой пары свой день")
    prices.add_argument("--refs", nargs="*", default=[],
                        help="опорные станции: цены от них до всех станций их поездов")
    prices.add_argument("--ends", action="store_true",
                        help="цены, нужные модели: от концов каждого поезда до его остановок, "
                             "а для Ласточек и т. п. — между всеми остановками")
    prices.add_argument("--week", action="store_true",
                        help="цены для всех поездов базовой недели, экономно: общие опорные концы (fare_refs.py)")
    prices.add_argument("--pairs", nargs="*", default=[], help="отдельные пары КОД:КОД")
    prices.add_argument("--resave", action="store_true",
                        help="заново разобрать уже скачанные страницы цен, без сети")
    prices.add_argument("--wait-hours", type=float, default=0,
                        help="сколько часов ждать снятия капчи, проверяя раз в 30 минут")
    prices.set_defaults(func=cmd_prices)

    check = commands.add_parser("fare-check", help="проверить модель цен на случайных участках")
    check.add_argument("--date", type=date.fromisoformat, required=True)
    check.add_argument("--sample", type=int, default=30)
    check.add_argument("--seed", type=int, default=1)
    check.set_defaults(func=cmd_fare_check)

    stats = commands.add_parser("stats", help="сводка по собранной базе")
    stats.set_defaults(func=cmd_stats)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
