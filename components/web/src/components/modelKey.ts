import type { CatalogueModel } from "../api/types";

// TASK-229: a catalogue model whose provider has no API key cannot run.
// The pickers show it muted with "No key" and do not let the operator pick
// it. An older app sends no `has_key`: then the model counts as usable.

/** True when no API key is set for the provider of the model. */
export function noKey(m: CatalogueModel | undefined): boolean {
  return m?.has_key === false;
}

/**
 * The models with a key first, then the models with no key. The order in
 * each group stays. A model for which `keep` is true stays in its place,
 * so the current choice stays visible when its key went away.
 */
export function usableFirst<T extends CatalogueModel>(
  models: T[],
  keep: (m: T) => boolean,
): T[] {
  const late = (m: T) => noKey(m) && !keep(m);
  return [...models.filter((m) => !late(m)), ...models.filter(late)];
}
