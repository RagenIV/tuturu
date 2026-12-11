import { describe, expect, it } from "vitest";
import { clock, duration, parseClock } from "../src/engine/format";
import { Network, type RawNetwork } from "../src/engine/network";
import { searchWindow } from "../src/engine/raptor";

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

describe("format", () => {
  it("parseClock", () => {
    expect(parseClock("6:05")).toBe(365);
    expect(() => parseClock("утро")).toThrow();
  });
});
