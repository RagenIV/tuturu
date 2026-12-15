// Сеть пригородного сообщения в форме, удобной для RAPTOR.
// Сырые данные делает pipeline: python -m tuturu export (формат описан в pipeline/tuturu/export.py).

import { distanceKm } from "./tracks";

export type Category = "electric" | "electric_seat" | "swallow" | "swallow_seat";

export type RawTrip = [
  number: string,
  category: Category,
  carrier: string,
  stops: [station: number, arr: number | null, dep: number | null][],
  priceClass?: string | null,
  fareFrom?: string,
  fareTo?: string,
  /** Дни рейса: бит i — выходит в день meta.calendarStart + i. Нет поля — рейс только в день расписания. */
  days?: number,
];

export interface RawNetwork {
  version: 1 | 2 | 3;
  meta: {
    /** v1–2: один день расписания. */
    serviceDate?: string;
    base?: string;
    /** v3: дни, на которые есть расписание, и от какого дня считаются биты календаря рейсов. */
    firstDate?: string;
    lastDate?: string;
    calendarStart?: string;
    /** Базовая неделя: биты 0…6 — дни недели от calendarStart, расписание повторяется на любую дату. */
    repeatWeekly?: boolean;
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

/** Город, в котором несколько станций: ехать можно от любой. */
export interface City {
  name: string;
  stations: number[];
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
  /** Рейс выходит в день поиска + day (−1 — накануне, 1 — на следующий день). */
  day: number;
  /** Время по позициям шаблона, минуты от полуночи дня поиска (по Москве). */
  arr: Int32Array;
  dep: Int32Array;
}

/**
 * Маршрутный шаблон: поезда с одинаковыми остановками, видом и тарифом, которые не обгоняют друг друга. Поэтому
 * из шаблона всегда достаточно рассматривать ближайший поезд: следующий и приедет позже, и стоит столько же.
 */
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

/** Сколько дней после дня поиска разворачиваем рейсы обычно. Дальние поездки на электричках идут по нескольку
 * суток (Челябинск — Петербург — около недели), для них сеть строится с daysAhead побольше. */
export const DAYS_AHEAD = 2;

export class Network {
  /** День поиска (YYYY-MM-DD): время в сети — минуты от его полуночи. */
  readonly date: string;
  readonly stations: Station[];
  readonly trips: Trip[] = [];
  readonly patterns: Pattern[] = [];
  readonly footpaths: Footpath[][];
  /** Для каждой станции: в каких шаблонах она есть и на какой позиции. */
  readonly patternsAtStop: { pattern: number; pos: number }[][];
  private readonly fareByPair = new Map<number, number>();
  /** Номера тарифных классов и кодов станций — из них складывается ключ пары в fareByPair. */
  private readonly classIds = new Map<string, number>();
  private readonly codeIds = new Map<string, number>();
  /**
   * Цены участков по шаблонам: поиск спрашивает цену миллион раз, а различных участков — тысячи. У поездов шаблона
   * тариф общий, поэтому цена зависит только от позиций (посадка × длина шаблона + высадка); null — неизвестна.
   */
  private readonly fareCache: (Fare | null | undefined)[][] = [];

  /** categories — какие виды поездов брать; остальных для поиска как будто нет. По умолчанию все. */
  constructor(readonly raw: RawNetwork, date?: string, private readonly categories?: ReadonlySet<Category>,
              readonly daysAhead = DAYS_AHEAD) {
    this.date = date ?? raw.meta.firstDate ?? raw.meta.serviceDate ?? "";
    this.stations = raw.stations.map(([code, name, lat, lon, approx], id) => ({
      id, code, name, lat, lon, approximate: approx === 1,
    }));
    this.footpaths = this.stations.map(() => []);
    for (const [a, b, minutes, meters] of raw.footpaths) {
      this.footpaths[a]!.push({ to: b, minutes, meters });
      this.footpaths[b]!.push({ to: a, minutes, meters });
    }
    for (const [cls, a, b, kop] of raw.fares?.pairs ?? []) this.fareByPair.set(this.pairKey(cls, a, b), kop);
    this.buildPatterns();
    this.patternsAtStop = this.stations.map(() => []);
    for (const pattern of this.patterns) {
      pattern.stops.forEach((stop, pos) => this.patternsAtStop[stop]!.push({ pattern: pattern.id, pos }));
    }
  }

  private buildPatterns(): void {
    const groups = new Map<string, { stops: Int32Array; trips: Trip[] }>();
    const start = this.raw.meta.calendarStart;
    const dayIndex = start ? daysBetween(start, this.date) : 0;
    const weekly = this.raw.meta.repeatWeekly === true;
    const bit = (day: number) => (weekly ? (((dayIndex + day) % 7) + 7) % 7 : dayIndex + day);
    this.raw.trips.forEach(([number, category, carrier, stops, priceClass, fareFrom, fareTo, days]) => {
      if (this.categories && !this.categories.has(category)) return;
      const stopsKey = stops.map(([s]) => s).join(",");
      for (let day = -1; day <= this.daysAhead; day++) { // накануне — рейсы, идущие после полуночи
        if (days === undefined ? day !== 0 : !runsOn(days, bit(day))) continue;
        const shift = day * 1440;
        const arr = new Int32Array(stops.length);
        const dep = new Int32Array(stops.length);
        stops.forEach(([, a, d], i) => {
          arr[i] = (a ?? d!) + shift; // у начальной остановки нет прибытия
          dep[i] = (d ?? a!) + shift; // у конечной нет отправления
        });
        const trip: Trip = {
          id: this.trips.length, number, category, carrier, pattern: -1, day, arr, dep,
          priceClass: priceClass ?? undefined, fareFrom, fareTo,
        };
        this.trips.push(trip);
        const key = `${stopsKey}|${category}|${priceClass}|${fareFrom}|${fareTo}`;
        let group = groups.get(key);
        if (!group) groups.set(key, (group = { stops: Int32Array.from(stops, ([s]) => s), trips: [] }));
        group.trips.push(trip);
      }
    });

    for (const { stops, trips: group } of groups.values()) {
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

  private pairKey(cls: string, a: string, b: string): number {
    const x = idOf(this.codeIds, a), y = idOf(this.codeIds, b);
    return (idOf(this.classIds, cls) * MAX_CODES + Math.min(x, y)) * MAX_CODES + Math.max(x, y);
  }

  private pairFare(cls: string, a: string, b: string): number | undefined {
    return a === b ? 0 : this.fareByPair.get(this.pairKey(cls, a, b));
  }

  /**
   * Полная цена участка поезда от позиции boardPos до alightPos. Если tutu не называл цену этой пары,
   * считаем по ценам от концов маршрута O и D: цена(A, B) = цена(O, B) + цена(A, D) − цена(O, D)
   * (почему так — pipeline/tuturu/fares.py). undefined — данных не хватает.
   */
  fare(trip: Trip, boardPos: number, alightPos: number): Fare | undefined {
    if (!trip.priceClass) return undefined;
    const n = this.patterns[trip.pattern]!.stops.length;
    const cache = (this.fareCache[trip.pattern] ??= new Array(n * n));
    let value = cache[boardPos * n + alightPos];
    if (value === undefined) value = cache[boardPos * n + alightPos] = this.computeFare(trip, boardPos, alightPos) ?? null;
    return value ?? undefined;
  }

  private computeFare(trip: Trip, boardPos: number, alightPos: number): Fare | undefined {
    const cls = trip.priceClass;
    if (!cls) return undefined;
    const stops = this.patterns[trip.pattern]!.stops;
    const a = this.stations[stops[boardPos]!]!.code;
    const b = this.stations[stops[alightPos]!]!.code;
    const exact = this.pairFare(cls, a, b);
    // У скорых Ласточек цена меняется со спросом, собрана самая низкая — это не точная цена.
    if (exact !== undefined) return { kop: exact, exact: cls !== "swallow" };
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

  /**
   * Станция по названию или его началу. Полное совпадение важнее целого слова («Смоленск» — это
   * «Смоленск Центральный», а не «Смоленское»), целое слово важнее его части. Среди равных — не сортировочная
   * и не товарная, затем та, где останавливается больше поездов.
   */
  stationByName(name: string): Station | undefined {
    const wanted = normalize(name);
    if (!wanted) return undefined;
    let best: Station | undefined;
    let bestRank: number[] = [];
    for (const station of this.stations) {
      const full = normalize(station.name);
      if (!full.startsWith(wanted) || !this.patternsAtStop[station.id]!.length) continue;
      const kind = full === wanted ? 2 : /[\p{L}\p{N}]/u.test(full[wanted.length]!) ? 0 : 1;
      const passenger = FREIGHT.test(full) ? 0 : 1;
      const rank = [kind, passenger, this.trainsAt(station.id)];
      const diff = rank.map((r, i) => r - (bestRank[i] ?? -1)).find((d) => d !== 0) ?? 0;
      if (diff > 0) [best, bestRank] = [station, rank];
    }
    return best;
  }

  /** Сколько поездов останавливается на станции (за дни, загруженные в эту сеть). */
  private trainsAt(stop: number): number {
    return this.patternsAtStop[stop]!.reduce((sum, p) => sum + this.patterns[p.pattern]!.trips.length, 0);
  }

  /**
   * Города с несколькими станциями: «Москва» → все московские вокзалы. Город узнаём по станциям вида «Тула-1» или
   * «Ярославль-Главный»; к нему относятся станции, чьё название начинается с города, не дальше CITY_RADIUS_KM
   * от самой оживлённой. Если есть станция, названная просто именем города, группа не нужна.
   */
  cities(): City[] {
    const active = this.stations
      .filter((s) => this.patternsAtStop[s.id]!.length > 0)
      .map((s) => ({ s, full: normalize(s.name) }));
    const exact = new Set(active.map((a) => a.full));
    const found = new Map<string, City>();
    for (const { s, full } of active) {
      const match = CITY_STATION.exec(full);
      const key = match?.[1];
      if (!key || NOT_A_CITY.test(key) || exact.has(key) || found.has(key)) continue;
      const members = active.filter((a) => a.full.startsWith(`${key} `) && !FREIGHT.test(a.full)).map((a) => a.s);
      if (members.length < 2) continue;
      const main = members.reduce((a, b) => (this.trainsAt(b.id) > this.trainsAt(a.id) ? b : a));
      const ids = members.filter((m) => distanceKm(m, main) <= CITY_RADIUS_KM).map((m) => m.id);
      // Имя города — начало названия станции: нормализация не меняет длину слов, только разделители.
      if (ids.length > 1) found.set(key, { name: s.name.slice(0, key.length), stations: ids });
    }
    return [...found.values()].sort((a, b) => a.name.localeCompare(b.name, "ru"));
  }

  cityByName(name: string): City | undefined {
    const wanted = normalize(name);
    return this.cities().find((c) => normalize(c.name) === wanted);
  }
}

function runsOn(days: number, bit: number): boolean {
  return bit >= 0 && bit < 31 && (days & (1 << bit)) !== 0;
}

/** Сколько дней от a до b (даты YYYY-MM-DD). */
export function daysBetween(a: string, b: string): number {
  return Math.round((Date.parse(`${b}T00:00:00Z`) - Date.parse(`${a}T00:00:00Z`)) / 86_400_000);
}

/** Дата на n дней позже (YYYY-MM-DD). */
export function addDays(date: string, n: number): string {
  return new Date(Date.parse(`${date}T00:00:00Z`) + n * 86_400_000).toISOString().slice(0, 10);
}

/** Больше, чем кодов станций может встретиться: ключ пары остаётся точным целым числом. */
const MAX_CODES = 1 << 20;

/** Порядковый номер строки; новой даёт следующий. */
function idOf(ids: Map<string, number>, text: string): number {
  let id = ids.get(text);
  if (id === undefined) ids.set(text, (id = ids.size));
  return id;
}

function notBefore(trip: Trip, previous: Trip): boolean {
  for (let i = 0; i < trip.dep.length; i++) {
    if (trip.dep[i]! < previous.dep[i]! || trip.arr[i]! < previous.arr[i]!) return false;
  }
  return true;
}

const CITY_RADIUS_KM = 25;
const FREIGHT = /(^|[^\p{L}])(сорт|товарн)/u;
const CITY_STATION = /^(.+?) (?:\d+(?= |$)(?! км)|пасс|главн|центральн|сорт|товарн)/u;
const NOT_A_CITY = /^(пл|платформа|пост|рзд|разъезд|о п|оп|бп|блокпост|блок пост)( |$)/;

function normalize(name: string): string {
  return name.toLowerCase().replace(/ё/g, "е").replace(/[-–\s.]+/g, " ").trim();
}
