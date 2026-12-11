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
 *
 * The save lives outside the panel too. So the panel knows the save that runs,
 * also when the operator types on or opens the panel again.
 */
import { useQueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { ApiError, api } from "../../api/client";
import { agentQuery, keys } from "../../api/queries";
import type { Agent, AgentDefinition } from "../../api/types";

interface Draft {
  text: string;
  /** The saved text at the first change of the operator. */
  base: string;
}

interface Field {
  draft: Draft | null;
  /** The last save of this field. */
  save: "none" | "runs" | "done" | "failed";
  error: unknown;
}

const NONE: Field = { draft: null, save: "none", error: null };
const fields = new Map<string, Field>();
const listeners = new Set<() => void>();

function put(key: string, change: Partial<Field>) {
  fields.set(key, { ...(fields.get(key) ?? NONE), ...change });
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
  fields.clear();
  for (const tell of listeners) tell();
}

/** The draft of a field. A draft with the text that it started from holds no
 * text of the operator, so a newer saved text ends it. */
function draftOf(key: string, saved: string): Draft | null {
  const draft = fields.get(key)?.draft ?? null;
  return draft?.text === draft?.base && draft?.base !== saved ? null : draft;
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
  const field = useSyncExternalStore(subscribe, () => fields.get(key) ?? NONE);
  const saved = read(agent.definition);
  const draft = draftOf(key, saved);
  const dirty = draft !== null && draft.text !== saved;
  const pending = field.save === "runs";

  const send = async ({ text, base }: Draft) => {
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
        const old = err instanceof ApiError && err.code === "version_conflict";
        if (!old || n === TRIES) throw err;
        newest = await client.query({ ...query, staleTime: 0 });
      }
    }
  };
  const run = async (sent: Draft) => {
    try {
      const result = await send(sent);
      const base = read(result.definition);
      const now = fields.get(key)?.draft;
      // The operator can type on while the save runs.
      const more = now && now.text !== sent.text;
      client.setQueryData(keys.agent(agent.id), result);
      put(key, {
        draft: more ? { text: now.text, base } : null,
        save: more ? "none" : "done",
      });
      await client.invalidateQueries({ queryKey: keys.agents });
    } catch (err) {
      put(key, {
        save: "failed",
        // The panel asks about a field that changed.
        error: err instanceof FieldChangedError ? null : err,
      });
    }
  };
  return {
    saved,
    text: draft?.text ?? saved,
    /** The operator typed, also when the text is the saved one again. */
    typed: draft !== null,
    dirty,
    /** The saved text changed after the operator started to edit. A save that
     * runs can be the change. */
    changed: dirty && !pending && draft.base !== saved,
    pending,
    done: field.save === "done",
    error: field.error,
    /** The save that runs goes on, and the fault of the last one stays. */
    edit: (text: string) => {
      const base = text === saved ? saved : (draft?.base ?? saved);
      const save = field.save === "done" ? "none" : field.save;
      put(key, { draft: { text, base }, save });
    },
    /** Save the draft. `replace` is the answer of the operator to the
     * question: write over the saved text that the panel shows. */
    save: (text: string, replace = false) => {
      if (pending) return;
      const sent = { text, base: replace ? saved : (draft?.base ?? saved) };
      put(key, { draft: sent, save: "runs", error: null });
      void run(sent);
    },
    /** Forget the text of the operator. */
    revert: () => {
      put(key, NONE);
    },
    /** The operator left the field. The result of the save stays. */
    leave: () => {
      if (!dirty) put(key, { draft: null });
    },
  };
}
