import { useQuery } from "@tanstack/react-query";
import { agentsQuery } from "../api/queries";
import type { AgentDefinition, ValidationIssue } from "../api/types";
import { issuesFor } from "../definition";
import { DEFINITION_FIELDS, DEFINITION_SECTIONS } from "../help";
import { FormSection } from "./defaults";
import { Field, NumberInput } from "./fields";
import { fieldProps } from "./helpProps";
import { Picker, type PickerOption } from "./Picker";

type ListPath = "peers.send_to" | "peers.accept_from";
type LimitPath = "peers.max_depth" | "peers.max_per_hour";

const LIMITS: { path: LimitPath; min: number; max: number }[] = [
  { path: "peers.max_depth", min: 1, max: 10 },
  { path: "peers.max_per_hour", min: 1, max: 120 },
];

function text(path: string) {
  const entry = DEFINITION_FIELDS[path];
  if (!entry) throw new Error(`no help text for ${path} in src/help.ts`);
  return entry;
}

/**
 * The peer agents of a definition (task-55): the agents that it may send
 * messages to and accept messages from, and the limits. The lists hold
 * agent IDs; the pickers show the names of the live top-level agents. An
 * ID that names no live agent shows as a warning, so that the person can
 * remove it.
 */
export function PeersSection({
  definition: d,
  agentId,
  issues,
  onChange,
}: {
  definition: AgentDefinition;
  /** The agent of the form, or null for a new agent. */
  agentId: string | null;
  issues: ValidationIssue[];
  onChange: (path: string, value: unknown) => void;
}) {
  const agents = useQuery(agentsQuery());
  const peers = (agents.data ?? []).filter(
    (a) => !a.parent_agent_id && a.id !== agentId,
  );
  const options: PickerOption[] = peers.map((a) => ({
    value: a.id,
    label: a.name,
  }));
  const known = new Set(peers.map((a) => a.id));
  const picker = (path: ListPath) => {
    const value =
      path === "peers.send_to" ? d.peers.send_to : d.peers.accept_from;
    const unknown = agents.data ? value.filter((id) => !known.has(id)) : [];
    const { label, help } = fieldProps(text(path));
    return (
      <Field
        path={path}
        label=""
        name={label}
        help={help}
        issues={issuesFor(issues, path)}
      >
        <Picker
          path={path}
          label={label}
          options={options}
          value={value}
          allowCustom={false}
          placeholder="Search agents…"
          onChange={(next) => {
            onChange(path, next);
          }}
        />
        {unknown.map((id) => (
          <small key={id} className="warning" role="status">
            {id} is not a live top-level agent. Remove it.
          </small>
        ))}
      </Field>
    );
  };
  return (
    <FormSection legend={DEFINITION_SECTIONS.peers} paths={["peers"]}>
      {picker("peers.send_to")}
      {picker("peers.accept_from")}
      <div className="row">
        {LIMITS.map(({ path, min, max }) => (
          <Field
            key={path}
            path={path}
            {...fieldProps(text(path))}
            issues={issuesFor(issues, path)}
          >
            <NumberInput
              path={path}
              value={
                path === "peers.max_depth"
                  ? d.peers.max_depth
                  : d.peers.max_per_hour
              }
              min={min}
              max={max}
              onChange={(value) => {
                onChange(path, value);
              }}
            />
          </Field>
        ))}
      </div>
    </FormSection>
  );
}
