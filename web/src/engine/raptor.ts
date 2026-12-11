// RAPTOR (Delling, Pajor, Werneck, 2012): поиск маршрутов по раундам.
// Раунд k находит лучшие прибытия на станции, использующие ровно k поездов (k − 1 пересадку).
// Поверх него — поиск в окне отправления: все варианты, не хуже друг друга по
// (отправление позже, прибытие раньше, меньше пересадок).

import type { Footpath, Network, Trip } from "./network";

/** Запас на пересадку по умолчанию, минут. */
export const DEFAULT_TRANSFER_MINUTES = 5;

export interface SearchOptions {
  /** Сколько пересадок максимум (поездов будет на одну больше). Не задано — без ограничения. */
  maxTransfers?: number;
  /**
   * Запас на пересадку, минут: на той же станции — ровно он, между разными станциями —
   * он плюс время пешком. По умолчанию DEFAULT_TRANSFER_MINUTES.
   */
  minTransferMinutes?: number;
}

export interface TrainLeg {
  kind: "train";
  trip: Trip;
  from: number;
  to: number;
  boardPos: number;
  alightPos: number;
  departure: number;
  arrival: number;
}

export interface WalkLeg {
  kind: "walk";
  from: number;
  to: number;
  departure: number;
  arrival: number;
  meters: number;
}

export type Leg = TrainLeg | WalkLeg;

export interface Journey {
  departure: number;
  arrival: number;
  duration: number;
  transfers: number;
  legs: Leg[];
}

const INF = 0x3fffffff;

type Label =
  | { kind: "origin"; time: number }
  | { kind: "trip"; time: number; round: number; trip: number; boardStop: number; boardPos: number; alightPos: number }
  | { kind: "walk"; time: number; round: number; fromStop: number; path: Footpath; minutes: number };

/** Одна «вспышка» RAPTOR: выезжаем со станций origins не раньше их времени. */
export function raptor(
  net: Network,
  origins: Map<number, number>,
  options: SearchOptions = {},
): (Label | undefined)[][] {
  // Без ограничения раунды идут, пока что-то улучшается: время прибытия только уменьшается, так что это конечно.
  const maxRounds = options.maxTransfers === undefined ? Infinity : options.maxTransfers + 1;
  const transferBuffer = options.minTransferMinutes ?? DEFAULT_TRANSFER_MINUTES;
  const walkMinutes = (path: Footpath) => path.minutes + transferBuffer;
  const n = net.stations.length;
  const best = new Int32Array(n).fill(INF);
  const rounds: (Label | undefined)[][] = [];

  const round0: (Label | undefined)[] = new Array(n);
  let marked = new Set<number>();
  for (const [stop, time] of origins) {
    if (time < best[stop]!) {
      round0[stop] = { kind: "origin", time };
      best[stop] = time;
      marked.add(stop);
    }
  }
  // Пешком от станции отправления до соседней тоже можно.
  for (const stop of [...marked]) {
    for (const path of net.footpaths[stop]!) {
      const minutes = walkMinutes(path);
      const time = round0[stop]!.time + minutes;
      if (time < best[path.to]!) {
        round0[path.to] = { kind: "walk", time, round: 0, fromStop: stop, path, minutes };
        best[path.to] = time;
        marked.add(path.to);
      }
    }
  }
  rounds.push(round0);

  for (let k = 1; k <= maxRounds && marked.size > 0; k++) {
    const previous = rounds[k - 1]!;
    const current = previous.slice(); // лучшее «не более чем k поездами» начинается с k − 1
    const improved = new Set<number>();

    // Для каждого шаблона — самая ранняя позиция, где его стоит начать просматривать.
    const queue = new Map<number, number>();
    for (const stop of marked) {
      for (const { pattern, pos } of net.patternsAtStop[stop]!) {
        const known = queue.get(pattern);
        if (known === undefined || pos < known) queue.set(pattern, pos);
      }
    }

    for (const [patternId, startPos] of queue) {
      const pattern = net.patterns[patternId]!;
      let tripIdx = -1; // индекс в pattern.trips
      let boardPos = -1;
      for (let pos = startPos; pos < pattern.stops.length; pos++) {
        const stop = pattern.stops[pos]!;
        if (tripIdx >= 0) {
          const trip = net.trips[pattern.trips[tripIdx]!]!;
          const arrival = trip.arr[pos]!;
          if (arrival < best[stop]!) {
            current[stop] = {
              kind: "trip", time: arrival, round: k, trip: trip.id,
              boardStop: pattern.stops[boardPos]!, boardPos, alightPos: pos,
            };
            best[stop] = arrival;
            improved.add(stop);
          }
        }
        // Можно ли здесь сесть на поезд раньше текущего?
        const reached = previous[stop];
        if (!reached) continue;
        const ready = reached.time + (reached.kind === "trip" ? transferBuffer : 0);
        const candidate = earliestTrip(net, pattern.trips, pos, ready);
        if (candidate >= 0 && (tripIdx < 0 || candidate < tripIdx)) {
          tripIdx = candidate;
          boardPos = pos;
        }
      }
    }

    // Пешие переходы — только после поезда (две прогулки подряд не склеиваем).
    for (const stop of [...improved]) {
      const label = current[stop]!;
      for (const path of net.footpaths[stop]!) {
        const minutes = walkMinutes(path);
        const time = label.time + minutes;
        if (time < best[path.to]!) {
          current[path.to] = { kind: "walk", time, round: k, fromStop: stop, path, minutes };
          best[path.to] = time;
          improved.add(path.to);
        }
      }
    }

    rounds.push(current);
    marked = improved;
  }
  return rounds;
}

/** Индекс первого поезда шаблона, отправляющегося с позиции pos не раньше ready (поезда упорядочены). */
function earliestTrip(net: Network, trips: number[], pos: number, ready: number): number {
  let lo = 0;
  let hi = trips.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (net.trips[trips[mid]!]!.dep[pos]! < ready) lo = mid + 1;
    else hi = mid;
  }
  return lo < trips.length ? lo : -1;
}

/** Собрать маршрут до станции target из меток раунда k. */
function reconstruct(
  net: Network,
  rounds: (Label | undefined)[][],
  target: number,
  k: number,
): Journey | undefined {
  const legs: Leg[] = [];
  let stop = target;
  let label = rounds[k]![stop];
  if (!label) return undefined;
  while (label.kind !== "origin") {
    if (label.kind === "trip") {
      const trip = net.trips[label.trip]!;
      legs.push({
        kind: "train", trip, from: label.boardStop, to: stop,
        boardPos: label.boardPos, alightPos: label.alightPos,
        departure: trip.dep[label.boardPos]!, arrival: label.time,
      });
      stop = label.boardStop;
      label = rounds[label.round - 1]![stop];
    } else {
      legs.push({
        kind: "walk", from: label.fromStop, to: stop,
        departure: label.time - label.minutes, arrival: label.time, meters: label.path.meters,
      });
      stop = label.fromStop;
      label = rounds[label.round]![stop];
    }
    if (!label) return undefined; // не должно случаться: значит, метки рассогласованы
  }
  legs.reverse();
  const trains = legs.filter((l) => l.kind === "train").length;
  if (trains === 0) return undefined;
  // Пешком до первого поезда выходим впритык к его отправлению, а не с начала окна.
  const first = legs[0]!;
  if (first.kind === "walk" && legs[1]?.kind === "train") {
    const shift = legs[1].departure - first.arrival;
    first.departure += shift;
    first.arrival += shift;
  }
  const departure = legs[0]!.departure;
  const arrival = legs[legs.length - 1]!.arrival;
  return { departure, arrival, duration: arrival - departure, transfers: trains - 1, legs };
}

/**
 * Все разумные варианты из from в to с отправлением в окне [earliest, earliest + windowMinutes].
 * Вариант остаётся, если никакой другой не выезжает позже, не приезжает раньше и не имеет меньше пересадок
 * одновременно (то есть не хуже по всем трём).
 */
export function searchWindow(
  net: Network,
  from: number[],
  to: number[],
  earliest: number,
  windowMinutes: number,
  options: SearchOptions = {},
): Journey[] {
  const targets = new Set(to);
  // Моменты, когда имеет смысл выезжать: отправления поездов со станций отправления
  // (и с соседних, куда можно дойти пешком) внутри окна.
  const starts = new Set<number>();
  const startStops = new Map<number, number>(); // станция → минут пешком (с запасом) от точки отправления
  const buffer = options.minTransferMinutes ?? DEFAULT_TRANSFER_MINUTES;
  for (const s of from) {
    startStops.set(s, 0);
    for (const p of net.footpaths[s]!) {
      const walk = p.minutes + buffer;
      if (!startStops.has(p.to) || startStops.get(p.to)! > walk) startStops.set(p.to, walk);
    }
  }
  for (const [stop, walk] of startStops) {
    for (const { pattern, pos } of net.patternsAtStop[stop]!) {
      for (const tripId of net.patterns[pattern]!.trips) {
        const t = net.trips[tripId]!.dep[pos]! - walk;
        if (t >= earliest && t <= earliest + windowMinutes) starts.add(t);
      }
    }
  }

  const found: Journey[] = [];
  for (const start of [...starts].sort((a, b) => a - b)) {
    const origins = new Map(from.map((s) => [s, start] as [number, number]));
    const rounds = raptor(net, origins, options);
    for (let k = 1; k < rounds.length; k++) {
      // Лучшая цель этого раунда, если раунд её улучшил.
      let bestTarget = -1;
      for (const t of targets) {
        const label = rounds[k]![t];
        if (label && label !== rounds[k - 1]![t] && (bestTarget < 0 || label.time < rounds[k]![bestTarget]!.time)) {
          bestTarget = t;
        }
      }
      if (bestTarget < 0) continue;
      const journey = reconstruct(net, rounds, bestTarget, k);
      if (journey && journey.departure <= earliest + windowMinutes) found.push(journey);
    }
  }
  return paretoFilter(dedupe(found));
}

function signature(j: Journey): string {
  return j.legs.map((l) => (l.kind === "train" ? `${l.trip.id}:${l.from}>${l.to}` : `w${l.from}>${l.to}`)).join("|");
}

function dedupe(journeys: Journey[]): Journey[] {
  const seen = new Map<string, Journey>();
  for (const j of journeys) if (!seen.has(signature(j))) seen.set(signature(j), j);
  return [...seen.values()];
}

function dominates(a: Journey, b: Journey): boolean {
  const noWorse = a.departure >= b.departure && a.arrival <= b.arrival && a.transfers <= b.transfers;
  const better = a.departure > b.departure || a.arrival < b.arrival || a.transfers < b.transfers;
  return noWorse && better;
}

export function paretoFilter(journeys: Journey[]): Journey[] {
  return journeys
    .filter((j) => !journeys.some((other) => other !== j && dominates(other, j)))
    .sort((a, b) => a.departure - b.departure || a.arrival - b.arrival);
}
