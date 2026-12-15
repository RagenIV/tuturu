// Совсем другие маршруты: не те же поезда в другое время, а другие линии и пересадки.
//
// Обычный поиск оставляет только варианты, которые хоть в чём-то лучше остальных, поэтому объезд другой дорогой
// (медленнее и не дешевле) в выдачу не попадает. Здесь ищем его отдельно: штрафуем каждый километр, проеханный
// там же, где уже найденные маршруты, и берём самый быстрый вариант, у которого общего пути мало. Потом
// добавляем его к уже найденным и повторяем.

import type { Network } from "./network";
import { searchWindow, type CostFn, type Journey, type SearchOptions } from "./raptor";
import { distanceKm, type Point } from "./tracks";

/** Шаг точек вдоль пути, км. */
const STEP_KM = 2;
/** Ближе этого к пути другого маршрута — тот же путь, км (параллельные линии в одном коридоре — тоже). */
const NEAR_KM = 3;
/** Маршрут возвращается туда, где уже был: точки ближе этого, км… */
const LOOP_NEAR_KM = 1;
/** …если между ними по пути больше этого, км. */
const LOOP_GAP_KM = 10;
/** Штраф — в сотнях метров общего пути. */
const UNITS_PER_KM = 10;

export interface DiverseOptions {
  /** Сколько маршрутов искать. */
  count?: number;
  /** Какая доля пути может совпадать с уже найденными. */
  maxShared?: number;
  /** Во сколько раз дольше самого быстрого ещё показываем. */
  maxSlowdown?: number;
  /** Сколько километров общего пути должен избегать каждый лишний час: иначе объезд того не стоит. */
  kmPerHour?: number;
}

export interface Alternative {
  journey: Journey;
  /** Доля пути, общая с маршрутами, найденными до него (от 0 до 1). */
  shared: number;
}

interface Sample extends Point {
  /** Сколько километров пути представляет точка. */
  km: number;
  /** Километров от начала маршрута. */
  along: number;
}

/** Точки на прямой a → b через ~STEP_KM, каждая — середина своего кусочка. */
function sampleSegment(a: Point, b: Point, along: number, out: Sample[]): number {
  const length = distanceKm(a, b);
  const n = Math.max(1, Math.ceil(length / STEP_KM));
  for (let i = 0; i < n; i++) {
    const t = (i + 0.5) / n;
    out.push({ lat: a.lat + (b.lat - a.lat) * t, lon: a.lon + (b.lon - a.lon) * t, km: length / n, along: along + length * t });
  }
  return along + length;
}

/** Путь маршрута точками: поезда — через все свои остановки, пешие переходы — по прямой. */
export function routeSamples(net: Network, j: Journey): Sample[] {
  const out: Sample[] = [];
  let along = 0;
  for (const leg of j.legs) {
    const stops = leg.kind === "train"
      ? Array.from(net.patterns[leg.trip.pattern]!.stops.subarray(leg.boardPos, leg.alightPos + 1))
      : [leg.from, leg.to];
    for (let i = 0; i + 1 < stops.length; i++) {
      along = sampleSegment(net.stations[stops[i]!]!, net.stations[stops[i + 1]!]!, along, out);
    }
  }
  return out;
}

/** Точки на сетке с ячейкой в cellKm: быстро найти, есть ли рядом точка. */
class Grid<T extends Point> {
  private readonly cells = new Map<string, T[]>();

  constructor(private readonly cellKm: number) {}

  private cell(p: Point): [number, number] {
    return [Math.floor((p.lat * 111.2) / this.cellKm), Math.floor((p.lon * 111.2 * Math.cos((p.lat * Math.PI) / 180)) / this.cellKm)];
  }

  add(p: T): void {
    const [y, x] = this.cell(p);
    const key = `${y}:${x}`;
    const list = this.cells.get(key);
    if (list) list.push(p);
    else this.cells.set(key, [p]);
  }

  /** Есть ли точка ближе km (km не больше ячейки), подходящая под условие. */
  near(p: Point, km: number, accept: (q: T) => boolean = () => true): boolean {
    const [y, x] = this.cell(p);
    for (let dy = -1; dy <= 1; dy++) {
      for (let dx = -1; dx <= 1; dx++) {
        for (const q of this.cells.get(`${y + dy}:${x + dx}`) ?? []) if (accept(q) && distanceKm(p, q) <= km) return true;
      }
    }
    return false;
  }
}

/** Где уже проходят найденные маршруты. */
export class Footprint {
  private readonly grid = new Grid<Point>(NEAR_KM);

  add(samples: readonly Point[]): void {
    for (const s of samples) this.grid.add(s);
  }

  covers(p: Point): boolean {
    return this.grid.near(p, NEAR_KM);
  }

  /** Доля пути маршрута, которая идёт там же, где уже найденные. */
  shared(samples: readonly Sample[]): number {
    let total = 0, common = 0;
    for (const s of samples) {
      total += s.km;
      if (this.covers(s)) common += s.km;
    }
    return total > 0 ? common / total : 0;
  }
}

/** Возвращается ли маршрут туда, где уже проезжал (петля, поездка туда и обратно). */
export function selfIntersects(samples: readonly Sample[]): boolean {
  const grid = new Grid<Sample>(LOOP_NEAR_KM);
  for (const s of samples) {
    if (grid.near(s, LOOP_NEAR_KM, (q) => s.along - q.along > LOOP_GAP_KM)) return true;
    grid.add(s);
  }
  return false;
}

/** Штраф за каждый участок поезда: сколько на нём километров общего пути (по шаблону — остановки у поездов общие). */
function overlapCost(net: Network, footprint: Footprint): CostFn {
  const prefix = new Map<number, Float64Array>();
  return (trip, board, alight) => {
    let sums = prefix.get(trip.pattern);
    if (!sums) {
      const stops = net.patterns[trip.pattern]!.stops;
      sums = new Float64Array(stops.length);
      for (let i = 0; i + 1 < stops.length; i++) {
        const samples: Sample[] = [];
        sampleSegment(net.stations[stops[i]!]!, net.stations[stops[i + 1]!]!, 0, samples);
        let common = 0;
        for (const s of samples) if (footprint.covers(s)) common += s.km;
        sums[i + 1] = sums[i]! + common;
      }
      prefix.set(trip.pattern, sums);
    }
    return Math.round((sums[alight]! - sums[board]!) * UNITS_PER_KM);
  };
}

/**
 * Маршруты, непохожие на found и друг на друга, без петель; не больше options.count, по одному за шаг.
 * Каждый — самый быстрый из тех, у кого общего пути с уже найденными не больше maxShared.
 */
export function* diverseRoutes(
  net: Network, from: number[], to: number[], earliest: number, windowMinutes: number,
  search: SearchOptions, found: readonly Journey[], options: DiverseOptions = {},
): Generator<Alternative, void, void> {
  const { count = 5, maxShared = 0.4, maxSlowdown = 10, kmPerHour = 5 } = options;
  if (!found.length) return;
  const footprint = new Footprint();
  for (const j of found) footprint.add(routeSamples(net, j));
  const fastest = Math.min(...found.map((j) => j.duration));
  const price = search.cost ?? (() => 0);
  for (let n = 0; n < count; n++) {
    const candidates = searchWindow(net, from, to, earliest, windowMinutes, {
      ...search, cost: overlapCost(net, footprint), minKopPerHour: kmPerHour * UNITS_PER_KM, byDuration: false,
    });
    let best: { journey: Journey; shared: number; samples: Sample[] } | undefined;
    for (const journey of candidates) {
      if (journey.duration > fastest * maxSlowdown) continue;
      if (best && (journey.duration > best.journey.duration ||
        (journey.duration === best.journey.duration && journey.transfers >= best.journey.transfers))) continue;
      const samples = routeSamples(net, journey);
      const shared = footprint.shared(samples);
      if (shared > maxShared || selfIntersects(samples)) continue;
      best = { journey, shared, samples };
    }
    if (!best) return;
    // В поиске стоимостью был штраф — вернуть настоящую цену.
    let cost = 0;
    for (const leg of best.journey.legs) {
      if (leg.kind !== "train") continue;
      leg.cost = price(leg.trip, leg.boardPos, leg.alightPos);
      cost += leg.cost;
    }
    best.journey.cost = cost;
    footprint.add(best.samples);
    yield { journey: best.journey, shared: best.shared };
  }
}
