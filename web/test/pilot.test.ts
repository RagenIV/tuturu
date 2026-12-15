// Проверки на реальной выгрузке сети (если она есть: python -m tuturu export --date ...).
import { existsSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { Network, type RawNetwork } from "../src/engine/network";
import { paretoFilter, searchWindow, type Journey } from "../src/engine/raptor";
import { paretoByDuration, planDay } from "../src/engine/planner";
import { costFunction } from "../src/pricing";

const file = new URL("../public/data/network.json", import.meta.url);
const available = existsSync(file);

describe.skipIf(!available)("реальная сеть: случайные запросы", () => {
  const net = available ? new Network(JSON.parse(readFileSync(file, "utf-8")) as RawNetwork) : undefined!;

  it("по неполному названию берёт главную станцию", () => {
    for (const [text, name] of [
      ["Смоленск", "Смоленск Центральный"], ["смоленск-сорт", "Смоленск-Сорт."], ["Минск", "Минск-Пасс."],
      ["Нижний Новгород", "Нижний Новгород Моск."], ["Тверь", "Тверь"], ["Дмитров", "Дмитров"], ["орел", "Орёл"],
    ]) expect(net.stationByName(text!)?.name).toBe(name);
    expect(net.stationByName(" ")).toBeUndefined();
    expect(net.stationByName("Нет такой")).toBeUndefined();
  });

  it("«Москва» — это все вокзалы города, а посторонние станции туда не попадают", () => {
    const names = (city: string) => net.cityByName(city)?.stations.map((id) => net.stations[id]!.name) ?? [];
    expect(names("Москва")).toEqual(expect.arrayContaining(
      ["Москва Ленинградская", "Москва Киевская", "Москва Казанская", "Москва Ярославская", "Москва Павелецкая"]));
    expect(names("санкт-петербург").sort()).toEqual(["Санкт-Петербург Ладож.", "Санкт-Петербург-Балт.",
      "Санкт-Петербург-Витеб.", "Санкт-Петербург-Главн.", "Санкт-Петербург-Финл."]);
    expect(names("Тверь")).toEqual([]);
    const from = net.cityByName("Москва")!.stations, to = [net.stationByName("Тула-1-Курская")!.id];
    const all = searchWindow(net, from, to, 6 * 60, 6 * 60);
    expect(all.length).toBeGreaterThan(0);
    // Поиск от города не хуже поиска от любого отдельного вокзала. Варианты через другой вокзал города не сравниваем:
    // «доехать до него и ждать поезда, который уходит после конца окна» от города в целом смысла не имеет.
    for (const one of from) {
      for (const j of searchWindow(net, [one], to, 6 * 60, 6 * 60)) {
        if (j.legs.slice(1).some((l) => from.includes(l.from))) continue;
        expect(all.some((a) => a.departure >= j.departure && a.arrival <= j.arrival && a.transfers <= j.transfers)).toBe(true);
      }
    }
  }, 60_000);

  it("поездку на несколько суток находит сеть на неделю вперёд", () => {
    // Челябинск — Петербург на электричках — около 3,5 суток: в обычные два дня вперёд не помещается.
    const search = (n: Network) => searchWindow(n, n.cityByName("Челябинск")?.stations ?? [n.stationByName("Челябинск")!.id],
      n.cityByName("санкт-петербург")!.stations, 6 * 60, 6 * 60);
    expect(search(net)).toHaveLength(0);
    const week = new Network(net.raw, net.date, undefined, 7);
    const found = search(week);
    expect(found.length).toBeGreaterThan(0);
    expect(Math.min(...found.map((j) => j.arrival - j.departure))).toBeGreaterThan(2 * 1440);
  }, 60_000);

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
  }, 120_000);

  it("поиск по диапазону находит то же, что поиск от каждой минуты отдельно", () => {
    // Полные цены без скидок — так в поиске участвует и стоимость.
    const cost = costFunction(net, { discounts: { electric: 0, electric_seat: 0, swallow: 0, swallow_seat: 0 } });
    const sig = (j: Journey) => `${j.departure}>${j.arrival}:${j.cost}:` +
      j.legs.map((l) => (l.kind === "train" ? `${l.trip.id}@${l.boardPos}-${l.alightPos}` : "w")).join("+");
    let seed = 7;
    const random = () => ((seed = (seed * 1103515245 + 12345) % 2 ** 31) / 2 ** 31);
    const hubs = net.stations.filter((s) => net.patternsAtStop[s.id]!.length >= 30);
    let compared = 0;
    for (let q = 0; q < 12; q++) {
      // Сеть — вся Россия: случайные пары почти всегда далеко друг от друга, а на многих линиях лишь несколько
      // поездов в день. Поэтому первая станция крупная, вторая — на линии первой.
      const from = hubs[Math.floor(random() * hubs.length)]!;
      const line = net.patterns[net.patternsAtStop[from.id]![Math.floor(random() * net.patternsAtStop[from.id]!.length)]!.pattern]!.stops;
      const to = net.stations[line[Math.floor(random() * line.length)]!]!;
      if (from.id === to.id) continue;
      const start = 5 * 60 + Math.floor(random() * 10 * 60), window = 60;
      const range = searchWindow(net, [from.id], [to.id], start, window, { cost });
      const single: Journey[] = [];
      for (let s = start; s <= start + window; s++) single.push(...searchWindow(net, [from.id], [to.id], s, 0, { cost }));
      expect(range.map(sig).sort()).toEqual(paretoFilter(single).map(sig).sort());
      compared += range.length;
    }
    expect(compared).toBeGreaterThan(5);
  }, 600_000); // ~700 поминутных поисков: на загруженной машине бывает дольше 4 минут

  it("планирование без часа находит то же, что полный поиск за сутки", () => {
    const cost = costFunction(net, { discounts: { electric: 0, electric_seat: 0, swallow: 0, swallow_seat: 0 } });
    // Из равных по (в пути, цена, пересадки) поиски могут оставить разные выезды — сравниваем сами значения.
    const key = (j: Journey) => `${j.duration}:${j.cost}:${j.transfers}`;
    let seed = 11;
    const random = () => ((seed = (seed * 1103515245 + 12345) % 2 ** 31) / 2 ** 31);
    const busy = net.stations.filter((s) => net.patternsAtStop[s.id]!.length > 0);
    let compared = 0;
    for (let q = 0; q < 25; q++) {
      const from = busy[Math.floor(random() * busy.length)]!;
      const to = busy[Math.floor(random() * busy.length)]!;
      if (from.id === to.id) continue;
      const planned = planDay(net, { from: [from.id], to: [to.id], departFrom: 0, departTo: 1440 }, { cost });
      const full = searchWindow(net, [from.id], [to.id], 0, 1440, { cost });
      expect(planned.map((p) => key(p.journey)).sort()).toEqual(paretoByDuration(full).map(key).sort());
      compared += planned.length;
    }
    expect(compared).toBeGreaterThan(5);
  }, 240_000);
});
