// Фоновый поток: совсем другие маршруты (engine/diverse.ts). Отвечает по одному маршруту, как только найден.

import { fromData, toData, type AlternativesReply, type AlternativesRequest } from "./alternatives";
import { diverseRoutes } from "./engine/diverse";
import { Network, type RawNetwork } from "./engine/network";
import { costFunction } from "./pricing";

let raw: Promise<RawNetwork> | undefined;
let net: { key: string; value: Network } | undefined;

const reply = (message: AlternativesReply): void => postMessage(message);

self.onmessage = async (event: MessageEvent<AlternativesRequest>) => {
  const q = event.data;
  try {
    raw ??= fetch(q.url).then((r) => r.json() as Promise<RawNetwork>);
    const key = `${q.date}|${q.kinds.join()}|${q.daysAhead}`;
    if (net?.key !== key) net = { key, value: new Network(await raw, q.date, new Set(q.kinds), q.daysAhead) };
    const n = net.value;
    const options = { ...q.options, cost: costFunction(n, q.profile) };
    const found = q.found.map((legs) => fromData(n, legs));
    for (const alt of diverseRoutes(n, q.from, q.to, q.earliest, q.windowMinutes, options, found)) {
      reply({ id: q.id, legs: toData(alt.journey), shared: alt.shared });
    }
    reply({ id: q.id, done: true });
  } catch (error) {
    reply({ id: q.id, error: String(error) });
  }
};
