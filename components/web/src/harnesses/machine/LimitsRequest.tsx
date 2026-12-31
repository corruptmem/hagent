/**
 * The card of a request for a larger machine (TASK-301, design-machine section 5.10):
 * more memory, disk, CPU or processes. Each number comes from the host or from the
 * app, and none from the machine. The operator approves all of it, a smaller amount,
 * or nothing. A limit above the machine setting must wait for a new setting.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  machineChatApi,
  machineChatKeys,
  type LimitField,
  type LimitRow,
  type LimitsAccess,
  type LimitsRequest,
  type RequestGrant,
} from "../../api/machineChat";
import { pinKeys } from "../../api/pins";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Loading } from "../../components/ui";
import { chatTime } from "../../screens/inspect/format";
import { useKept } from "./kept";
import { SettledButton } from "./SettledButton";

const NAMES: Record<LimitField, string> = {
  memory_mib: "Memory",
  disk_gib: "Disk",
  cpus: "CPU",
  processes: "Processes",
};
const UNITS: Record<LimitField, string> = {
  memory_mib: "MiB",
  disk_gib: "GiB",
  cpus: "CPUs",
  processes: "processes",
};
const FIELDS = Object.keys(NAMES) as LimitField[];

const shown = (value: number) => String(Math.round(value * 100) / 100);

const amount = (field: LimitField, value: number) =>
  `${shown(value)} ${field === "cpus" && value === 1 ? "CPU" : UNITS[field]}`;

/** For example "1228 to 2048 MiB (1.7 times)". */
function change({ field, now }: LimitRow, wanted: number): string {
  if (now === null) return amount(field, wanted);
  const factor = wanted / now;
  const times =
    now > 0 && factor > 1
      ? ` (${String(Number(factor.toFixed(factor < 10 ? 1 : 0)))} times)`
      : "";
  return `${shown(now)} to ${amount(field, wanted)}${times}`;
}

/** The limits of all machines together with this value. The app counts them with the
 * value of the request. */
function together(row: LimitRow, value: number): number | null {
  if (row.all_limits === null) return null;
  const now = row.now ?? 0;
  return row.all_limits - Math.max(row.wanted, now) + Math.max(value, now);
}

/** What the operator typed for one limit. Empty: the limit stays. */
function typed(text: string, row: LimitRow): number | null | "wrong" {
  if (!text.trim()) return null;
  const value = Number(text);
  const whole = row.field === "cpus" || Number.isInteger(value);
  return whole && value > (row.now ?? 0) && value <= row.wanted
    ? value
    : "wrong";
}

/** One limit: the change, and the numbers to judge it. */
function Limit({
  row,
  value,
  text,
  onText,
}: {
  row: LimitRow;
  /** The value to approve. Null: the limit stays. */
  value: number | null;
  /** The text of the field, or null for no field. */
  text: string | null;
  onText: (text: string) => void;
}) {
  const { field } = row;
  const name = NAMES[field];
  const all = value === null ? null : together(row, value);
  const above = value !== null && value > row.setting;
  const tooMuch =
    all !== null && row.host_total !== null && all > row.host_total;
  const facts = [
    row.used === null ? null : `In use now: ${amount(field, row.used)}.`,
    row.peak === null ? null : `Peak: ${amount(field, row.peak)}.`,
    row.host_total === null
      ? null
      : row.host_free === null
        ? `The host has ${amount(field, row.host_total)}.`
        : `The host has ${amount(field, row.host_free)} free of ${amount(field, row.host_total)}.`,
  ].filter((f) => f !== null);
  return (
    <li>
      <strong>{name}:</strong>{" "}
      {value === null
        ? `stays at ${row.now === null ? "no limit" : amount(field, row.now)}`
        : change(row, value)}
      {text === null ? null : (
        <label>
          <span>
            Approve ({UNITS[field]}, at most {shown(row.wanted)})
          </span>
          <input
            type="text"
            inputMode={field === "cpus" ? "decimal" : "numeric"}
            aria-label={`${name} to approve, in ${UNITS[field]}`}
            aria-invalid={typed(text, row) === "wrong"}
            value={text}
            onChange={(e) => {
              onText(e.target.value);
            }}
          />
        </label>
      )}
      {facts.length ? <p>{facts.join(" ")}</p> : null}
      {above ? (
        <p className="agent-card-warning">
          The machine setting permits {amount(field, row.setting)} at most.
          Raise the setting first, or approve a smaller amount.
        </p>
      ) : null}
      {tooMuch ? (
        <p className="agent-card-warning">
          The limits of all machines are then {amount(field, all)} together. The
          host has only {amount(field, row.host_total ?? 0)}. When all machines
          use their limits, the host has too little.
        </p>
      ) : null}
    </li>
  );
}

/** The memory kills, when the request is about memory or there was one. */
function Kills({ request }: { request: LimitsRequest }) {
  const machine = request.machine;
  if (!machine) return null;
  const { memory_kills: kills, memory_kills_day: day } = machine;
  if (!kills && !day && request.limits.memory_mib === undefined) return null;
  return (
    <p>
      Memory kills:{" "}
      {kills === null
        ? null
        : `${String(kills)} since the start of the machine, `}
      {String(day)} in the last 24 hours.
      {machine.last_kill_at
        ? ` Last: ${chatTime(machine.last_kill_at)}.`
        : null}
    </p>
  );
}

export function OpenLimits({
  agentId,
  request,
}: {
  agentId: string;
  request: LimitsRequest;
}) {
  const client = useQueryClient();
  const [note, setNote] = useKept(`${request.id}:note`, "");
  const [choosing, setChoosing] = useKept(`${request.id}:choosing`, false);
  const [texts, setTexts] = useKept<Partial<Record<LimitField, string>>>(
    `${request.id}:limits`,
    {},
  );
  const rows = request.machine?.limits ?? [];
  // The largest amount that the operator can approve now.
  const textOf = (row: LimitRow) =>
    texts[row.field] ??
    (row.setting > (row.now ?? 0)
      ? shown(Math.min(row.wanted, row.setting))
      : "");
  const found = rows.map(
    (row) => [row.field, typed(textOf(row), row)] as const,
  );
  const wrong = found.some(([, v]) => v === "wrong");
  const subset: LimitsAccess = Object.fromEntries(
    found.filter(([, v]) => typeof v === "number"),
  );
  const some = !wrong && Object.keys(subset).length > 0;
  const preview = useQuery({
    queryKey: machineChatKeys.grant(
      agentId,
      request.id,
      JSON.stringify(subset),
    ),
    queryFn: () => machineChatApi.previewGrant(agentId, request.id, subset),
    enabled: choosing && some,
    retry: false,
  });
  // The operator approves only what the card shows (`RequestCard.tsx`).
  const grant = choosing
    ? some && !preview.error
      ? (preview.data?.grant ?? null)
      : null
    : request.grant;
  const problem = choosing
    ? some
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
            ...(choosing ? { subset } : {}),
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
  // The warning at the limit says it already.
  const said = rows.some((row) => {
    const value = choosing ? subset[row.field] : row.wanted;
    return value !== undefined && value > row.setting;
  });
  return (
    <>
      <div className="agent-card-main">
        <ul aria-label="Requested limits" className="agent-card-limits">
          {rows.map((row) => {
            const value = choosing ? subset[row.field] : row.wanted;
            return (
              <Limit
                key={row.field}
                row={row}
                value={value ?? null}
                text={choosing ? textOf(row) : null}
                onText={(text) => {
                  setTexts({ ...texts, [row.field]: text });
                }}
              />
            );
          })}
        </ul>
        {request.machine ? null : (
          <p role="alert">
            hagent cannot read the limits of the machine now. Try again later.
          </p>
        )}
        <Kills request={request} />
        {choosing && wrong ? (
          <p role="alert">
            Give a number above the limit now and not above the request. Leave a
            field empty to keep the limit.
          </p>
        ) : null}
        {choosing && some && preview.isPending ? <Loading inline /> : null}
        {choosing ? <ErrorMessage error={preview.error} /> : null}
        {problem && !said && request.machine ? (
          <p role="alert">{problem.message}</p>
        ) : null}
        {grant?.changes?.length === 0 ? (
          <p>
            The approval changes nothing: the machine has these limits already.
          </p>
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
        <SettledButton
          className="agent-card-primary"
          // Another grant is another action: the button counts as new.
          aim={JSON.stringify(grant)}
          disabled={decide.isPending || !grant}
          onPress={() => {
            if (grant) decide.mutate(grant);
          }}
        >
          {choosing ? "Approve these" : "Approve all"}
        </SettledButton>
      </div>
    </>
  );
}

const lines = (limits: LimitsAccess) =>
  FIELDS.flatMap((field) => {
    const value = limits[field];
    return value === undefined
      ? []
      : [`${NAMES[field]}: ${amount(field, value)}`];
  });

function Lines({ label, of }: { label: string; of: string[] }) {
  return (
    <ul aria-label={label}>
      {of.map((line) => (
        <li key={line}>{line}</li>
      ))}
    </ul>
  );
}

/** What the operator approved, and what not. */
export function DecidedLimits({ request }: { request: LimitsRequest }) {
  const decision = request.decision;
  if (!decision?.granted)
    return <Lines label="Requested limits" of={lines(request.limits)} />;
  const rest = lines(decision.not_granted ?? {});
  const waits = request.not_applied ?? [];
  return (
    <>
      <p>Approved:</p>
      <Lines
        label="Approved limits"
        of={
          decision.changes?.length ? decision.changes : lines(decision.granted)
        }
      />
      {rest.length ? (
        <>
          <p>The agent asked for:</p>
          <Lines label="Limits not approved in full" of={rest} />
        </>
      ) : null}
      {waits.length ? (
        <p className="agent-card-warning" role="status">
          Not applied yet: {waits.map((f) => NAMES[f]).join(", ")}. hagent could
          not change the machine and tries again.
        </p>
      ) : null}
    </>
  );
}
