import { formatUsd } from "../../screens/inspect/format";

/** The amounts of the status panel (TASK-210.25). */

const MIB = 1024 ** 2;

/** A size with the units of the limits: 1 GB is 1,024 MB. */
export function formatSize(bytes: number): string {
  const [value, unit] =
    bytes >= 1024 * MIB
      ? [bytes / (1024 * MIB), "GB"]
      : bytes >= MIB || bytes === 0
        ? [bytes / MIB, "MB"]
        : [bytes / 1024, "kB"];
  return `${value.toFixed(value < 10 ? 1 : 0).replace(/\.0$/, "")} ${unit}`;
}

/** A part as a percent with no odd number: "0%", "<1%", "12%". */
export function formatPercent(part: number): string {
  if (part > 0 && part < 0.01) return "<1%";
  return `${String(Math.round(part * 100))}%`;
}

/** A number of CPUs: "1 CPU", "0.5 CPU", "2 CPUs". */
export function formatCpus(cpus: number): string {
  const text = cpus.toFixed(2).replace(/\.?0+$/, "");
  return `${text} ${cpus > 1 ? "CPUs" : "CPU"}`;
}

/** A time since `from`: "12 s", "5 m", "3 h 12 m" or "2 d 4 h". */
export function formatSince(from: string, now: number): string {
  const seconds = Math.max(0, Math.floor((now - Date.parse(from)) / 1000));
  return formatDuration(seconds);
}

export function formatDuration(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  const hours = Math.floor(minutes / 60);
  if (minutes === 0) return `${String(seconds)} s`;
  if (hours === 0) return `${String(minutes)} m`;
  if (hours < 24) return `${String(hours)} h ${String(minutes % 60)} m`;
  return `${String(Math.floor(hours / 24))} d ${String(hours % 24)} h`;
}

/** An amount as at the composer, with the unit in the text around it:
 * "0.0049", "0.25". */
export function formatAmount(value: number): string {
  return formatUsd(value).replace("$", "");
}

/** A budget: "0.25", "0.5", "50" or "0.00001", with no exponent. */
export function formatLimit(value: number): string {
  return value.toFixed(value < 0.001 ? 12 : 4).replace(/\.?0+$/, "");
}
