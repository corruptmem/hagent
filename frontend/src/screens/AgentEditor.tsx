import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Intro } from "../components/helpText";
import { useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import { ApiError, api } from "../api/client";
import {
  agentDefaultsQuery,
  agentQuery,
  cacheLifetimesQuery,
  catalogQuery,
  defaultsQuery,
  keys,
  schedulesQuery,
  storesQuery,
} from "../api/queries";
import type { Agent, AgentDefinition } from "../api/types";
import { DefinitionForm } from "../components/DefinitionForm";
import { DefaultsProvider } from "../components/defaults";
import { ago, when } from "./inspect/format";
import { pickerOptions } from "../components/pickerOptions";
import { ErrorMessage } from "../components/ErrorMessage";
import { issuePath } from "../definition";
import { Loading, SectionIndex } from "../components/ui";
import { AgentResetDialog } from "./AgentReset";

/** The form for a new agent. */
export function NewAgent() {
  const defaults = useQuery(defaultsQuery());
  if (defaults.error) return <ErrorMessage error={defaults.error} />;
  if (!defaults.data) return <Loading />;
  return (
    <Editor
      initial={defaults.data.definition}
      defaults={defaults.data.definition}
      agent={null}
    />
  );
}

/** The form for an existing agent. */
export function EditAgent({ agentId }: { agentId: string }) {
  const client = useQueryClient();
  const agent = useQuery(agentQuery(agentId));
  // The default definition of this agent, for the "modified" marks. The
  // form works without it.
  const defaults = useQuery(agentDefaultsQuery(agentId));
  const [reset, setReset] = useState(0);
  if (agent.error) return <ErrorMessage error={agent.error} />;
  if (!agent.data) return <Loading />;
  return (
    <Editor
      key={`${agentId}-${reset}`}
      initial={agent.data.definition}
      defaults={defaults.data?.definition ?? null}
      agent={agent.data}
      onReload={async () => {
        await agent.refetch();
        await client.invalidateQueries({
          queryKey: keys.agentDefaults(agentId),
        });
        setReset((n) => n + 1);
      }}
    />
  );
}

interface EditorProps {
  initial: AgentDefinition;
  defaults: AgentDefinition | null;
  agent: Agent | null;
  onReload?: () => Promise<void>;
}

function Editor({ initial, defaults, agent, onReload }: EditorProps) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const catalog = useQuery(catalogQuery());
  const cacheLifetimes = useQuery(cacheLifetimesQuery());
  // The store picker. If the list does not load, the knowledge editor
  // falls back to a store ID field.
  const storeList = useQuery(storesQuery());
  // The prompt texts that apply when the definition sets none.
  const newAgentDefaults = useQuery(defaultsQuery());
  // The saved minimum wake-up and its next time of an existing agent.
  const schedules = useQuery({
    ...schedulesQuery(agent?.id ?? ""),
    enabled: agent !== null,
  });
  const savedWakeUp = schedules.data?.wake_ups?.find(
    (w) => w.agent_id === agent?.id,
  );
  const stores = storeList.isError
    ? undefined
    : (storeList.data ?? []).map((s) => ({
        id: s.id,
        name: s.private ? `${s.name} (private)` : s.name,
      }));
  const [draft, setDraft] = useState(initial);
  const [baseVersion] = useState(agent?.version ?? 0);
  const [badJson, setBadJson] = useState<Set<string>>(new Set());
  // A field reset remounts the form, so that each JSON field shows the
  // new value.
  const [formKey, setFormKey] = useState(0);
  const [resetOpen, setResetOpen] = useState(false);
  const dirty = JSON.stringify(draft) !== JSON.stringify(initial);

  const save = useMutation({
    mutationFn: (definition: AgentDefinition) =>
      agent
        ? api.updateAgent(agent.id, definition, baseVersion)
        : api.createAgent(definition),
    onSuccess: async (result) => {
      client.setQueryData(keys.agent(result.id), result);
      await client.invalidateQueries({ queryKey: keys.agents });
      if (agent) {
        await onReload?.();
      } else {
        await navigate({
          to: "/agents/$agentId",
          params: { agentId: result.id },
        });
      }
    },
  });

  const error = save.error instanceof ApiError ? save.error : null;
  const issues = error?.issues ?? [];
  const conflict = error?.code === "version_conflict";

  return (
    <form
      className="editor"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate(draft);
      }}
    >
      <Intro id={agent === null ? "newAgent" : "definition"} />
      <div className="toolbar">
        <button
          type="submit"
          className="primary"
          disabled={
            save.isPending || badJson.size > 0 || (agent !== null && !dirty)
          }
          aria-busy={save.isPending}
        >
          {agent ? "Save" : "Create agent"}
        </button>
        {agent ? (
          <button
            type="button"
            onClick={() => {
              setResetOpen(true);
            }}
          >
            Reset to default
          </button>
        ) : null}
        {agent ? (
          <span className="muted">
            Version {agent.version}
            {agent.code_commit ? (
              <>
                {" · code commit "}
                <time
                  dateTime={agent.code_commit.at}
                  title={when(agent.code_commit.at)}
                >
                  {ago(agent.code_commit.at)}
                </time>{" "}
                <code>{agent.code_commit.sha.slice(0, 7)}</code>
              </>
            ) : null}
            {dirty ? " · unsaved changes" : ""}
          </span>
        ) : null}
        {catalog.data?.stale ? (
          <span className="warning">HA data may be out of date.</span>
        ) : null}
        {catalog.error ? (
          <span className="warning">HA data is not available.</span>
        ) : null}
      </div>
      {conflict ? (
        <div className="error-box" role="alert">
          Another change saved a newer version. Your edits are not saved.{" "}
          <button type="button" onClick={() => void onReload?.()}>
            Load the current version
          </button>
        </div>
      ) : issues.length ? (
        <div className="error-box" role="alert">
          <p>The definition is not valid:</p>
          <ul>
            {issues.map((issue, i) => (
              <li key={i}>
                <code>{issuePath(issue) || "(definition)"}</code>: {issue.msg}
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <ErrorMessage error={save.error} />
      )}
      {resetOpen && agent ? (
        <AgentResetDialog
          agent={agent}
          dirty={dirty}
          onClose={() => {
            setResetOpen(false);
          }}
          onDone={async () => {
            setResetOpen(false);
            await onReload?.();
          }}
        />
      ) : null}
      <DefaultsProvider
        source={{
          values: draft,
          defaults,
          apply: (_paths, next) => {
            setBadJson(new Set());
            setDraft(next as AgentDefinition);
            setFormKey((n) => n + 1);
          },
          format: (path, value) => {
            if (path === "budget.daily_usd" && value === null)
              return "the settings default";
            if (
              (path === "wake_up.note" || path === "summary.instructions") &&
              value === null
            )
              return "the inherited text";
            if (path === "knowledge" && Array.isArray(value))
              return value.length === 1
                ? "1 attached store"
                : `${value.length} attached stores`;
            return undefined;
          },
          note: agent
            ? "The reset changes the form. Save it to make a new version. A restore of the earlier version undoes it."
            : "The reset changes the form.",
        }}
      >
        <SectionIndex label="Sections of the definition">
          <DefinitionForm
            key={formKey}
            definition={draft}
            onChange={(next) => {
              setDraft(next);
            }}
            issues={issues}
            options={pickerOptions(catalog.data)}
            privateStore={agent?.private_store ?? null}
            inheritedPrompts={newAgentDefaults.data?.prompts}
            wakeUp={savedWakeUp}
            agentId={agent?.id ?? null}
            {...(stores ? { stores } : {})}
            {...(cacheLifetimes.data
              ? { cacheLifetimes: cacheLifetimes.data }
              : {})}
            onJsonValidity={(path, valid) => {
              setBadJson((current) => {
                const next = new Set(current);
                if (valid) next.delete(path);
                else next.add(path);
                return next;
              });
            }}
          />
        </SectionIndex>
      </DefaultsProvider>
    </form>
  );
}
