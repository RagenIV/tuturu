import { describe, expect, it } from "vitest";
import { clock, duration, parseClock } from "../src/engine/format";
import { Network, type Category, type RawNetwork } from "../src/engine/network";
import { isWeekend, paretoByDuration, planDates } from "../src/engine/planner";
import { pickBest, searchWindow, type CostFn, type Journey } from "../src/engine/raptor";

// Станции: 0 A, 1 B, 2 C, 3 D, 4 E (E в 500 м от C)
function network(trips: RawNetwork["trips"], footpaths: RawNetwork["footpaths"] = []): Network {
  return new Network({
    version: 1,
    meta: { serviceDate: "2026-12-15", base: "2026-12-15T00:00:00+03:00", categories: {} as never, attribution: [] },
    stations: ["A", "B", "C", "D", "E"].map((n, i) => [n, n, 57 + i / 100, 34, 0]),
    trips,
    footpaths,
  });
}

const t = (h: number, m = 0) => h * 60 + m;
const A = 0, B = 1, C = 2, D = 3, E = 4;

describe("RAPTOR", () => {
  it("находит прямой поезд", () => {
    const net = network([["1", "electric", "ППК", [[A, null, t(8)], [B, t(8, 30), t(8, 31)], [C, t(9), null]]]]);
    const [j] = searchWindow(net, [A], [C], t(7), 120);
    expect(j).toMatchObject({ departure: t(8), arrival: t(9), transfers: 0 });
    expect(j!.legs).toHaveLength(1);
  });

  it("учитывает запас на пересадку", () => {
    const net = network([
      ["1", "electric", "", [[A, null, t(8)], [B, t(9), null]]],
      ["2", "electric", "", [[B, null, t(9, 2)], [C, t(9, 30), null]]], // 2 мин — не успеть при запасе 3
      ["3", "electric", "", [[B, null, t(9, 10)], [C, t(9, 40), null]]],
    ]);
    const [j] = searchWindow(net, [A], [C], t(7), 120, { minTransferMinutes: 3 });
    expect(j!.arrival).toBe(t(9, 40));
    expect(j!.transfers).toBe(1);
    const [fast] = searchWindow(net, [A], [C], t(7), 120, { minTransferMinutes: 1 });
    expect(fast!.arrival).toBe(t(9, 30));
  });

  it("переходит пешком между станциями", () => {
    const net = network(
      [
        ["1", "electric", "", [[A, null, t(8)], [C, t(9), null]]],
        ["2", "swallow", "", [[E, null, t(9, 15)], [D, t(10), null]]],
      ],
      [[C, E, 9, 500]],
    );
    const [j] = searchWindow(net, [A], [D], t(7), 120);
    expect(j!.legs.map((l) => l.kind)).toEqual(["train", "walk", "train"]);
    // 9 мин пешком + 5 мин запаса по умолчанию
    expect(j!.legs[1]).toMatchObject({ from: C, to: E, meters: 500, departure: t(9), arrival: t(9, 14) });
    expect(j!.transfers).toBe(1);
  });

  it("по умолчанию закладывает 5 минут на пересадку на той же станции", () => {
    const net = network([
      ["1", "electric", "", [[A, null, t(8)], [B, t(9), null]]],
      ["2", "electric", "", [[B, null, t(9, 4)], [C, t(9, 30), null]]],
      ["3", "electric", "", [[B, null, t(9, 5)], [C, t(9, 40), null]]],
    ]);
    const [j] = searchWindow(net, [A], [C], t(7), 120);
    expect(j!.arrival).toBe(t(9, 40));
  });

  it("между станциями запас прибавляется к времени пешком и меняется вместе с ним", () => {
    const net = network(
      [
        ["1", "electric", "", [[A, null, t(8)], [C, t(9), null]]],
        ["2", "swallow", "", [[E, null, t(9, 12)], [D, t(10), null]]],
      ],
      [[C, E, 9, 500]],
    );
    expect(searchWindow(net, [A], [D], t(7), 120)).toHaveLength(0); // 9 + 5 > 12
    const [j] = searchWindow(net, [A], [D], t(7), 120, { minTransferMinutes: 2 });
    expect(j!.legs[1]).toMatchObject({ arrival: t(9, 11) });
  });

  it("по умолчанию не ограничивает число пересадок", () => {
    // Линия из 8 станций, каждый перегон — свой поезд: доехать можно только с 6 пересадками.
    const trips: RawNetwork["trips"] = [];
    for (let i = 0; i < 7; i++) trips.push([`c${i}`, "electric", "", [[i, null, t(8 + i)], [i + 1, t(8 + i, 30), null]]]);
    const net = new Network({
      version: 1,
      meta: { serviceDate: "2026-12-15", base: "2026-12-15T00:00:00+03:00", categories: {} as never, attribution: [] },
      stations: Array.from({ length: 8 }, (_, i) => [`S${i}`, `S${i}`, 57 + i / 100, 34, 0]),
      trips,
      footpaths: [],
    });
    const [j] = searchWindow(net, [0], [7], t(7), 120);
    expect(j!.transfers).toBe(6);
    expect(searchWindow(net, [0], [7], t(7), 120, { maxTransfers: 5 })).toHaveLength(0);
  });

  it("оставляет и быстрый вариант с пересадкой, и медленный прямой", () => {
    const net = network([
      ["slow", "electric", "", [[A, null, t(8)], [B, t(9), t(9, 1)], [D, t(11), null]]],
      ["x1", "swallow", "", [[A, null, t(8, 5)], [C, t(8, 40), null]]],
      ["x2", "swallow", "", [[C, null, t(8, 50)], [D, t(9, 30), null]]],
    ]);
    const found = searchWindow(net, [A], [D], t(7), 120);
    expect(found.map((j) => [j.transfers, j.arrival])).toEqual([
      [0, t(11)],
      [1, t(9, 30)],
    ]);
  });

  it("убирает вариант, который хуже другого по всем параметрам", () => {
    const net = network([
      ["early", "electric", "", [[A, null, t(8)], [D, t(10), null]]],
      ["late", "electric", "", [[A, null, t(8, 30)], [D, t(9, 50), null]]],
    ]);
    const found = searchWindow(net, [A], [D], t(7), 180);
    expect(found.map((j) => j.legs[0]!.kind === "train" && j.legs[0]!.trip.number)).toEqual(["late"]);
  });

  it("с порогом экономии отбрасывает варианты, которые дешевле, но намного дольше", () => {
    const net = network([
      ["slow", "electric", "", [[A, null, t(8)], [D, t(18), null]]],
      ["mid", "electric", "", [[A, null, t(8)], [D, t(11), null]]],
      ["fast", "swallow", "", [[A, null, t(8)], [D, t(9), null]]],
    ]);
    const prices: Record<string, number> = { slow: 70_000, mid: 80_000, fast: 100_000 };
    const cost: CostFn = (trip) => prices[trip.number]!;
    const numbers = (options: object) => searchWindow(net, [A], [D], t(7), 120, { cost, ...options })
      .map((j) => (j.legs[0]!.kind === "train" ? j.legs[0]!.trip.number : "")).sort();
    expect(numbers({})).toEqual(["fast", "mid", "slow"]);
    // mid экономит 200 ₽ за 2 лишних часа, slow — 300 ₽ за 9.
    expect(numbers({ minKopPerHour: 5000 })).toEqual(["fast", "mid"]);
    const all = searchWindow(net, [A], [D], t(7), 120, { cost });
    expect(pickBest(all, 300)!.cheapest.cost).toBe(70_000);
    expect(pickBest(all, 300, 5000)!.cheapest.cost).toBe(80_000);
  });

  it("не пропускает более дешёвый поезд, который идёт теми же остановками следом за дорогим", () => {
    const net = network([
      ["dear", "swallow", "", [[A, null, t(8)], [D, t(9), null]], "swallow"],
      ["cheap", "electric", "", [[A, null, t(8, 10)], [D, t(9, 10), null]], "simple"],
      ["in", "electric", "", [[B, null, t(7)], [A, t(7, 30), null]], "simple"],
    ]);
    const cost: CostFn = (trip) => (trip.number === "dear" ? 90_000 : 10_000);
    expect(searchWindow(net, [B], [D], t(7), 30, { cost }).map((j) => j.cost).sort((a, b) => a - b)).toEqual([20_000, 100_000]);
  });

  it("приехавший поездом может пойти дальше пешком, даже если на станцию можно прийти и раньше", () => {
    // До C можно дойти пешком от B к 8:20, но две прогулки подряд запрещены: к E ведёт только поезд до C.
    const net = network(
      [
        ["1", "electric", "", [[A, null, t(8)], [B, t(8, 10), t(8, 11)], [C, t(8, 25), null]]],
        ["2", "electric", "", [[E, null, t(8, 40)], [D, t(9), null]]],
      ],
      [[B, C, 5, 300], [C, E, 5, 300]],
    );
    const found = searchWindow(net, [A], [D], t(7), 120);
    expect(found.map((j) => j.legs.map((l) => l.kind))).toEqual([["train", "walk", "train"]]);
  });

  it("не путает поезда, когда один обгоняет другой", () => {
    const net = network([
      ["local", "electric", "", [[A, null, t(8)], [B, t(8, 30), t(8, 31)], [C, t(9, 30), null]]],
      ["express", "swallow", "", [[A, null, t(8, 5)], [B, t(8, 20), t(8, 21)], [C, t(8, 50), null]]],
    ]);
    expect(net.patterns).toHaveLength(2);
    const found = searchWindow(net, [B], [C], t(8, 15), 60);
    expect(found[0]!.arrival).toBe(t(8, 50));
  });

  it("переходит через полночь", () => {
    const net = network([
      ["night", "electric", "", [[A, null, t(23, 40)], [B, t(24, 20), null]]],
    ]);
    const [j] = searchWindow(net, [A], [B], t(23), 120);
    expect(clock(j!.arrival)).toBe("00:20 (+1 д)");
    expect(duration(j!.duration)).toBe("40 мин");
  });
});

describe("McRAPTOR с ценой", () => {
  // Цена: электричка 100 ₽ за перегон, Ласточка 300 ₽ за перегон (в копейках).
  const fare: CostFn = (trip, board, alight) => (alight - board) * (trip.category === "swallow" ? 30000 : 10000);

  it("оставляет и быструю дорогую Ласточку, и медленную дешёвую электричку", () => {
    const net = network([
      ["slow", "electric", "", [[A, null, t(8)], [B, t(8, 40), t(8, 41)], [C, t(9, 20), null]]],
      ["fast", "swallow", "", [[A, null, t(8, 10)], [B, t(8, 30), t(8, 31)], [C, t(8, 50), null]]],
    ]);
    // Без цены медленная электричка хуже по времени и прячется.
    expect(searchWindow(net, [A], [C], t(7), 120)).toHaveLength(1);
    const found = searchWindow(net, [A], [C], t(7), 120, { cost: fare });
    // Третий вариант — Ласточка до B и электричка дальше: выезд позже медленной, дешевле быстрой.
    expect(found.map((j) => [j.departure, j.cost, j.arrival])).toEqual([
      [t(8), 20000, t(9, 20)],
      [t(8, 10), 60000, t(8, 50)],
      [t(8, 10), 40000, t(9, 20)],
    ]);
    const best = pickBest(found, 300)!;
    expect(best.fastest.cost).toBe(60000);
    expect(best.cheapest.cost).toBe(20000);
    // 40 минут экономии стоят 400 ₽ (600 ₽/ч): при 300 ₽/ч выгоднее электричка, при 1000 ₽/ч — Ласточка.
    expect(best.optimal.cost).toBe(20000);
    expect(pickBest(found, 1000)!.optimal.cost).toBe(60000);
  });

  it("находит дешёвый вариант с пересадкой рядом с дорогим прямым", () => {
    const net = network([
      ["direct", "swallow", "", [[A, null, t(8)], [B, t(8, 20), t(8, 21)], [D, t(8, 45), null]]],
      ["e1", "electric", "", [[A, null, t(8, 5)], [B, t(8, 40), null]]],
      ["e2", "electric", "", [[B, null, t(8, 50)], [D, t(9, 30), null]]],
    ]);
    const found = searchWindow(net, [A], [D], t(7), 120, { cost: fare });
    expect(found.map((j) => [j.transfers, j.cost])).toEqual([[0, 60000], [1, 20000]]);
    expect(found[1]!.legs.map((l) => (l.kind === "train" ? l.cost : -1))).toEqual([10000, 10000]);
  });

  it("не путает цену участка: платим от места посадки до места выхода", () => {
    const net = network([
      ["s", "swallow", "", [[A, null, t(8)], [B, t(8, 10), t(8, 11)], [C, t(8, 20), t(8, 21)], [D, t(8, 30), null]]],
    ]);
    const [j] = searchWindow(net, [B], [D], t(7), 120, { cost: fare });
    expect(j!.cost).toBe(60000);
  });

  it("самый дешёвый — самый быстрый среди почти самых дешёвых", () => {
    const j = (duration: number, cost: number) => ({ departure: 0, arrival: duration, duration, transfers: 0, cost, legs: [] });
    const slowCheap = j(500, 66000), direct = j(180, 66800), swallow = j(100, 90000);
    expect(pickBest([slowCheap, direct, swallow], 300)!.cheapest).toBe(direct); // 8 ₽ не стоят 5 часов
    const reallyCheaper = j(500, 40000);
    expect(pickBest([reallyCheaper, direct, swallow], 300)!.cheapest).toBe(reallyCheaper);
  });

  it("неизвестная цена не мешает найти вариант", () => {
    const net = network([["x", "electric", "", [[A, null, t(8)], [B, t(9), null]]]]);
    const [j] = searchWindow(net, [A], [B], t(7), 120, { cost: () => Infinity });
    expect(j!.cost).toBe(Infinity);
  });
});

describe("Цена участка по ценам от концов маршрута", () => {
  // Станции: A (Москва) … D (конец). Зонный тариф 61 + 39 за зону; B и C в одной зоне.
  const net = new Network({
    version: 2,
    meta: { serviceDate: "2026-12-15", base: "2026-12-15T00:00:00+03:00", categories: {} as never, attribution: [] },
    stations: ["A", "B", "C", "D", "E"].map((n, i) => [n, n, 57 + i / 100, 34, 0]),
    trips: [["1", "electric", "", [[A, null, t(8)], [B, t(8, 10), t(8, 11)], [C, t(8, 20), t(8, 21)], [D, t(8, 40), null]], "simple", "A", "D"]],
    footpaths: [],
    fares: {
      min: { simple: 6100 },
      // зоны: A 0, B 3, C 3, D 4 → A–B 139, A–C 139, A–D 178; B–D и C–D — одна зона, 61
      pairs: [["simple", "A", "B", 13900], ["simple", "A", "C", 13900], ["simple", "A", "D", 17800],
        ["simple", "B", "D", 6100], ["simple", "C", "D", 6100]],
    },
  });
  const trip = net.trips[0]!;

  it("берёт цену tutu, если она есть для пары", () => {
    expect(net.fare(trip, 0, 3)).toEqual({ kop: 17800, exact: true });
  });
  it("считает участок между промежуточными станциями", () => {
    // B → C — одна зона (61 ₽), а не «надбавка» 22 ₽, которую дала бы формула напрямую
    expect(net.fare(trip, 1, 2)).toEqual({ kop: 6100, exact: false });
  });
  it("без ценового класса цена неизвестна", () => {
    expect(net.fare({ ...trip, priceClass: undefined }, 0, 3)).toBeUndefined();
  });
});

describe("format", () => {
  it("parseClock", () => {
    expect(parseClock("6:05")).toBe(365);
    expect(() => parseClock("утро")).toThrow();
  });
});

describe("Календарь рейсов", () => {
  // Календарь с 14.12: бит 0 — 14-е, 1 — 15-е, 2 — 16-е.
  const raw = (trips: RawNetwork["trips"]): RawNetwork => ({
    version: 3,
    meta: { firstDate: "2026-12-15", lastDate: "2026-12-16", calendarStart: "2026-12-14", categories: {} as never, attribution: [] },
    stations: ["A", "B", "C", "D", "E"].map((n, i) => [n, n, 57 + i / 100, 34, 0]),
    trips,
    footpaths: [],
  });
  const data = raw([
    // A → B каждый день в 22:00–23:00
    ["6001", "electric", "", [[A, null, t(22)], [B, t(23), null]], null, undefined, undefined, 0b111],
    // B → C только 16-го утром
    ["6003", "electric", "", [[B, null, t(6)], [C, t(7), null]], null, undefined, undefined, 0b100],
    // Ночной A → D 14-го: 23:30 – 00:40 следующего дня
    ["6005", "electric", "", [[A, null, t(23, 30)], [D, t(24, 40), null]], null, undefined, undefined, 0b001],
  ]);

  it("поездка с ночёвкой: пересадка на поезд следующего дня", () => {
    const [j] = searchWindow(new Network(data, "2026-12-15"), [A], [C], t(21), 120);
    expect(j!.legs.map((l) => (l.kind === "train" ? l.trip.number : "walk"))).toEqual(["6001", "6003"]);
    expect(clock(j!.arrival)).toBe("07:00 (+1 д)");
    expect((j!.legs[1] as { trip: { day: number } }).trip.day).toBe(1);
  });

  it("поезд не ходит в дни без бита календаря", () => {
    // 16-го ночёвки нет: 17-го расписания нет вовсе, 6003 17-го не идёт.
    expect(searchWindow(new Network(data, "2026-12-16"), [A], [C], t(21), 120)).toEqual([]);
    expect(searchWindow(new Network(data, "2026-12-15"), [B], [C], t(5), 120)).toEqual([]);
    expect(searchWindow(new Network(data, "2026-12-16"), [B], [C], t(5), 120)).toHaveLength(1);
  });

  it("рейс накануне, идущий после полуночи, виден в день поиска", () => {
    const net = new Network(data, "2026-12-15");
    const night = net.trips.find((trip) => trip.number === "6005")!;
    expect(night.day).toBe(-1);
    expect([night.dep[0], night.arr[1]]).toEqual([t(23, 30) - 1440, t(0, 40)]);
  });
  it("базовая неделя повторяется на любую дату", () => {
    // Неделя с понедельника 14.12: бит 0 — пн, 5 — сб, 6 — вс.
    const week: RawNetwork = {
      ...raw([
        ["7001", "electric", "", [[A, null, t(8)], [B, t(9), null]], null, undefined, undefined, 0b0011111], // будни
        ["7002", "electric", "", [[A, null, t(10)], [B, t(11), null]], null, undefined, undefined, 0b1100000], // выходные
        ["7003", "electric", "", [[B, null, t(23, 30)], [C, t(24, 30), null]], null, undefined, undefined, 0b1000000], // вс, ночной
      ]),
      meta: { firstDate: "2026-12-14", calendarStart: "2026-12-14", repeatWeekly: true, categories: {} as never, attribution: [] },
    };
    const numbers = (date: string) => searchWindow(new Network(week, date), [A], [B], 0, 1439).map((j) => j.legs[0]!.kind === "train" ? j.legs[0]!.trip.number : "");
    expect(numbers("2027-06-02")).toEqual(["7001"]); // среда через полгода
    expect(numbers("2027-06-05")).toEqual(["7002"]); // суббота
    expect(numbers("2026-12-07")).toEqual(["7001"]); // понедельник до снятой недели
    // Ночной воскресный виден в понедельник как рейс накануне.
    const monday = new Network(week, "2027-06-07");
    expect(monday.trips.find((trip) => trip.number === "7003")?.day).toBe(-1);
  });
});

describe("Выбор видов поездов", () => {
  const base = network([
    ["1", "swallow_seat", "", [[A, null, t(8)], [C, t(9), null]]],
    ["2", "electric", "", [[A, null, t(8)], [B, t(9), null]]],
    ["3", "electric", "", [[B, null, t(9, 10)], [C, t(10), null]]],
  ]);
  const numbers = (kinds?: Category[]) =>
    searchWindow(new Network(base.raw, base.date, kinds && new Set(kinds)), [A], [C], t(7), 120)
      .map((j) => j.legs.map((l) => (l.kind === "train" ? l.trip.number : "")).join("+"));

  it("без набора берёт все, снятые виды не использует, пересадки строит из оставшихся", () => {
    expect(numbers()).toContain("1");
    expect(numbers(["electric", "electric_seat", "swallow", "swallow_seat"])).toEqual(numbers());
    expect(numbers(["electric"])).toEqual(["2+3"]);
    expect(numbers(["swallow_seat"])).toEqual(["1"]);
    expect(numbers(["swallow"])).toEqual([]);
  });
});

describe("Подбор, когда ехать", () => {
  it("выбирает дни по фильтру", () => {
    expect(isWeekend("2026-12-19")).toBe(true);
    expect(isWeekend("2026-12-21")).toBe(false);
    expect(planDates("2026-12-15", "2026-12-21", "any")).toHaveLength(7);
    expect(planDates("2026-12-15", "2026-12-21", "weekends")).toEqual(["2026-12-19", "2026-12-20"]);
    expect(planDates("2026-12-15", "2026-12-21", "weekdays")).toEqual(
      ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"]);
  });

  it("сравнивает по времени в пути, а не по часу выезда", () => {
    const j = (departure: number, duration: number, cost: number, transfers = 0) =>
      ({ departure, arrival: departure + duration, duration, cost, transfers, legs: [] }) as Journey;
    const kept = paretoByDuration([j(600, 90, 500), j(900, 90, 500), j(300, 120, 300), j(700, 130, 400)]);
    // Одинаковые по всем трём — остаётся ранний выезд; 130 мин за 400 ₽ хуже 120 мин за 300 ₽.
    expect(kept.map((x) => x.departure)).toEqual([600, 300]);
  });
});
