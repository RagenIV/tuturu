// Проверки на реальной выгрузке пилота (если она есть: python -m tuturu export --date ...).
import { existsSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { Network, type RawNetwork } from "../src/engine/network";
import { searchWindow } from "../src/engine/raptor";

const file = new URL("../public/data/network.json", import.meta.url);
const available = existsSync(file);

describe.skipIf(!available)("пилот: случайные запросы", () => {
  const net = available ? new Network(JSON.parse(readFileSync(file, "utf-8")) as RawNetwork) : undefined!;

  it("каждый найденный маршрут физически выполним", () => {
    let seed = 42;
    const random = () => ((seed = (seed * 1103515245 + 12345) % 2 ** 31) / 2 ** 31);
    const busy = net.stations.filter((s) => net.patternsAtStop[s.id]!.length > 0);
    let checked = 0;
    for (let q = 0; q < 150; q++) {
      const from = busy[Math.floor(random() * busy.length)]!;
      const to = busy[Math.floor(random() * busy.length)]!;
      if (from.id === to.id) continue;
      for (const j of searchWindow(net, [from.id], [to.id], 4 * 60, 8 * 60, { minTransferMinutes: 3 })) {
        checked++;
        expect(net.stations[j.legs[0]!.from]!.id === from.id || j.legs[0]!.kind === "walk").toBe(true);
        expect(j.legs.at(-1)!.to).toBe(to.id);
        let previous: (typeof j.legs)[number] | undefined;
        for (const leg of j.legs) {
          expect(leg.arrival).toBeGreaterThanOrEqual(leg.departure);
          if (leg.kind === "train") {
            // поезд действительно идёт от from к to в эти минуты
            const stops = net.patterns[leg.trip.pattern]!.stops;
            expect(stops[leg.boardPos]).toBe(leg.from);
            expect(stops[leg.alightPos]).toBe(leg.to);
            expect(leg.alightPos).toBeGreaterThan(leg.boardPos);
          }
          if (previous) {
            expect(leg.from).toBe(previous.to);
            const buffer = previous.kind === "train" && leg.kind === "train" ? 3 : 0;
            expect(leg.departure).toBeGreaterThanOrEqual(previous.arrival + buffer);
          }
          previous = leg;
        }
      }
    }
    expect(checked).toBeGreaterThan(50);
  });
});
