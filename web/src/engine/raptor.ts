// McRAPTOR (Delling, Pajor, Werneck, 2012): поиск маршрутов по раундам с несколькими критериями.
// Раунд k находит варианты ровно на k поездах (k − 1 пересадка). На каждой станции хранится не одно
// лучшее время, а «мешок» вариантов, не хуже друг друга по (прибытие, стоимость).
// Поверх него — поиск в окне отправления: остаются варианты, не хуже друг друга по
// (отправление позже, прибытие раньше, меньше пересадок, дешевле).

import { earliestArrivals, lowerBounds } from "./bounds";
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
  /**
   * Сколько копеек должен экономить каждый лишний час пути, чтобы вариант стоило показывать. По умолчанию 0: остаются
   * все варианты, хотя бы на копейку дешевле других. С порогом пропадают «на 100 ₽ дешевле, но на двое суток дольше»,
   * и поиск намного быстрее.
   */
  minKopPerHour?: number;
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
  /** Вытеснен вариантом того же раунда — дальше от него не едем. */
  dead?: boolean;
  prev?: Label;
  leg?:
    | { kind: "train"; trip: number; boardPos: number; alightPos: number; cost: number }
    | { kind: "walk"; path: Footpath; minutes: number };
}

/**
 * Варианты на одной станции, не хуже друг друга по (готовность ехать дальше, стоимость, число поездов). Пришедший
 * пешком не вытесняет приехавшего поездом: две прогулки подряд запрещены, а приехавший может пойти дальше пешком.
 */
class Bag {
  labels: Label[] = [];

  /** Есть ли вариант не хуже данного по всем трём. */
  dominates(ready: number, cost: number, round: number, walked = false): boolean {
    for (const x of this.labels) {
      if (x.ready <= ready && x.cost <= cost && x.round <= round && (walked || x.leg?.kind !== "walk")) return true;
    }
    return false;
  }

  add(label: Label): boolean {
    const { ready, cost, round } = label;
    const walked = label.leg?.kind === "walk";
    if (this.dominates(ready, cost, round, walked)) return false;
    let kept = 0;
    for (const x of this.labels) {
      if (ready <= x.ready && cost <= x.cost && round <= x.round && (!walked || x.leg?.kind === "walk")) x.dead = true;
      else this.labels[kept++] = x;
    }
    this.labels.length = kept;
    this.labels.push(label);
    return true;
  }
}

/**
 * Лучшее, что уже найдено до цели: (минуты, стоимость, число поездов). Минуты — прибытие или время в пути.
 * Вариант не нужен, если найден не более долгий и не с большим числом поездов, который дороже разве что на
 * kopPerMinute за каждую сэкономленную минуту. При kopPerMinute = 0 это обычное «не хуже по всем трём».
 */
class Frontier {
  private items: { minutes: number; score: number; round: number }[] = [];

  constructor(private readonly kopPerMinute: number) {}

  /** least — если известно: меньше этого не может быть «стоимость + kopPerMinute × минуты». */
  beats(minutes: number, cost: number, round: number, least = 0): boolean {
    const score = Math.max(least, cost + this.kopPerMinute * minutes);
    for (const x of this.items) if (x.minutes <= minutes && x.score <= score && x.round <= round) return true;
    return false;
  }

  add(minutes: number, cost: number, round: number): void {
    if (this.beats(minutes, cost, round)) return;
    const score = cost + this.kopPerMinute * minutes;
    this.items = this.items.filter((x) => !(minutes <= x.minutes && score <= x.score && round <= x.round));
    this.items.push({ minutes, score, round });
  }
}

/** Моменты выезда → поезда, на которые тогда успеваешь впритык: шаблон и самая ранняя позиция посадки. */
type Starts = Map<number, Map<number, number>>;

interface RouteLabel {
  tripIdx: number;
  boardPos: number;
  from: Label;
  /** Меньше этого поездка до цели не стоит, где бы ни вышел. */
  minCost: number;
  /** То же для «стоимость + kopPerMinute × прибытие». */
  minScore: number;
  dropped?: boolean;
}

/**
 * McRAPTOR по диапазону отправлений (как rRAPTOR): моменты выезда перебираем от поздних к ранним и не
 * сбрасываем найденное. Всё, что найдено для более позднего выезда, годится и для раннего (можно подождать),
 * поэтому ранний выезд добавляет только то, что приезжает раньше, дешевле или с меньшим числом пересадок.
 * По той же причине в первый поезд садимся только без ожидания: поезд попозже уже посмотрели при его выезде.
 * Возвращает новые варианты на целях для каждого момента выезда.
 */
function rangeMcRaptor(
  net: Network, from: number[], starts: Starts,  targets: Set<number>, options: SearchOptions,
): Label[] {
  // Без ограничения раунды идут, пока что-то улучшается: время и стоимость вдоль пути только растут, так что это конечно.
  const maxRounds = options.maxTransfers === undefined ? Infinity : options.maxTransfers + 1;
  const buffer = options.minTransferMinutes ?? DEFAULT_TRANSFER_MINUTES;
  const costOf = options.cost ?? (() => 0);
  const kopPerMinute = (options.minKopPerHour ?? 0) / 60;
  const best: Bag[] = net.stations.map(() => new Bag());
  // Оценки снизу, сколько ещё ехать, платить и на скольких поездах от каждой станции до цели. Если вариант даже
  // с ними хуже уже найденного до цели, продолжать его незачем. На точность поиска это не влияет.
  const rest = lowerBounds(net, targets, costOf, kopPerMinute);
  const timetable = earliestArrivals(net, targets, buffer);
  const arrivals = new Frontier(kopPerMinute);
  const found: Label[] = [];
  // Для byDuration: время в пути найденных вариантов. Выезды перебираются от поздних к ранним, а вариант,
  // найденный при выезде start, выезжает не раньше start, так что label.time − start — оценка сверху
  // его времени в пути: отбрасывать по ней безопасно.
  const durations = options.byDuration ? new Frontier(kopPerMinute) : undefined;
  let start = 0;
  /** Вариант, который приедет не раньше arrival, дешевле cost не будет и займёт не меньше round поездов, уже не нужен. */
  const hopeless = (arrival: number, cost: number, round: number, least = 0): boolean =>
    round > maxRounds || arrivals.beats(arrival, cost, round, least) ||
    (durations?.beats(arrival - start, cost, round, least - kopPerMinute * start) ?? false);

  const tryAdd = (label: Label): boolean => {
    const { stop } = label;
    const atTarget = targets.has(stop);
    if (!atTarget && rest.trains[stop] === Infinity) return false; // отсюда до цели не доехать
    if (atTarget ? hopeless(label.time, label.cost, label.round) : hopeless(
      timetable.from(stop, label.ready), label.cost + rest.cost[stop]!, label.round + rest.trains[stop]!,
      label.cost + kopPerMinute * label.ready + rest.score[stop]!,
    )) return false;
    if (!best[stop]!.add(label)) return false;
    if (atTarget && label.round > 0) {
      arrivals.add(label.time, label.cost, label.round);
      durations?.add(label.time - start, label.cost, label.round);
      found.push(label);
    }
    return true;
  };
  // Посадки, которые уже просмотрены (в том числе при более поздних выездах): по станциям шаблонов.
  const boardings = new Map<number, { tripIdx: number; cost: number; round: number }[][]>();
  /** Имеет ли смысл садиться: не садились ли здесь на этот же или более ранний поезд не дороже и не позже по счёту. */
  const firstBoarding = (pattern: number, pos: number, tripIdx: number, cost: number, round: number): boolean => {
    let byPos = boardings.get(pattern);
    if (!byPos) boardings.set(pattern, (byPos = Array.from(net.patterns[pattern]!.stops, () => [])));
    const known = byPos[pos]!;
    for (const b of known) if (b.tripIdx <= tripIdx && b.cost <= cost && b.round <= round) return false;
    byPos[pos] = known.filter((b) => !(tripIdx <= b.tripIdx && cost <= b.cost && round <= b.round));
    byPos[pos]!.push({ tripIdx, cost, round });
    return true;
  };
  const walkFrom = (label: Label, fresh: Label[]): void => {
    for (const path of net.footpaths[label.stop]!) {
      const minutes = path.minutes + buffer;
      const walk: Label = {
        time: label.time + minutes, ready: label.time + minutes, cost: label.cost, round: label.round, stop: path.to,
        prev: label, leg: { kind: "walk", path, minutes },
      };
      if (tryAdd(walk)) fresh.push(walk);
    }
  };

  for (start of [...starts.keys()].sort((a, b) => b - a)) {
    let fresh: Label[] = [];
    for (const stop of from) {
      const label: Label = { time: start, ready: start, cost: 0, round: 0, stop };
      if (tryAdd(label)) fresh.push(label);
    }
    // Пешком от станции отправления до соседней тоже можно (две прогулки подряд не склеиваем).
    for (const label of [...fresh]) walkFrom(label, fresh);
    runRounds(fresh, starts.get(start)!);
  }
  return found;

  function runRounds(fresh: Label[], first: Map<number, number>): void {
  for (let k = 1; k <= maxRounds && fresh.length > 0; k++) {
    const boardable = new Map<number, Label[]>();
    for (const label of fresh) {
      if (label.dead) continue;
      const list = boardable.get(label.stop) ?? [];
      list.push(label);
      boardable.set(label.stop, list);
    }
    // Для каждого шаблона — самая ранняя позиция, где его стоит начать просматривать.
    const queue = k === 1 ? first : new Map<number, number>();
    if (k > 1) for (const stop of boardable.keys()) {
      for (const { pattern, pos } of net.patternsAtStop[stop]!) {
        const known = queue.get(pattern);
        if (known === undefined || pos < known) queue.set(pattern, pos);
      }
    }

    const byTrain: Label[] = [];
    for (const [patternId, startPos] of queue) {
      const pattern = net.patterns[patternId]!;
      const aboard = rest.aboard(patternId);
      let route: RouteLabel[] = [];
      for (let pos = startPos; pos < pattern.stops.length; pos++) {
        const stop = pattern.stops[pos]!;
        const atTarget = targets.has(stop);
        const restCost = rest.cost[stop]!, restTrains = rest.trains[stop]!, restScore = rest.score[stop]!;
        // Выйти здесь из каждого поезда, в который уже сели.
        let dropped = false;
        for (const r of route) {
          const trip = net.trips[pattern.trips[r.tripIdx]!]!;
          const arrival = trip.arr[pos]!;
          // Если хуже найденного и выйти здесь, и ехать дальше, поезд больше не просматриваем.
          if (hopeless(timetable.arriving(trip, pos), r.minCost, k, r.minScore)) {
            r.dropped = dropped = true;
            continue;
          }
          const ready = arrival + buffer;
          if (best[stop]!.dominates(ready, r.from.cost, k)) continue;
          const finish = atTarget ? arrival : timetable.from(stop, ready);
          const least = atTarget ? 0 : kopPerMinute * ready + restScore;
          if (hopeless(finish, r.from.cost + restCost, k + restTrains, r.from.cost + least)) continue;
          const legCost = costOf(trip, r.boardPos, pos);
          const cost = r.from.cost + legCost;
          if (best[stop]!.dominates(ready, cost, k) || hopeless(finish, cost + restCost, k + restTrains, cost + least)) continue;
          const label: Label = {
            time: arrival, ready, cost, round: k, stop, prev: r.from,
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
          const tripId = pattern.trips[tripIdx]!;
          const departure = net.trips[tripId]!.dep[pos]!;
          if (k === 1 && departure !== from.ready) continue;
          if (!firstBoarding(patternId, pos, tripIdx, from.cost, k)) continue;
          const minCost = from.cost + aboard.cost[pos]!;
          const minScore = from.cost + kopPerMinute * departure + aboard.score[pos]!;
          if (hopeless(timetable.aboard(tripId, pos), minCost, k, minScore)) continue;
          route.push({ tripIdx, boardPos: pos, from, minCost, minScore });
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
 * и не дороже одновременно (то есть не хуже по всем четырём). С options.minKopPerHour отбрасываются и варианты,
 * которые дешевле, но слишком мало экономят за каждый лишний час.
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
  const starts: Starts = new Map();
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
        if (t < earliest || t > earliest + windowMinutes) continue;
        const queue = starts.get(t) ?? new Map<number, number>();
        queue.set(pattern, Math.min(pos, queue.get(pattern) ?? pos));
        starts.set(t, queue);
      }
    }
  }

  const found: Journey[] = [];
  for (const label of rangeMcRaptor(net, from, starts, targets, options)) {
    const journey = reconstruct(net, label);
    if (journey && journey.departure <= earliest + windowMinutes) found.push(journey);
  }
  return paretoFilter(dedupe(found), options.minKopPerHour);
}

function signature(j: Journey): string {
  return j.legs.map((l) => (l.kind === "train" ? `${l.trip.id}:${l.from}>${l.to}` : `w${l.from}>${l.to}`)).join("|");
}

function dedupe(journeys: Journey[]): Journey[] {
  const seen = new Map<string, Journey>();
  for (const j of journeys) if (!seen.has(signature(j))) seen.set(signature(j), j);
  return [...seen.values()];
}

function dominates(a: Journey, b: Journey, kopPerMinute: number): boolean {
  const score = (j: Journey) => j.cost + kopPerMinute * j.duration;
  const noWorse = a.departure >= b.departure && a.arrival <= b.arrival && a.transfers <= b.transfers && score(a) <= score(b);
  const better = a.departure > b.departure || a.arrival < b.arrival || a.transfers < b.transfers || a.cost < b.cost;
  return noWorse && better;
}

export function paretoFilter(journeys: Journey[], minKopPerHour = 0): Journey[] {
  return journeys
    .filter((j) => !journeys.some((other) => other !== j && dominates(other, j, minKopPerHour / 60)))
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
 * лишних часов в пути (такое бывает на стыках тарифных зон) — плохая рекомендация. С minKopPerHour самым дешёвым
 * не станет и вариант, который экономит меньше этого за каждый час сверх более быстрого.
 */
export function pickBest(journeys: Journey[], rublesPerHour: number, minKopPerHour = 0): BestPicks | undefined {
  if (!journeys.length) return undefined;
  const by = (list: Journey[], score: (j: Journey) => number, tie: (j: Journey) => number) =>
    list.reduce((a, b) => (score(b) < score(a) || (score(b) === score(a) && tie(b) < tie(a)) ? b : a));
  const score = (j: Journey) => j.cost + (minKopPerHour / 60) * j.duration;
  const worthy = journeys.filter((j) => !journeys.some((k) => k.duration < j.duration && score(k) <= score(j)));
  const minCost = Math.min(...worthy.map((j) => j.cost));
  const limit = minCost + Math.max(CHEAP_TOLERANCE_KOP, minCost * CHEAP_TOLERANCE_SHARE);
  const nearlyCheapest = Number.isFinite(minCost) ? worthy.filter((j) => j.cost <= limit) : worthy;
  return {
    fastest: by(journeys, (j) => j.duration, (j) => j.cost),
    cheapest: by(nearlyCheapest, (j) => j.duration, (j) => j.cost),
    optimal: by(journeys, (j) => j.cost / 100 + (rublesPerHour * j.duration) / 60, (j) => j.duration),
  };
}
