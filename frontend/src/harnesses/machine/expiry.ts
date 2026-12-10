/** The time that is left, for example "Expires in 2 days". */
export function expiresIn(
  at: string | null | undefined,
  now = Date.now(),
): string | null {
  if (!at) return null;
  const minutes = Math.floor((Date.parse(at) - now) / 60_000);
  if (Number.isNaN(minutes)) return null;
  if (minutes < 1) return "Expires now";
  const of = (n: number, unit: string) =>
    `Expires in ${String(n)} ${unit}${n === 1 ? "" : "s"}`;
  if (minutes < 60) return of(minutes, "minute");
  if (minutes < 24 * 60) return of(Math.floor(minutes / 60), "hour");
  return of(Math.floor(minutes / (24 * 60)), "day");
}
