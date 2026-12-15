import { describe, expect, it } from "vitest";
import { colorize, rasterize } from "../src/territories";

describe("зоны перевозчиков", () => {
  // Две линии с запада на восток: перевозчик 0 до 37°, перевозчик 1 после; третья линия далеко на севере.
  const segments = [
    { a: [35, 55] as [number, number], b: [37, 55] as [number, number], owner: 0 },
    { a: [37, 55] as [number, number], b: [39, 55] as [number, number], owner: 1 },
    { a: [35, 62] as [number, number], b: [36, 62] as [number, number], owner: 2 },
  ];
  const t = rasterize(segments, 400, 30)!;
  const at = (lon: number, lat: number) => {
    const [[x0, y0], [x1], , [, y1]] = t.corners;
    const mercY = (l: number) => Math.log(Math.tan(Math.PI / 4 + (l * Math.PI) / 360));
    const x = Math.floor(((lon - x0) / (x1 - x0)) * t.width);
    const y = Math.floor(((mercY(y0) - mercY(lat)) / (mercY(y0) - mercY(y1))) * t.height);
    return t.owner[y * t.width + x];
  };

  it("каждая точка — ближайшей линии, вдали от линий ничья", () => {
    expect(at(35.5, 55.1)).toBe(0);
    expect(at(38.5, 54.9)).toBe(1);
    expect(at(35.5, 62)).toBe(2);
    expect(at(37, 58.5)).toBe(-1); // 400 км от всех линий
  });

  it("соседние зоны граничат и получают разные цвета", () => {
    expect([...t.borders]).toEqual(["0-1"]);
    const colors = colorize(3, t.borders, [10, 5, 1], 2);
    expect(colors[0]).not.toBe(colors[1]);
  });
});
