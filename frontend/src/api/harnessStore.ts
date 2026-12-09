import type { HarnessList } from "./types";

/**
 * The `localStorage` key of the last harness descriptors that this browser
 * loaded (TASK-208.3). With them, a screen picks the view of an agent of a
 * stored kind before any request ends (TASK-185). The query loads the
 * descriptors again at each start of the UI.
 */
export const HARNESSES_KEY = "hagent.harnesses";

/** The stored descriptors, or undefined. */
export function storedHarnesses(): HarnessList | undefined {
  try {
    const raw = window.localStorage.getItem(HARNESSES_KEY);
    const value: unknown = raw ? JSON.parse(raw) : null;
    if (
      typeof value === "object" &&
      value !== null &&
      Array.isArray((value as HarnessList).harnesses)
    )
      return value as HarnessList;
  } catch {
    // The stored descriptors are only a hint.
  }
  return undefined;
}

/** Keep the descriptors for the next start, without the schemas. */
export function storeHarnesses(list: HarnessList): void {
  try {
    const harnesses = list.harnesses.map((h) => {
      const copy = { ...h };
      delete copy.schema;
      return copy;
    });
    window.localStorage.setItem(
      HARNESSES_KEY,
      JSON.stringify({ ...list, harnesses }),
    );
  } catch {
    // The stored descriptors are only a hint.
  }
}
