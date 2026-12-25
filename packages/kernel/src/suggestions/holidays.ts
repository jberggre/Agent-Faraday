// Holiday dates for the suggestions check. Slugs are stable keys. All date maths is UTC on YYYY-MM-DD
// strings, so no time zone can move a date by a day.
export interface Holiday {
  slug: string;
  name: string;
  date: string;
}

// Lunar New Year moves with the moon, so only the years listed here are known.
const LUNAR_NEW_YEAR: Record<number, string> = {
  2027: "2027-02-06",
  2028: "2028-01-26",
  2029: "2029-02-13",
  2030: "2030-02-03",
};

const DAY_MS = 86_400_000;

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

function ymd(year: number, month: number, day: number): string {
  return `${year}-${pad(month)}-${pad(day)}`;
}

/** The nth weekday (0 = Sunday) of a month, month 1-12. */
function nthWeekday(year: number, month: number, weekday: number, n: number): string {
  const firstDow = new Date(Date.UTC(year, month - 1, 1)).getUTCDay();
  const offset = (weekday - firstDow + 7) % 7;
  return ymd(year, month, 1 + offset + (n - 1) * 7);
}

/** Western (Gregorian) Easter Sunday, by the anonymous computus. */
export function easterSunday(year: number): string {
  const a = year % 19;
  const b = Math.floor(year / 100);
  const c = year % 100;
  const d = Math.floor(b / 4);
  const e = b % 4;
  const f = Math.floor((b + 8) / 25);
  const g = Math.floor((b - f + 1) / 3);
  const h = (19 * a + b - d - g + 15) % 30;
  const i = Math.floor(c / 4);
  const k = c % 4;
  const l = (32 + 2 * e + 2 * i - h - k) % 7;
  const m = Math.floor((a + 11 * h + 22 * l) / 451);
  const month = Math.floor((h + l - 7 * m + 114) / 31);
  const day = ((h + l - 7 * m + 114) % 31) + 1;
  return ymd(year, month, day);
}

/** Every holiday that falls in one calendar year. */
export function holidaysInYear(year: number): Holiday[] {
  const list: Holiday[] = [
    { slug: "new-year", name: "New Year's Day", date: ymd(year, 1, 1) },
    { slug: "valentines-day", name: "Valentine's Day", date: ymd(year, 2, 14) },
    { slug: "st-patricks-day", name: "St. Patrick's Day", date: ymd(year, 3, 17) },
    { slug: "easter", name: "Easter", date: easterSunday(year) },
    { slug: "mothers-day", name: "Mother's Day", date: nthWeekday(year, 5, 0, 2) },
    { slug: "fathers-day", name: "Father's Day", date: nthWeekday(year, 6, 0, 3) },
    { slug: "fourth-of-july", name: "Fourth of July", date: ymd(year, 7, 4) },
    { slug: "halloween", name: "Halloween", date: ymd(year, 10, 31) },
    { slug: "thanksgiving", name: "Thanksgiving", date: nthWeekday(year, 11, 4, 4) },
    { slug: "christmas", name: "Christmas", date: ymd(year, 12, 25) },
  ];
  const lunar = LUNAR_NEW_YEAR[year];
  if (lunar) list.push({ slug: "lunar-new-year", name: "Lunar New Year", date: lunar });
  return list;
}

/** Whole days from one YYYY-MM-DD to another (negative when the second is earlier). */
export function daysBetween(from: string, to: string): number {
  return Math.round((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / DAY_MS);
}

/** Adds whole days to a YYYY-MM-DD date. */
export function addDays(date: string, days: number): string {
  return new Date(Date.parse(`${date}T00:00:00Z`) + days * DAY_MS).toISOString().slice(0, 10);
}

/** Holidays from `today` up to `withinDays` ahead (today included), sorted by date. */
export function upcomingHolidays(today: string, withinDays: number): Holiday[] {
  const year = Number(today.slice(0, 4));
  const found = [...holidaysInYear(year), ...holidaysInYear(year + 1)].filter((h) => {
    const away = daysBetween(today, h.date);
    return away >= 0 && away <= withinDays;
  });
  return found.sort((x, y) => (x.date < y.date ? -1 : x.date > y.date ? 1 : 0));
}
