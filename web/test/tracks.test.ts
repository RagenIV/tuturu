import { describe, expect, it } from "vitest";
import { Tracks, distanceKm } from "../src/engine/tracks";

// Линия 0—1—2—3 слегка изогнута; станция 4 в стороне.
const points = [
  { lat: 55.0, lon: 37.0 }, { lat: 55.1, lon: 37.03 }, { lat: 55.2, lon: 37.03 }, { lat: 55.3, lon: 37.0 },
  { lat: 55.15, lon: 37.8 },
];

describe("Tracks", () => {
  it("ведёт экспресс через станции линии, в обе стороны", () => {
    const tracks = new Tracks(points, [[0, 3], [0, 1], [2, 1], [2, 3]]);
    expect(tracks.path(0, 3)).toEqual([0, 1, 2, 3]);
    expect(tracks.path(3, 0)).toEqual([3, 2, 1, 0]);
    expect(tracks.path(0, 1)).toEqual([0, 1]);
  });

  it("не делает крюк через другую линию", () => {
    const tracks = new Tracks(points, [[0, 4], [4, 3], [0, 3]]);
    expect(tracks.path(0, 3)).toEqual([0, 3]);
  });

  it("считает расстояние", () => {
    expect(distanceKm({ lat: 55, lon: 37 }, { lat: 56, lon: 37 })).toBeCloseTo(111.2, 0);
  });
});
