import {
  takesField,
  useHarness,
  useHarnesses,
} from "../../harnesses/descriptors";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, api } from "../../api/client";
import { agentQuery, keys, settingsQuery } from "../../api/queries";
import { harnessView } from "../settings/scopes";
import type {
  Agent,
  AgentDefinition,
  AgentRuntime,
  HarnessDescriptor,
} from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Intro } from "../../components/helpText";
import { Readable, ShowRaw } from "../../components/ShowRaw";
import { Loading } from "../../components/ui";
import { getPath, issuePath } from "../../definition";
import {
  DEFINITION_FIELDS,
  INSTALLATION_DEFAULT,
  JUDGE_SWITCH,
  NOTES,
  RUNTIME_FIELDS,
  RUNTIME_TITLE,
} from "../../help";
import { ago, useAgentNames, when } from "../inspect/format";
import { LibrarySkills } from "./LibrarySkills";
import { RemoteSetting } from "./RemoteSetting";
import { type JobDefaults, SECTIONS, rowsOf, rowText } from "./rows";
import "./definition.css";

/**
 * The definition tab of an agent (TASK-105): a read-only view of the
 * definition. The agent changes its own definition. The operator changes
 * only the on/off state, the operator instructions, the selection of
 * library skills (TASK-115) and the switch of the trajectory judge
 * (TASK-242) here.
 */
export function DefinitionView({ agentId }: { agentId: string }) {
  const agent = useQuery(agentQuery(agentId));
  // The harness of the agent picks the rows and the controls (TASK-208.3).
  const harnesses = useHarnesses();
  const harness = useHarness(agent.data?.definition.kind);
  if (agent.error) return <ErrorMessage error={agent.error} />;
  if (!agent.data || (!harness && harnesses.isPending)) return <Loading />;
  const a = agent.data;
  return (
    <section className="definition-view">
      <Intro id="definition" />
      <div className="definition-status">
        <OnOff agent={a} />
        <span className="muted">
          Version {a.version}
          {a.code_commit ? (
            <>
              {" · code commit "}
              <time dateTime={a.code_commit.at} title={when(a.code_commit.at)}>
                {ago(a.code_commit.at)}
              </time>{" "}
              <code>{a.code_commit.sha.slice(0, 7)}</code>
            </>
          ) : null}
        </span>
      </div>
      {/* The operator edits these harness fields (TASK-208.3). */}
      {takesField(harness, "operator_instructions") ? (
        <OperatorInstructions
          agent={a}
          onReload={async () => {
            await agent.refetch();
          }}
        />
      ) : null}
      {takesField(harness, "library_skills") ? (
        <LibrarySkills
          agent={a}
          onReload={async () => {
            await agent.refetch();
          }}
        />
      ) : null}
      {takesField(harness, "trajectory_judge.enabled") ? (
        <JudgeSwitch
          agent={a}
          onReload={async () => {
            await agent.refetch();
          }}
        />
      ) : null}
      {takesField(harness, "remote") ? (
        <RemoteSetting
          agent={a}
          onReload={async () => {
            await agent.refetch();
          }}
        />
      ) : null}
      <DefinitionRows agent={a} harness={harness} />
      {a.runtime ? <RuntimeSettings runtime={a.runtime} /> : null}
    </section>
  );
}

/** The definition of the agent, read-only. */
export function DefinitionRows({
  agent: a,
  harness,
}: {
  agent: Agent;
  harness: HarnessDescriptor | undefined;
}) {
  return (
    <ShowRaw label="Definition" value={a.definition}>
      <Sections
        definition={a.definition}
        harness={harness}
        seedOnly={Boolean(a.runtime && "models.chat" in a.runtime.values)}
      />
    </ShowRaw>
  );
}

/**
 * The runtime settings that a code agent sets in `[runtime]` of its
 * agent.toml (TASK-82.2): read-only, the value that the app uses.
 */
function RuntimeSettings({ runtime }: { runtime: AgentRuntime }) {
  return (
    <ShowRaw label="Runtime settings" value={runtime}>
      <details className="definition-section" data-section="runtime">
        <summary>{RUNTIME_TITLE}</summary>
        <dl className="definition-rows">
          {runtimeRows(runtime.effective).map(([path, value]) => {
            const entry = RUNTIME_FIELDS[path] ?? DEFINITION_FIELDS[path];
            return (
              <div key={path} data-runtime-path={path}>
                <dt title={entry?.help}>
                  {entry?.label || entry?.name || path}
                </dt>
                <dd>
                  {value === null && path in APP_DEFAULTS ? (
                    <span className="muted">{APP_DEFAULTS[path]}</span>
                  ) : value === null && INSTALLATION_PATHS.has(path) ? (
                    <span className="muted">{INSTALLATION_DEFAULT}</span>
                  ) : (
                    <Readable value={value} />
                  )}
                </dd>
              </div>
            );
          })}
        </dl>
      </details>
    </ShowRaw>
  );
}

/** The runtime fields whose null value is the installation default. */
const INSTALLATION_PATHS = new Set(["models.cache_lifetime"]);

/**
 * The runtime fields whose null value is a fixed default of the app, not
 * the installation setting: a code turn spills a tool result from 8000
 * characters on (`TOOL_RESULT_CHARS` of the app).
 */
const APP_DEFAULTS: Record<string, string> = {
  "tool_results.threshold_chars": "App default (8000)",
};

/**
 * The rows of the runtime settings: `on_failure` is one runtime field, but
 * the view shows its mode and its value as two rows, like the definition.
 */
function runtimeRows(effective: Record<string, unknown>): [string, unknown][] {
  return Object.entries(effective).flatMap(([path, value]) => {
    if (path !== "on_failure" || typeof value !== "object" || !value)
      return [[path, value] as [string, unknown]];
    const { mode, value: fixed } = value as { mode?: unknown; value?: unknown };
    return [
      ["on_failure.mode", mode ?? null],
      ["on_failure.value", fixed ?? null],
    ] as [string, unknown][];
  });
}

/** The hint of the definition chat model when agent.toml sets the model. */
const SEED_ONLY = "Seed only: agent.toml sets the model";

/** The on/off switch of the agent. */
export function OnOff({ agent }: { agent: Agent }) {
  const client = useQueryClient();
  const toggle = useMutation({
    mutationFn: () => api.setEnabled(agent.id, !agent.enabled),
    onSuccess: async (result) => {
      client.setQueryData(keys.agent(agent.id), result);
      await client.invalidateQueries({ queryKey: keys.agents });
    },
  });
  return (
    <>
      <label className="switch definition-switch">
        <input
          type="checkbox"
          aria-label="Agent on"
          checked={agent.enabled}
          disabled={toggle.isPending}
          onChange={() => {
            toggle.mutate();
          }}
        />
        <span aria-hidden="true">{agent.enabled ? "On" : "Off"}</span>
      </label>
      <ErrorMessage error={toggle.error} />
    </>
  );
}

/**
 * The operator switch of the trajectory judge of a code agent (TASK-242).
 * A change saves at once: it sends the current definition with only this
 * field changed. A version conflict loads the current definition.
 */
export function JudgeSwitch({
  agent,
  onReload,
}: {
  agent: Agent;
  onReload: () => Promise<void>;
}) {
  const client = useQueryClient();
  const enabled = agent.definition.trajectory_judge?.enabled ?? true;
  const save = useMutation({
    mutationFn: (value: boolean) =>
      api.updateAgent(
        agent.id,
        { ...agent.definition, trajectory_judge: { enabled: value } },
        agent.version,
      ),
    onSuccess: async (result) => {
      client.setQueryData(keys.agent(agent.id), result);
      await client.invalidateQueries({ queryKey: keys.agents });
    },
    onError: async (err) => {
      if (err instanceof ApiError && err.code === "version_conflict")
        await onReload();
    },
  });
  const label = JUDGE_SWITCH.label;
  const conflict =
    save.error instanceof ApiError && save.error.code === "version_conflict";
  return (
    <div className="judge-switch" data-path="trajectory_judge.enabled">
      <label className="switch definition-switch" title={JUDGE_SWITCH.help}>
        <input
          type="checkbox"
          aria-label={label}
          checked={enabled}
          disabled={save.isPending}
          onChange={() => {
            save.mutate(!enabled);
          }}
        />
        <span>{label}</span>
        <span className="muted">{enabled ? "On" : "Off"}</span>
      </label>
      {conflict ? (
        <p className="error-box" role="alert">
          {NOTES.judgeConflict}
        </p>
      ) : (
        <ErrorMessage error={save.error} />
      )}
    </div>
  );
}

/**
 * The editor of OPERATOR.md of a code agent. A save sends the current
 * definition with only this field changed. A version conflict keeps the
 * draft and loads the current definition.
 */
export function OperatorInstructions({
  agent,
  onReload,
}: {
  agent: Agent;
  onReload: () => Promise<void>;
}) {
  const client = useQueryClient();
  const current = agent.definition.operator_instructions ?? "";
  // null: no edit, so the text follows the saved value.
  const [draft, setDraft] = useState<string | null>(null);
  const text = draft ?? current;
  const dirty = draft !== null && draft !== current;
  const save = useMutation({
    mutationFn: (value: string) =>
      api.updateAgent(
        agent.id,
        {
          ...agent.definition,
          operator_instructions: value.trim() ? value : null,
        },
        agent.version,
      ),
    onSuccess: async (result) => {
      client.setQueryData(keys.agent(agent.id), result);
      setDraft(null);
      await client.invalidateQueries({ queryKey: keys.agents });
    },
    onError: async (err) => {
      if (err instanceof ApiError && err.code === "version_conflict")
        await onReload();
    },
  });
  const error = save.error instanceof ApiError ? save.error : null;
  const conflict = error?.code === "version_conflict";
  const issues = error?.issues ?? [];
  const label =
    DEFINITION_FIELDS.operator_instructions?.label ?? "Operator instructions";
  return (
    <form
      className="operator-instructions"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate(text);
      }}
    >
      <label htmlFor="operator_instructions">{label}</label>
      <textarea
        id="operator_instructions"
        data-path="operator_instructions"
        rows={8}
        value={text}
        onChange={(e) => {
          setDraft(e.target.value);
        }}
      />
      <div className="toolbar">
        <button
          type="submit"
          className="primary"
          disabled={!dirty || save.isPending}
          aria-busy={save.isPending}
        >
          Save
        </button>
        {dirty ? (
          <button
            type="button"
            onClick={() => {
              save.reset();
              setDraft(null);
            }}
          >
            Discard
          </button>
        ) : null}
      </div>
      {conflict ? (
        <p className="error-box" role="alert">
          {NOTES.operatorConflict}
        </p>
      ) : issues.length ? (
        <div className="error-box" role="alert">
          {issues.map((issue, i) => (
            <p key={i}>
              <code>{issuePath(issue) || "(definition)"}</code>: {issue.msg}
            </p>
          ))}
        </div>
      ) : (
        <ErrorMessage error={save.error} />
      )}
    </form>
  );
}

/** The definition in sections of label and value rows. */
function Sections({
  definition: d,
  harness,
  seedOnly = false,
}: {
  definition: AgentDefinition;
  harness: HarnessDescriptor | undefined;
  /** agent.toml sets the chat model: the definition value is a seed only. */
  seedOnly?: boolean;
}) {
  const agentName = useAgentNames();
  // The settings give the model of each unset job (TASK-168). Without them
  // the row shows only "Settings default".
  const settings = useQuery(settingsQuery());
  // The job models of the harness of the agent (TASK-208.4).
  const own = settings.data ? harnessView(settings.data, d.kind) : undefined;
  const jobDefaults: JobDefaults | undefined = own
    ? {
        ...(own.defaults.job_models ?? {}),
        ...(own.settings.job_models ?? {}),
      }
    : undefined;
  return (
    <div className="definition-sections">
      {SECTIONS.map((section) => {
        const rows = rowsOf(section, harness);
        if (!rows.length) return null;
        return (
          <details
            key={section.id}
            className="definition-section"
            open={section.id === "general"}
          >
            <summary>{section.title}</summary>
            <dl className="definition-rows">
              {rows.map((path) => {
                const entry = DEFINITION_FIELDS[path];
                const shown = rowText(path, d, agentName, jobDefaults);
                return (
                  <div key={path} data-path={path}>
                    <dt title={entry?.help}>
                      {entry?.label || entry?.name || path}
                    </dt>
                    <dd>
                      {shown !== undefined ? (
                        shown
                      ) : (
                        <Readable value={getPath(d, path)} />
                      )}
                      {seedOnly && path === "models.chat" ? (
                        <span className="muted" data-hint="seed">
                          {" "}
                          {SEED_ONLY}
                        </span>
                      ) : null}
                    </dd>
                  </div>
                );
              })}
            </dl>
          </details>
        );
      })}
    </div>
  );
}
