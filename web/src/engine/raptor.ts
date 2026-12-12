// McRAPTOR (Delling, Pajor, Werneck, 2012): поиск маршрутов по раундам с несколькими критериями.
// Раунд k находит варианты ровно на k поездах (k − 1 пересадка). На каждой станции хранится не одно
// лучшее время, а «мешок» вариантов, не хуже друг друга по (прибытие, стоимость).
// Поверх него — поиск в окне отправления: остаются варианты, не хуже друг друга по
// (отправление позже, прибытие раньше, меньше пересадок, дешевле).

import type { Footpath, Network, Trip } from "./network";

/** Запас на пересадку по умолчанию, минут. */
export const DEFAULT_TRANSFER_MINUTES = 5;

/** Стоимость поездки на поезде trip от позиции boardPos до alightPos (в копейках; Infinity — неизвестно). */
export type CostFn = (trip: Trip, boardPos: number, alightPos: number) => number;

export interface SearchOptions {
  /** Сколько пересадок максимум (поездов будет на одну больше). Не задано — без ограничения. */
  maxTransfers?: number;
  /**
   * Запас на пересадку, минут: на той же станции — ровно он, между разными станциями —
   * он плюс время пешком. По умолчанию DEFAULT_TRANSFER_MINUTES.
   */
  minTransferMinutes?: number;
  /** Сколько стоит участок для этого пассажира. Не задано — всё бесплатно, ищем только по времени. */
  cost?: CostFn;
  /**
   * Время отправления неважно (планирование без даты и часа): вариант отбрасывается, если уже найден не более
   * долгий в пути, не дороже и не с большим числом поездов — пусть даже в другое время. Сильно сокращает перебор.
   */
  byDuration?: boolean;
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
  /** Стоимость участка для пассажира, копеек (Infinity — неизвестно). */
  cost: number;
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
  /** Сумма по поездам, копеек (Infinity — цена хотя бы одного участка неизвестна). */
  cost: number;
  legs: Leg[];
}

interface Label {
  time: number;
  /** Когда можно садиться в следующий поезд: после поезда — с запасом на пересадку, после пешего перехода — сразу. */
  ready: number;
  cost: number;
  round: number;
  stop: number;
  /** Только у станций отправления (раунд 0): позже этого момента первый поезд не годится — выезд вне окна. */
  latestBoard?: number;
  /** Вытеснен вариантом того же раунда — дальше от него не едем. */
  dead?: boolean;
  prev?: Label;
  leg?:
    | { kind: "train"; trip: number; boardPos: number; alightPos: number; cost: number }
    | { kind: "walk"; path: Footpath; minutes: number };
}

/**
 * Варианты на одной станции, не хуже друг друга по (время, стоимость, число поездов). На промежуточных станциях
 * время — готовность ехать дальше (ready), на целях — прибытие (time).
 */
class Bag {
  labels: Label[] = [];

  constructor(private readonly byArrival = false) {}

  private at(label: Label): number {
    return this.byArrival ? label.time : label.ready;
  }

  dominates(label: Label): boolean {
    return this.dominatesValues(this.at(label), label.time, label.cost, label.round);
  }

  /** То же без объекта варианта: ready и time — готовность и прибытие. */
  dominatesValues(ready: number, time: number, cost: number, round: number): boolean {
    const at = this.byArrival ? time : ready;
    for (const x of this.labels) if (this.at(x) <= at && x.cost <= cost && x.round <= round) return true;
    return false;
  }

  add(label: Label): boolean {
    if (this.dominates(label)) return false;
    const at = this.at(label);
    this.labels = this.labels.filter((x) => {
      const beaten = at <= this.at(x) && label.cost <= x.cost && label.round <= x.round;
      if (beaten) x.dead = true;
      return !beaten;
    });
    this.labels.push(label);
    return true;
  }
}

interface RouteLabel {
  tripIdx: number;
  boardPos: number;
  from: Label;
  dropped?: boolean;
}

/**
 * McRAPTOR по диапазону отправлений (как rRAPTOR): моменты выезда перебираем от поздних к ранним и не
 * сбрасываем найденное. Всё, что найдено для более позднего выезда, годится и для раннего (можно подождать),
 * поэтому ранний выезд добавляет только то, что приезжает раньше, дешевле или с меньшим числом пересадок.
 * Возвращает новые варианты на целях для каждого момента выезда.
 */
function rangeMcRaptor(
  net: Network, from: number[], starts: number[], windowEnd: number, targets: Set<number>, options: SearchOptions,
): Label[] {
  // Без ограничения раунды идут, пока что-то улучшается: время и стоимость вдоль пути только растут, так что это конечно.
  const maxRounds = options.maxTransfers === undefined ? Infinity : options.maxTransfers + 1;
  const buffer = options.minTransferMinutes ?? DEFAULT_TRANSFER_MINUTES;
  const costOf = options.cost ?? (() => 0);
  const best: Bag[] = net.stations.map(() => new Bag());
  const atTargets = new Bag(true); // для отсечения: всё, что хуже уже найденного до цели, не продолжаем
  const found: Label[] = [];
  // Для byDuration: (время в пути, стоимость, поездов) найденных вариантов. Выезды перебираются от поздних
  // к ранним, а вариант, найденный при выезде start, выезжает не раньше start, так что label.time − start —
  // оценка сверху его времени в пути: отбрасывать по ней безопасно.
  const byDuration = options.byDuration ?? false;
  const durations: { minutes: number; cost: number; round: number }[] = [];
  let start = 0;
  const slower = (time: number, cost: number, round: number): boolean =>
    byDuration && durations.some((d) => d.minutes <= time - start && d.cost <= cost && d.round <= round);

  const tryAdd = (label: Label): boolean => {
    if (atTargets.dominates(label) || (label.round > 0 && slower(label.time, label.cost, label.round))) return false;
    if (!best[label.stop]!.add(label)) return false;
    if (targets.has(label.stop) && label.round > 0) {
      atTargets.add({ ...label });
      found.push(label);
      if (byDuration) {
        const d = { minutes: label.time - start, cost: label.cost, round: label.round };
        if (!slower(label.time, label.cost, label.round)) {
          // Храним только не вытесненные — список короткий, проверка быстрая.
          for (let i = durations.length - 1; i >= 0; i--) {
            const x = durations[i]!;
            if (d.minutes <= x.minutes && d.cost <= x.cost && d.round <= x.round) durations.splice(i, 1);
          }
          durations.push(d);
        }
      }
    }
    return true;
  };
  const walkFrom = (label: Label, fresh: Label[]): void => {
    for (const path of net.footpaths[label.stop]!) {
      const minutes = path.minutes + buffer;
      const walk: Label = {
        time: label.time + minutes, ready: label.time + minutes, cost: label.cost, round: label.round, stop: path.to,
        prev: label, leg: { kind: "walk", path, minutes },
        latestBoard: label.latestBoard === undefined ? undefined : label.latestBoard + minutes,
      };
      if (tryAdd(walk)) fresh.push(walk);
    }
  };

  for (start of [...starts].sort((a, b) => b - a)) {
    let fresh: Label[] = [];
    for (const stop of from) {
      // Иначе вариант «подождать на вокзале до поезда после окна» вытеснил бы варианты внутри окна.
      const label: Label = { time: start, ready: start, cost: 0, round: 0, stop, latestBoard: windowEnd };
      if (tryAdd(label)) fresh.push(label);
    }
    // Пешком от станции отправления до соседней тоже можно (две прогулки подряд не склеиваем).
    for (const label of [...fresh]) walkFrom(label, fresh);
    runRounds(fresh);
  }
  return found;

  function runRounds(fresh: Label[]): void {
  for (let k = 1; k <= maxRounds && fresh.length > 0; k++) {
    const boardable = new Map<number, Label[]>();
    for (const label of fresh) {
      if (label.dead) continue;
      const list = boardable.get(label.stop) ?? [];
      list.push(label);
      boardable.set(label.stop, list);
    }
    // Для каждого шаблона — самая ранняя позиция, где его стоит начать просматривать.
    const queue = new Map<number, number>();
    for (const stop of boardable.keys()) {
      for (const { pattern, pos } of net.patternsAtStop[stop]!) {
        const known = queue.get(pattern);
        if (known === undefined || pos < known) queue.set(pattern, pos);
      }
    }

    const byTrain: Label[] = [];
    for (const [patternId, startPos] of queue) {
      const pattern = net.patterns[patternId]!;
      let route: RouteLabel[] = [];
      for (let pos = startPos; pos < pattern.stops.length; pos++) {
        const stop = pattern.stops[pos]!;
        // Выйти здесь из каждого поезда, в который уже сели.
        let dropped = false;
        for (const r of route) {
          const trip = net.trips[pattern.trips[r.tripIdx]!]!;
          const arrival = trip.arr[pos]!;
          // Цена участка не меньше нуля, так что r.from.cost — оценка снизу. Если даже по ней приезд хуже найденного
          // до цели, то дальше по этому поезду — тем более: время только растёт. Поезд больше не просматриваем.
          if (atTargets.dominatesValues(arrival, arrival, r.from.cost, k) || slower(arrival, r.from.cost, k)) {
            r.dropped = dropped = true;
            continue;
          }
          if (best[stop]!.dominatesValues(arrival + buffer, arrival, r.from.cost, k)) continue;
          const legCost = costOf(trip, r.boardPos, pos);
          const cost = r.from.cost + legCost;
          if (atTargets.dominatesValues(arrival, arrival, cost, k) || slower(arrival, cost, k) || best[stop]!.dominatesValues(arrival + buffer, arrival, cost, k)) continue;
          const label: Label = {
            time: trip.arr[pos]!, ready: trip.arr[pos]! + buffer, cost: r.from.cost + legCost, round: k, stop,
            prev: r.from,
            leg: { kind: "train", trip: trip.id, boardPos: r.boardPos, alightPos: pos, cost: legCost },
          };
          if (tryAdd(label)) byTrain.push(label);
        }
        if (dropped) route = route.filter((r) => !r.dropped);
        // Сесть здесь на ближайший поезд после каждого варианта прошлого раунда.
        for (const from of boardable.get(stop) ?? []) {
          if (from.dead) continue;
          const tripIdx = earliestTrip(net, pattern.trips, pos, from.ready);
          if (tripIdx < 0) continue;
          if (from.latestBoard !== undefined && net.trips[pattern.trips[tripIdx]!]!.dep[pos]! > from.latestBoard) continue;
          // С одной и той же станции имеет смысл только более ранний поезд при не большей цене.
          if (route.some((r) => r.boardPos === pos && r.tripIdx <= tripIdx && r.from.cost <= from.cost)) continue;
          route = route.filter((r) => !(r.boardPos === pos && tripIdx <= r.tripIdx && from.cost <= r.from.cost));
          route.push({ tripIdx, boardPos: pos, from });
        }
      }
    }

    fresh = [...byTrain];
    // Пешие переходы — только после поезда.
    for (const label of byTrain) if (!label.dead) walkFrom(label, fresh);
  }
  }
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

function reconstruct(net: Network, target: Label): Journey | undefined {
  const legs: Leg[] = [];
  for (let label: Label | undefined = target; label?.leg; label = label.prev) {
    const prev = label.prev!;
    if (label.leg.kind === "train") {
      const trip = net.trips[label.leg.trip]!;
      legs.push({
        kind: "train", trip, from: prev.stop, to: label.stop,
        boardPos: label.leg.boardPos, alightPos: label.leg.alightPos,
        departure: trip.dep[label.leg.boardPos]!, arrival: label.time, cost: label.leg.cost,
      });
    } else {
      legs.push({
        kind: "walk", from: prev.stop, to: label.stop,
        departure: label.time - label.leg.minutes, arrival: label.time, meters: label.leg.path.meters,
      });
    }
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
  return { departure, arrival, duration: arrival - departure, transfers: trains - 1, cost: target.cost, legs };
}

/**
 * Все разумные варианты из from в to с отправлением в окне [earliest, earliest + windowMinutes].
 * Вариант остаётся, если никакой другой не выезжает позже, не приезжает раньше, не имеет больше пересадок
 * и не дороже одновременно (то есть не хуже по всем четырём).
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
  for (const label of rangeMcRaptor(net, from, [...starts], earliest + windowMinutes, targets, options)) {
    const journey = reconstruct(net, label);
    if (journey && journey.departure <= earliest + windowMinutes) found.push(journey);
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
  const noWorse = a.departure >= b.departure && a.arrival <= b.arrival && a.transfers <= b.transfers && a.cost <= b.cost;
  const better = a.departure > b.departure || a.arrival < b.arrival || a.transfers < b.transfers || a.cost < b.cost;
  return noWorse && better;
}

export function paretoFilter(journeys: Journey[]): Journey[] {
  return journeys
    .filter((j) => !journeys.some((other) => other !== j && dominates(other, j)))
    .sort((a, b) => a.departure - b.departure || a.arrival - b.arrival || a.cost - b.cost);
}

export interface BestPicks {
  fastest: Journey;
  cheapest: Journey;
  optimal: Journey;
}

/** Насколько дороже самого дешёвого вариант ещё считается «таким же дешёвым»: 20 ₽ или 3 %. */
const CHEAP_TOLERANCE_KOP = 2000;
const CHEAP_TOLERANCE_SHARE = 0.03;

/**
 * Самый быстрый, самый дешёвый и оптимальный (цена + курс ₽/ч × время в пути) из найденных.
 * Самый дешёвый — самый быстрый среди почти самых дешёвых: экономия в несколько рублей ценой
 * лишних часов в пути (такое бывает на стыках тарифных зон) — плохая рекомендация.
 */
export function pickBest(journeys: Journey[], rublesPerHour: number): BestPicks | undefined {
  if (!journeys.length) return undefined;
  const by = (list: Journey[], score: (j: Journey) => number, tie: (j: Journey) => number) =>
    list.reduce((a, b) => (score(b) < score(a) || (score(b) === score(a) && tie(b) < tie(a)) ? b : a));
  const minCost = Math.min(...journeys.map((j) => j.cost));
  const limit = minCost + Math.max(CHEAP_TOLERANCE_KOP, minCost * CHEAP_TOLERANCE_SHARE);
  const nearlyCheapest = Number.isFinite(minCost) ? journeys.filter((j) => j.cost <= limit) : journeys;
  return {
    fastest: by(journeys, (j) => j.duration, (j) => j.cost),
    cheapest: by(nearlyCheapest, (j) => j.duration, (j) => j.cost),
    optimal: by(journeys, (j) => j.cost / 100 + (rublesPerHour * j.duration) / 60, (j) => j.duration),
  };
}
