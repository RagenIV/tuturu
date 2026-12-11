"""Извлечение железнодорожных станций и остановочных пунктов из выгрузки OpenStreetMap (.osm.pbf).

Нужен пакет osmium (pyosmium): pip install --user osmium.
Данные OSM распространяются по лицензии ODbL — на сайте нужна подпись «© участники OpenStreetMap».
"""

from __future__ import annotations

import json
from pathlib import Path

RAILWAY_VALUES = {"station", "halt", "stop"}
KEEP_TAGS = (
    "name", "official_name", "alt_name", "old_name", "short_name",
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


def save(stations: list[dict], out: Path) -> None:
    out.write_text(json.dumps(stations, ensure_ascii=False, indent=0), encoding="utf-8")
