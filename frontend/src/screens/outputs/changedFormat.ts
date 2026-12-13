import type { Tone } from "../../components/ui";

/** The text helpers of the entities that the agent changed (TASK-245). */

/** The changes in the timeline of an output that is not numeric. */
export const TIMELINE_CHANGES = 10;

/** The selection key of a row. */
export function changedKey(item: { target: string; source: string }): string {
  return `changed:${item.source}:${item.target}`;
}

/** A target that is not one entity, as short text. */
export function targetLabel(target: string): string {
  if (target === "all") return "All entities";
  const [kind, ...rest] = target.split(":");
  const id = rest.join(":");
  switch (kind) {
    case "area":
      return `Area ${id}`;
    case "device":
      return `Device ${id}`;
    case "floor":
      return `Floor ${id}`;
    case "label":
      return `Label ${id}`;
    case "service":
      return `${id} (no target)`;
    case "command":
      return `Command ${id}`;
    default:
      return target;
  }
}

/** The result of a call as a short word and a tone. */
export function callResult(call: {
  status: string;
  would_change: boolean;
}): [string, Tone] {
  if (call.would_change) return ["would change", "info"];
  switch (call.status) {
    case "ok":
      return ["done", "success"];
    case "error":
      return ["failed", "error"];
    case "pending":
      return ["pending", "warning"];
    default:
      return [call.status, "neutral"];
  }
}

/** true for a text that `new Date` reads as a time. A bad time throws in
 * `Intl.DateTimeFormat.format`, so each time passes this check first. */
export function validTime(at: string): boolean {
  return !Number.isNaN(new Date(at).getTime());
}
