/**
 * The card of a harness request (TASK-210.17, design-machine section 5.10).
 * The agent asks for more HA access; the operator approves all of it or
 * some parts, or denies it. The card shows what the approval changes, from
 * the grant of the app, next to the reason of the agent. TASK-210.22 gives
 * the card its own design.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  machineChatApi,
  machineChatKeys,
  type HaAccess,
  type HaRest,
  type HarnessRequest,
  type RequestGrant,
} from "../../api/machineChat";
import { pinKeys } from "../../api/pins";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Loading, StatusChip } from "../../components/ui";
import { chatTime } from "../../screens/inspect/format";

type Choice = "control" | "read" | "grant" | "none";

interface Part {
  key: string;
  group: "read" | "control" | "services";
  field: "entities" | "domains";
  name: string;
}

const STATE: Record<
  HarnessRequest["state"],
  { label: string; tone: "info" | "success" | "warning" | "neutral" }
> = {
  open: { label: "Open", tone: "info" },
  approved: { label: "Approved", tone: "success" },
  partially_approved: { label: "Partly approved", tone: "success" },
  denied: { label: "Denied", tone: "warning" },
  expired: { label: "Expired", tone: "neutral" },
  withdrawn: { label: "Withdrawn", tone: "neutral" },
};

const VERB = { read: "Read", control: "Control", services: "Call" } as const;

function partsOf(ha: HaAccess | HaRest): Part[] {
  const parts: Part[] = [];
  const add = (group: Part["group"], field: Part["field"], names: string[]) => {
    for (const name of names)
      parts.push({ key: `${group}:${field}:${name}`, group, field, name });
  };
  add("read", "entities", ha.read.entities);
  add("read", "domains", ha.read.domains);
  add("control", "entities", ha.control.entities);
  add("control", "domains", ha.control.domains);
  add("services", "entities", ha.services);
  return parts;
}

/** The access that the operator chose, or null when nothing is left. */
function subsetOf(
  ha: HaAccess,
  choices: Record<string, Choice>,
): HaAccess | null {
  const out: HaAccess = {
    level: "read",
    read: { entities: [], domains: [] },
    control: { entities: [], domains: [] },
    services: [],
  };
  let any = false;
  for (const part of partsOf(ha)) {
    const choice = choices[part.key] ?? defaultChoice(part);
    if (choice === "none") continue;
    any = true;
    if (part.group === "services") {
      out.services.push(part.name);
      // A service needs the level that the agent asked for.
      out.level = ha.level;
    } else if (choice === "control") {
      out.control[part.field].push(part.name);
      out.level = "control";
    } else {
      out.read[part.field].push(part.name);
    }
  }
  return any ? out : null;
}

function defaultChoice(part: Part): Choice {
  return part.group === "control" ? "control" : "grant";
}

/** The name of a part, with the friendly name of an entity. */
function partName(part: Part, request: HarnessRequest): string {
  if (part.group === "services") return part.name;
  if (part.field === "domains") return `all ${part.name} entities`;
  const found = request.entities.find((e) => e.entity_id === part.name);
  if (found?.name) return `${found.name} (${part.name})`;
  return found?.known === false
    ? `${part.name} (not in Home Assistant)`
    : part.name;
}

function count(n: number, one: string, many: string): string {
  return `${String(n)} ${n === 1 ? one : many}`;
}

function summary(ha: HaAccess): string {
  const read = ha.read.entities.length + ha.read.domains.length;
  const control = ha.control.entities.length + ha.control.domains.length;
  return [
    read > 0 ? `read ${count(read, "item", "items")}` : "",
    control > 0 ? `control ${count(control, "item", "items")}` : "",
    ha.services.length > 0
      ? `call ${count(ha.services.length, "service", "services")}`
      : "",
  ]
    .filter(Boolean)
    .join(", ");
}

/** The open requests above the chat. A request can be older than the
 * loaded entries, so the bar has its own query. */
export function RequestBar({
  agentId,
  requests,
}: {
  agentId: string;
  requests: HarnessRequest[];
}) {
  const [shown, setShown] = useState<string | null>(null);
  if (requests.length === 0) return null;
  return (
    <div className="machine-chat-open" role="group" aria-label="Open requests">
      {requests.map((r) => (
        <div key={r.id}>
          <div className="machine-request-bar-row">
            <strong>HA access request: {summary(r.ha)}</strong>
            <button
              type="button"
              aria-expanded={shown === r.id}
              onClick={() => {
                setShown(shown === r.id ? null : r.id);
              }}
            >
              {shown === r.id ? "Close" : "Review"}
            </button>
          </div>
          {shown === r.id ? (
            <RequestCard agentId={agentId} request={r} />
          ) : null}
        </div>
      ))}
    </div>
  );
}

export function RequestCard({
  agentId,
  request,
}: {
  agentId: string;
  request: HarnessRequest;
}) {
  const { label, tone } = STATE[request.state];
  return (
    <div className="machine-request">
      <div className="machine-request-bar-row">
        <strong>HA access request</strong>
        <StatusChip tone={tone}>{label}</StatusChip>
        <time className="muted" dateTime={request.created_at}>
          {chatTime(request.created_at)}
        </time>
      </div>
      <p>
        <span className="muted">Reason of the agent: </span>
        {request.reason}
      </p>
      {request.state === "open" ? (
        <OpenRequest agentId={agentId} request={request} />
      ) : (
        <>
          <DecidedParts request={request} />
          {request.decision?.note ? (
            <p>
              <span className="muted">Your note: </span>
              {request.decision.note}
            </p>
          ) : null}
          {request.decision?.version ? (
            <p className="muted">
              Definition version {request.decision.version}
            </p>
          ) : null}
        </>
      )}
    </div>
  );
}

function PartList({
  request,
  ha = request.ha,
  label = "Requested access",
}: {
  request: HarnessRequest;
  ha?: HaAccess | HaRest;
  label?: string;
}) {
  return (
    <ul aria-label={label}>
      {partsOf(ha).map((p) => (
        <li key={p.key}>
          {VERB[p.group]} {partName(p, request)}
        </li>
      ))}
    </ul>
  );
}

/** What the operator granted and what not (decision D8). A request without
 * a grant shows what the agent asked for. */
function DecidedParts({ request }: { request: HarnessRequest }) {
  const granted = request.decision?.granted;
  const rest = request.decision?.not_granted;
  if (!granted) return <PartList request={request} />;
  return (
    <>
      <p className="muted">Granted:</p>
      <PartList request={request} ha={granted} label="Granted access" />
      {rest && (rest.level !== null || partsOf(rest).length > 0) ? (
        <>
          <p className="muted">Not granted:</p>
          {partsOf(rest).length > 0 ? (
            <PartList request={request} ha={rest} label="Access not granted" />
          ) : null}
          {rest.level !== null ? (
            <p>The agent did not get the HA level {rest.level}.</p>
          ) : null}
        </>
      ) : null}
    </>
  );
}

function OpenRequest({
  agentId,
  request,
}: {
  agentId: string;
  request: HarnessRequest;
}) {
  const client = useQueryClient();
  const [note, setNote] = useState("");
  const [choosing, setChoosing] = useState(false);
  const [choices, setChoices] = useState<Record<string, Choice>>({});
  const subset = choosing ? subsetOf(request.ha, choices) : null;
  const preview = useQuery({
    queryKey: machineChatKeys.grant(
      agentId,
      request.id,
      JSON.stringify(subset),
    ),
    queryFn: () =>
      subset
        ? machineChatApi.previewGrant(agentId, request.id, subset)
        : Promise.resolve(null),
    enabled: subset !== null,
    retry: false,
  });
  // The operator approves only what the card shows: the grant of these
  // parts on this version of the definition.
  const grant = choosing
    ? subset && !preview.isFetching && !preview.error
      ? (preview.data?.grant ?? null)
      : null
    : request.grant;
  const problem = choosing
    ? subset && !preview.isFetching
      ? preview.data?.grant_problem
      : null
    : request.grant_problem;
  const decide = useMutation({
    // The grant to approve, or null to deny.
    mutationFn: (approved: RequestGrant | null) => {
      const text = note.trim() ? { note: note.trim() } : {};
      return approved
        ? machineChatApi.approve(agentId, request.id, {
            ...text,
            ...(subset ? { subset } : {}),
            base_version: approved.base_version,
          })
        : machineChatApi.deny(agentId, request.id, text);
    },
    onSettled: async () => {
      await client.invalidateQueries({
        queryKey: machineChatKeys.agent(agentId),
      });
      await client.invalidateQueries({ queryKey: pinKeys.all });
    },
  });
  return (
    <>
      {choosing ? (
        <ul aria-label="Requested access">
          {partsOf(request.ha).map((p) => (
            <li key={p.key}>
              <label>
                {VERB[p.group]} {partName(p, request)}{" "}
                <select
                  value={choices[p.key] ?? defaultChoice(p)}
                  onChange={(e) => {
                    setChoices({
                      ...choices,
                      [p.key]: e.target.value as Choice,
                    });
                  }}
                >
                  {p.group === "control" ? (
                    <>
                      <option value="control">Control</option>
                      <option value="read">Read only</option>
                    </>
                  ) : (
                    <option value="grant">Allow</option>
                  )}
                  <option value="none">Do not allow</option>
                </select>
              </label>
            </li>
          ))}
        </ul>
      ) : (
        <PartList request={request} />
      )}
      {choosing && preview.isFetching ? <Loading inline /> : null}
      {choosing ? <ErrorMessage error={preview.error} /> : null}
      {grant ? <GrantEffects grant={grant} /> : null}
      {problem ? <p role="alert">{problem.message}</p> : null}
      <label>
        Note to the agent (optional){" "}
        <input
          type="text"
          maxLength={2000}
          value={note}
          onChange={(e) => {
            setNote(e.target.value);
          }}
        />
      </label>
      <ErrorMessage error={decide.error} />
      <div className="machine-choices" role="group" aria-label="Decision">
        <button
          type="button"
          disabled={decide.isPending || !grant}
          onClick={() => {
            if (grant) decide.mutate(grant);
          }}
        >
          {choosing ? "Approve selected" : "Approve"}
        </button>
        <button
          type="button"
          disabled={decide.isPending}
          onClick={() => {
            decide.mutate(null);
          }}
        >
          Deny
        </button>
        <button
          type="button"
          className="link"
          onClick={() => {
            setChoosing(!choosing);
          }}
        >
          {choosing ? "Approve all parts" : "Choose parts"}
        </button>
      </div>
    </>
  );
}

/** The effects of an approval that the list of the parts does not show. */
function GrantEffects({ grant }: { grant: RequestGrant }) {
  const targets = Object.entries(grant.newly_controllable_targets);
  const all = grant.newly_controllable_targets["all"] === true;
  return (
    <>
      {grant.level_from !== grant.level_to ? (
        <p>
          The HA level changes from {grant.level_from} to {grant.level_to}.
        </p>
      ) : null}
      {all ? (
        <p role="alert">
          The agent can then control each entity in Home Assistant.
        </p>
      ) : null}
      {grant.newly_controllable.length > 0 ? (
        <p role="alert">
          The agent can then also control what it only reads now:{" "}
          {grant.newly_controllable.join(", ")}.
        </p>
      ) : null}
      {!all && targets.length > 0 ? (
        <p role="alert">
          This includes each entity that joins these later:{" "}
          {targets
            .map(
              ([kind, names]) =>
                `${kind} ${Array.isArray(names) ? names.join(", ") : ""}`,
            )
            .join("; ")}
          .
        </p>
      ) : null}
      {grant.services_narrowed ? (
        <p role="alert">
          The agent can call most services now. After the approval it can call
          only these: {grant.services_to.join(", ")}. The list does not limit
          the direct services of its outputs.
        </p>
      ) : grant.level_to === "control" && grant.services_to.length > 0 ? (
        <p>
          The services list limits the agent. It can call only these:{" "}
          {grant.services_to.join(", ")}. The list does not limit the direct
          services of its outputs.
        </p>
      ) : null}
      {grant.services_unlimited ? (
        <p role="alert">
          The agent can call each service of these entities that is not
          indirect.
        </p>
      ) : null}
    </>
  );
}
