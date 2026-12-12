// Путь поезда по карте. Экспресс идёт от остановки до остановки мимо десятка станций; прямой отрезок
// между ними срезал бы изгибы линии. Поэтому длинный перегон заменяем цепочкой коротких, если они
// складываются почти в ту же длину, — то есть ведём его через станции, которые он проезжает.

/** Насколько путь через промежуточные станции может быть длиннее прямой. */
const MAX_DETOUR = 1.15;
/** Прибавка к допуску, км: на коротких перегонах линия петляет заметнее. */
const SLACK_KM = 0.5;

export interface Point {
  lat: number;
  lon: number;
}

export function distanceKm(a: Point, b: Point): number {
  const rad = Math.PI / 180;
  const h =
    Math.sin(((b.lat - a.lat) * rad) / 2) ** 2 +
    Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * Math.sin(((b.lon - a.lon) * rad) / 2) ** 2;
  return 12742 * Math.asin(Math.sqrt(h));
}

export class Tracks {
  private readonly paths = new Map<string, number[]>();
  private readonly edges = new Map<number, { to: number; km: number }[]>();

  /** hops — перегоны между соседними остановками поездов (индексы станций, в любом направлении). */
  constructor(private readonly points: Point[], hops: Iterable<readonly [number, number]>) {
    const unique = new Map<string, { a: number; b: number; km: number }>();
    for (const [x, y] of hops) {
      if (x === y) continue;
      const [a, b] = x < y ? [x, y] : [y, x];
      const key = `${a}-${b}`;
      if (!unique.has(key)) unique.set(key, { a, b, km: distanceKm(points[a]!, points[b]!) });
    }
    // От коротких к длинным: к моменту, когда дошли до перегона экспресса, станции под ним уже связаны.
    for (const { a, b, km } of [...unique.values()].sort((x, y) => x.km - y.km)) {
      const path = this.shortest(a, b, km * MAX_DETOUR + SLACK_KM);
      if (path) {
        this.paths.set(`${a}-${b}`, path);
      } else {
        this.link(a, b, km);
        this.link(b, a, km);
      }
    }
  }

  /** Станции, через которые проходит перегон a → b, включая концы. */
  path(a: number, b: number): number[] {
    const known = this.paths.get(a < b ? `${a}-${b}` : `${b}-${a}`);
    if (!known) return [a, b];
    return a < b ? known : [...known].reverse();
  }

  private link(a: number, b: number, km: number): void {
    const list = this.edges.get(a);
    if (list) list.push({ to: b, km });
    else this.edges.set(a, [{ to: b, km }]);
  }

  /** Дейкстра с ограничением длины и отсечением станций в стороне от прямой. */
  private shortest(from: number, to: number, limit: number): number[] | undefined {
    const best = new Map<number, number>([[from, 0]]);
    const previous = new Map<number, number>();
    const open = new Set<number>([from]);
    while (open.size) {
      let at = -1;
      for (const s of open) if (at < 0 || best.get(s)! < best.get(at)!) at = s;
      open.delete(at);
      if (at === to) {
        const path = [to];
        while (path[0] !== from) path.unshift(previous.get(path[0]!)!);
        return path;
      }
      for (const { to: next, km } of this.edges.get(at) ?? []) {
        const total = best.get(at)! + km;
        if (total >= (best.get(next) ?? Infinity)) continue;
        if (total + distanceKm(this.points[next]!, this.points[to]!) > limit) continue;
        best.set(next, total);
        previous.set(next, at);
        open.add(next);
      }
    }
    return undefined;
  }
}
