"""Цены электричек со страницы поиска tutu (rasp.php → /etrain/offers).

На странице по паре станций перечислены все пригородные поезда между ними и цена разового
билета для каждого. Цена зависит от пары станций и вида поезда (электричка, Ласточка…),
поэтому одной страницы хватает на все поезда этой пары.

В кэш кладём не страницу целиком (~500 КБ), а выжимку на пару килобайт — см. `trim_search_page`.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta

SEARCH_URL = "https://www.tutu.ru/rasp.php?st1={a}&st2={b}&date={date}"
TRIM_VERSION = 1


@dataclass(frozen=True)
class Offer:
    number: str
    vehicle: str          # код вида поезда у tutu: simple, comfort, swallowBlue, swallow…
    vehicle_name: str
    departure: str        # ISO-время отправления с первой станции пары
    arrival: str
    from_code: str        # старые коды станций tutu (как в расписаниях)
    to_code: str
    price_kop: int | None
    price_type: str       # approximate / exact / absent (цены нет, tutu присылает 0)
    sale_status: str


def _next_data(text: str) -> dict:
    match = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', text, re.S)
    if not match:
        raise ValueError("на странице нет __NEXT_DATA__")
    return json.loads(match.group(1))


def trim_search_page(text: str) -> str:
    """Оставить от страницы поиска только поезда и цены (JSON на пару килобайт)."""
    data = _next_data(text)["props"]["pageProps"]["backendData"]["serverSearchData"] or {}
    if not data.get("dictionary"):  # пара без поездов (например, техническая остановка): tutu не присылает ничего
        return json.dumps({"v": TRIM_VERSION, "offers": []})
    common = data["dictionary"]["common"]
    etrain = data["dictionary"]["etrain"]
    points = {str(pid): str(p.get("etrainId", "")) for pid, p in etrain.get("points", {}).items()}
    offers = []
    for trip in data.get("trips", {}).values():
        if trip.get("offers") and trip["offers"][0].get("offerType") != "etrain":
            continue
        variants = [v for o in trip.get("offers", []) for v in o.get("offerVariants", [])]
        price = variants[0]["price"] if variants else None
        for route_id in trip.get("routeIds", []):
            segment_ids = common["routes"][route_id].get("segmentIds") or []
            if len(segment_ids) != 1:
                continue  # с пересадкой — такие варианты tutu собирает сам, нам не нужны
            seg = common["segments"][segment_ids[0]]
            if seg.get("type") != "etrain":
                continue
            voyage = etrain["voyages"].get(seg["voyageNumber"], {})
            vehicle = etrain["vehicles"].get(seg.get("vehicleId"), {})
            offers.append([
                voyage.get("number", ""),
                vehicle.get("code", ""),
                vehicle.get("name", ""),
                seg["departureDateTime"],
                seg["arrivalDateTime"],
                points.get(str(seg["departureGeoPointId"]), ""),
                points.get(str(seg["arrivalGeoPointId"]), ""),
                round(price["value"]["amount"] * 100 / price["value"].get("fraction", 100)) if price else None,
                price.get("type", "") if price else "",
                variants[0].get("status", {}).get("saleStatus", "") if variants else "",
            ])
    return json.dumps({"v": TRIM_VERSION, "offers": offers}, ensure_ascii=False, separators=(",", ":"))


def parse_search(trimmed: str) -> list[Offer]:
    data = json.loads(trimmed)
    offers = [Offer(*row) for row in data["offers"]]
    # «absent» — tutu цену не знает и пишет 0 ₽; ноль приняли бы за бесплатный проезд.
    return [replace(o, price_kop=None) if o.price_type == "absent" else o for o in offers]


def own_offers(connection, from_code: str, to_code: str, offers: list[Offer]) -> list[Offer]:
    """Поезда именно этой пары станций.

    У станций, где останавливаются и поезда дальнего следования (Владимир, Чудово…), tutu иногда не называет код
    пригородной станции. Такой поезд берём, если в эту минуту он есть в нашем расписании станции.
    """
    minutes: dict[tuple[str, str], set[str]] = {}

    def same(code: str, wanted: str, moment: str, column: str) -> bool:
        if code == wanted:
            return True
        if code not in ("", "None"):
            return False
        if (wanted, column) not in minutes:
            minutes[wanted, column] = {t for (t,) in connection.execute(
                f"SELECT DISTINCT substr({column}, 12, 5) FROM stop_times"
                f" WHERE station_code = ? AND {column} IS NOT NULL", (wanted,))}
        return moment[11:16] in minutes[wanted, column]

    return [o for o in offers if same(o.from_code, from_code, o.departure, "departure")
            and same(o.to_code, to_code, o.arrival, "arrival")]


def save_fares(connection, service_date: str, from_code: str, to_code: str, offers: list[Offer]) -> int:
    """Записать цены пары. Возвращает число прямых поездов именно этой пары."""
    own = own_offers(connection, from_code, to_code, offers)
    connection.execute(
        "INSERT OR REPLACE INTO fare_queries VALUES (?, ?, ?, ?)", (from_code, to_code, service_date, len(own))
    )
    connection.executemany(
        "INSERT OR REPLACE INTO fares VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (from_code, to_code, service_date, o.number, o.vehicle, o.vehicle_name, o.departure, o.price_kop, o.price_type)
            for o in own
        ],
    )
    connection.commit()
    return len(own)


def fetch_fares(fetcher, connection, service_date: str, from_code: str, to_code: str) -> int:
    """Спросить tutu цены пары (из кэша, если уже спрашивали) и сохранить их."""
    day = f"{service_date[8:10]}.{service_date[5:7]}.{service_date[:4]}"
    text = fetcher.fetch(SEARCH_URL.format(a=from_code, b=to_code, date=day), trim=trim_search_page)
    return save_fares(connection, service_date, from_code, to_code, parse_search(text))


def resave_fares(fetcher, connection, service_date: str) -> int:
    """Заново разобрать уже скачанные страницы цен (после правок разбора). Возвращает число пар."""
    day = f"{service_date[8:10]}.{service_date[5:7]}.{service_date[:4]}"
    pairs = connection.execute(
        "SELECT from_code, to_code FROM fare_queries WHERE service_date = ?", (service_date,)).fetchall()
    done = 0
    for a, b in pairs:
        url = SEARCH_URL.format(a=a, b=b, date=day)
        row = fetcher.db.execute("SELECT 1 FROM responses WHERE key = ?", (f"GET {url}",)).fetchone()
        if row:  # в сеть не ходим
            save_fares(connection, service_date, a, b, parse_search(fetcher.fetch(url, trim=trim_search_page)))
            done += 1
    return done


def reference_pairs(connection, service_date: str, references: list[str]) -> list[tuple[str, str]]:
    """Пары «опорная станция → каждая станция, куда от неё идёт прямой поезд» в порядке хода поездов.

    Направление берём то, в котором поезд реально идёт (поиск tutu показывает только его).
    """
    rows = connection.execute(
        "SELECT train_hash, station_code FROM stop_times"
        " WHERE service_date = ? AND (arrival IS NOT NULL OR departure IS NOT NULL) ORDER BY train_hash, seq",
        (service_date,),
    ).fetchall()
    routes: dict[str, list[str]] = {}
    for train, code in rows:
        routes.setdefault(train, []).append(code)
    pairs: dict[tuple[str, str], None] = {}
    seen: set[frozenset[str]] = set()
    for ref in references:
        for route in routes.values():
            if ref not in route:
                continue
            i = route.index(ref)
            for j, code in enumerate(route):
                key = frozenset((ref, code))
                if code == ref or key in seen:
                    continue
                seen.add(key)
                pairs[(ref, code) if j > i else (code, ref)] = None
    return list(pairs)


def end_pairs(trips) -> list[tuple[str, str]]:
    """Пары, нужные модели цен: для каждого поезда O → каждая остановка и каждая остановка → D.

    trips — (номер, тип, остановки) из fares.load_trips. Направление — как идёт поезд.
    """
    pairs: dict[tuple[str, str], None] = {}
    seen: set[frozenset[str]] = set()
    for *_, stops in trips:
        o, d = stops[0], stops[-1]
        for pair in [(o, s) for s in stops[1:]] + [(s, d) for s in stops[1:-1]]:
            key = frozenset(pair)
            if key not in seen:
                seen.add(key)
                pairs[pair] = None
    return list(pairs)


def all_stop_pairs(trips, classes) -> list[tuple[str, str]]:
    """Все пары остановок поездов, чей ценовой класс не «simple» (Ласточки и т. п.).

    Тариф Ласточек — таблица, которую по ценам от концов не восстановить (см. fares.py), зато
    остановок у них немного. classes — функция (номер, тип) → класс или None.
    """
    pairs: dict[tuple[str, str], None] = {}
    seen: set[frozenset[str]] = set()
    for number, type_code, stops in trips:
        if classes(number, type_code) in (None, "simple"):
            continue
        for i in range(len(stops)):
            for j in range(i + 1, len(stops)):
                key = frozenset((stops[i], stops[j]))
                if key not in seen:
                    seen.add(key)
                    pairs[(stops[i], stops[j])] = None
    return list(pairs)


def week_pairs(connection) -> list[tuple[str, str]]:
    """Пары, которых хватит на цены всех поездов базовой недели; уже спрошенные (на любую дату) не повторяем.

    Обычный тариф — по общим опорным концам (fare_refs.py), Ласточки — все пары остановок,
    остальные (РЭКС, Спутник, «Скорый») — от концов каждого поезда.
    """
    from .fare_refs import orient, plan_pairs
    from .fares import load_fares, load_trips, trip_class
    from .geo import distance_km

    # На технических остановках («Пост 60 км (тех.)») пассажиров не сажают, и поиск tutu о них ничего не знает.
    place = {c: (lat, lon) for c, lat, lon in connection.execute(
        "SELECT code, lat, lon FROM stations WHERE lat IS NOT NULL AND name NOT LIKE '%(тех%'")}
    table = load_fares(connection)
    known = {frozenset(p) for p in connection.execute("SELECT from_code, to_code FROM fare_queries")}
    by_class: dict[str, list] = {}
    for number, type_code, stops in load_trips(connection, regular=True):
        stops = [s for s in stops if s in place]
        if len(stops) >= 2:
            by_class.setdefault(trip_class(table, number, type_code) or "", []).append((number, type_code, stops))

    def distance(a: str, b: str) -> float:
        return distance_km(*place[a], *place[b])

    simple = [tuple(s) for _, _, s in by_class.pop("simple", [])]
    pairs = orient(plan_pairs(simple, known, distance), simple)
    for cls, trips in sorted(by_class.items()):
        pairs += all_stop_pairs(trips, lambda *_: cls) if cls.startswith("swallow") else end_pairs(trips)
    unique = {frozenset(p): p for p in reversed(pairs)}
    return [p for p in pairs if unique.pop(frozenset(p), None) and frozenset(p) not in known]


def pair_weekdays(connection, pairs) -> dict[tuple[str, str], set[int]]:
    """По каким дням недели (1 = пн) от первой станции пары уходит поезд базовой недели, идущий через обе.

    Поиск tutu показывает только поезда выбранного дня, а по России много поездов не каждый день.
    """
    wanted = {tuple(p) for p in pairs}
    weekdays = {h: json.loads(w) for h, w in connection.execute("SELECT train_hash, weekdays FROM regular_trains")}
    stops: dict[str, dict[str, tuple[int, int]]] = defaultdict(dict)  # станция → поезд → (место, сдвиг в днях)
    first_date: dict[str, str] = {}
    for h, day, seq, code, moment in connection.execute(
        "SELECT train_hash, service_date, seq, station_code, COALESCE(departure, arrival) FROM stop_times"
        " WHERE arrival IS NOT NULL OR departure IS NOT NULL ORDER BY train_hash, service_date, seq"):
        if h not in weekdays or first_date.setdefault(h, day) != day:
            continue  # у поезда базовой недели берём одну дату
        shift = (date.fromisoformat(moment[:10]) - date.fromisoformat(day)).days
        stops[code].setdefault(h, (seq, shift))
    result: dict[tuple[str, str], set[int]] = {}
    for a, b in wanted:
        days: set[int] = set()
        for h, (i, shift) in stops.get(a, {}).items():
            j = stops.get(b, {}).get(h)
            if j is not None and j[0] > i:
                days |= {(w - 1 + shift) % 7 + 1 for w in weekdays[h]}
        result[a, b] = days
    return result


def next_date(weekdays: set[int], start: date) -> date:
    """Первый день с start, когда ходит поезд; дни неизвестны — сам start."""
    for k in range(7):
        day = start + timedelta(days=k)
        if not weekdays or day.isoweekday() in weekdays:
            return day
    return start
