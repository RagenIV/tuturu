"""Модель цен: цена любого участка поезда по ценам от его конечных станций.

Собираем у tutu цены от каждой конечной станции поездов до всех их остановок (`prices --refs`).
Цену участка A → B поезда, который идёт из O в D, считаем так:

    цена(A, B) = цена(O, B) + цена(A, D) − цена(O, D)

Это точно для зонного тарифа вида «первая зона + ставка за каждую следующую» (так считают ЦППК
и МТППК), для тарифа по километрам и для поездки через границу двух таких тарифов. Неточно — внутри
особых зон (например, поездки в пределах Москвы по единой цене) и для нелинейных таблиц, поэтому
точность проверяем на случайных участках (`fare-check`). Две станции в одной зоне формула оценила бы
слишком дёшево (одной «надбавкой»), поэтому для них берём цену одной зоны — до ближайшей остановки
следующей зоны.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter, defaultdict

# Виды поездов tutu → ценовой класс. Комфорт, «Стандарт плюс», укороченные составы и Иволги — по билетам обычной
# электрички (проверено на парах, где ходят и те и другие). Спутники, РЭКС и «Скорые» дороже — свои классы.
PRICE_CLASS = {
    "simple": "simple",
    "comfort": "simple",
    "standardPlus": "simple",
    "simpleSixCarriages": "simple",
    "ivolga": "simple",
    "swallowBlue": "swallowBlue",
    "swallow": "swallow",
}
# Дальние поезда tutu иногда показывает и в пригородном поиске — это не наш транспорт.
EXCLUDED_VEHICLES = {"sapsan", "distant", "twoStorey", "aeroexpress"}

# У скорых Ласточек с местами (№ 7xx) цена своя у каждого поезда и меняется со спросом: на одном участке бывает
# и 647, и 5296 ₽. Для обычной недели берём самую низкую — «от».
DYNAMIC_CLASSES = {"swallow"}
# Дороже 3000 ₽ обычная электричка не бывает: у tutu встречаются ошибочные 16 930 ₽.
MAX_SIMPLE_KOP = 300_000

# Если номер поезда не нашёлся в ценах — класс по типу поезда tutu (см. parse.TRAIN_TYPES).
CLASS_BY_TYPE = {1: "simple", 12: "simple", 21: "simple", 16: "simple", 17: "simple",
                 18: "simple", 19: "simple", 20: "simple", 22: "simple", 10: "simple",
                 2: "sputnik", 3: "concept", 6: "regionExpress",
                 8: "swallowBlue", 15: "swallowBlue", 7: "swallow"}


def normalize_number(number: str) -> str:
    """«724В», «6407 Р» → «724», «6407»: буквы у tutu в поиске есть, в расписаниях — нет."""
    return re.sub(r"[^\d/]", "", number or "")


def price_class(vehicle: str) -> str | None:
    if vehicle in EXCLUDED_VEHICLES:
        return None
    return PRICE_CLASS.get(vehicle, vehicle)


class FareTable:
    """Измеренные цены: (класс, станция, станция) → копейки; пары неупорядоченные."""

    def __init__(self) -> None:
        self.prices: dict[tuple[str, str, str], int] = {}
        self.conflicts: list[tuple[str, str, str, list[int]]] = []
        self.class_by_number: dict[str, str] = {}
        self.min_price: dict[str, int] = {}

    @staticmethod
    def key(cls: str, a: str, b: str) -> tuple[str, str, str]:
        return (cls, a, b) if a <= b else (cls, b, a)

    def get(self, cls: str, a: str, b: str) -> int | None:
        if a == b:
            return 0
        return self.prices.get(self.key(cls, a, b))

    def estimate(self, cls: str, stops: list[str], i: int, j: int, use_exact: bool = True) -> tuple[int, bool] | None:
        """Цена участка stops[i] → stops[j] поезда с остановками stops: (копейки, измерена ли точно)."""
        a, b = stops[i], stops[j]
        exact = self.get(cls, a, b)
        if use_exact and exact is not None:
            return exact, True
        o, d = stops[0], stops[-1]
        ob, ad, od = self.get(cls, o, b), self.get(cls, a, d), self.get(cls, o, d)
        if ob is None or ad is None or od is None:
            return None
        if ob == self.get(cls, o, a):
            # A и B в одной зоне: платим за одну зону — как до ближайшей остановки следующей зоны.
            for k in range(j + 1, len(stops)):
                oc = self.get(cls, o, stops[k])
                if oc is not None and oc > ob:
                    ob = oc
                    break
        value = ob + ad - od
        return (value if value > 0 else self.min_price.get(cls, 0)), False


def load_fares(connection: sqlite3.Connection, service_date: str | None = None) -> FareTable:
    """Цены на дату; без даты — за все даты сразу (пары по России спрашиваем на день, когда там ходят поезда)."""
    table = FareTable()
    seen: dict[tuple[str, str, str], Counter] = defaultdict(Counter)
    numbers: dict[str, Counter] = defaultdict(Counter)
    for a, b, number, vehicle, price in connection.execute(
        "SELECT from_code, to_code, number, vehicle, price_kop FROM fares"
        " WHERE (? IS NULL OR service_date = ?) AND price_type != 'absent'",  # старые «цены нет» хранились как 0
        (service_date, service_date)
    ):
        cls = price_class(vehicle)
        if cls is None or price is None or (cls == "simple" and price > MAX_SIMPLE_KOP):
            continue
        seen[FareTable.key(cls, a, b)][price] += 1
        numbers[normalize_number(number)][cls] += 1
    for key, counts in seen.items():
        price = min(counts) if key[0] in DYNAMIC_CLASSES else counts.most_common(1)[0][0]
        table.prices[key] = price
        if len(counts) > 1:
            table.conflicts.append((*key, sorted(counts)))
    for key, price in table.prices.items():
        cls = key[0]
        table.min_price[cls] = min(table.min_price.get(cls, price), price)
    table.class_by_number = {n: c.most_common(1)[0][0] for n, c in numbers.items()}
    return table


def trip_class(table: FareTable, number: str, type_code: int | None) -> str | None:
    return table.class_by_number.get(normalize_number(number)) or CLASS_BY_TYPE.get(type_code or 0)


def load_trips(connection: sqlite3.Connection, service_date: str | None = None, regular: bool = False) -> list[tuple[str, int | None, list[str]]]:
    """Поезда: (номер, тип, станции остановок по порядку). Без даты — все поезда по их шаблонам (страницам);
    regular — только поезда базовой недели."""
    if regular:
        rows = connection.execute("SELECT train_hash, service_date, number, type_code FROM trains"
                                  " JOIN regular_trains USING (train_hash)")
    elif service_date:
        rows = connection.execute("SELECT train_hash, service_date, number, type_code FROM trains WHERE service_date = ?",
                                  (service_date,))
    else:
        rows = connection.execute("SELECT train_hash, MAX(service_date), number, type_code FROM trains GROUP BY 1")
    info = {(h, d): (n, tc) for h, d, n, tc in rows}
    stops: dict[tuple[str, str], list[str]] = defaultdict(list)
    for h, d, code in connection.execute(
        "SELECT train_hash, service_date, station_code FROM stop_times"
        " WHERE (arrival IS NOT NULL OR departure IS NOT NULL) ORDER BY train_hash, service_date, seq"):
        if (h, d) in info:
            stops[(h, d)].append(code)
    return [(*info[k], s) for k, s in stops.items() if len(s) >= 2]
