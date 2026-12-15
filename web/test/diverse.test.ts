import { existsSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { Footprint, diverseRoutes, routeSamples, selfIntersects } from "../src/engine/diverse";
import { Network, type RawNetwork } from "../src/engine/network";
import { searchWindow } from "../src/engine/raptor";

/** Точки на прямой по широте 56°: lon от a до b, шаг 0,02° (~1,2 км). */
const line = (a: number, b: number, start = 0) => {
  const n = Math.round(Math.abs(b - a) / 0.02);
  return Array.from({ length: n + 1 }, (_, i) => {
    const lon = a + ((b - a) * i) / n;
    return { lat: 56, lon, km: 1.25, along: start + Math.abs(lon - a) * 62.4 };
  });
};

describe("непохожие маршруты", () => {
  it("туда и обратно — петля, а прямой путь — нет", () => {
    expect(selfIntersects(line(37, 38))).toBe(false);
    const there = line(37, 38);
    expect(selfIntersects([...there, ...line(38, 37.5, there[there.length - 1]!.along)])).toBe(true);
  });

  it("доля общего пути", () => {
    const footprint = new Footprint();
    footprint.add(line(37, 38));
    expect(footprint.shared(line(37, 38))).toBe(1);
    expect(footprint.shared(line(39, 40))).toBe(0);
    expect(footprint.shared(line(37.5, 38.5))).toBeCloseTo(0.5, 1);
  });
});

const file = new URL("../public/data/network.json", import.meta.url);
describe.skipIf(!existsSync(file))("непохожие маршруты на реальной сети", () => {
  it("Москва — Владимир: другой дорогой, а не по Горьковскому ходу", () => {
    const raw = JSON.parse(readFileSync(file, "utf-8")) as RawNetwork;
    const net = new Network(raw, raw.meta.firstDate);
    const from = net.cityByName("Москва")!.stations, to = [net.stationByName("Владимир")!.id];
    const main = searchWindow(net, from, to, 6 * 60, 6 * 60);
    const [alt] = [...diverseRoutes(net, from, to, 6 * 60, 6 * 60, {}, main, { count: 1 })];
    expect(alt).toBeDefined();
    expect(alt!.shared).toBeLessThanOrEqual(0.4);
    expect(selfIntersects(routeSamples(net, alt!.journey))).toBe(false);
    expect(alt!.journey.legs[alt!.journey.legs.length - 1]!.to).toBe(to[0]);
  }, 120_000);
});
