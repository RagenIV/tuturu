// Зоны перевозчиков, как на политической карте: каждая точка суши рядом с линиями достаётся перевозчику,
// чья линия ближе всего. Считаем на растре в проекции Меркатора — его MapLibre кладёт на карту как картинку.

export interface Segment {
  a: [number, number]; // [lon, lat]
  b: [number, number];
  owner: number; // номер перевозчика
}

export interface Territories {
  width: number;
  height: number;
  /** Номер перевозчика у каждого пикселя, −1 — ничей. */
  owner: Int16Array;
  /** Углы растра [lon, lat]: левый верхний, правый верхний, правый нижний, левый нижний. */
  corners: [[number, number], [number, number], [number, number], [number, number]];
  /** Пары соседних перевозчиков (у их зон общая граница). */
  borders: Set<string>;
  /** Место для подписи каждого перевозчика: точка его линии, ближайшая к середине зоны. */
  labels: Map<number, [number, number]>;
}

const EARTH_KM = 40075;
const STEP_KM = 4; // шаг точек вдоль линии

const mercX = (lon: number) => (lon + 180) / 360;
const mercY = (lat: number) => (1 - Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360)) / Math.PI) / 2;
const lonOf = (x: number) => x * 360 - 180;
const latOf = (y: number) => (Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180) / Math.PI;

function kmBetween([lon1, lat1]: [number, number], [lon2, lat2]: [number, number]): number {
  const p = Math.PI / 180;
  const h = Math.sin(((lat2 - lat1) * p) / 2) ** 2 +
    Math.cos(lat1 * p) * Math.cos(lat2 * p) * Math.sin(((lon2 - lon1) * p) / 2) ** 2;
  return 2 * 6371 * Math.asin(Math.sqrt(h));
}

/** Растр зон шириной width пикселей; зона тянется от линии не дальше radiusKm. */
export function rasterize(segments: Segment[], width: number, radiusKm: number): Territories | undefined {
  const points: { lon: number; lat: number; owner: number }[] = [];
  for (const { a, b, owner } of segments) {
    const n = Math.max(1, Math.ceil(kmBetween(a, b) / STEP_KM));
    for (let i = 0; i <= n; i++) {
      points.push({ lon: a[0] + ((b[0] - a[0]) * i) / n, lat: a[1] + ((b[1] - a[1]) * i) / n, owner });
    }
  }
  if (!points.length) return undefined;

  let minLon = Infinity, maxLon = -Infinity, minLat = Infinity, maxLat = -Infinity;
  for (const p of points) {
    minLon = Math.min(minLon, p.lon); maxLon = Math.max(maxLon, p.lon);
    minLat = Math.min(minLat, p.lat); maxLat = Math.max(maxLat, p.lat);
  }
  const padLat = radiusKm / 111 + 0.1;
  const padLon = radiusKm / (111 * Math.cos((Math.max(Math.abs(minLat), Math.abs(maxLat)) * Math.PI) / 180)) + 0.1;
  const x0 = mercX(minLon - padLon), x1 = mercX(maxLon + padLon);
  const y0 = mercY(Math.min(85, maxLat + padLat)), y1 = mercY(Math.max(-85, minLat - padLat));
  const scale = width / (x1 - x0); // пикселей на весь мир по горизонтали
  const height = Math.max(1, Math.ceil((y1 - y0) * scale));

  const owner = new Int16Array(width * height).fill(-1);
  const dist = new Float32Array(width * height).fill(Infinity);
  for (const p of points) {
    const kmPerPx = (EARTH_KM * Math.cos((p.lat * Math.PI) / 180)) / scale;
    const cx = (mercX(p.lon) - x0) * scale, cy = (mercY(p.lat) - y0) * scale;
    const r = radiusKm / kmPerPx;
    const xa = Math.max(0, Math.floor(cx - r)), xb = Math.min(width - 1, Math.ceil(cx + r));
    const ya = Math.max(0, Math.floor(cy - r)), yb = Math.min(height - 1, Math.ceil(cy + r));
    for (let y = ya; y <= yb; y++) {
      const dy = y + 0.5 - cy;
      for (let x = xa; x <= xb; x++) {
        const dx = x + 0.5 - cx;
        const d = dx * dx + dy * dy;
        if (d > r * r) continue;
        const i = y * width + x;
        if (d < dist[i]!) { dist[i] = d; owner[i] = p.owner; }
      }
    }
  }

  const borders = new Set<string>();
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const o = owner[y * width + x]!;
      if (o < 0) continue;
      for (const n of [x + 1 < width ? owner[y * width + x + 1]! : -1, y + 1 < height ? owner[(y + 1) * width + x]! : -1]) {
        if (n >= 0 && n !== o) borders.add(o < n ? `${o}-${n}` : `${n}-${o}`);
      }
    }
  }

  // Подпись — у точки линии, ближайшей к среднему всех точек перевозчика.
  const sums = new Map<number, [number, number, number]>();
  for (const p of points) {
    const s = sums.get(p.owner) ?? [0, 0, 0];
    sums.set(p.owner, [s[0] + p.lon, s[1] + p.lat, s[2] + 1]);
  }
  const labels = new Map<number, [number, number]>();
  for (const [o, [lon, lat, n]] of sums) {
    let best = points[0]!, bestD = Infinity;
    for (const p of points) {
      if (p.owner !== o) continue;
      const d = (p.lon - lon / n) ** 2 + (p.lat - lat / n) ** 2;
      if (d < bestD) { bestD = d; best = p; }
    }
    labels.set(o, [best.lon, best.lat]);
  }

  const yEnd = y0 + height / scale;
  return {
    width, height, owner, borders, labels,
    corners: [[lonOf(x0), latOf(y0)], [lonOf(x1), latOf(y0)], [lonOf(x1), latOf(yEnd)], [lonOf(x0), latOf(yEnd)]],
  };
}

/** Цвета так, чтобы у соседних зон они различались; крупные перевозчики выбирают первыми. */
export function colorize(count: number, borders: Set<string>, weight: number[], paletteSize: number): number[] {
  const neighbors: Set<number>[] = Array.from({ length: count }, () => new Set());
  for (const pair of borders) {
    const [a, b] = pair.split("-").map(Number) as [number, number];
    neighbors[a]!.add(b);
    neighbors[b]!.add(a);
  }
  const color = new Array<number>(count).fill(-1);
  const used = new Array<number>(paletteSize).fill(0);
  const order = [...Array(count).keys()].sort((a, b) => weight[b]! - weight[a]!);
  for (const c of order) {
    const taken = new Set([...neighbors[c]!].map((n) => color[n]!));
    const free = [...Array(paletteSize).keys()].filter((k) => !taken.has(k));
    // Из свободных — самый редкий, чтобы цвета расходились по карте равномерно.
    const pick = (free.length ? free : [...Array(paletteSize).keys()]).sort((a, b) => used[a]! - used[b]! || a - b)[0]!;
    color[c] = pick;
    used[pick]!++;
  }
  return color;
}

/** Картинка зон: полупрозрачная заливка, границы между перевозчиками плотнее. */
export function paint(t: Territories, colors: string[]): ImageData {
  const rgb = colors.map((c) => [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16)) as [number, number, number]);
  const img = new ImageData(t.width, t.height);
  const { width, height, owner } = t;
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const i = y * width + x;
      const o = owner[i]!;
      if (o < 0) continue;
      const near = [x > 0 ? owner[i - 1]! : -1, x + 1 < width ? owner[i + 1]! : -1,
        y > 0 ? owner[i - width]! : -1, y + 1 < height ? owner[i + width]! : -1];
      const border = near.some((n) => n >= 0 && n !== o);
      const edge = near.some((n) => n < 0);
      const [r, g, b] = rgb[o] ?? [136, 136, 136];
      img.data.set([r, g, b, border ? 170 : edge ? 110 : 46], i * 4);
    }
  }
  return img;
}
