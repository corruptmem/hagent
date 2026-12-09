import { useState } from "react";
import type { MessageModel } from "../../api/client";
import {
  PROVIDERS,
  type Agent,
  type CatalogueModel,
  type ModelRef,
  type ReasoningEffort,
} from "../../api/types";

// The model choice of the chat composer (TASK-161), kept in this browser
// for each agent until the operator picks "Agent default".

export const EFFORTS: ReasoningEffort[] = ["minimal", "low", "medium", "high"];

const KEY = (agentId: string) => `hagent.model.${agentId}`;

/** The stored choice of an agent, or null. A blocked storage gives null. */
export function readModelChoice(agentId: string): MessageModel | null {
  try {
    const raw = window.localStorage.getItem(KEY(agentId));
    if (!raw) return null;
    const value = JSON.parse(raw) as Partial<MessageModel>;
    if (
      value.provider !== undefined &&
      PROVIDERS.includes(value.provider) &&
      typeof value.model === "string" &&
      value.model
    ) {
      const effort = value.reasoning_effort;
      return {
        provider: value.provider,
        model: value.model,
        reasoning_effort: effort && EFFORTS.includes(effort) ? effort : null,
        effortOnly: value.effortOnly === true,
      };
    }
  } catch {
    // No storage or a bad value: the agent default.
  }
  return null;
}

export function storeModelChoice(
  agentId: string,
  choice: MessageModel | null,
): void {
  try {
    if (choice)
      window.localStorage.setItem(KEY(agentId), JSON.stringify(choice));
    else window.localStorage.removeItem(KEY(agentId));
  } catch {
    // The choice then lasts for this page only.
  }
}

/** The model choice of an agent, kept in the browser. */
export function useModelChoice(
  agentId: string,
): [MessageModel | null, (choice: MessageModel | null) => void] {
  const [choice, setChoice] = useState(() => readModelChoice(agentId));
  return [
    choice,
    (next) => {
      storeModelChoice(agentId, next);
      setChoice(next);
    },
  ];
}

/** The efforts that a model takes: its profile list, else all four. */
export function effortsOf(
  model: CatalogueModel | undefined,
): ReasoningEffort[] {
  const listed = (model?.reasoning_efforts ?? []).filter(
    (e): e is ReasoningEffort => EFFORTS.includes(e as ReasoningEffort),
  );
  if (model?.reasoning === false) return [];
  return listed.length ? listed : EFFORTS;
}

/** The label of the chip: the model and the effort. */
export function choiceLabel(
  choice: MessageModel | null,
  fallback: ModelRef | null,
): { model: string; effort: string | null } {
  if (choice && !choice.effortOnly)
    return { model: choice.model, effort: choice.reasoning_effort };
  return {
    model: fallback?.model ?? "Agent default",
    effort: choice?.reasoning_effort ?? fallback?.reasoning_effort ?? null,
  };
}

/**
 * The chat model that the turns of an agent use: the runtime of its
 * agent.toml first (TASK-82.2), else the definition. The definition value
 * is only the seed of a code agent.
 */
export function agentChatModel(agent: Agent): ModelRef {
  const value = agent.runtime?.effective["models.chat"];
  if (value && typeof value === "object") {
    const ref = value as Partial<ModelRef>;
    if (
      ref.provider !== undefined &&
      PROVIDERS.includes(ref.provider) &&
      typeof ref.model === "string" &&
      ref.model
    )
      return {
        provider: ref.provider,
        model: ref.model,
        reasoning_effort: ref.reasoning_effort ?? null,
      };
  }
  return agent.definition.models.chat;
}
