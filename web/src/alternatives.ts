// Поиск совсем других маршрутов идёт в фоновом потоке (alternatives.worker.ts): он долгий, и страница не должна
// замирать. Поток строит свою копию сети на тот же день; поезда в ней под теми же номерами, поэтому маршрут
// передаём как номера поездов и позиции посадки и высадки.

import type { Category, Network } from "./engine/network";
import type { CostFn, Journey, Leg, SearchOptions } from "./engine/raptor";
import type { Profile } from "./pricing";

export type LegData =
  | { kind: "train"; trip: number; boardPos: number; alightPos: number }
  | { kind: "walk"; from: number; to: number; departure: number; arrival: number; meters: number };

export interface AlternativesRequest {
  id: number;
  /** Полный адрес network.json: относительный поток понял бы от своего файла. */
  url: string;
  date: string;
  kinds: Category[];
  daysAhead: number;
  from: number[];
  to: number[];
  earliest: number;
  windowMinutes: number;
  options: Omit<SearchOptions, "cost">;
  profile: Profile;
  /** Уже показанные варианты: новые должны быть непохожи на них. */
  found: LegData[][];
}

export type AlternativesReply =
  | { id: number; legs: LegData[]; shared: number }
  | { id: number; done: true }
  | { id: number; error: string };

export function toData(j: Journey): LegData[] {
  return j.legs.map((l) => l.kind === "train"
    ? { kind: "train", trip: l.trip.id, boardPos: l.boardPos, alightPos: l.alightPos }
    : { kind: "walk", from: l.from, to: l.to, departure: l.departure, arrival: l.arrival, meters: l.meters });
}

export function fromData(net: Network, data: LegData[], costOf: CostFn = () => 0): Journey {
  const legs: Leg[] = data.map((l) => {
    if (l.kind === "walk") return { ...l };
    const trip = net.trips[l.trip]!;
    const stops = net.patterns[trip.pattern]!.stops;
    return {
      kind: "train", trip, from: stops[l.boardPos]!, to: stops[l.alightPos]!, boardPos: l.boardPos, alightPos: l.alightPos,
      departure: trip.dep[l.boardPos]!, arrival: trip.arr[l.alightPos]!, cost: costOf(trip, l.boardPos, l.alightPos),
    };
  });
  const departure = legs[0]!.departure, arrival = legs[legs.length - 1]!.arrival;
  let cost = 0, trains = 0;
  for (const l of legs) if (l.kind === "train") { cost += l.cost; trains++; }
  return { departure, arrival, duration: arrival - departure, transfers: trains - 1, cost, legs };
}
