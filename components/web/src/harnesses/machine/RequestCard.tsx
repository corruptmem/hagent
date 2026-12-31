/**
 * The card of a harness request (TASK-210.17, design-machine section 5.10).
 * The agent asks for more HA access, for hosts or for the radio data
 * (TASK-260); the operator approves all of it or some parts, or denies it.
 * The title is text of the app and names the permission. The reason of the
 * agent stands below it, in quotes (`AgentReason`). The card shows what the
 * approval changes, from the grant of the app, and marks each part that the
 * agent has already (the design is TASK-210.22). A decided card has Undo (TASK-210.42): an undo of a grant
 * takes the scope back through a new definition version, and an undo of a
 * denial opens the request again before its expiry. The app decides what
 * to take back; the card shows the result.
 *
 * TASK-248.3: a request for HA access maps directly onto `tools.ha` (read, control and
 * the services `any` and `allow`). It has no level, so the card has no
 * level-rise warning. It shows the change lines of the app
 * (`grant.changes`).
 *
 * TASK-290: a request can also ask for rights on the automations of HA, or for
 * the write of one automation (`AutomationChange.tsx`). TASK-300: the same for the
 * config files of HA (`FileChange.tsx`). TASK-301: a request can ask for a larger
 * machine (`LimitsRequest.tsx`).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "../../api/client";
import {
  machineChatApi,
  machineChatKeys,
  type AccessRequest,
  type AutomationAccess,
  type GrantProblem,
  type HaAccess,
  type HaGrant,
  type HarnessRequest,
  type PartGrant,
  type RequestAccess,
  type RequestGrant,
  type RequestServices,
  type RequestUndo,
} from "../../api/machineChat";
import { pinKeys } from "../../api/pins";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Loading } from "../../components/ui";
import { chatTime } from "../../screens/inspect/format";
import { AgentCard } from "./AgentCard";
import { AgentReason } from "./AgentReason";
import {
  AutomationDetails,
  AutomationName,
  OpenChange,
  Waiting,
} from "./AutomationChange";
import {
  Activation,
  FileDetails,
  FileProblem,
  OpenFileChange,
} from "./FileChange";
import { expiresIn } from "./expiry";
import { isIndirect } from "./haAccess";
import { HOST_TIMES, type HostTime } from "./hostTime";
import { Actor } from "./PersonName";
import { SettledButton } from "./SettledButton";
import { useKept } from "./kept";
import { DecidedLimits, OpenLimits } from "./LimitsRequest";

type Choice = "control" | "read" | "grant" | "none";

interface HaPart {
  key: string;
  group: "read" | "control" | "services" | "any";
  field: "entities" | "domains" | "allow";
  name: string;
}

/** A host (TASK-260): the operator allows it or not. */
interface HostPart {
  key: string;
  group: "host";
  name: string;
}

/** A permission with no parts: the radio data (TASK-260), or the right to change
 * notes (TASK-291) or to the config files (TASK-300). */
type SwitchPart =
  | { key: string; group: "radio"; name: string }
  | { key: string; group: "notes"; name: string }
  | { key: string; group: "config_files"; name: string };

/** A right on the automations (TASK-290): `view`, `run`, `run:<entity ID>` or
 * `propose`, as the grant names it. */
interface RightPart {
  key: string;
  group: "right";
  name: string;
}

type Part = HaPart | HostPart | SwitchPart | RightPart;

const RUN_ONE = "run:";

/** The request asks for one switch, so the operator has no parts to choose. */
function isSwitch(kind: HarnessRequest["kind"]): kind is SwitchPart["group"] {
  return kind === "radio" || kind === "notes" || kind === "config_files";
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

const VERB = {
  read: "Read",
  control: "Control",
  services: "Call",
  any: "Call",
  host: "Connect to",
  radio: "Read",
  notes: "Change",
  config_files: "Read",
  right: "",
} as const;

/** What the request asks for: the field of its kind. */
function accessOf(request: AccessRequest): RequestAccess {
  if (request.kind === "automations") return request.automations;
  if (request.kind === "egress") return request.egress;
  if (request.kind === "radio") return request.radio;
  if (request.kind === "notes") return request.notes;
  if (request.kind === "config_files") return request.config_files;
  return request.ha;
}

/** The services of a request in the form of TASK-248.2. A stored request
 * from before has a list of exact names: it never asks for `any`. */
function servicesOf(ha: HaAccess): RequestServices {
  const s = ha.services;
  return Array.isArray(s)
    ? { any: false, allow: [...s] }
    : { any: s.any, allow: [...s.allow] };
}

/** Why the app cannot approve. A definition problem shows its issues with
 * the same renderer as a refused save. */
function Problem({ problem }: { problem: GrantProblem | null | undefined }) {
  if (!problem) return null;
  if (problem.code === "definition_invalid" && problem.details?.length)
    return (
      <ErrorMessage
        heading="This approval cannot be saved:"
        error={
          new ApiError(422, problem.code, problem.message, problem.details)
        }
      />
    );
  return <p role="alert">{problem.message}</p>;
}

function partsOf(access: RequestAccess, kind: HarnessRequest["kind"]): Part[] {
  if (typeof access === "boolean")
    return access && isSwitch(kind)
      ? [{ key: kind, group: kind, name: "" }]
      : [];
  if (Array.isArray(access))
    return access.map((name) => ({ key: `host:${name}`, group: "host", name }));
  return isHa(access) ? haPartsOf(access) : rightPartsOf(access);
}

function isHa(access: HaAccess | AutomationAccess): access is HaAccess {
  return "control" in access;
}

function rightPartsOf(access: AutomationAccess): RightPart[] {
  const names = [
    ...(access.view ? ["view"] : []),
    ...(Array.isArray(access.run)
      ? access.run.map((name) => RUN_ONE + name)
      : access.run
        ? ["run"]
        : []),
    ...(access.propose ? ["propose"] : []),
  ];
  return names.map((name) => ({ key: `right:${name}`, group: "right", name }));
}

/** The rights that the operator chose, or null when nothing is left. */
function rightsOf(
  access: AutomationAccess,
  choices: Record<string, Choice>,
): AutomationAccess | null {
  const kept = rightPartsOf(access)
    .filter((p) => choices[p.key] !== "none")
    .map((p) => p.name);
  const run = kept
    .filter((name) => name.startsWith(RUN_ONE))
    .map((name) => name.slice(RUN_ONE.length));
  if (!kept.length) return null;
  return {
    ...(kept.includes("view") ? { view: true } : {}),
    ...(kept.includes("run") ? { run: true } : run.length ? { run } : {}),
    ...(kept.includes("propose") ? { propose: true } : {}),
  };
}

function haPartsOf(ha: HaAccess): HaPart[] {
  const parts: HaPart[] = [];
  const add = (
    group: HaPart["group"],
    field: HaPart["field"],
    names: string[],
  ) => {
    for (const name of names)
      parts.push({ key: `${group}:${field}:${name}`, group, field, name });
  };
  const services = servicesOf(ha);
  add("read", "entities", ha.read.entities);
  add("read", "domains", ha.read.domains);
  add("control", "entities", ha.control.entities);
  add("control", "domains", ha.control.domains);
  add("services", "allow", services.allow);
  if (services.any)
    parts.push({ key: "any", group: "any", field: "allow", name: "" });
  return parts;
}

/** The access that the operator chose, or null when nothing is left. */
function subsetOf(
  access: RequestAccess,
  choices: Record<string, Choice>,
): RequestAccess | null {
  if (typeof access === "boolean") return access || null;
  if (Array.isArray(access)) {
    const hosts = access.filter((name) => choices[`host:${name}`] !== "none");
    return hosts.length ? hosts : null;
  }
  if (!isHa(access)) return rightsOf(access, choices);
  const out = {
    read: { entities: [] as string[], domains: [] as string[] },
    control: { entities: [] as string[], domains: [] as string[] },
    services: { any: false, allow: [] as string[] },
  };
  let some = false;
  for (const part of haPartsOf(access)) {
    const choice = choices[part.key] ?? defaultChoice(part);
    if (choice === "none") continue;
    some = true;
    if (part.group === "any") out.services.any = true;
    else if (part.group === "services") out.services.allow.push(part.name);
    else if (part.field === "allow") continue;
    else if (choice === "control") out.control[part.field].push(part.name);
    else out.read[part.field].push(part.name);
  }
  return some ? out : null;
}

function defaultChoice(part: Part): Choice {
  return part.group === "control" ? "control" : "grant";
}

/** True when the agent has the part already: an approval with this grant adds
 * nothing for it. The operator can change the definition while the card is
 * open, so the card must say which parts are still new. */
function isHeld(
  part: Part,
  grant: RequestGrant | null,
  choice: Choice = defaultChoice(part),
): boolean {
  if (!grant) return false;
  if (part.group === "host" || part.group === "right")
    return !(grant as PartGrant).add.includes(part.name);
  if (
    part.group === "radio" ||
    part.group === "notes" ||
    part.group === "config_files"
  )
    return !(grant as PartGrant).add.includes(part.group);
  // An app before TASK-248.2 sends another grant.
  const { read_add, control_add, services_add, services_any } =
    grant as Partial<HaGrant>;
  if (!read_add || !control_add || !services_add || !services_any) return false;
  // With new control, a change line says what `any` does.
  if (part.group === "any")
    return (
      services_any.from &&
      control_add.entities.length + control_add.domains.length === 0
    );
  if (part.field === "allow") return !services_add.includes(part.name);
  const add = choice === "control" ? control_add : read_add;
  return !add[part.field].includes(part.name);
}

/** The mark of a held part. It names the access that the agent has: a control
 * part can go to "Read only", and the agent then has only the read access. */
function HeldMark({
  part,
  choice = defaultChoice(part),
}: {
  part: Part;
  choice?: Choice;
}) {
  const has =
    part.group === "host"
      ? "the allowlist has this already"
      : part.group === "notes"
        ? "the agent can change notes already"
        : part.group === "right" || part.group === "config_files"
          ? "the agent has this right already"
          : part.group === "radio" || part.group === "read" || choice === "read"
            ? "the agent can read this already"
            : part.group === "control"
              ? "the agent can control this already"
              : "the agent can call this already";
  return <span className="agent-card-held"> ({has})</span>;
}

/** A host as the card shows it. A wildcard says what it opens. */
function hostName(host: string): string {
  if (!host.startsWith("*.")) return host;
  const end = host.lastIndexOf(":");
  return `any name below ${host.slice(2, end)}, port ${host.slice(end + 1)} (${host})`;
}

/** The text of a part: what the agent could do. */
function partText(part: Part, request: AccessRequest): string {
  const name = partName(part, request);
  return part.group === "right" ? name : `${VERB[part.group]} ${name}`;
}

function rightName(name: string, request: AccessRequest): string {
  if (name === "view") return "View each automation";
  if (name === "run") return "Run each automation";
  if (name === "propose") return "Propose automations";
  const id = name.slice(RUN_ONE.length);
  const found = request.entities.find((e) => e.entity_id === id);
  const shown = found?.name
    ? `${found.name} (${id})`
    : found?.known === false
      ? `${id} (not in Home Assistant)`
      : id;
  return `Run ${shown}`;
}

/** The name of a part, with the friendly name of an entity. */
function partName(part: Part, request: AccessRequest): string {
  if (part.group === "right") return rightName(part.name, request);
  if (part.group === "radio")
    return "the Bluetooth radio data (devices that the scanners hear)";
  if (part.group === "notes")
    return "the notes of all entities and devices (also delete them)";
  if (part.group === "config_files")
    return "the config files of Home Assistant, and propose changes (a person approves each one)";
  if (part.group === "host") return hostName(part.name);
  if (part.group === "any") return "any service (not the indirect ones)";
  // An exact indirect name permits a call with no target (review L5).
  if (part.group === "services")
    return isIndirect(part.name)
      ? `${part.name} (indirect: can run with no target)`
      : part.name;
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
  const change = request.kind === "automation_change" ? request : null;
  const files = request.kind === "file_change" ? request : null;
  // The app does not know yet if HA wrote the automation.
  const direct = change?.change.direct ?? false;
  return (
    <AgentCard
      kind="request"
      // The app pins the card of each open request.
      pinned={open && !direct}
      hold={open ? request.id : undefined}
      aside={
        open && !(change ?? files)?.change.writing
          ? expiresIn(request.expires_at)
          : null
      }
      label={direct ? "Automation change" : undefined}
    >
      <div className="agent-card-main">
        <p className="agent-card-title">{request.title}</p>
        {change ? <AutomationName request={change} /> : null}
        <AgentReason reason={request.reason} />
        {open ? null : request.kind === "automation_change" ? (
          <AutomationDetails agentId={agentId} request={request} />
        ) : request.kind === "file_change" ? (
          <FileDetails agentId={agentId} request={request} />
        ) : request.kind === "limits" ? (
          <DecidedLimits request={request} />
        ) : (
          <DecidedParts request={request} />
        )}
      </div>
      <LastUndo request={request} />
      {open ? (
        request.kind === "automation_change" ? (
          <OpenChange agentId={agentId} request={request} />
        ) : request.kind === "limits" ? (
          <OpenLimits agentId={agentId} request={request} />
        ) : request.kind === "file_change" ? (
          <OpenFileChange agentId={agentId} request={request} />
        ) : (
          <OpenRequest agentId={agentId} request={request} />
        )
      ) : (
        <>
          {files ? <Activation agentId={agentId} request={files} /> : null}
          <DecidedResult agentId={agentId} request={request} />
        </>
      )}
    </AgentCard>
  );
}

/** True when the operator can undo the decision. A denial opens the
 * request again, so it needs time before the expiry. */
function undoable(request: HarnessRequest): boolean {
  if (
    request.kind === "file_change" &&
    request.state === "approved" &&
    request.change.no_undo !== null
  )
    return false;
  if (request.state === "approved" || request.state === "partially_approved")
    return true;
  return (
    request.state === "denied" && Date.parse(request.expires_at) > Date.now()
  );
}

/** The state of a decided request. A change with no question has no approval. */
function stateText(request: HarnessRequest): string {
  if (request.kind === "file_change" && request.state === "revoked")
    return "Undone";
  if (request.kind !== "automation_change") return STATE[request.state];
  if (request.state === "revoked") return "Undone";
  if (!request.change.direct) return STATE[request.state];
  return request.state === "approved"
    ? "Changed by the agent, with no question"
    : "Not changed";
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
  // The undo of a written change goes to HA.
  const change =
    (request.kind === "automation_change" || request.kind === "file_change") &&
    request.state === "approved"
      ? request
      : null;
  const writing = change?.change.writing ?? false;
  const undo = useMutation({
    mutationFn: () =>
      machineChatApi.undo(
        agentId,
        request.id,
        request.decision?.at ?? "",
        change?.kind === "automation_change"
          ? { entity_id: change.change.target }
          : undefined,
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
        <strong>{stateText(request)}</strong>
        {request.decision?.user_name ? (
          <>
            {" by "}
            <Actor of={request.decision} />
          </>
        ) : null}
        {request.decision?.at && !Number.isNaN(Date.parse(request.decision.at))
          ? ` · ${chatTime(request.decision.at)}`
          : null}
        {request.decision?.version
          ? ` · Definition version ${String(request.decision.version)}`
          : null}
        {request.decision?.ends_at
          ? ` · Ends ${chatTime(request.decision.ends_at)}`
          : null}
        {undoable(request) && !writing ? (
          <>
            {" · "}
            <SettledButton
              className="agent-card-undo"
              disabled={undo.isPending}
              onPress={() => {
                undo.mutate();
              }}
            >
              Undo
            </SettledButton>
          </>
        ) : null}
        {request.decision?.note ? (
          <span className="agent-card-note">
            {request.decision.user_name ? "Note" : "Your note"}:{" "}
            <span>{request.decision.note}</span>
          </span>
        ) : null}
      </p>
      {change?.change.writing ? (
        <Waiting agentId={agentId} request={change} />
      ) : null}
      {change?.kind === "file_change" && change.change.problem ? (
        <FileProblem change={change.change} />
      ) : (
        <ErrorMessage error={undo.error} />
      )}
    </>
  );
}

/** What the last undo of the request did. */
function LastUndo({ request }: { request: HarnessRequest }) {
  const last = request.undos.at(-1);
  if (!last) return null;
  const grant = last.decision !== "denied";
  const direct = request.kind === "automation_change" && request.change.direct;
  return (
    <div className="agent-card-main agent-card-undone">
      <p>
        <Actor of={last} /> undid the{" "}
        {direct ? "change" : UNDONE[last.decision]}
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
  access = accessOf(request),
  label = "Requested access",
  grant = null,
}: {
  request: AccessRequest;
  access?: RequestAccess;
  label?: string;
  /** The grant of an open request: it marks the parts that are not new. */
  grant?: RequestGrant | null;
}) {
  return (
    <ul aria-label={label}>
      {partsOf(access, request.kind).map((p) => (
        <li key={p.key}>
          {partText(p, request)}
          {isHeld(p, grant) ? <HeldMark part={p} /> : null}
        </li>
      ))}
    </ul>
  );
}

/** What the operator granted and what not (decision D8). A request without
 * a grant shows what the agent asked for. */
function DecidedParts({ request }: { request: AccessRequest }) {
  const granted = request.decision?.granted;
  const rest = request.decision?.not_granted;
  if (!granted) return <PartList request={request} />;
  return (
    <>
      <p>Granted:</p>
      <PartList request={request} access={granted} label="Granted access" />
      {rest && partsOf(rest, request.kind).length > 0 ? (
        <>
          <p>Not granted:</p>
          <PartList
            request={request}
            access={rest}
            label="Access not granted"
          />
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
  request: AccessRequest;
}) {
  const client = useQueryClient();
  const [note, setNote] = useKept(`${request.id}:note`, "");
  const [time, setTime] = useKept<HostTime>(`${request.id}:time`, "always");
  const [choosing, setChoosing] = useKept(`${request.id}:choosing`, false);
  const [choices, setChoices] = useKept<Record<string, Choice>>(
    `${request.id}:choices`,
    {},
  );
  const access = accessOf(request);
  const subset = choosing ? subsetOf(access, choices) : null;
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
  // parts on this version of the definition. A reload of the preview keeps
  // the last one on the card (TASK-292.41): a change of the definition since
  // then fails at `base_version`.
  const grant = choosing
    ? subset && !preview.error
      ? (preview.data?.grant ?? null)
      : null
    : request.grant;
  const problem = choosing
    ? subset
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
            ...(time === "always" ? {} : { duration: time }),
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
  const parts = partsOf(access, request.kind);
  const kept = parts.filter(
    (p) => (choices[p.key] ?? defaultChoice(p)) !== "none",
  ).length;
  // The grant of a selection does not name a part that is not selected.
  const heldMark = (p: Part) => {
    const choice = choices[p.key] ?? defaultChoice(p);
    if (choice === "none")
      return isHeld(p, request.grant) ? <HeldMark part={p} /> : null;
    return isHeld(p, grant, choice) ? (
      <HeldMark part={p} choice={choice} />
    ) : null;
  };
  return (
    <>
      <div className="agent-card-main">
        {choosing ? (
          <ul aria-label="Requested access">
            {parts.map((p) => (
              <li key={p.key}>
                <label>
                  <span>
                    {partText(p, request)}
                    {heldMark(p)}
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
          <PartList request={request} grant={grant} />
        )}
        {choosing && subset && preview.isPending ? <Loading inline /> : null}
        {choosing ? <ErrorMessage error={preview.error} /> : null}
        {grant ? <GrantEffects grant={grant} /> : null}
        <Problem problem={problem} />
        {request.kind === "egress" ? (
          <label className="agent-card-time">
            Allow for{" "}
            <select
              value={time}
              onChange={(e) => {
                setTime(e.target.value as HostTime);
              }}
            >
              {HOST_TIMES.map(({ value, label }) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
        ) : null}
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
        {isSwitch(request.kind) ? null : (
          <button
            type="button"
            aria-pressed={choosing}
            onClick={() => {
              setChoosing(!choosing);
            }}
          >
            Customise
          </button>
        )}
        <button
          type="button"
          disabled={decide.isPending}
          onClick={() => {
            decide.mutate(null);
          }}
        >
          Deny
        </button>
        <SettledButton
          className="agent-card-primary"
          // Another grant is another action: the button counts as new.
          aim={JSON.stringify(grant)}
          disabled={decide.isPending || !grant}
          onPress={() => {
            if (grant) decide.mutate(grant);
          }}
        >
          {choosing
            ? `Approve ${String(kept)} of ${String(parts.length)}`
            : isSwitch(request.kind)
              ? "Approve"
              : "Approve all"}
        </SettledButton>
      </div>
    </>
  );
}

/** What an approval changes, in the words of the app (`grant.changes`),
 * for example "Control: 4 entities" and "Services: input_number.set_value". */
function GrantEffects({ grant }: { grant: RequestGrant }) {
  // An app before TASK-248.2 sends no change lines: the parts say enough.
  if (grant.changes === undefined) return null;
  if (!grant.changes.length) {
    return <p>The approval changes nothing: the agent has this access.</p>;
  }
  return (
    <ul className="agent-card-changes" aria-label="Changes">
      {grant.changes.map((line) => (
        <li key={line}>{line}</li>
      ))}
    </ul>
  );
}
