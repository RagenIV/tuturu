"""Извлечение железнодорожных станций и остановочных пунктов из выгрузки OpenStreetMap (.osm.pbf).

Нужен пакет osmium (pyosmium): pip install --user osmium.
Данные OSM распространяются по лицензии ODbL — на сайте нужна подпись «© участники OpenStreetMap».
"""

from __future__ import annotations

import json
from pathlib import Path

RAILWAY_VALUES = {"station", "halt", "stop"}
KEEP_TAGS = (
    "name", "name:ru", "official_name", "alt_name", "old_name", "short_name",
    "railway", "station", "train", "public_transport", "usage",
    "esr:user", "express:user", "uic_ref", "railway:ref", "operator", "network",
)


def extract_stations(pbf_paths: list[Path]) -> list[dict]:
    import osmium  # тяжёлая зависимость нужна только здесь

    found: dict[int, dict] = {}
    for path in pbf_paths:
        processor = (
            osmium.FileProcessor(str(path), osmium.osm.NODE)
            .with_filter(osmium.filter.KeyFilter("railway"))
        )
        for node in processor:
            if node.tags.get("railway") not in RAILWAY_VALUES:
                continue
            if node.tags.get("station") in ("subway", "light_rail", "monorail", "funicular"):
                continue
            if not node.tags.get("name"):
                continue
            found[node.id] = {
                "osm_id": node.id,
                "lat": round(node.location.lat, 6),
                "lon": round(node.location.lon, 6),
                **{k: node.tags[k] for k in KEEP_TAGS if k in node.tags},
            }
    return sorted(found.values(), key=lambda s: s["osm_id"])


def merge(old: list[dict], new: list[dict]) -> list[dict]:
    """Добавить станции новых выгрузок к уже извлечённым; при совпадении id берём новую запись."""
    by_id = {s["osm_id"]: s for s in old} | {s["osm_id"]: s for s in new}
    return sorted(by_id.values(), key=lambda s: s["osm_id"])


def save(stations: list[dict], out: Path) -> None:
    out.write_text(json.dumps(stations, ensure_ascii=False, indent=0), encoding="utf-8")


# ------------------------------------------------------------------ пути

SKIP_USAGE = {"industrial", "military", "tourism", "test", "scientific"}


def extract_railways(pbf_paths: list[Path], tolerance_deg: float = 0.002) -> list[list[tuple[float, float]]]:
    """Железнодорожные линии (без подъездных путей, парков и узкоколеек) — упрощённые ломаные [(lon, lat)].
    tolerance_deg — допуск упрощения: 0.002° — около 100–200 м, на обзорной карте незаметно."""
    import osmium

    lines: list[list[tuple[float, float]]] = []
    seen: set[int] = set()
    for path in pbf_paths:
        processor = (
            osmium.FileProcessor(str(path), osmium.osm.NODE | osmium.osm.WAY)
            .with_locations()
            .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
            .with_filter(osmium.filter.TagFilter(("railway", "rail")))
        )
        for way in processor:
            if way.id in seen or "service" in way.tags or way.tags.get("usage") in SKIP_USAGE:
                continue
            seen.add(way.id)
            try:
                points = [(n.lon, n.lat) for n in way.nodes]
            except osmium.InvalidLocationError:
                points = [(n.lon, n.lat) for n in way.nodes if n.location.valid()]
            if len(points) >= 2:
                lines.append(simplify(points, tolerance_deg))
    return lines


def simplify(points: list[tuple[float, float]], tolerance: float) -> list[tuple[float, float]]:
    """Дуглас — Пекер: выбросить точки, которые отходят от хорды меньше чем на tolerance."""
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        (x1, y1), (x2, y2) = points[a], points[b]
        dx, dy = x2 - x1, y2 - y1
        norm = (dx * dx + dy * dy) ** 0.5
        worst, at = 0.0, -1
        for i in range(a + 1, b):
            x, y = points[i]
            d = abs(dy * (x - x1) - dx * (y - y1)) / norm if norm else ((x - x1) ** 2 + (y - y1) ** 2) ** 0.5
            if d > worst:
                worst, at = d, i
        if worst > tolerance:
            keep[at] = True
            stack += [(a, at), (at, b)]
    return [p for p, k in zip(points, keep) if k]


def save_railways(lines: list[list[tuple[float, float]]], out: Path) -> int:
    """Для сайта: каждая линия — целые числа (1e-4°), первая точка как есть, дальше разности."""
    encoded = []
    for line in lines:
        flat, px, py = [], 0, 0
        for lon, lat in line:
            x, y = round(lon * 1e4), round(lat * 1e4)
            flat += [x - px, y - py]
            px, py = x, y
        encoded.append(flat)
    text = json.dumps({"scale": 1e-4, "lines": encoded}, separators=(",", ":"))
    out.write_text(text, encoding="utf-8")
    return len(text)
