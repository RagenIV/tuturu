// Оценки снизу для отсечения в RAPTOR: сколько ещё минимум ехать, платить и сколько поездов нужно до цели.
// Считаются обратным обходом сети от цели без оглядки на расписание: ожиданий нет, каждый перегон — за лучшее
// время, каждая из трёх оценок — по своему наилучшему пути. Поэтому настоящий маршрут никогда не лучше оценки.

import type { Network, Pattern, Trip } from "./network";
import type { CostFn } from "./raptor";

export interface LowerBounds {
  /** По станциям, от готовности ехать дальше; Infinity — до цели не добраться. */
  cost: Float64Array;
  /** Стоимость + kopPerMinute × минуты одного и того же пути (без ожиданий). */
  score: Float64Array;
  /** Сколько ещё поездов (0 — цель или до неё можно дойти пешком). */
  trains: Float64Array;
  /** То же по позициям шаблона для того, кто садится там в поезд, от отправления. */
  aboard(pattern: number): Aboard;
}

interface Aboard {
  score: Float64Array;
  cost: Float64Array;
}

const newAboard = (n: number): Aboard => ({ score: new Float64Array(n).fill(Infinity), cost: new Float64Array(n).fill(Infinity) });

/** Что не зависит от цели: лучшее время перегонов и цены участков шаблона. */
interface PatternCosts {
  hop: Float64Array;
  /** Цена участка: посадка × число остановок + высадка. */
  cost: Float64Array;
}

const cached = new WeakMap<CostFn, Map<number, PatternCosts>>();

function patternCosts(net: Network, pattern: Pattern, costOf: CostFn): PatternCosts {
  let byPattern = cached.get(costOf);
  if (!byPattern) cached.set(costOf, (byPattern = new Map()));
  const known = byPattern.get(pattern.id);
  if (known) return known;
  const n = pattern.stops.length;
  const hop = new Float64Array(n).fill(Infinity);
  const cost = new Float64Array(n * n).fill(Infinity);
  for (const id of pattern.trips) {
    const { arr, dep } = net.trips[id]!;
    for (let i = 0; i + 1 < n; i++) hop[i] = Math.min(hop[i]!, arr[i + 1]! - dep[i]!);
  }
  // Тариф у поездов шаблона общий — хватит одного.
  const trip = net.trips[pattern.trips[0]!]!;
  for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) cost[i * n + j] = costOf(trip, i, j);
  const result = { hop, cost };
  byPattern.set(pattern.id, result);
  return result;
}

export function lowerBounds(net: Network, targets: ReadonlySet<number>, costOf: CostFn, kopPerMinute: number): LowerBounds {
  const count = net.stations.length;
  const score = new Float64Array(count).fill(Infinity);
  const cost = new Float64Array(count).fill(Infinity);
  const trains = new Float64Array(count).fill(Infinity);
  const aboard = new Map<number, Aboard>();

  let changed = new Set<number>();
  const lower = (stop: number, v: number, c: number, k: number, into: Set<number>): void => {
    if (v >= score[stop]! && c >= cost[stop]! && k >= trains[stop]!) return;
    score[stop] = Math.min(score[stop]!, v);
    cost[stop] = Math.min(cost[stop]!, c);
    trains[stop] = Math.min(trains[stop]!, k);
    into.add(stop);
  };
  // Пешком до станции, откуда оценка стала лучше. Две прогулки подряд в поиске запрещены, здесь — не мешают.
  const walk = (stops: Set<number>): void => {
    for (const stop of [...stops]) {
      for (const p of net.footpaths[stop]!) lower(p.to, score[stop]! + kopPerMinute * p.minutes, cost[stop]!, trains[stop]!, stops);
    }
  };
  for (const t of targets) lower(t, 0, 0, 0, changed);
  walk(changed);

  while (changed.size) {
    const patterns = new Set<number>();
    for (const stop of changed) for (const { pattern } of net.patternsAtStop[stop]!) patterns.add(pattern);
    const next = new Set<number>();
    for (const id of patterns) {
      const pattern = net.patterns[id]!;
      const { stops } = pattern, n = stops.length;
      const costs = patternCosts(net, pattern, costOf);
      let on = aboard.get(id);
      if (!on) aboard.set(id, (on = newAboard(n)));
      let fewest = Infinity;
      for (let i = n - 2; i >= 0; i--) {
        fewest = Math.min(fewest, trains[stops[i + 1]!]! + 1);
        let cheapest = on.cost[i]!, least = on.score[i]!, ride = 0;
        for (let j = i + 1, at = i * n + j; j < n; j++, at++) {
          const c = costs.cost[at]! + cost[stops[j]!]!;
          if (c < cheapest) cheapest = c;
          ride += costs.hop[j - 1]!;
          const v = costs.cost[at]! + kopPerMinute * ride + score[stops[j]!]!;
          if (v < least) least = v;
        }
        on.score[i] = least;
        on.cost[i] = cheapest;
        lower(stops[i]!, least, cheapest, fewest, next);
      }
    }
    walk(next);
    changed = next;
  }
  const none = new Map<number, Aboard>();
  return {
    cost, score, trains,
    aboard(id) {
      let on = aboard.get(id) ?? none.get(id);
      if (!on) {
        const n = net.patterns[id]!.stops.length;
        none.set(id, (on = newAboard(n)));
      }
      return on;
    },
  };
}

/** Перегоны всех рейсов сети; order — их номера от поздних отправлений к ранним. От цели не зависит. */
interface Connections {
  order: number[];
  /** Номер первого перегона рейса. */
  base: number[];
  tripOf: Int32Array;
  posOf: Int32Array;
}

const cachedConnections = new WeakMap<Network, Connections>();

function connections(net: Network): Connections {
  const known = cachedConnections.get(net);
  if (known) return known;
  const order: number[] = [];
  const base: number[] = [];
  let total = 0;
  for (const t of net.trips) { base.push(total); total += t.dep.length; }
  const tripOf = new Int32Array(total), posOf = new Int32Array(total), depOf = new Int32Array(total);
  for (const t of net.trips) {
    for (let i = 0; i + 1 < t.dep.length; i++) {
      const c = base[t.id]! + i;
      tripOf[c] = t.id; posOf[c] = i; depOf[c] = t.dep[i]!;
      order.push(c);
    }
  }
  order.sort((a, b) => depOf[b]! - depOf[a]! || b - a); // внутри рейса — от последнего перегона к первому
  const result = { order, base, tripOf, posOf };
  cachedConnections.set(net, result);
  return result;
}

export interface Timetable {
  /** Прибытие на цель, если быть готовым ехать со станции stop в момент ready. */
  from(stop: number, ready: number): number;
  /** Если сесть на рейс на позиции pos. */
  aboard(trip: number, pos: number): number;
  /** Если на позиции pos рейса ещё ехать в нём: выйти здесь или позже. */
  arriving(trip: Trip, pos: number): number;
}

/**
 * Самое раннее прибытие на цель — по расписанию, с ожиданиями и запасом на пересадку, но без учёта цены и числа
 * поездов. Считается один раз на весь поиск: перегоны перебираются от поздних к ранним (Connection Scan,
 * Dibbelt и др., 2013).
 */
export function earliestArrivals(net: Network, targets: ReadonlySet<number>, buffer: number): Timetable {
  // По станциям: моменты готовности по убыванию и лучшее прибытие для каждого (тоже по убыванию).
  const readyAt: number[][] = net.stations.map(() => []);
  const arriveAt: number[][] = net.stations.map(() => []);
  const lookup = (stop: number, ready: number): number => {
    const times = readyAt[stop]!;
    let lo = 0, hi = times.length; // последний момент не раньше ready
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (times[mid]! >= ready) lo = mid + 1;
      else hi = mid;
    }
    return lo ? arriveAt[stop]![lo - 1]! : Infinity;
  };
  // Пешком до цели: сколько минут после готовности (запас на пересадку в готовность уже входит).
  const walkToTarget = new Float64Array(net.stations.length).fill(Infinity);
  for (const t of targets) for (const p of net.footpaths[t]!) walkToTarget[p.to] = Math.min(walkToTarget[p.to]!, p.minutes);

  const { order, base, tripOf, posOf } = connections(net);
  // По перегонам: лучшее прибытие для едущих в этом рейсе.
  const aboard = new Float64Array(tripOf.length).fill(Infinity);
  const inTrip = new Float64Array(net.trips.length).fill(Infinity);
  const add = (stop: number, ready: number, arrival: number): void => {
    const times = readyAt[stop]!, values = arriveAt[stop]!;
    // Пешие переходы приходят не строго по убыванию: вставляем на место и убираем вытесненные.
    let at = times.length;
    while (at > 0 && times[at - 1]! < ready) at--;
    if (at > 0 && values[at - 1]! <= arrival) return;
    let start = at;
    if (start > 0 && times[start - 1] === ready) start--;
    let end = at;
    while (end < times.length && values[end]! >= arrival) end++;
    times.splice(start, end - start, ready);
    values.splice(start, end - start, arrival);
  };
  const from = (stop: number, ready: number): number => Math.min(lookup(stop, ready), ready + walkToTarget[stop]!);
  const alight = (stop: number, arrival: number): number => (targets.has(stop) ? arrival : from(stop, arrival + buffer));
  for (const c of order) {
    const trip = net.trips[tripOf[c]!]!, i = posOf[c]!;
    const stops = net.patterns[trip.pattern]!.stops;
    const arrival = trip.arr[i + 1]!, next = stops[i + 1]!;
    const best = Math.min(inTrip[trip.id]!, alight(next, arrival));
    if (best === Infinity) continue;
    inTrip[trip.id] = aboard[c] = best;
    const stop = stops[i]!, dep = trip.dep[i]!;
    add(stop, dep, best);
    for (const p of net.footpaths[stop]!) add(p.to, dep - p.minutes, best);
  }
  return {
    from,
    aboard: (trip, pos) => aboard[base[trip]! + pos]!,
    arriving: (trip, pos) => Math.min(aboard[base[trip.id]! + pos]!, alight(net.patterns[trip.pattern]!.stops[pos]!, trip.arr[pos]!)),
  };
}
