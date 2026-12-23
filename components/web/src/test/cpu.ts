/**
 * The CPU time of this worker in ms. Use it and not the wall time for a limit
 * of the cost: the time that a busy host takes away does not count.
 */
export function cpuMs(): number {
  const { user, system } = process.cpuUsage();
  return (user + system) / 1000;
}
