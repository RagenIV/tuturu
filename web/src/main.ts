import "./style.css";
import { fromData, toData, type AlternativesReply, type AlternativesRequest } from "./alternatives";
import { clock, duration, parseClock } from "./engine/format";
import { DAYS_AHEAD, Network, addDays, type Category, type RawNetwork } from "./engine/network";
import { planDates, planDay, type DayFilter, type Planned } from "./engine/planner";
import { DEFAULT_TRANSFER_MINUTES, pickBest, searchWindow, type Journey, type SearchOptions } from "./engine/raptor";
import { MapView, ROUTE_COLOR } from "./map";
import { costFunction, journeyPrice, legPrice, priceText, rub, type Profile } from "./pricing";

const SETTINGS_KEY = "tuturu.settings.v2";
const DEFAULT_RUB_PER_HOUR = 300;
/**
 * Дешёвый, но долгий вариант показываем, только если каждый лишний час экономит хотя бы столько рублей.
 * Иначе «самым дешёвым» становится поездка на двое суток дольше ради двухсот рублей.
 */
const MIN_RUB_PER_EXTRA_HOUR = 50;
const CATEGORIES: Category[] = ["electric", "electric_seat", "swallow", "swallow_seat"];
// Льготник по умолчанию едет бесплатно везде. Для мест и Ласточек льгота зависит от региона и вида льготы
// (см. «Открытые вопросы» в PLAN.md) — если у вас иначе, снимите галочку и впишите свои скидки.
const PRIVILEGED_DEFAULTS: Record<Category, number> = { electric: 100, electric_seat: 100, swallow: 100, swallow_seat: 100 };

const form = document.querySelector<HTMLFormElement>("#search")!;
const results = document.querySelector<HTMLElement>("#results")!;
const field = <T extends HTMLInputElement | HTMLSelectElement>(name: string) => form.elements.namedItem(name) as T;

/** На сколько дней вперёд ищем, если в обычный горизонт (DAYS_AHEAD) доехать нельзя. */
const LONG_DAYS_AHEAD = 7;

async function main(): Promise<void> {
  results.innerHTML = `<p class="summary-line">Загружаю расписание…</p>`;
  const response = await fetch(`${import.meta.env.BASE_URL}data/network.json`);
  if (!response.ok) {
    results.innerHTML = `<p class="empty">Нет данных сети. Выгрузите их: <code>python -m tuturu export --date …</code></p>`;
    return;
  }
  const raw = (await response.json()) as RawNetwork;
  const net = new Network(raw);
  // Базовая неделя повторяется на любую дату: ищем от сегодняшнего дня без верхней границы.
  const weekly = raw.meta.repeatWeekly === true;
  const today = localToday();
  const firstDate = weekly ? today : net.date;
  const lastDate = weekly ? FAR_FUTURE : raw.meta.lastDate ?? net.date;
  // Сеть на каждый день поиска строим один раз: рейсы этого дня, накануне и двух следующих.
  // Снятые виды поездов в неё не попадают; сменился набор — сети строим заново. Карта остаётся полной.
  const byDate = new Map<string, Network>();
  let builtFor = "";
  // Если за два дня вперёд доехать нельзя, ищем ещё раз в сети на неделю: дальние поездки на электричках
  // (Челябинск — Петербург) идут по нескольку суток. Такая сеть больше и поиск в ней медленнее, поэтому не всегда.
  const networkFor = (date: string, kinds: Category[], daysAhead = DAYS_AHEAD): Network => {
    if (kinds.join() !== builtFor) {
      byDate.clear();
      builtFor = kinds.join();
    }
    const key = `${date}+${daysAhead}`;
    let n = byDate.get(key);
    if (!n) byDate.set(key, (n = new Network(raw, date, new Set(kinds), daysAhead)));
    return n;
  };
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
  // Города с несколькими станциями — первыми: «Москва» ищет сразу от всех вокзалов.
  const cities = new Map(net.cities().map((c) => [`${c.name} (все станции)`, c]));
  for (const name of [...cities.keys()].reverse()) {
    const option = document.createElement("option");
    option.value = name;
    datalist.prepend(option);
  }
  const cityLabels = new Map([...cities].map(([text, c]) => [text.toLowerCase(), c]));
  const resolve = (text: string): Place | undefined => {
    const wanted = text.trim().toLowerCase();
    const id = names.get(wanted);
    if (id !== undefined) return { label: label(id), stations: [id] };
    const city = cityLabels.get(wanted) ?? net.cityByName(text);
    if (city) return { label: `${city.name} (все станции)`, stations: city.stations };
    const station = net.stationByName(text);
    return station && { label: label(station.id), stations: [station.id] };
  };

  const dateField = field<HTMLInputElement>("date");
  if (!weekly) {
    dateField.min = firstDate;
    dateField.max = lastDate;
  }
  dateField.value = today >= firstDate && today <= lastDate ? today : firstDate;
  const period = weekly ? "любую дату"
    : firstDate === lastDate ? dayText(firstDate) : `${dayText(firstDate)} — ${dayText(lastDate)}`;
  const credits = document.querySelector("#credits")!;
  credits.textContent = (weekly
    ? `Обычное расписание по дням недели (снято с недели от ${dayText(net.date)}); праздничные и ремонтные изменения не учтены. `
    : `Расписание на ${period}. `) + `${raw.meta.attribution.join(" · ")} · Подложка: OpenFreeMap · `;
  const historyLink = document.createElement("a");
  historyLink.href = "history.html";
  historyLink.textContent = "История ППК";
  credits.append(historyLink);

  const mapView = new MapView(document.querySelector("#map")!, net, {
    onFrom: (id) => { field<HTMLInputElement>("from").value = label(id); maybeSearch(); },
    onTo: (id) => { field<HTMLInputElement>("to").value = label(id); maybeSearch(); },
  });
  renderLegend(net, mapView);
  restoreSettings();
  syncDiscounts();
  syncLimits();
  syncMode();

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
  form.querySelectorAll<HTMLInputElement>("input[name=mode]").forEach((radio) =>
    radio.addEventListener("change", () => { syncMode(); saveSettings(); }));
  form.addEventListener("change", saveSettings);
  // Перебор дней идёт с паузами; новый поиск отменяет недоделанный.
  let searchSeq = 0;
  let worker: Worker | undefined;
  let workerBusy = false;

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
    // Название могло быть неполным: показываем в полях, какую станцию взяли.
    field<HTMLInputElement>("from").value = from.label;
    field<HTMLInputElement>("to").value = to.label;
    // Из города на его же вокзал: выезжаем с остальных станций.
    if (from.stations.length > 1) from.stations = from.stations.filter((id) => !to.stations.includes(id));
    else to.stations = to.stations.filter((id) => !from.stations.includes(id));
    if (!from.stations.length || !to.stations.length) return showMessage("Станции отправления и назначения совпадают.");
    saveSettings();
    const seq = ++searchSeq;
    if (workerBusy) alternativesWorker(); // прошлый поиск других маршрутов больше не нужен
    const kinds = readKinds();
    if (!kinds.length) return showMessage("Не выбран ни один вид поездов. Отметьте хотя бы один в начале формы.");
    if (planMode()) {
      void plan(from, to, kinds, seq);
      return;
    }
    const date = dateField.value;
    if (!date || (!weekly && (date < firstDate || date > lastDate))) {
      return showMessage(`Расписание есть на ${period}. Выберите дату из этих дней.`);
    }
    const profile = readProfile();
    const started = performance.now();
    const earliest = parseClock(field<HTMLInputElement>("time").value);
    const windowMinutes = Number(field<HTMLSelectElement>("window").value) * 60;
    const search = (n: Network) => searchWindow(n, from.stations, to.stations, earliest, windowMinutes, searchOptions(n, profile));
    let dayNet = networkFor(date, kinds);
    let journeys = search(dayNet);
    let longNote = "";
    if (!journeys.length) {
      dayNet = networkFor(date, kinds, LONG_DAYS_AHEAD);
      journeys = search(dayNet);
      longNote = journeys.length ? " · поездка дольше двух суток" : "";
    }
    const head = `${from.label} → ${to.label}, ${dayText(date)}: ` +
      `вариантов ${journeys.length} · ${(performance.now() - started).toFixed(0)} мс${longNote}`;
    const shown = renderResults(mapView, journeys.map((journey) => ({ date, net: dayNet, journey })), {
      head, profile, rate: readRate(), showDates: false,
      empty: "В этом окне на электричках не доехать. Попробуйте окно побольше, другое время или больше пересадок." +
        (date === lastDate ? ` Расписание собрано по ${dayText(lastDate)}, поэтому поездки, которые идут дальше, не находятся.` : "") + excludedNote(kinds),
    });
    if (!journeys.length) return;
    // Совсем другие маршруты ищутся дольше — в фоновом потоке; показываем их по одному, когда найдутся.
    const list = shown.alternatives();
    const net = dayNet;
    const { cost, ...options } = searchOptions(net, profile);
    const worker = alternativesWorker();
    worker.onmessage = (event: MessageEvent<AlternativesReply>) => {
      const m = event.data;
      if (m.id !== seq) return;
      if ("legs" in m) return list.add({ date, net, journey: fromData(net, m.legs, cost) }, m.shared);
      workerBusy = false;
      if ("error" in m) console.error("Поиск других маршрутов:", m.error);
      list.finish();
    };
    workerBusy = true;
    worker.postMessage({
      id: seq, url: new URL(`${import.meta.env.BASE_URL}data/network.json`, location.href).href,
      date, kinds, daysAhead: net.daysAhead, from: from.stations, to: to.stations, earliest, windowMinutes,
      options, profile, found: journeys.map(toData),
    } satisfies AlternativesRequest);
  }

  /** Поток для поиска других маршрутов. Если он ещё занят прошлым поиском — начинаем с новым. */
  function alternativesWorker(): Worker {
    if (worker && workerBusy) {
      worker.terminate();
      worker = undefined;
      workerBusy = false;
    }
    return (worker ??= new Worker(new URL("./alternatives.worker.ts", import.meta.url), { type: "module" }));
  }

  /** Без даты и часа: перебираем подходящие дни и выбираем, когда ехать. */
  async function plan(from: Place, to: Place, kinds: Category[], seq: number): Promise<void> {
    const filter = field<HTMLSelectElement>("days").value as DayFilter;
    // Подбираем на ближайшую неделю: дальше расписание повторяется.
    const dates = planDates(firstDate, weekly ? addDays(firstDate, 6) : lastDate, filter);
    if (!dates.length) return showMessage(`Среди дней ${period} таких нет.`);
    const departFrom = parseClock(field<HTMLInputElement>("planFrom").value || "00:00");
    const departTo = Math.min(1440, parseClock(field<HTMLInputElement>("planTo").value || "23:59"));
    if (departTo < departFrom) return showMessage("«Не позже» должно быть позже, чем «не раньше».");
    const profile = readProfile();
    const started = performance.now();
    results.innerHTML = `<p class="summary-line"></p><div class="progress"><div style="width:0"></div></div>`;
    const status = results.querySelector<HTMLElement>(".summary-line")!;
    const bar = results.querySelector<HTMLElement>(".progress > div")!;
    const found: Planned[] = [];
    for (const daysAhead of [DAYS_AHEAD, LONG_DAYS_AHEAD]) {
      const long = daysAhead !== DAYS_AHEAD;
      for (const [i, date] of dates.entries()) {
        status.textContent = `${long ? "Поездка дольше двух суток — ищу на неделю вперёд" : "Перебираю дни"}: ` +
          `${dayText(date)} (${i + 1} из ${dates.length})…`;
        await new Promise((resolve) => setTimeout(resolve, 0)); // дать странице отрисоваться
        if (seq !== searchSeq) return;
        const dayNet = networkFor(date, kinds, daysAhead);
        found.push(...planDay(dayNet, { from: from.stations, to: to.stations, departFrom, departTo }, searchOptions(dayNet, profile)));
        bar.style.width = `${((i + 1) / dates.length) * 100}%`;
      }
      if (found.length) break;
    }
    const span = dates.length === 1 ? dayText(dates[0]!) : `${dayText(dates[0]!)} — ${dayText(dates[dates.length - 1]!)}`;
    const head = `${from.label} → ${to.label}, ${span}` +
      `${filter === "any" ? "" : filter === "weekends" ? " (выходные)" : " (будни)"}: ` +
      `вариантов ${found.length} · ${((performance.now() - started) / 1000).toFixed(1)} с`;
    renderResults(mapView, found, {
      head, profile, rate: readRate(), showDates: true, perDay: dates.length > 1,
      empty: "Ни в один из этих дней на электричках не доехать. Попробуйте расширить время выезда или разрешить больше пересадок." + excludedNote(kinds),
    });
  }

  /** Подсказка к пустой выдаче: возможно, мешает снятая галочка. */
  function excludedNote(kinds: Category[]): string {
    const off = CATEGORIES.filter((c) => !kinds.includes(c)).map((c) => `«${raw.meta.categories[c]}»`);
    return off.length ? ` Не рассматриваются: ${off.join(", ")} — можно вернуть их в начале формы.` : "";
  }

  function searchOptions(dayNet: Network, profile: Profile): SearchOptions {
    return {
      maxTransfers: field<HTMLInputElement>("unlimitedTransfers").checked
        ? undefined : Number(field<HTMLInputElement>("maxTransfers").value),
      minTransferMinutes: field<HTMLInputElement>("autoBuffer").checked
        ? DEFAULT_TRANSFER_MINUTES : Number(field<HTMLInputElement>("buffer").value),
      cost: costFunction(dayNet, profile),
      minKopPerHour: minKopPerHour(readRate()),
    };
  }
}

function readRate(): number {
  return Number(field<HTMLInputElement>("rubPerHour").value) || DEFAULT_RUB_PER_HOUR;
}

/** Порог экономии не выше оценки часа самим пользователем: иначе мог бы пропасть оптимальный вариант. */
function minKopPerHour(rate: number): number {
  return 100 * Math.min(MIN_RUB_PER_EXTRA_HOUR, rate);
}

/** Виды поездов, которые можно использовать. */
function readKinds(): Category[] {
  return CATEGORIES.filter((c) => field<HTMLInputElement>(`use_${c}`).checked);
}

function planMode(): boolean {
  return form.querySelector<HTMLInputElement>("input[name=mode]:checked")?.value === "plan";
}

function syncMode(): void {
  const planning = planMode();
  form.querySelectorAll<HTMLElement>(".when-date").forEach((el) => (el.hidden = planning));
  form.querySelectorAll<HTMLElement>(".when-plan").forEach((el) => (el.hidden = !planning));
  form.querySelector<HTMLButtonElement>(".go")!.textContent = planning ? "Подобрать время" : "Найти маршрут";
}

const FAR_FUTURE = "9999-12-31";

/** Сегодня по часам пользователя, YYYY-MM-DD. */
function localToday(): string {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60_000).toISOString().slice(0, 10);
}

/** «вт, 15 декабря» */
function dayText(date: string): string {
  return new Date(`${date}T00:00:00Z`).toLocaleDateString("ru-RU", {
    weekday: "short", day: "numeric", month: "long", timeZone: "UTC",
  });
}

function showMessage(text: string): void {
  results.innerHTML = "";
  const p = document.createElement("p");
  p.className = "empty";
  p.textContent = text;
  results.append(p);
}

function readProfile(): Profile {
  const discounts = {} as Profile["discounts"];
  for (const c of CATEGORIES) {
    const value = Number(field<HTMLInputElement>(`d_${c}`).value);
    discounts[c] = Number.isFinite(value) ? Math.min(100, Math.max(0, value)) : 0;
  }
  return { discounts };
}

/** Что выбрано в поле: одна станция или все станции города. */
interface Place {
  label: string;
  stations: number[];
}

interface ResultsView {
  head: string;
  empty: string;
  profile: Profile;
  rate: number;
  /** Показывать день отправления на карточках (планирование). */
  showDates: boolean;
  /** Добавить список «лучший вариант в каждый день». */
  perDay?: boolean;
}

interface AlternativeList {
  add(item: Planned, shared: number): void;
  finish(): void;
}

interface ShownResults {
  /** Раздел «совсем другие маршруты» под вариантами: туда добавляются найденные позже. */
  alternatives(): AlternativeList;
}

function renderResults(mapView: MapView, items: Planned[], view: ResultsView): ShownResults {
  results.innerHTML = "";
  mapView.showJourney();
  const head = document.createElement("p");
  head.className = "summary-line";
  head.textContent = view.head;
  results.append(head);
  if (!items.length) {
    showMessage(view.empty);
    results.prepend(head);
    return { alternatives: () => ({ add: () => undefined, finish: () => undefined }) };
  }
  const { profile, rate } = view;
  const journeys = items.map((i) => i.journey);
  const itemOf = new Map(items.map((i) => [i.journey, i]));
  const { fastest, cheapest, optimal } = pickBest(journeys, rate, minKopPerHour(rate))!;
  const anyCost = journeys.some((j) => j.cost > 0);
  const badgesOf = (j: Journey): [string, string][] => {
    const badges: [string, string][] = [];
    if (anyCost && j === optimal) badges.push(["Оптимальный", "badge optimal"]);
    if (j === fastest) badges.push(["Самый быстрый", "badge fast"]);
    if (j === cheapest && cheapest.cost < fastest.cost) badges.push(["Самый дешёвый", "badge cheap"]);
    return badges;
  };

  const cards: { card: HTMLButtonElement; journey: Journey }[] = [];
  const makeCard = (j: Journey, withBadges = true, note = ""): HTMLButtonElement => {
    const { net, date } = itemOf.get(j)!;
    const card = document.createElement("button");
    card.type = "button";
    card.className = "card";
    if (view.showDates) {
      const when = document.createElement("div");
      when.className = "when";
      when.textContent = dayText(date);
      card.append(when);
    }
    const times = document.createElement("div");
    times.className = "times";
    times.innerHTML = `<span></span><span class="dur"></span><span class="price"></span>`;
    times.children[0]!.textContent = `${clock(j.departure)} → ${clock(j.arrival)}`;
    times.children[1]!.textContent = duration(j.duration);
    const price = journeyPrice(net, j, profile);
    times.children[2]!.textContent = priceText(price.pay, price.approximate);
    if (price.pay === 0 && Number.isFinite(price.full) && price.full > 0) {
      (times.children[2] as HTMLElement).title = `Полная цена ${price.approximate ? "≈ " : ""}${rub(price.full)}`;
    }
    const meta = document.createElement("div");
    meta.className = "meta";
    if (withBadges) for (const [text, cls] of badgesOf(j)) meta.append(span(text, cls));
    if (note) meta.append(span(note, "badge other"));
    meta.append(span(j.transfers === 0 ? "без пересадок" : `пересадок: ${j.transfers}`));
    const cats = new Set(j.legs.flatMap((l) => (l.kind === "train" ? [l.trip.category] : [])));
    for (const c of cats) meta.append(span(net.raw.meta.categories[c], "cat"));
    card.append(times, meta);
    card.addEventListener("click", () => {
      const open = card.classList.contains("selected");
      cards.forEach(({ card: c }) => { c.classList.remove("selected"); c.querySelector(".sheet")?.remove(); });
      if (open) return mapView.showJourney();
      card.classList.add("selected");
      card.append(routeSheet(net, j, profile));
      mapView.showJourney(j, net);
    });
    cards.push({ card, journey: j });
    return card;
  };

  // Сверху — лучшие варианты, ниже — все, по времени отправления.
  const picks = [...new Set([optimal, fastest, cheapest])].filter((j) => badgesOf(j).length > 0);
  for (const j of picks) results.append(makeCard(j));
  if (anyCost) {
    const note = document.createElement("p");
    note.className = "summary-line";
    note.textContent = `Оптимальный — меньше всего «цена + ${rate} ₽ за каждый час в пути». ` +
      `Варианты, которые экономят меньше ${minKopPerHour(rate) / 100} ₽ за каждый лишний час, не показаны.`;
    results.append(note);
  }
  if (view.perDay) {
    // В каждый день — его лучший вариант по тому же правилу, что «оптимальный» (без цен — самый быстрый).
    const byDay = new Map<string, Journey[]>();
    for (const i of items) byDay.set(i.date, [...(byDay.get(i.date) ?? []), i.journey]);
    const days = document.createElement("details");
    days.className = "day-list";
    days.open = true;
    const summary = document.createElement("summary");
    summary.textContent = `Лучшее в каждый день: ${byDay.size}`;
    days.append(summary);
    for (const date of [...byDay.keys()].sort()) {
      const best = pickBest(byDay.get(date)!, rate, minKopPerHour(rate))!;
      days.append(makeCard(anyCost ? best.optimal : best.fastest, false));
    }
    results.append(days);
  }
  const rest = journeys.filter((j) => !picks.includes(j))
    .sort((a, b) => itemOf.get(a)!.date.localeCompare(itemOf.get(b)!.date) || a.departure - b.departure);
  if (rest.length) {
    const all = document.createElement("details");
    all.className = "all-options";
    const summary = document.createElement("summary");
    summary.textContent = `Другие варианты: ${rest.length}`;
    all.append(summary);
    for (const j of rest) all.append(makeCard(j));
    results.append(all);
  }
  cards[0]!.card.click();

  return {
    alternatives(): AlternativeList {
      const section = document.createElement("details");
      section.className = "all-options other-routes";
      section.open = true;
      const summary = document.createElement("summary");
      const hint = document.createElement("p");
      hint.className = "summary-line";
      hint.textContent = "Другими линиями и через другие пересадки, без петель и возвратов туда, где уже были. " +
        "Каждый — самый быстрый из тех, у кого почти нет общего пути с вариантами выше.";
      section.append(summary, hint);
      results.append(section);
      let count = 0;
      const title = (searching: boolean) => {
        summary.textContent = `Совсем другие маршруты${count ? `: ${count}` : ""}${searching ? " · ищу…" : ""}`;
      };
      title(true);
      return {
        add(item, shared) {
          itemOf.set(item.journey, item);
          count++;
          title(true);
          section.append(makeCard(item.journey, false, `общий путь с вариантами выше: ${Math.round(shared * 100)} %`));
        },
        finish() {
          title(false);
          if (!count) hint.textContent = "Других дорог нет: все маршруты в этом окне идут в основном там же, что и варианты выше.";
        },
      };
    },
  };
}

/** Полный маршрутный лист: поезда, пересадки, пешие переходы. */
function routeSheet(net: Network, j: Journey, profile: Profile): HTMLElement {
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
    const { full, pay } = legPrice(net, leg, profile);
    const fullText = full ? `${full.exact ? "" : "≈ "}${rub(full.kop)}` : "цена неизвестна";
    const priceNote = pay === 0
      ? `бесплатно${full ? ` (полная цена ${fullText})` : ""}`
      : pay === full?.kop ? fullText : `${priceText(pay, !full?.exact)} со скидкой (полная ${fullText})`;
    row(clock(leg.departure), ROUTE_COLOR, (c) => {
      c.innerHTML = `<strong></strong><div class="train-info"></div><div class="leg-price"></div>`;
      c.querySelector("strong")!.textContent = from;
      c.querySelector(".train-info")!.textContent =
        `${net.raw.meta.categories[leg.trip.category]} № ${leg.trip.number} · ${leg.trip.carrier || "перевозчик не указан"} · ` +
        `${stops} ${plural(stops, "перегон", "перегона", "перегонов")}, ${duration(leg.arrival - leg.departure)}`;
      c.querySelector(".leg-price")!.textContent = `Билет: ${priceNote}`;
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

const LEGEND_KEY = "tuturu.legend";

function renderLegend(net: Network, mapView: MapView): void {
  const legend = document.querySelector<HTMLElement>("#legend")!;
  const counts = new Map<string, number>();
  for (const t of net.trips) {
    if (t.day !== 0) continue; // в сети дня есть и рейсы соседних дней
    const c = MapView.mainCarrier(t.carrier);
    counts.set(c, (counts.get(c) ?? 0) + 1);
  }
  legend.innerHTML = `<div class="legend-head"><h3>Перевозчики (поездов ${mapView.dayName})</h3>` +
    `<button type="button" class="legend-toggle"></button></div><div class="legend-body"></div>`;
  const body = legend.querySelector<HTMLElement>(".legend-body")!;
  const toggle = legend.querySelector<HTMLButtonElement>(".legend-toggle")!;
  const saved = localStorage.getItem(LEGEND_KEY);
  // На телефоне легенда закрывала бы карту — там по умолчанию свёрнута.
  const show = (open: boolean) => {
    legend.classList.toggle("collapsed", !open);
    toggle.textContent = open ? "Свернуть" : "Развернуть";
    toggle.setAttribute("aria-expanded", String(open));
  };
  show(saved === null ? !matchMedia("(max-width: 760px)").matches : saved === "open");
  toggle.addEventListener("click", () => {
    const open = legend.classList.contains("collapsed");
    show(open);
    localStorage.setItem(LEGEND_KEY, open ? "open" : "closed");
  });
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
    body.append(button);
  }
  const more = document.createElement("a");
  more.className = "history-link";
  more.href = "history.html";
  more.textContent = "История перевозчиков →";
  body.append(more);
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

const SAVED = ["mode", "from", "to", "time", "window", "days", "planFrom", "planTo", "unlimitedTransfers", "maxTransfers", "autoBuffer", "buffer", "privileged", "rubPerHour", ...CATEGORIES.flatMap((c) => [`d_${c}`, `use_${c}`])];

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
