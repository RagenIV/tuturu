// Поиск маршрута из командной строки: npm run route -- "Тверь" "Санкт-Петербург-Главн." 06:00 [окно, ч]
// Цены — полные, без скидок. DISCOUNT=100 — как льготник (всё бесплатно), MAX_TRANSFERS — предел пересадок,
// DATE=2026-12-19 — день поиска (по умолчанию первый день расписания).
import { readFileSync } from "node:fs";
import { clock, duration, parseClock } from "../src/engine/format";
import { Network, type RawNetwork } from "../src/engine/network";
import { pickBest, searchWindow } from "../src/engine/raptor";
import { costFunction, priceText, type Profile } from "../src/pricing";

const [fromName, toName, at = "06:00", windowHours = "6"] = process.argv.slice(2);
if (!fromName || !toName) throw new Error('нужно: npm run route -- "откуда" "куда" [ЧЧ:ММ] [окно, ч]');

const raw = JSON.parse(readFileSync(new URL("../public/data/network.json", import.meta.url), "utf-8")) as RawNetwork;
const net = new Network(raw, process.env.DATE || undefined);
const from = net.stationByName(fromName);
const to = net.stationByName(toName);
if (!from || !to) throw new Error(`станция не найдена: ${!from ? fromName : toName}`);

const started = performance.now();
const maxTransfers = process.env.MAX_TRANSFERS ? Number(process.env.MAX_TRANSFERS) : undefined;
const discount = Number(process.env.DISCOUNT ?? 0);
const profile: Profile = { discounts: { electric: discount, electric_seat: discount, swallow: discount, swallow_seat: discount } };
const journeys = searchWindow(net, [from.id], [to.id], parseClock(at), Number(windowHours) * 60, {
  maxTransfers, cost: costFunction(net, profile),
});
const best = pickBest(journeys, 300);
const ms = performance.now() - started;

console.log(`${from.name} → ${to.name}, ${net.date}, отправление ${at}–+${windowHours} ч: вариантов ${journeys.length} (${ms.toFixed(0)} мс)`);
for (const j of journeys) {
  const marks = [j === best?.fastest && "быстрый", j === best?.cheapest && "дешёвый", j === best?.optimal && "оптимальный"].filter(Boolean);
  console.log(`\n${clock(j.departure)} → ${clock(j.arrival)}  в пути ${duration(j.duration)}, пересадок ${j.transfers}, ` +
    `${priceText(j.cost, j.legs.some((l) => l.kind === "train" && !net.fare(l.trip, l.boardPos, l.alightPos)?.exact))}` +
    (marks.length ? `  [${marks.join(", ")}]` : ""));
  for (const leg of j.legs) {
    const a = net.stations[leg.from]!.name, b = net.stations[leg.to]!.name;
    if (leg.kind === "train") {
      const fare = net.fare(leg.trip, leg.boardPos, leg.alightPos);
      console.log(`   ${clock(leg.departure)}–${clock(leg.arrival)}  ${raw.meta.categories[leg.trip.category]} ${leg.trip.number} (${leg.trip.carrier}): ${a} → ${b}` +
        `  ${fare ? `${fare.exact ? "" : "≈"}${fare.kop / 100} ₽` : "цена ?"}`);
    } else {
      console.log(`   пешком ${leg.meters} м, ${leg.arrival - leg.departure} мин: ${a} → ${b}`);
    }
  }
}
