import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import { keys } from "../api/queries";
import type { Agent, ResetKeep } from "../api/types";
import { ChangeList } from "../components/defaults";
import { Dialog, ErrorMessage, Loading } from "../components/ui";

/**
 * "Reset to default" for one agent (docs/api.md, "Reset to default").
 *
 * The dialog loads a preview, lists each change, and saves the reset as a
 * new version. An agent with a built-in definition returns to it. Another
 * agent returns to the new-agent defaults, and the person chooses what it
 * keeps. The rules option turns off the active rules of the agent through
 * the rule routes.
 */
export function AgentResetDialog({
  agent,
  dirty,
  onClose,
  onDone,
}: {
  agent: Agent;
  dirty: boolean;
  onClose: () => void;
  onDone: () => Promise<void>;
}) {
  const client = useQueryClient();
  const [keep, setKeep] = useState<ResetKeep>({ name: true, knowledge: true });
  const [rulesOff, setRulesOff] = useState(false);
  const preview = useQuery({
    queryKey: [...keys.agent(agent.id), "reset-preview", keep],
    queryFn: () => api.previewAgentReset(agent.id, keep),
    staleTime: 0,
  });
  const rules = useQuery({
    queryKey: keys.agentRules(agent.id),
    queryFn: () => api.listRules(agent.id),
    enabled: rulesOff,
  });
  const activeRules = (rules.data ?? []).filter((r) => r.state === "active");
  const builtin = preview.data?.builtin ?? agent.builtin ?? false;

  const reset = useMutation({
    mutationFn: async () => {
      const result = await api.resetAgent(agent.id, keep, agent.version);
      if (rulesOff) {
        for (const rule of activeRules) {
          await api.setRuleState(agent.id, rule.id, "off");
        }
      }
      return result;
    },
    onSuccess: async (result) => {
      client.setQueryData(keys.agent(result.id), result);
      await client.invalidateQueries({ queryKey: keys.agents });
      await client.invalidateQueries({ queryKey: keys.rules });
      await onDone();
    },
  });

  const nothing =
    preview.data !== undefined &&
    preview.data.changes.length === 0 &&
    !(rulesOff && activeRules.length > 0);

  return (
    <Dialog
      label="Reset to default"
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="primary"
            disabled={
              !preview.data ||
              nothing ||
              reset.isPending ||
              (rulesOff && rules.isPending)
            }
            aria-busy={reset.isPending}
            onClick={() => {
              reset.mutate();
            }}
          >
            Reset
          </button>
        </>
      }
    >
      <p>
        {builtin
          ? "The agent returns to its built-in definition."
          : "The agent returns to the defaults of a new agent."}{" "}
        The reset saves a new version. A restore of version {agent.version} on
        the Versions tab undoes it.
      </p>
      {dirty ? (
        <p className="warning" role="note">
          The form has unsaved changes. The reset discards them.
        </p>
      ) : null}
      {!builtin ? (
        <fieldset>
          <legend>Keep</legend>
          <label className="checkbox">
            <input
              type="checkbox"
              checked={keep.name}
              onChange={(e) => {
                setKeep({ ...keep, name: e.target.checked });
              }}
            />
            Keep the name
          </label>
          <label className="checkbox">
            <input
              type="checkbox"
              checked={keep.knowledge}
              onChange={(e) => {
                setKeep({ ...keep, knowledge: e.target.checked });
              }}
            />
            Keep the knowledge attachments
          </label>
          <p className="help">
            The private store always stays attached. The reset never deletes a
            store or its items.
          </p>
        </fieldset>
      ) : null}
      <label className="checkbox">
        <input
          type="checkbox"
          checked={rulesOff}
          onChange={(e) => {
            setRulesOff(e.target.checked);
          }}
        />
        Turn off the active rules of the agent
      </label>
      <p className="help">
        The reset keeps the rules unless you select this. A version restore does
        not turn rules on again. Turn them on in Inspect, Rules.
      </p>
      {rulesOff && rules.data ? (
        <p>
          {activeRules.length === 1
            ? "1 active rule turns off."
            : `${activeRules.length} active rules turn off.`}
        </p>
      ) : null}
      <ErrorMessage error={preview.error ?? rules.error ?? reset.error} />
      {preview.isPending ? (
        <Loading />
      ) : preview.data ? (
        <ChangeList changes={preview.data.changes} />
      ) : null}
    </Dialog>
  );
}
