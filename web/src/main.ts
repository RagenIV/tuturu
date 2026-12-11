import "./style.css";
import { clock, duration, parseClock } from "./engine/format";
import { Network, type Category, type RawNetwork } from "./engine/network";
import { DEFAULT_TRANSFER_MINUTES, searchWindow, type Journey } from "./engine/raptor";
import { MapView, ROUTE_COLOR } from "./map";

const SETTINGS_KEY = "tuturu.settings.v2";
const CATEGORIES: Category[] = ["electric", "electric_seat", "swallow", "swallow_seat"];
// Льготник по умолчанию едет бесплатно везде. Для мест и Ласточек льгота зависит от региона и вида льготы
// (см. «Открытые вопросы» в PLAN.md) — если у вас иначе, снимите галочку и впишите свои скидки.
const PRIVILEGED_DEFAULTS: Record<Category, number> = { electric: 100, electric_seat: 100, swallow: 100, swallow_seat: 100 };

const form = document.querySelector<HTMLFormElement>("#search")!;
const results = document.querySelector<HTMLElement>("#results")!;
const field = <T extends HTMLInputElement | HTMLSelectElement>(name: string) => form.elements.namedItem(name) as T;

async function main(): Promise<void> {
  results.innerHTML = `<p class="summary-line">Загружаю расписание…</p>`;
  const response = await fetch(`${import.meta.env.BASE_URL}data/network.json`);
  if (!response.ok) {
    results.innerHTML = `<p class="empty">Нет данных сети. Выгрузите их: <code>python -m tuturu export --date …</code></p>`;
    return;
  }
  const raw = (await response.json()) as RawNetwork;
  const net = new Network(raw);
  results.innerHTML = "";

  // Станции для подсказок: в одинаковых названиях показываем код, чтобы их различать.
  const names = new Map<string, number>();
  const nameCount = new Map<string, number>();
  net.stations.forEach((s) => nameCount.set(s.name, (nameCount.get(s.name) ?? 0) + 1));
  const label = (id: number) => {
    const s = net.stations[id]!;
    return nameCount.get(s.name)! > 1 ? `${s.name} (${s.code})` : s.name;
  };
  const datalist = document.querySelector("#station-names")!;
  net.stations
    .filter((s) => net.patternsAtStop[s.id]!.length > 0)
    .sort((a, b) => a.name.localeCompare(b.name, "ru"))
    .forEach((s) => {
      names.set(label(s.id).toLowerCase(), s.id);
      const option = document.createElement("option");
      option.value = label(s.id);
      datalist.append(option);
    });
  const resolve = (text: string): number | undefined =>
    names.get(text.trim().toLowerCase()) ?? net.stationByName(text)?.id;

  field<HTMLInputElement>("date").value = raw.meta.serviceDate;
  document.querySelector("#credits")!.textContent =
    `Данные на ${raw.meta.serviceDate}. ${raw.meta.attribution.join(" · ")} · Подложка: OpenFreeMap`;

  const mapView = new MapView(document.querySelector("#map")!, net, {
    onFrom: (id) => { field<HTMLInputElement>("from").value = label(id); maybeSearch(); },
    onTo: (id) => { field<HTMLInputElement>("to").value = label(id); maybeSearch(); },
  });
  renderLegend(net, mapView);
  restoreSettings();
  syncDiscounts();
  syncLimits();

  form.addEventListener("submit", (e) => { e.preventDefault(); search(); });
  document.querySelector("#swap")!.addEventListener("click", () => {
    const from = field<HTMLInputElement>("from"), to = field<HTMLInputElement>("to");
    [from.value, to.value] = [to.value, from.value];
    maybeSearch();
  });
  field<HTMLInputElement>("privileged").addEventListener("change", () => { syncDiscounts(); saveSettings(); });
  for (const name of ["unlimitedTransfers", "autoBuffer"]) {
    field<HTMLInputElement>(name).addEventListener("change", () => { syncLimits(); saveSettings(); });
  }
  form.addEventListener("change", saveSettings);

  function maybeSearch(): void {
    if (field<HTMLInputElement>("from").value && field<HTMLInputElement>("to").value) search();
  }

  function search(): void {
    const fromText = field<HTMLInputElement>("from").value, toText = field<HTMLInputElement>("to").value;
    const from = resolve(fromText), to = resolve(toText);
    if (from === undefined || to === undefined) {
      showMessage(`Не нашёл станцию «${from === undefined ? fromText : toText}». Выберите из подсказок или кликните по станции на карте.`);
      return;
    }
    if (from === to) return showMessage("Станции отправления и назначения совпадают.");
    saveSettings();
    const started = performance.now();
    const journeys = searchWindow(net, [from], [to], parseClock(field<HTMLInputElement>("time").value),
      Number(field<HTMLSelectElement>("window").value) * 60, {
        maxTransfers: field<HTMLInputElement>("unlimitedTransfers").checked
          ? undefined : Number(field<HTMLInputElement>("maxTransfers").value),
        minTransferMinutes: field<HTMLInputElement>("autoBuffer").checked
          ? DEFAULT_TRANSFER_MINUTES : Number(field<HTMLInputElement>("buffer").value),
      });
    renderResults(net, mapView, journeys, from, to, performance.now() - started);
  }
}

function showMessage(text: string): void {
  results.innerHTML = "";
  const p = document.createElement("p");
  p.className = "empty";
  p.textContent = text;
  results.append(p);
}

function renderResults(net: Network, mapView: MapView, journeys: Journey[], from: number, to: number, ms: number): void {
  results.innerHTML = "";
  mapView.showJourney(undefined);
  const head = document.createElement("p");
  head.className = "summary-line";
  head.textContent = `${net.stations[from]!.name} → ${net.stations[to]!.name}: вариантов ${journeys.length} · ${ms.toFixed(0)} мс`;
  results.append(head);
  if (!journeys.length) {
    showMessage("В этом окне на электричках не доехать. Попробуйте окно побольше, другое время или больше пересадок. " +
      "Пока в данных один день, так что поездки с ночёвкой не находятся.");
    results.prepend(head);
    return;
  }
  const fastest = journeys.reduce((a, b) => (b.duration < a.duration ? b : a));
  const simplest = journeys.reduce((a, b) => (b.transfers < a.transfers || (b.transfers === a.transfers && b.duration < a.duration) ? b : a));

  const cards: HTMLButtonElement[] = [];
  journeys.forEach((j) => {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "card";
    const times = document.createElement("div");
    times.className = "times";
    times.innerHTML = `<span></span><span class="dur"></span>`;
    times.children[0]!.textContent = `${clock(j.departure)} → ${clock(j.arrival)}`;
    times.children[1]!.textContent = duration(j.duration);
    const meta = document.createElement("div");
    meta.className = "meta";
    const badges: [string, string][] = [];
    if (j === fastest) badges.push(["Самый быстрый", "badge fast"]);
    if (j === simplest && j.transfers < fastest.transfers) badges.push(["Меньше пересадок", "badge simple"]);
    for (const [text, cls] of badges) meta.append(span(text, cls));
    meta.append(span(j.transfers === 0 ? "без пересадок" : `пересадок: ${j.transfers}`));
    const cats = new Set(j.legs.flatMap((l) => (l.kind === "train" ? [l.trip.category] : [])));
    for (const c of cats) meta.append(span(net.raw.meta.categories[c], "cat"));
    card.append(times, meta);
    card.addEventListener("click", () => {
      const open = card.classList.contains("selected");
      cards.forEach((c) => { c.classList.remove("selected"); c.querySelector(".sheet")?.remove(); });
      if (open) return mapView.showJourney(undefined);
      card.classList.add("selected");
      card.append(routeSheet(net, j));
      mapView.showJourney(j);
    });
    cards.push(card);
    results.append(card);
  });
  cards[journeys.indexOf(fastest)]!.click();
}

/** Полный маршрутный лист: поезда, пересадки, пешие переходы. */
function routeSheet(net: Network, j: Journey): HTMLElement {
  const list = document.createElement("ol");
  list.className = "sheet";
  const row = (time: string, color: string, html: (cell: HTMLElement) => void) => {
    const li = document.createElement("li");
    li.innerHTML = `<span class="t"></span><span class="dot"></span><span class="what"></span>`;
    li.querySelector(".t")!.textContent = time;
    (li.querySelector(".dot") as HTMLElement).style.color = color;
    html(li.querySelector(".what")!);
    list.append(li);
  };
  j.legs.forEach((leg, i) => {
    const from = net.stations[leg.from]!.name, to = net.stations[leg.to]!.name;
    if (leg.kind === "walk") {
      row("", "#a19b94", (c) => {
        c.className = "walk";
        const minutes = leg.arrival - leg.departure;
        c.textContent = leg.meters < 50
          ? `Переход на соседнюю станцию в том же месте, ~${minutes} мин с запасом: ${from} → ${to}`
          : `Пешком ${leg.meters} м, ~${minutes} мин с запасом: ${from} → ${to}`;
      });
      return;
    }
    const stops = leg.alightPos - leg.boardPos;
    row(clock(leg.departure), ROUTE_COLOR, (c) => {
      c.innerHTML = `<strong></strong><div class="train-info"></div>`;
      c.querySelector("strong")!.textContent = from;
      c.querySelector(".train-info")!.textContent =
        `${net.raw.meta.categories[leg.trip.category]} № ${leg.trip.number} · ${leg.trip.carrier || "перевозчик не указан"} · ` +
        `${stops} ${plural(stops, "перегон", "перегона", "перегонов")}, ${duration(leg.arrival - leg.departure)}`;
    });
    row(clock(leg.arrival), ROUTE_COLOR, (c) => {
      c.innerHTML = `<strong></strong>`;
      c.querySelector("strong")!.textContent = to;
      const next = j.legs[i + 1];
      const after = next?.kind === "walk" ? j.legs[i + 2] : next;
      if (after && after.kind === "train") {
        const wait = after.departure - leg.arrival;
        const note = document.createElement("div");
        note.className = "transfer";
        note.textContent = `Пересадка: ${duration(wait)} до следующего поезда`;
        c.append(note);
      }
    });
  });
  return list;
}

function renderLegend(net: Network, mapView: MapView): void {
  const legend = document.querySelector<HTMLElement>("#legend")!;
  const counts = new Map<string, number>();
  for (const t of net.trips) {
    const c = MapView.mainCarrier(t.carrier);
    counts.set(c, (counts.get(c) ?? 0) + 1);
  }
  legend.innerHTML = `<h3>Перевозчики (поездов за день)</h3>`;
  for (const [carrier, color] of mapView.carrierColors) {
    const button = document.createElement("button");
    button.type = "button";
    button.innerHTML = `<span class="swatch"></span><span class="name"></span><span class="count"></span>`;
    (button.querySelector(".swatch") as HTMLElement).style.background = color;
    button.querySelector(".name")!.textContent = carrier;
    button.querySelector(".count")!.textContent = String(counts.get(carrier) ?? 0);
    button.addEventListener("click", () => {
      const off = button.classList.toggle("off");
      mapView.setCarrierVisible(carrier, !off);
    });
    legend.append(button);
  }
}

function syncDiscounts(): void {
  const privileged = field<HTMLInputElement>("privileged").checked;
  const set = form.querySelector<HTMLFieldSetElement>(".discounts")!;
  set.disabled = privileged;
  if (privileged) for (const c of CATEGORIES) field<HTMLInputElement>(`d_${c}`).value = String(PRIVILEGED_DEFAULTS[c]);
}

/** Числа пересадок и запаса вводятся, только когда снята соответствующая галочка. */
function syncLimits(): void {
  field<HTMLInputElement>("maxTransfers").disabled = field<HTMLInputElement>("unlimitedTransfers").checked;
  const auto = field<HTMLInputElement>("autoBuffer").checked;
  field<HTMLInputElement>("buffer").disabled = auto;
  if (auto) field<HTMLInputElement>("buffer").value = String(DEFAULT_TRANSFER_MINUTES);
}

const SAVED = ["from", "to", "time", "window", "unlimitedTransfers", "maxTransfers", "autoBuffer", "buffer", "privileged", "rubPerHour", ...CATEGORIES.map((c) => `d_${c}`)];

function saveSettings(): void {
  const data: Record<string, string | boolean> = {};
  for (const name of SAVED) {
    const el = field<HTMLInputElement>(name);
    data[name] = el.type === "checkbox" ? el.checked : el.value;
  }
  localStorage.setItem(SETTINGS_KEY, JSON.stringify(data));
}

function restoreSettings(): void {
  try {
    const data = JSON.parse(localStorage.getItem(SETTINGS_KEY) ?? "{}") as Record<string, string | boolean>;
    for (const [name, value] of Object.entries(data)) {
      const el = form.elements.namedItem(name) as HTMLInputElement | null;
      if (!el) continue;
      if (el.type === "checkbox") el.checked = Boolean(value);
      else el.value = String(value);
    }
  } catch {
    localStorage.removeItem(SETTINGS_KEY);
  }
}

function span(text: string, className = ""): HTMLSpanElement {
  const s = document.createElement("span");
  if (className) s.className = className;
  s.textContent = text;
  return s;
}

function plural(n: number, one: string, few: string, many: string): string {
  const mod10 = n % 10, mod100 = n % 100;
  if (mod10 === 1 && mod100 !== 11) return one;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 10 || mod100 >= 20)) return few;
  return many;
}

main().catch((error: unknown) => showMessage(`Ошибка: ${error instanceof Error ? error.message : String(error)}`));
