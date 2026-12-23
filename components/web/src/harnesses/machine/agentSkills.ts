/**
 * The changes of the skills of a machine agent (TASK-210.29).
 *
 * Each change is a step on the list of the newest definition
 * (`changeDefinition.ts`), never a list that the panel saw before. The steps
 * of one agent run one after the other. The state lives outside the panel: a
 * closed panel keeps the save that runs and the Undo of a removal.
 */
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { keys } from "../../api/queries";
import type { SkillRef } from "../../api/types";
import { AGENT_SKILLS as TEXT } from "../../help";
import { changeDefinition } from "./changeDefinition";

/** The limit of the definition (docs/api.md, "skills"). */
export const MAX_SKILLS = 20;

type Refs = readonly SkillRef[];
/** One change. It gives the same list back when it has no effect. */
type Step = (refs: Refs) => Refs;

/** A removed skill, with the names that stood before it. */
interface Removed {
  ref: SkillRef;
  before: readonly string[];
}

interface Failure {
  /** The step that did not work. */
  text: string;
  error: unknown;
  retry: () => void;
}

interface State {
  /** The removed skills, the last one at the end. */
  removed: readonly Removed[];
  /** The skills with a step that did not end. The value is the state that
   * the switch gets, or null for another step. */
  busy: ReadonlyMap<string, boolean | null>;
  failure: Failure | null;
}

const NONE: State = { removed: [], busy: new Map(), failure: null };
const states = new Map<string, State>();
const queues = new Map<string, Promise<void>>();
const listeners = new Set<() => void>();

function put(agentId: string, change: (now: State) => Partial<State>) {
  const now = states.get(agentId) ?? NONE;
  states.set(agentId, { ...now, ...change(now) });
  for (const tell of listeners) tell();
}

const subscribe = (tell: () => void) => {
  listeners.add(tell);
  return () => {
    listeners.delete(tell);
  };
};

/** For the tests: each test starts with no change. */
export function clearSkillChanges() {
  states.clear();
  queues.clear();
  for (const tell of listeners) tell();
}

export const isOn = (ref: SkillRef) => ref.enabled !== false;

const has = (refs: Refs, name: string) => refs.some((r) => r.name === name);

function insert(refs: Refs, at: number, ref: SkillRef): Refs {
  if (has(refs, ref.name)) return refs;
  if (refs.length >= MAX_SKILLS) throw new Error(TEXT.full(MAX_SKILLS));
  return [...refs.slice(0, at), ref, ...refs.slice(at)];
}

/** Put a removed skill back after the nearest skill that stood before it.
 * The other skills can have changed since the removal: they stay. */
export function putBack(refs: Refs, { ref, before }: Removed): Refs {
  const place = Math.max(
    ...before.map((name) => refs.findIndex((r) => r.name === name)),
    -1,
  );
  return insert(refs, place + 1, ref);
}

function run(
  client: QueryClient,
  agentId: string,
  name: string,
  step: Step,
  failed: string,
  wanted: boolean | null = null,
) {
  // A second click on a skill does nothing while its first step runs.
  if (states.get(agentId)?.busy.has(name)) return;
  put(agentId, ({ busy }) => ({
    busy: new Map(busy).set(name, wanted),
    failure: null,
  }));
  const work = async () => {
    let failure: Failure | null = null;
    let refs: Refs = [];
    try {
      const saved = await changeDefinition(client, agentId, (definition) => {
        const skills = step(definition.skills);
        return skills === definition.skills
          ? definition
          : { ...definition, skills: [...skills] };
      });
      refs = saved.definition.skills;
    } catch (error) {
      const retry = () => {
        run(client, agentId, name, step, failed, wanted);
      };
      failure = { text: failed, error, retry };
    }
    put(agentId, (now) => {
      const busy = new Map(now.busy);
      busy.delete(name);
      return {
        busy,
        failure: failure ?? now.failure,
        // A skill that is there again has no Undo.
        removed: now.removed.filter((r) => !has(refs, r.ref.name)),
      };
    });
    if (!failure) await client.invalidateQueries({ queryKey: keys.agents });
  };
  const before = queues.get(agentId) ?? Promise.resolve();
  queues.set(agentId, before.then(work));
}

export function useSkillChanges(agentId: string) {
  const client = useQueryClient();
  const state = useSyncExternalStore(
    subscribe,
    () => states.get(agentId) ?? NONE,
  );
  const change = (
    name: string,
    step: Step,
    failed: string,
    wanted?: boolean,
  ) => {
    run(client, agentId, name, step, failed, wanted);
  };
  return {
    ...state,
    /** `installed`: the skill came from an install just now. */
    add: (name: string, installed = false) => {
      change(
        name,
        (refs) => insert(refs, refs.length, { name, version: null }),
        installed ? TEXT.onlyInstalled(name) : TEXT.noAdd(name),
      );
    },
    turn: (name: string, enabled: boolean) => {
      change(
        name,
        (refs) =>
          refs.some((r) => r.name === name && isOn(r) !== enabled)
            ? refs.map((r) => (r.name === name ? { ...r, enabled } : r))
            : refs,
        TEXT.noSwitch(name),
        enabled,
      );
    },
    remove: (name: string) => {
      change(
        name,
        (refs) => {
          const at = refs.findIndex((r) => r.name === name);
          const ref = refs[at];
          if (!ref) return refs;
          const before = refs.slice(0, at).map((r) => r.name);
          // The panel shows Undo only for a skill that the agent does not
          // have, so the entry can come before the end of the save.
          put(agentId, ({ removed }) => ({
            removed: [
              ...removed.filter((r) => r.ref.name !== name),
              { ref, before },
            ],
          }));
          return refs.filter((r) => r !== ref);
        },
        TEXT.noRemove(name),
      );
    },
    undo: (gone: Removed) => {
      change(
        gone.ref.name,
        (refs) => putBack(refs, gone),
        TEXT.noUndo(gone.ref.name),
      );
    },
  };
}
