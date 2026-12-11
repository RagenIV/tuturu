// Сеть пригородного сообщения в форме, удобной для RAPTOR.
// Сырые данные делает pipeline: python -m tuturu export (формат описан в pipeline/tuturu/export.py).

export type Category = "electric" | "electric_seat" | "swallow" | "swallow_seat";

export type RawTrip = [
  number: string,
  category: Category,
  carrier: string,
  stops: [station: number, arr: number | null, dep: number | null][],
  priceClass?: string | null,
  fareFrom?: string,
  fareTo?: string,
];

export interface RawNetwork {
  version: 1 | 2;
  meta: {
    serviceDate: string;
    base: string;
    categories: Record<Category, string>;
    attribution: string[];
  };
  stations: [code: string, name: string, lat: number, lon: number, approximate: number][];
  trips: RawTrip[];
  footpaths: [a: number, b: number, minutes: number, meters: number][];
  /** Цены tutu по неупорядоченным парам станций (коды), копейки. */
  fares?: { min: Record<string, number>; pairs: [cls: string, a: string, b: string, kop: number][] };
}

/** Цена участка: копейки и точная ли она (tutu назвал её для этой пары) или рассчитана по модели. */
export interface Fare {
  kop: number;
  exact: boolean;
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
  /** Ценовой класс tutu (simple, swallowBlue, swallow…); undefined — цена неизвестна. */
  priceClass?: string;
  /** Коды настоящих начальной и конечной станций маршрута — по ним считается цена участка. */
  fareFrom?: string;
  fareTo?: string;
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
  private readonly fareByPair = new Map<string, number>();

  constructor(readonly raw: RawNetwork) {
    this.stations = raw.stations.map(([code, name, lat, lon, approx], id) => ({
      id, code, name, lat, lon, approximate: approx === 1,
    }));
    this.footpaths = this.stations.map(() => []);
    for (const [a, b, minutes, meters] of raw.footpaths) {
      this.footpaths[a]!.push({ to: b, minutes, meters });
      this.footpaths[b]!.push({ to: a, minutes, meters });
    }
    for (const [cls, a, b, kop] of raw.fares?.pairs ?? []) this.fareByPair.set(pairKey(cls, a, b), kop);
    this.buildPatterns();
    this.patternsAtStop = this.stations.map(() => []);
    for (const pattern of this.patterns) {
      pattern.stops.forEach((stop, pos) => this.patternsAtStop[stop]!.push({ pattern: pattern.id, pos }));
    }
  }

  private buildPatterns(): void {
    const groups = new Map<string, Trip[]>();
    this.raw.trips.forEach(([number, category, carrier, stops, priceClass, fareFrom, fareTo]) => {
      const arr = new Int32Array(stops.length);
      const dep = new Int32Array(stops.length);
      stops.forEach(([, a, d], i) => {
        arr[i] = a ?? d!; // у начальной остановки нет прибытия
        dep[i] = d ?? a!; // у конечной нет отправления
      });
      const trip: Trip = {
        id: this.trips.length, number, category, carrier, pattern: -1, arr, dep,
        priceClass: priceClass ?? undefined, fareFrom, fareTo,
      };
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

  private pairFare(cls: string, a: string, b: string): number | undefined {
    return a === b ? 0 : this.fareByPair.get(pairKey(cls, a, b));
  }

  /**
   * Полная цена участка поезда от позиции boardPos до alightPos. Если tutu не называл цену этой пары,
   * считаем по ценам от концов маршрута O и D: цена(A, B) = цена(O, B) + цена(A, D) − цена(O, D)
   * (почему так — pipeline/tuturu/fares.py). undefined — данных не хватает.
   */
  fare(trip: Trip, boardPos: number, alightPos: number): Fare | undefined {
    const cls = trip.priceClass;
    if (!cls) return undefined;
    const stops = this.patterns[trip.pattern]!.stops;
    const a = this.stations[stops[boardPos]!]!.code;
    const b = this.stations[stops[alightPos]!]!.code;
    const exact = this.pairFare(cls, a, b);
    if (exact !== undefined) return { kop: exact, exact: true };
    const o = trip.fareFrom, d = trip.fareTo;
    if (!o || !d) return undefined;
    let ob = this.pairFare(cls, o, b);
    const ad = this.pairFare(cls, a, d), od = this.pairFare(cls, o, d);
    if (ob === undefined || ad === undefined || od === undefined) return undefined;
    if (ob === this.pairFare(cls, o, a)) {
      // A и B в одной зоне: платим за одну зону — как до ближайшей остановки следующей зоны.
      for (let k = alightPos + 1; k < stops.length; k++) {
        const oc = this.pairFare(cls, o, this.stations[stops[k]!]!.code);
        if (oc !== undefined && oc > ob) { ob = oc; break; }
      }
    }
    const value = ob + ad - od;
    return { kop: value > 0 ? value : this.raw.fares?.min[cls] ?? 0, exact: false };
  }

  stationByName(name: string): Station | undefined {
    const wanted = normalize(name);
    return (
      this.stations.find((s) => normalize(s.name) === wanted) ??
      this.stations.find((s) => normalize(s.name).startsWith(wanted))
    );
  }
}

function pairKey(cls: string, a: string, b: string): string {
  return a < b ? `${cls}|${a}|${b}` : `${cls}|${b}|${a}`;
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
