// Планирование поездки без даты и часа: перебираем все дни, на которые есть расписание, и выбираем,
// когда ехать. Время отправления само по себе не критерий — сравниваем время в пути, цену и пересадки.

import { addDays, type Network } from "./network";
import { searchWindow, type Journey, type SearchOptions } from "./raptor";

export type DayFilter = "any" | "weekdays" | "weekends";

export interface PlanQuery {
  from: number[];
  to: number[];
  /** Выезд не раньше и не позже, минут от полуночи дня отправления (0…1440). */
  departFrom: number;
  departTo: number;
}

/** Вариант с днём отправления и сетью этого дня (по ней считаются цены и маршрутный лист). */
export interface Planned {
  date: string;
  net: Network;
  journey: Journey;
}

/** Суббота или воскресенье. Праздники не учитываем: расписание и так собрано по фактическим дням. */
export function isWeekend(date: string): boolean {
  const day = new Date(`${date}T00:00:00Z`).getUTCDay();
  return day === 0 || day === 6;
}

/** Дни с first по last включительно, подходящие под фильтр. */
export function planDates(first: string, last: string, filter: DayFilter): string[] {
  const dates: string[] = [];
  for (let d = first; d <= last; d = addDays(d, 1)) {
    if (filter === "any" || (filter === "weekends") === isWeekend(d)) dates.push(d);
  }
  return dates;
}

/**
 * Варианты одного дня, не хуже друг друга по (время в пути, цена, пересадки). Из равных по всем трём
 * оставляем более ранний выезд.
 */
export function planDay(net: Network, query: PlanQuery, options: SearchOptions = {}): Planned[] {
  const from = Math.max(0, query.departFrom), to = Math.min(1440, query.departTo);
  if (to < from) return [];
  const journeys = searchWindow(net, query.from, query.to, from, to - from, { ...options, byDuration: true });
  return paretoByDuration(journeys.filter((j) => j.departure <= to), options.minKopPerHour).map((journey) => ({ date: net.date, net, journey }));
}

export function paretoByDuration(journeys: Journey[], minKopPerHour = 0): Journey[] {
  const score = (j: Journey) => j.cost + (minKopPerHour / 60) * j.duration;
  const sorted = [...journeys].sort((a, b) => a.duration - b.duration || a.cost - b.cost || a.transfers - b.transfers || a.departure - b.departure);
  const kept: Journey[] = [];
  for (const j of sorted) {
    if (!kept.some((k) => k.duration <= j.duration && score(k) <= score(j) && k.transfers <= j.transfers)) kept.push(j);
  }
  return kept;
}

/** Все дни сразу (для тестов и скриптов; сайт перебирает дни сам, чтобы показывать ход поиска). */
export function planTrip(
  networkFor: (date: string) => Network, dates: string[], query: PlanQuery, options: (net: Network) => SearchOptions,
): Planned[] {
  return dates.flatMap((date) => {
    const net = networkFor(date);
    return planDay(net, query, options(net));
  });
}
