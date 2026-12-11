// Поиск маршрута из командной строки: npm run route -- "Тверь" "Санкт-Петербург-Главн." 06:00 [окно, ч]
import { readFileSync } from "node:fs";
import { clock, duration, parseClock } from "../src/engine/format";
import { Network, type RawNetwork } from "../src/engine/network";
import { searchWindow } from "../src/engine/raptor";

const [fromName, toName, at = "06:00", windowHours = "6"] = process.argv.slice(2);
if (!fromName || !toName) throw new Error('нужно: npm run route -- "откуда" "куда" [ЧЧ:ММ] [окно, ч]');

const raw = JSON.parse(readFileSync(new URL("../public/data/network.json", import.meta.url), "utf-8")) as RawNetwork;
const net = new Network(raw);
const from = net.stationByName(fromName);
const to = net.stationByName(toName);
if (!from || !to) throw new Error(`станция не найдена: ${!from ? fromName : toName}`);

const started = performance.now();
const maxTransfers = process.env.MAX_TRANSFERS ? Number(process.env.MAX_TRANSFERS) : undefined;
const journeys = searchWindow(net, [from.id], [to.id], parseClock(at), Number(windowHours) * 60, { maxTransfers });
const ms = performance.now() - started;

console.log(`${from.name} → ${to.name}, ${raw.meta.serviceDate}, отправление ${at}–+${windowHours} ч: вариантов ${journeys.length} (${ms.toFixed(0)} мс)`);
for (const j of journeys) {
  console.log(`\n${clock(j.departure)} → ${clock(j.arrival)}  в пути ${duration(j.duration)}, пересадок ${j.transfers}`);
  for (const leg of j.legs) {
    const a = net.stations[leg.from]!.name, b = net.stations[leg.to]!.name;
    if (leg.kind === "train") {
      console.log(`   ${clock(leg.departure)}–${clock(leg.arrival)}  ${raw.meta.categories[leg.trip.category]} ${leg.trip.number} (${leg.trip.carrier}): ${a} → ${b}`);
    } else {
      console.log(`   пешком ${leg.meters} м, ${leg.arrival - leg.departure} мин: ${a} → ${b}`);
    }
  }
}
