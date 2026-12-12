"""Станции всей России, с которых начинается обход (команда russia).

У части регионов на tutu есть списки станций по направлениям, как у Москвы: https://ekburg.tutu.ru/01.php.
У остальных списков нет, и стартовые станции берём из подсказчика поиска. Все станции он не покажет, но это и не
нужно: остальные находятся по маршрутам поездов (NodeCrawl с expand=True). Зарубежных сетей в данных tutu нет —
за границей видны только поезда, которые ходят из России, поэтому обход не разрастается.
"""

from __future__ import annotations

import json
import re
from typing import Callable
from urllib.parse import quote

from .fetch import BlockedError, FetchError, Fetcher
from .node import parse_direction

REGIONS_PAGE = "https://www.tutu.ru/prigorod/"
SPB_DIRECTION = "https://www.tutu.ru/spb/{n:02d}.php"
SPB_DIRECTIONS = range(1, 6)
SUGGEST = "https://{region}.tutu.ru/station/suggest.php?region={region}&name={query}"
# Частые начала названий; «км» находит остановочные пункты. Имя города региона добавляется само.
SUGGEST_QUERIES = ("но", "ко", "кр", "бе", "ма", "по", "са", "км")
_NOT_REGIONS = {"www", "avia", "bus", "hotel", "tours", "avto", "aeroexpress", "lastochka", "bonus", "id", "c"}

_REGION_LINK = re.compile(r'<a[^>]+href="https://([a-z-]+)\.tutu\.ru/"[^>]*>(.*?)</a>', re.S)
_DIRECTION_LINK = re.compile(r'href="(/\d\d\.php)"')


def parse_regions(page: str) -> dict[str, str]:
    """Регионы со страницы «Электрички»: поддомен → город."""
    regions = {}
    for host, text in _REGION_LINK.findall(page):
        name = " ".join(re.sub(r"<[^>]+>", "", text).split())
        if host not in _NOT_REGIONS and name:
            regions[host] = name
    return regions


def parse_suggest(text: str, region: str | None = None) -> dict[str, str]:
    """Подсказки: код → название. Одно название бывает у станций разных регионов: «2024047-samara|2042655-orenburg»;
    region оставляет только станции этого региона."""
    found = {}
    for item in json.loads(text):
        for value in item["value"].split("|"):
            code, _, tag = value.partition("-")
            if region is None or tag == region:
                found[code] = item["label"]
    return found


def seeds(fetcher: Fetcher, only: list[str] | None = None, run: Callable = lambda step: step(),
          log: Callable[[str], None] = print) -> dict[str, str]:
    """Стартовые станции регионов: код → название. run выполняет запрос (например, с ожиданием после капчи)."""
    stations: dict[str, str] = {}

    def add(url: str, parse: Callable[[str], dict[str, str]]) -> None:
        try:
            for code, name in parse(run(lambda: fetcher.fetch(url))).items():
                stations.setdefault(code, name)
        except BlockedError:
            raise
        except (FetchError, ValueError, KeyError) as error:
            log(f"  ! {url}: {error}")

    regions = parse_regions(run(lambda: fetcher.fetch(REGIONS_PAGE)))
    if only:
        regions = {r: regions[r] for r in only}
    else:
        for n in SPB_DIRECTIONS:
            add(SPB_DIRECTION.format(n=n), parse_direction)
    for region, city in regions.items():
        before = len(stations)
        home = f"https://{region}.tutu.ru"
        try:
            directions = sorted(set(_DIRECTION_LINK.findall(run(lambda: fetcher.fetch(home + "/")))))
        except BlockedError:
            raise
        except FetchError as error:
            log(f"  ! {home}: {error}")
            directions = []
        for path in directions:
            add(home + path, parse_direction)
        for query in (city, *SUGGEST_QUERIES):
            add(SUGGEST.format(region=region, query=quote(query)),
                lambda text: parse_suggest(text, region if only else None))
        log(f"  {city}: направлений {len(directions)}, новых станций {len(stations) - before}")
    return stations
