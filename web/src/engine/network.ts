// Сеть пригородного сообщения в форме, удобной для RAPTOR.
// Сырые данные делает pipeline: python -m tuturu export (формат описан в pipeline/tuturu/export.py).

export type Category = "electric" | "electric_seat" | "swallow" | "swallow_seat";

export interface RawNetwork {
  version: 1;
  meta: {
    serviceDate: string;
    base: string;
    categories: Record<Category, string>;
    attribution: string[];
  };
  stations: [code: string, name: string, lat: number, lon: number, approximate: number][];
  trips: [number: string, category: Category, carrier: string, stops: [station: number, arr: number | null, dep: number | null][]][];
  footpaths: [a: number, b: number, minutes: number, meters: number][];
}

export interface Station {
  id: number;
  code: string;
  name: string;
  lat: number;
  lon: number;
  approximate: boolean;
}

export interface Trip {
  id: number;
  number: string;
  category: Category;
  carrier: string;
  pattern: number;
  /** Время по позициям шаблона, минуты от meta.base. */
  arr: Int32Array;
  dep: Int32Array;
}

/** Маршрутный шаблон: поезда с одинаковой последовательностью остановок, которые не обгоняют друг друга. */
export interface Pattern {
  id: number;
  stops: Int32Array;
  /** Поезда, упорядоченные по отправлению (одинаково на каждой остановке). */
  trips: number[];
}

export interface Footpath {
  to: number;
  minutes: number;
  meters: number;
}

export class Network {
  readonly stations: Station[];
  readonly trips: Trip[] = [];
  readonly patterns: Pattern[] = [];
  readonly footpaths: Footpath[][];
  /** Для каждой станции: в каких шаблонах она есть и на какой позиции. */
  readonly patternsAtStop: { pattern: number; pos: number }[][];

  constructor(readonly raw: RawNetwork) {
    this.stations = raw.stations.map(([code, name, lat, lon, approx], id) => ({
      id, code, name, lat, lon, approximate: approx === 1,
    }));
    this.footpaths = this.stations.map(() => []);
    for (const [a, b, minutes, meters] of raw.footpaths) {
      this.footpaths[a]!.push({ to: b, minutes, meters });
      this.footpaths[b]!.push({ to: a, minutes, meters });
    }
    this.buildPatterns();
    this.patternsAtStop = this.stations.map(() => []);
    for (const pattern of this.patterns) {
      pattern.stops.forEach((stop, pos) => this.patternsAtStop[stop]!.push({ pattern: pattern.id, pos }));
    }
  }

  private buildPatterns(): void {
    const groups = new Map<string, Trip[]>();
    this.raw.trips.forEach(([number, category, carrier, stops]) => {
      const arr = new Int32Array(stops.length);
      const dep = new Int32Array(stops.length);
      stops.forEach(([, a, d], i) => {
        arr[i] = a ?? d!; // у начальной остановки нет прибытия
        dep[i] = d ?? a!; // у конечной нет отправления
      });
      const trip: Trip = { id: this.trips.length, number, category, carrier, pattern: -1, arr, dep };
      this.trips.push(trip);
      const key = stops.map(([s]) => s).join(",");
      const group = groups.get(key) ?? [];
      group.push(trip);
      groups.set(key, group);
    });

    for (const [key, group] of groups) {
      const stops = Int32Array.from(key.split(",").map(Number));
      group.sort((a, b) => a.dep[0]! - b.dep[0]!);
      // Раскладываем поезда по шаблонам без обгонов: каждый следующий поезд
      // должен быть не раньше предыдущего на всех остановках.
      const lanes: Trip[][] = [];
      for (const trip of group) {
        const lane = lanes.find((l) => notBefore(trip, l[l.length - 1]!));
        if (lane) lane.push(trip);
        else lanes.push([trip]);
      }
      for (const lane of lanes) {
        const id = this.patterns.length;
        lane.forEach((t) => (t.pattern = id));
        this.patterns.push({ id, stops, trips: lane.map((t) => t.id) });
      }
    }
  }

  stationByName(name: string): Station | undefined {
    const wanted = normalize(name);
    return (
      this.stations.find((s) => normalize(s.name) === wanted) ??
      this.stations.find((s) => normalize(s.name).startsWith(wanted))
    );
  }
}

function notBefore(trip: Trip, previous: Trip): boolean {
  for (let i = 0; i < trip.dep.length; i++) {
    if (trip.dep[i]! < previous.dep[i]! || trip.arr[i]! < previous.arr[i]!) return false;
  }
  return true;
}

function normalize(name: string): string {
  return name.toLowerCase().replace(/ё/g, "е").replace(/[-–\s.]+/g, " ").trim();
}
