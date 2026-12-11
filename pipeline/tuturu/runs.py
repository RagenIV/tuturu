"""Рейсы по дням: шаблон со страницы поезда + время из расписаний станций на каждую дату.

Страница поезда (view.php) показывает обычное расписание и не учитывает «изменения на дату»: поезд
может пойти на три часа позже и с другими остановками. Расписание станции (API) на дату их учитывает.
Поэтому:
  * порядок остановок и время на станциях, расписания которых мы не качали, — со страницы (шаблон);
  * время на станциях коридора — из их расписаний на эту дату (наблюдения);
  * станция коридора, на которой в этот день поезда нет, — поезд там не останавливается;
  * время на прочих станциях — по шаблону, сдвинутое так же, как ближайшая наблюдённая остановка.

Рейс — поезд (hash tutu) в день отправления с первой остановки (service_date).
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

# Расписание станции на дату D охватывает «сутки перевозок»: примерно с 03:00 D до 03:00 D+1
# (в ответе на 15.12 — с 03:34 15-го по 01:48 16-го).
DAY_BOUNDARY = timedelta(hours=3)


def transport_day(moment: datetime) -> date:
    """В расписание станции на какую дату попадает этот момент."""
    return (moment - DAY_BOUNDARY).date()


SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    train_hash    TEXT NOT NULL,
    service_date  TEXT NOT NULL,          -- день отправления с первой остановки рейса
    number        TEXT,
    type_code     INTEGER,
    carriers      TEXT,
    origin_code   TEXT,                   -- концы маршрута по шаблону (для цены)
    dest_code     TEXT,
    PRIMARY KEY (train_hash, service_date)
);
CREATE TABLE IF NOT EXISTS run_stops (
    train_hash    TEXT NOT NULL,
    service_date  TEXT NOT NULL,
    seq           INTEGER NOT NULL,
    station_code  TEXT NOT NULL,
    time          TEXT NOT NULL,          -- ISO 8601; одно время на остановку
    observed      INTEGER NOT NULL,       -- 1 — из расписания станции на эту дату, 0 — по шаблону
    PRIMARY KEY (train_hash, service_date, seq)
);
"""


@dataclass
class Template:
    number: str
    type_code: int | None
    carriers: str
    origin: str
    dest: str
    stops: list[tuple[int, str, float | None]]  # (seq, станция, минуты от первой остановки | None — проезд)


def minute(iso: str) -> datetime:
    """Время из API бывает с секундами (06:08:30), на странице поезда — до минуты."""
    return datetime.fromisoformat(iso).replace(second=0, microsecond=0)


def load_templates(db: sqlite3.Connection) -> dict[str, Template]:
    """Шаблон каждого поезда — последняя скачанная страница."""
    latest = {h: d for h, d in db.execute("SELECT train_hash, MAX(service_date) FROM trains GROUP BY 1")}
    templates: dict[str, Template] = {}
    for h, d, number, type_code, carriers, origin, dest in db.execute(
        "SELECT train_hash, service_date, number, type_code, carriers, origin_code, dest_code FROM trains"
    ):
        if latest[h] == d:
            templates[h] = Template(number, type_code, carriers or "[]", origin, dest, [])
    first: dict[str, datetime] = {}
    for h, d, seq, code, arr, dep in db.execute(
        "SELECT train_hash, service_date, seq, station_code, arrival, departure FROM stop_times ORDER BY 1, 2, 3"
    ):
        if h not in templates or latest[h] != d:
            continue
        moment = dep or arr
        rel = None
        if moment:
            t = minute(moment)
            first.setdefault(h, t)
            rel = (t - first[h]).total_seconds() / 60
        templates[h].stops.append((seq, code, rel))
    return templates


def _interpolate(stops: list[tuple[int, str, float | None]]) -> list[float | None]:
    """Минуты шаблона и для проездов (между соседними остановками) — чтобы разложить наблюдения по дням."""
    known = [(i, rel) for i, (_, _, rel) in enumerate(stops) if rel is not None]
    result: list[float | None] = [rel for _, _, rel in stops]
    for (i, a), (j, b) in zip(known, known[1:]):
        for k in range(i + 1, j):
            result[k] = a + (b - a) * (k - i) / (j - i)
    return result


def build_runs(db: sqlite3.Connection, first: date, last: date) -> dict:
    """Пересобрать рейсы по наблюдениям за дни first…last (даты запросов к API станций)."""
    db.executescript(SCHEMA)
    templates = load_templates(db)
    crawled = {code for (code,) in db.execute("SELECT code FROM stations WHERE timetable_fetched")}
    queried = {first + timedelta(days=i) for i in range((last - first).days + 1)}

    observations: dict[str, set[tuple[str, datetime]]] = defaultdict(set)
    for h, code, moment in db.execute(
        "SELECT train_hash, station_code, departure FROM station_departures WHERE service_date BETWEEN ? AND ?",
        (first.isoformat(), last.isoformat()),
    ):
        observations[h].add((code, minute(moment)))

    db.execute("DELETE FROM run_stops")
    db.execute("DELETE FROM runs")
    stats = defaultdict(int)
    for h, seen in observations.items():
        template = templates.get(h)
        if not template:
            stats["no_template"] += 1
            continue
        rel = _interpolate(template.stops)
        positions: dict[str, list[int]] = defaultdict(list)
        for i, (_, code, _) in enumerate(template.stops):
            if rel[i] is not None:
                positions[code].append(i)

        # Раскладываем наблюдения по рейсам: день рейса — дата (время − минуты шаблона от начала).
        by_run: dict[date, dict[int, datetime]] = defaultdict(dict)
        for code, moment in sorted(seen, key=lambda x: x[1]):
            if code not in positions:
                stats["observation_off_route"] += 1
                continue
            i = positions[code][0]
            start = moment - timedelta(minutes=rel[i])
            run = by_run[start.date()]
            # Станция дважды в маршруте (кольцо) — следующая свободная позиция.
            for j in positions[code]:
                if j not in run:
                    run[j] = moment
                    break

        for day, observed in by_run.items():
            stops = _run_stops(template, rel, observed, crawled, queried)
            if len(stops) < 2:
                stats["too_short"] += 1
                continue
            service_date = stops[0][2].date().isoformat()
            db.execute("INSERT OR REPLACE INTO runs VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (h, service_date, template.number, template.type_code, template.carriers,
                        template.origin, template.dest))
            db.execute("DELETE FROM run_stops WHERE train_hash = ? AND service_date = ?", (h, service_date))
            db.executemany("INSERT INTO run_stops VALUES (?, ?, ?, ?, ?, ?)",
                           [(h, service_date, seq, code, t.isoformat(), int(obs)) for seq, code, t, obs in stops])
            stats["runs"] += 1
            stats["changed"] += int(_differs(template, rel, stops))
    db.commit()
    return dict(stats)


def _run_stops(template: Template, rel: list[float | None], observed: dict[int, datetime],
               crawled: set[str], queried: set[date]) -> list[tuple[int, str, datetime, bool]]:
    """Остановки рейса по порядку: (seq, станция, время, наблюдено ли)."""
    seen_idx = sorted(observed)
    stops: list[tuple[int, str, datetime, bool]] = []
    for i, (seq, code, own) in enumerate(template.stops):
        if i in observed:
            stops.append((seq, code, observed[i], True))
            continue
        if own is None:
            continue  # проезд по шаблону и не наблюдался
        near = min(seen_idx, key=lambda j: abs(j - i))
        estimate = observed[near] + timedelta(minutes=own - rel[near])
        if code in crawled and transport_day(estimate) in queried:
            continue  # расписание этой станции на этот день есть, а поезда в нём нет — не останавливается
        stops.append((seq, code, estimate, False))
    # Время не должно идти назад: выкидываем оценённые остановки, которые этому мешают.
    clean: list[tuple[int, str, datetime, bool]] = []
    for stop in stops:
        while clean and stop[2] < clean[-1][2] and not clean[-1][3]:
            clean.pop()
        if clean and stop[2] < clean[-1][2]:
            continue
        clean.append(stop)
    return clean


def _differs(template: Template, rel: list[float | None], stops) -> bool:
    """Отличается ли рейс от шаблона (кроме сдвига на сутки): для статистики."""
    own = {seq: r for (seq, _, r) in template.stops if r is not None}
    if {s for s, *_ in stops} != set(own):
        return True
    t0 = stops[0][2]
    base = own[stops[0][0]]
    return any((t - t0).total_seconds() / 60 != own[seq] - base for seq, _, t, _ in stops)
