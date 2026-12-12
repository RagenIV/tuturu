// Карта: подложка OpenFreeMap, линии сети по перевозчикам (слой ППК), станции, подсветка маршрута.
import * as maplibregl from "maplibre-gl";
import type { GeoJSONSource, LngLatLike } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
// MapLibre 6 ищет worker рядом с собой; после сборки Vite его там нет, поэтому указываем путь явно.
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";

maplibregl.setWorkerUrl(workerUrl);
import type { Network } from "./engine/network";
import type { Journey } from "./engine/raptor";
import { Tracks } from "./engine/tracks";

const STYLE = "https://tiles.openfreemap.org/styles/positron";
const PALETTE = ["#2563eb", "#c2410c", "#7c3aed", "#0d9488", "#db2777", "#ca8a04", "#4d7c0f", "#0891b2", "#9f1239", "#57534e"];
export const ROUTE_COLOR = "#e11d48";

type Feature = GeoJSON.Feature<GeoJSON.Geometry, Record<string, unknown>>;

export interface StationClickHandlers {
  onFrom(stationId: number): void;
  onTo(stationId: number): void;
}

export class MapView {
  readonly map: maplibregl.Map;
  readonly carrierColors = new Map<string, string>();
  private hidden = new Set<string>();
  private readonly tracks: Tracks;
  /** Выделенный маршрут. Его могли выбрать до загрузки карты — тогда он рисуется вместе со слоями. */
  private route: { lines: Feature[]; points: Feature[] } = { lines: [], points: [] };

  constructor(container: HTMLElement, private net: Network, private handlers: StationClickHandlers) {
    this.tracks = new Tracks(net.stations, net.patterns.flatMap((p) =>
      Array.from(p.stops.slice(1), (stop, i) => [p.stops[i]!, stop] as const)));
    this.map = new maplibregl.Map({
      container,
      style: STYLE,
      bounds: this.bounds(),
      fitBoundsOptions: { padding: 40 },
      attributionControl: { compact: true },
    });
    this.map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    this.assignColors();
    this.map.on("load", () => this.addLayers());
  }

  /** Основной перевозчик поезда (первый из списка через «/»). */
  static mainCarrier(carrier: string): string {
    return carrier.split("/")[0]!.trim() || "Перевозчик не указан";
  }

  private bounds(): maplibregl.LngLatBoundsLike {
    const lons = this.net.stations.map((s) => s.lon);
    const lats = this.net.stations.map((s) => s.lat);
    return [[Math.min(...lons), Math.min(...lats)], [Math.max(...lons), Math.max(...lats)]];
  }

  private assignColors(): void {
    const counts = new Map<string, number>();
    for (const trip of this.net.trips) {
      const c = MapView.mainCarrier(trip.carrier);
      counts.set(c, (counts.get(c) ?? 0) + 1);
    }
    [...counts.entries()]
      .sort((a, b) => b[1] - a[1])
      .forEach(([carrier], i) => this.carrierColors.set(carrier, PALETTE[i % PALETTE.length]!));
  }

  /** Отрезки между соседними станциями (поезда без остановок ведём по линии, см. tracks.ts); цвет — по перевозчику, который ходит там чаще всего. */
  private segmentFeatures(): Feature[] {
    const segments = new Map<string, { a: number; b: number; carriers: Map<string, number> }>();
    for (const pattern of this.net.patterns) {
      const carrier = MapView.mainCarrier(this.net.trips[pattern.trips[0]!]!.carrier);
      if (this.hidden.has(carrier)) continue;
      for (let i = 0; i + 1 < pattern.stops.length; i++) {
        const path = this.tracks.path(pattern.stops[i]!, pattern.stops[i + 1]!);
        for (let j = 0; j + 1 < path.length; j++) {
          const a = Math.min(path[j]!, path[j + 1]!);
          const b = Math.max(path[j]!, path[j + 1]!);
          const key = `${a}-${b}`;
          const seg = segments.get(key) ?? { a, b, carriers: new Map() };
          seg.carriers.set(carrier, (seg.carriers.get(carrier) ?? 0) + pattern.trips.length);
          segments.set(key, seg);
        }
      }
    }
    return [...segments.values()].map(({ a, b, carriers }) => {
      const top = [...carriers.entries()].sort((x, y) => y[1] - x[1])[0]![0];
      return {
        type: "Feature",
        properties: { color: this.carrierColors.get(top) ?? "#888", carrier: top },
        geometry: { type: "LineString", coordinates: [this.lngLat(a), this.lngLat(b)] },
      };
    });
  }

  private stationFeatures(): Feature[] {
    return this.net.stations.map((s) => ({
      type: "Feature",
      id: s.id,
      properties: {
        id: s.id,
        name: s.name,
        approximate: s.approximate,
        trains: this.trainsAt(s.id),
      },
      geometry: { type: "Point", coordinates: this.lngLat(s.id) },
    }));
  }

  private trainPath(net: Network, pattern: number, boardPos: number, alightPos: number): number[] {
    const stops = net.patterns[pattern]!.stops;
    const path = [stops[boardPos]!];
    for (let i = boardPos; i < alightPos; i++) path.push(...this.tracks.path(stops[i]!, stops[i + 1]!).slice(1));
    return path;
  }

  /** День, за который посчитаны поезда на карте: в базовой неделе это её первый день, например вторник. */
  get dayName(): string {
    if (!this.net.raw.meta.repeatWeekly) return "за день";
    const names = ["воскресенье", "понедельник", "вторник", "среду", "четверг", "пятницу", "субботу"];
    return `за ${names[new Date(`${this.net.date}T00:00:00Z`).getUTCDay()]}`;
  }

  /** Сколько поездов останавливается здесь в первый день выгрузки (в сети есть и рейсы соседних дней). */
  private trainsAt(stationId: number): number {
    return this.net.patternsAtStop[stationId]!.reduce(
      (n, p) => n + this.net.patterns[p.pattern]!.trips.filter((t) => this.net.trips[t]!.day === 0).length, 0);
  }

  private lngLat(stationId: number): [number, number] {
    const s = this.net.stations[stationId]!;
    return [s.lon, s.lat];
  }

  private addLayers(): void {
    const map = this.map;
    map.addSource("segments", { type: "geojson", data: { type: "FeatureCollection", features: this.segmentFeatures() } });
    map.addSource("stations", { type: "geojson", data: { type: "FeatureCollection", features: this.stationFeatures() } });
    map.addSource("route", { type: "geojson", data: { type: "FeatureCollection", features: this.route.lines } });
    map.addSource("route-points", { type: "geojson", data: { type: "FeatureCollection", features: this.route.points } });

    map.addLayer({
      id: "segments", type: "line", source: "segments",
      layout: { "line-cap": "round", "line-join": "round" },
      paint: {
        "line-color": ["get", "color"],
        "line-width": ["interpolate", ["linear"], ["zoom"], 5, 1.8, 10, 3.5],
        "line-opacity": 0.75,
      },
    });
    map.addLayer({
      id: "stations", type: "circle", source: "stations",
      paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 5, 0.5, 7, 1.2, 9, 3, 13, 6],
        "circle-color": ["case", ["get", "approximate"], "#ffffff", "#3f3a35"],
        "circle-stroke-color": "#3f3a35",
        "circle-stroke-width": ["interpolate", ["linear"], ["zoom"], 5, 0, 9, ["case", ["get", "approximate"], 1.2, 0.6]],
      },
    });
    map.addLayer({
      id: "station-labels", type: "symbol", source: "stations", minzoom: 9,
      layout: {
        "text-field": ["get", "name"], "text-font": ["Noto Sans Regular"], "text-size": 11,
        "text-offset": [0.6, 0], "text-anchor": "left", "text-optional": true,
      },
      paint: { "text-color": "#3f3a35", "text-halo-color": "#fff", "text-halo-width": 1.2 },
    });
    map.addLayer({
      id: "route-casing", type: "line", source: "route", filter: ["==", ["get", "kind"], "train"],
      layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": "#fff", "line-width": 9 },
    });
    map.addLayer({
      id: "route-train", type: "line", source: "route", filter: ["==", ["get", "kind"], "train"],
      layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": ROUTE_COLOR, "line-width": 5 },
    });
    map.addLayer({
      id: "route-walk", type: "line", source: "route", filter: ["==", ["get", "kind"], "walk"],
      paint: { "line-color": ROUTE_COLOR, "line-width": 3, "line-dasharray": [1, 1.5] },
    });
    map.addLayer({
      id: "route-points", type: "circle", source: "route-points",
      paint: {
        "circle-radius": ["match", ["get", "role"], "transfer", 5, 7],
        "circle-color": ["match", ["get", "role"], "from", "#15803d", "to", ROUTE_COLOR, "#ffffff"],
        "circle-stroke-color": ROUTE_COLOR, "circle-stroke-width": 2,
      },
    });
    map.addLayer({
      id: "route-labels", type: "symbol", source: "route-points",
      layout: {
        "text-field": ["get", "name"], "text-font": ["Noto Sans Bold"], "text-size": 12,
        "text-offset": [0.9, 0], "text-anchor": "left", "text-allow-overlap": true,
      },
      paint: { "text-color": "#1c1b1a", "text-halo-color": "#fff", "text-halo-width": 1.5 },
    });

    // Точки станций мелкие, поэтому ищем ближайшую в радиусе нескольких пикселей от курсора.
    const nearest = (p: maplibregl.Point): number | undefined => {
      const r = 8;
      const hits = map.queryRenderedFeatures([[p.x - r, p.y - r], [p.x + r, p.y + r]], { layers: ["stations"] });
      let best: number | undefined, bestD = Infinity;
      for (const f of hits) {
        const id = Number(f.properties.id);
        const q = map.project(this.lngLat(id));
        const d = (q.x - p.x) ** 2 + (q.y - p.y) ** 2;
        if (d < bestD) { bestD = d; best = id; }
      }
      return best;
    };
    map.on("mousemove", (e) => (map.getCanvas().style.cursor = nearest(e.point) === undefined ? "" : "pointer"));
    map.on("click", (e) => {
      const id = nearest(e.point);
      if (id !== undefined) this.showStationPopup(id, this.lngLat(id));
    });
  }

  private showStationPopup(id: number, at: LngLatLike): void {
    const s = this.net.stations[id]!;
    const trains = this.trainsAt(id);
    const el = document.createElement("div");
    el.innerHTML = `<strong></strong><div class="muted"></div><div class="popup-actions">
      <button data-act="from">Отсюда</button><button data-act="to">Сюда</button></div>`;
    el.querySelector("strong")!.textContent = s.name;
    el.querySelector(".muted")!.textContent =
      `поездов ${this.dayName}: ${trains}` + (s.approximate ? " · место на карте приблизительное" : "");
    const popup = new maplibregl.Popup({ closeButton: false }).setLngLat(at).setDOMContent(el).addTo(this.map);
    el.querySelector('[data-act="from"]')!.addEventListener("click", () => { this.handlers.onFrom(id); popup.remove(); });
    el.querySelector('[data-act="to"]')!.addEventListener("click", () => { this.handlers.onTo(id); popup.remove(); });
  }

  setCarrierVisible(carrier: string, visible: boolean): void {
    if (visible) this.hidden.delete(carrier);
    else this.hidden.add(carrier);
    (this.map.getSource("segments") as GeoJSONSource | undefined)?.setData({
      type: "FeatureCollection", features: this.segmentFeatures(),
    });
  }

  showJourney(journey?: Journey, net: Network = this.net): void {
    const features: Feature[] = [];
    const points: Feature[] = [];
    if (journey) {
      for (const leg of journey.legs) {
        const coords =
          leg.kind === "train"
            ? this.trainPath(net, leg.trip.pattern, leg.boardPos, leg.alightPos).map((s) => this.lngLat(s))
            : [this.lngLat(leg.from), this.lngLat(leg.to)];
        features.push({ type: "Feature", properties: { kind: leg.kind }, geometry: { type: "LineString", coordinates: coords } });
      }
      const ends = journey.legs.map((l) => [l.from, l.to] as const);
      const roles = new Map<number, string>();
      ends.forEach(([a, b]) => { roles.set(a, roles.get(a) ?? "transfer"); roles.set(b, roles.get(b) ?? "transfer"); });
      roles.set(journey.legs[0]!.from, "from");
      roles.set(journey.legs.at(-1)!.to, "to");
      for (const [id, role] of roles) {
        points.push({
          type: "Feature",
          properties: { role, name: this.net.stations[id]!.name },
          geometry: { type: "Point", coordinates: this.lngLat(id) },
        });
      }
    }
    this.route = { lines: features, points };
    (this.map.getSource("route") as GeoJSONSource | undefined)?.setData({ type: "FeatureCollection", features });
    (this.map.getSource("route-points") as GeoJSONSource | undefined)?.setData({ type: "FeatureCollection", features: points });
    if (journey && features.length) {
      const all = features.flatMap((f) => (f.geometry as GeoJSON.LineString).coordinates as [number, number][]);
      const bounds = all.reduce((b, c) => b.extend(c), new maplibregl.LngLatBounds(all[0]!, all[0]!));
      this.map.fitBounds(bounds, { padding: 60, maxZoom: 12, duration: 600 });
    }
  }
}
