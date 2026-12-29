/**
 * The CPU time of the current thread in ms. This counts the synchronous work
 * of the test without CPU time spent on Node's background threads.
 */
export function cpuMs(): number {
  const { user, system } = process.threadCpuUsage();
  return (user + system) / 1000;
}
