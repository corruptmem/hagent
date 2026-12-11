/** The top of an axis: the next 1, 2, 2.5 or 5 times a power of 10, so that
 * the half of it is also a short number. */
export function axisTop(max: number): number {
  if (!(max > 0)) return 0.01;
  const unit = 10 ** Math.floor(Math.log10(max));
  // The small part takes the faults of the floating point numbers.
  const step = [1, 2, 2.5, 5, 10].find((s) => s * unit >= max * 0.999999);
  return Number(((step ?? 10) * unit).toPrecision(3));
}
