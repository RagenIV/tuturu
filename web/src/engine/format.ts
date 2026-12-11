// Время в движке — минуты от полуночи даты расписания (meta.base, по Москве).

export function clock(minutes: number): string {
  const day = Math.floor(minutes / 1440);
  const m = minutes - day * 1440;
  const hhmm = `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
  return day === 0 ? hhmm : `${hhmm} (${day > 0 ? "+" : ""}${day} д)`;
}

export function duration(minutes: number): string {
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return h > 0 ? `${h} ч ${String(m).padStart(2, "0")} мин` : `${m} мин`;
}

export function parseClock(text: string): number {
  const match = /^(\d{1,2}):(\d{2})$/.exec(text.trim());
  if (!match) throw new Error(`время должно быть в виде ЧЧ:ММ, получено: ${text}`);
  return Number(match[1]) * 60 + Number(match[2]);
}
