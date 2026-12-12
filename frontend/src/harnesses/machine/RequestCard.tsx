/**
 * The card of a harness request (TASK-210.17, design-machine section 5.10).
 * The agent asks for more HA access; the operator approves all of it or
 * some parts, or denies it. The card shows what the approval changes, from
 * the grant of the app, next to the reason of the agent (the design is
 * TASK-210.22). A decided card has Undo (TASK-210.42): an undo of a grant
 * takes the scope back through a new definition version, and an undo of a
 * denial opens the request again before its expiry. The app decides what
 * to take back; the card shows the result.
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
  type RequestUndo,
} from "../../api/machineChat";
import { pinKeys } from "../../api/pins";
import { ErrorMessage } from "../../components/ErrorMessage";
import { CommandText } from "../../components/Markdown";
import { Loading } from "../../components/ui";
import { chatTime } from "../../screens/inspect/format";
import { AgentCard } from "./AgentCard";
import { expiresIn } from "./expiry";

type Choice = "control" | "read" | "grant" | "none";

interface Part {
  key: string;
  group: "read" | "control" | "services";
  field: "entities" | "domains";
  name: string;
}

const STATE: Record<HarnessRequest["state"], string> = {
  open: "Open",
  approved: "Approved",
  partially_approved: "Partly approved",
  denied: "Denied",
  expired: "Expired",
  withdrawn: "Withdrawn",
  revoked: "Revoked",
};

/** The text of an undone decision. */
const UNDONE: Record<RequestUndo["decision"], string> = {
  approved: "approval",
  partially_approved: "partial approval",
  denied: "denial",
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

export function RequestCard({
  agentId,
  request,
}: {
  agentId: string;
  request: HarnessRequest;
}) {
  const open = request.state === "open";
  return (
    <AgentCard
      kind="request"
      // The app pins the card of each open request.
      pinned={open}
      aside={open ? expiresIn(request.expires_at) : null}
    >
      <div className="agent-card-main">
        <p className="agent-card-title">
          <CommandText text={request.reason} />
        </p>
        {open ? null : <DecidedParts request={request} />}
      </div>
      <LastUndo request={request} />
      {open ? (
        <OpenRequest agentId={agentId} request={request} />
      ) : (
        <DecidedResult agentId={agentId} request={request} />
      )}
    </AgentCard>
  );
}

/** True when the operator can undo the decision. A denial opens the
 * request again, so it needs time before the expiry. */
function undoable(request: HarnessRequest): boolean {
  if (request.state === "approved" || request.state === "partially_approved")
    return true;
  return (
    request.state === "denied" && Date.parse(request.expires_at) > Date.now()
  );
}

/** The result line of a decided card, with Undo. */
function DecidedResult({
  agentId,
  request,
}: {
  agentId: string;
  request: HarnessRequest;
}) {
  const client = useQueryClient();
  const undo = useMutation({
    mutationFn: () =>
      machineChatApi.undo(
        agentId,
        request.id,
        request.decision?.version ?? null,
      ),
    onSettled: async () => {
      await client.invalidateQueries({
        queryKey: machineChatKeys.agent(agentId),
      });
      await client.invalidateQueries({ queryKey: pinKeys.all });
    },
  });
  return (
    <>
      <p className="agent-card-result">
        <strong>{STATE[request.state]}</strong>
        {request.decision?.at && !Number.isNaN(Date.parse(request.decision.at))
          ? ` · ${chatTime(request.decision.at)}`
          : null}
        {request.decision?.version
          ? ` · Definition version ${String(request.decision.version)}`
          : null}
        {undoable(request) ? (
          <>
            {" · "}
            <button
              type="button"
              className="agent-card-undo"
              disabled={undo.isPending}
              onClick={() => {
                undo.mutate();
              }}
            >
              Undo
            </button>
          </>
        ) : null}
        {request.decision?.note ? (
          <span className="agent-card-note">
            Your note: <span>{request.decision.note}</span>
          </span>
        ) : null}
      </p>
      <ErrorMessage error={undo.error} />
    </>
  );
}

/** What the last undo of the request did. */
function LastUndo({ request }: { request: HarnessRequest }) {
  const last = request.undos.at(-1);
  if (!last) return null;
  const grant = last.decision !== "denied";
  return (
    <div className="agent-card-main agent-card-undone">
      <p>
        You undid the {UNDONE[last.decision]}
        {!Number.isNaN(Date.parse(last.at)) ? ` · ${chatTime(last.at)}` : null}
        {last.version ? ` · Definition version ${String(last.version)}` : null}.
      </p>
      {grant ? (
        <p>
          {last.taken_back.length > 0
            ? `Taken back: ${last.taken_back.join(", ")}.`
            : "Nothing of the grant was left to take back."}
        </p>
      ) : null}
      {last.kept.length > 0 ? (
        <ul aria-label="Kept access">
          {last.kept.map((k) => (
            <li key={k.part}>
              Kept {k.part}: {k.reason}.
            </li>
          ))}
        </ul>
      ) : null}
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
      <p>Granted:</p>
      <PartList request={request} ha={granted} label="Granted access" />
      {rest && (rest.level !== null || partsOf(rest).length > 0) ? (
        <>
          <p>Not granted:</p>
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
  const parts = partsOf(request.ha);
  const kept = parts.filter(
    (p) => (choices[p.key] ?? defaultChoice(p)) !== "none",
  ).length;
  return (
    <>
      <div className="agent-card-main">
        {choosing ? (
          <ul aria-label="Requested access">
            {parts.map((p) => (
              <li key={p.key}>
                <label>
                  <span>
                    {VERB[p.group]} {partName(p, request)}
                  </span>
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
        <input
          type="text"
          aria-label="Note to the agent"
          placeholder="Note to the agent"
          maxLength={2000}
          value={note}
          onChange={(e) => {
            setNote(e.target.value);
          }}
        />
      </div>
      <ErrorMessage error={decide.error} />
      <div className="agent-card-actions" role="group" aria-label="Decision">
        <button
          type="button"
          aria-pressed={choosing}
          onClick={() => {
            setChoosing(!choosing);
          }}
        >
          Customise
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
          className="agent-card-primary"
          disabled={decide.isPending || !grant}
          onClick={() => {
            if (grant) decide.mutate(grant);
          }}
        >
          {choosing
            ? `Approve ${String(kept)} of ${String(parts.length)}`
            : "Approve all"}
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
