// Какие пары соседних опорных станций соединены хотя бы одним поездом
import { readFileSync } from "node:fs";
import { Network, type RawNetwork } from "../src/engine/network";
import { raptor } from "../src/engine/raptor";
const raw = JSON.parse(readFileSync(new URL("../public/data/network.json", import.meta.url), "utf-8")) as RawNetwork;
const net = new Network(raw);
const names = ["Москва Ленинградская", "Москва Октябрьская", "Тверь", "Бологое-Московское", "Окуловка", "Малая Вишера", "Санкт-Петербург-Главн."];
const ids = names.map((n) => net.stationByName(n));
ids.forEach((s, i) => console.log(names[i], s ? `id ${s.id}, поездов через станцию: ${net.patternsAtStop[s.id]!.reduce((a, p) => a + net.patterns[p.pattern]!.trips.length, 0)}` : "НЕТ В ДАННЫХ"));
for (let i = 0; i + 1 < ids.length; i++) {
  const a = ids[i], b = ids[i + 1];
  if (!a || !b) continue;
  const rounds = raptor(net, new Map([[a.id, 0]]), { maxTransfers: 3 });
  const reached = rounds[rounds.length - 1]![b.id];
  console.log(`${names[i]} → ${names[i + 1]}: ${reached ? "есть" : "НЕТ"}`);
}
const m = net.stationByName("Москва Ленинградская")!;
console.log("пешком от Москвы Ленинградской:", net.footpaths[m.id]!.map((p) => `${net.stations[p.to]!.name} ${p.meters} м`));
