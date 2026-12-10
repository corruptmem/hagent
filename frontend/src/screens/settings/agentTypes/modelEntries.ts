/** The entries of the model chips: their texts and what a person types. */
import { NOTES } from "../../../help";
import {
  DECISION_PROVIDERS,
  PROVIDERS,
  type ModelRef,
  type Provider,
} from "../../../api/types";

/** The pattern that allows each model. */
export const ANY_MODEL = "*";

/** The entries that the app takes: `ENTRY_PATTERN` of
 * `providers/allowed_models.py`. An entry with no `/` starts with `*`. */
const ENTRY = /^(?:[a-z0-9_*?[\]!-]+\/\S+|\*[^\s/]*)$/;

/** What a typed text gives: a value, or why it gives none. */
export type Parsed<T> = { value: T } | { problem: string };

function providerOf(
  text: string,
  providers: readonly Provider[],
): { provider: Provider; model: string } | undefined {
  const found = /^([a-z]+)[:/](.+)$/.exec(text);
  const provider = providers.find((p) => p === found?.[1]);
  return provider && found?.[2] ? { provider, model: found[2] } : undefined;
}

/** A pattern as a person types it. `openai:gpt-6-*` is also valid. */
export function parsePattern(typed: string): Parsed<string> {
  const text = typed.trim();
  const named = providerOf(text, PROVIDERS);
  const value = named ? `${named.provider}/${named.model}` : text;
  return ENTRY.test(value) ? { value } : { problem: NOTES.patternInvalid };
}

/** The provider and the model pattern of an entry, for its chip. An entry
 * that names no provider of the app has only a pattern. */
export function splitPattern(entry: string): {
  provider?: Provider;
  model: string;
} {
  const slash = entry.indexOf("/");
  const provider = PROVIDERS.find((p) => p === entry.slice(0, slash));
  return provider
    ? { provider, model: entry.slice(slash + 1) }
    : { model: entry };
}

/** A decision model as a person types it: `<provider>:<model>`. A name
 * `<vendor>/<model>` with no provider is a model of OpenRouter. */
export function parseDecisionModel(typed: string): Parsed<ModelRef> {
  const text = typed.trim();
  const named = providerOf(text, DECISION_PROVIDERS);
  if (named && !/\s/.test(named.model)) return { value: named };
  return /^[^\s:/]+\/\S+$/.test(text)
    ? { value: { provider: "openrouter", model: text } }
    : { problem: NOTES.decisionModelInvalid };
}
