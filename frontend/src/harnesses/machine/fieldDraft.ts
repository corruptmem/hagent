/**
 * One field of the definition that a panel edits (TASK-210.23).
 *
 * The text that is not saved lives outside the panel: a live update and a
 * closed panel keep it. The draft also holds the saved text that the operator
 * started from. A save compares it with the newest definition:
 *
 * - The field is the same there: the save goes on, also when another part of
 *   the definition changed.
 * - The field changed in another tab or by another person: the save stops,
 *   and the panel asks.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { ApiError, api } from "../../api/client";
import { agentQuery, keys } from "../../api/queries";
import type { Agent, AgentDefinition } from "../../api/types";

interface Draft {
  text: string;
  /** The saved text at the first change of the operator. */
  base: string;
}

const drafts = new Map<string, Draft>();
const listeners = new Set<() => void>();

function put(key: string, draft: Draft | null) {
  if (draft) drafts.set(key, draft);
  else drafts.delete(key);
  for (const tell of listeners) tell();
}

const subscribe = (tell: () => void) => {
  listeners.add(tell);
  return () => {
    listeners.delete(tell);
  };
};

/** For the tests: each test starts with no draft. */
export function clearDrafts() {
  for (const key of [...drafts.keys()]) put(key, null);
}

/** The field has a newer saved text than the one that the draft is from. */
class FieldChangedError extends Error {}

/** Another save can come between the read and the write. */
const TRIES = 3;

export function useFieldDraft(
  agent: Agent,
  name: string,
  read: (definition: AgentDefinition) => string,
  write: (definition: AgentDefinition, text: string) => AgentDefinition,
) {
  const client = useQueryClient();
  const key = `${agent.id} ${name}`;
  const draft = useSyncExternalStore(subscribe, () => drafts.get(key));
  const saved = read(agent.definition);
  const dirty = draft !== undefined && draft.text !== saved;
  const save = useMutation({
    mutationFn: async ({ text, base }: Draft) => {
      const query = agentQuery(agent.id);
      let newest = client.getQueryData(query.queryKey) ?? agent;
      for (let n = 1; ; n += 1) {
        if (read(newest.definition) !== base) throw new FieldChangedError();
        try {
          return await api.updateAgent(
            agent.id,
            write(newest.definition, text),
            newest.version,
          );
        } catch (err) {
          const old =
            err instanceof ApiError && err.code === "version_conflict";
          if (!old || n === TRIES) throw err;
          newest = await client.query({ ...query, staleTime: 0 });
        }
      }
    },
    onSuccess: async (result, sent) => {
      const base = read(result.definition);
      const now = drafts.get(key);
      // The operator can type on while the save runs.
      put(key, now && now.text !== sent.text ? { text: now.text, base } : null);
      client.setQueryData(keys.agent(agent.id), result);
      await client.invalidateQueries({ queryKey: keys.agents });
    },
  });
  return {
    saved,
    text: draft?.text ?? saved,
    /** The operator typed, also when the text is the saved one again. */
    typed: draft !== undefined,
    dirty,
    /** The saved text changed after the operator started to edit. */
    changed: dirty && draft.base !== saved,
    pending: save.isPending,
    done: save.isSuccess,
    error: save.error instanceof FieldChangedError ? null : save.error,
    edit: (text: string) => {
      save.reset();
      put(key, { text, base: drafts.get(key)?.base ?? saved });
    },
    /** Save the draft. `replace` is the answer of the operator to the
     * question: write over the saved text that the panel shows. */
    save: (text: string, replace = false) => {
      const base = replace ? saved : (drafts.get(key)?.base ?? saved);
      put(key, { text: drafts.get(key)?.text ?? text, base });
      save.mutate({ text, base });
    },
    revert: () => {
      save.reset();
      put(key, null);
    },
  };
}
