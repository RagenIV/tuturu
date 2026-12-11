// Цена поездки для конкретного пассажира: полные цены tutu со скидками по категориям поездов.
import type { Category, Fare, Network } from "./engine/network";
import type { CostFn, Journey, TrainLeg } from "./engine/raptor";

export interface Profile {
  /** Скидка по категориям поездов, % (100 — бесплатно). */
  discounts: Record<Category, number>;
}

/** Сколько пассажир платит за участок, копеек; Infinity — цена неизвестна. */
export function payFor(fare: Fare | undefined, discount: number): number {
  if (discount >= 100) return 0; // бесплатно, даже если полной цены мы не знаем
  if (!fare) return Infinity;
  return Math.round((fare.kop * (100 - Math.max(0, discount))) / 100);
}

export function costFunction(net: Network, profile: Profile): CostFn {
  return (trip, board, alight) => payFor(net.fare(trip, board, alight), profile.discounts[trip.category]);
}

export interface LegPrice {
  full: Fare | undefined;
  pay: number;
}

export function legPrice(net: Network, leg: TrainLeg, profile: Profile): LegPrice {
  const full = net.fare(leg.trip, leg.boardPos, leg.alightPos);
  return { full, pay: payFor(full, profile.discounts[leg.trip.category]) };
}

export interface JourneyPrice {
  /** К оплате, копеек; Infinity — хотя бы один участок с неизвестной ценой. */
  pay: number;
  /** Полная цена без скидок; Infinity — неизвестна. */
  full: number;
  /** Хотя бы одна цена рассчитана по модели, а не названа tutu для этой пары. */
  approximate: boolean;
}

export function journeyPrice(net: Network, j: Journey, profile: Profile): JourneyPrice {
  let pay = 0, full = 0, approximate = false;
  for (const leg of j.legs) {
    if (leg.kind !== "train") continue;
    const p = legPrice(net, leg, profile);
    pay += p.pay;
    full += p.full ? p.full.kop : Infinity;
    if (p.full && !p.full.exact) approximate = true;
  }
  return { pay, full, approximate };
}

export function rub(kop: number): string {
  return `${Math.round(kop / 100).toLocaleString("ru-RU")} ₽`;
}

/** Цена для показа: «бесплатно», «412 ₽», «≈ 295 ₽» или «цена неизвестна». */
export function priceText(pay: number, approximate: boolean): string {
  if (pay === 0) return "бесплатно";
  if (!Number.isFinite(pay)) return "цена неизвестна";
  return `${approximate ? "≈ " : ""}${rub(pay)}`;
}
