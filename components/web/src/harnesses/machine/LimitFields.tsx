/**
 * The memory, the CPUs and the disk of the machine of an existing agent (TASK-327).
 *
 * A person can set a limit directly in Incus, and hagent keeps it. hagent writes a
 * limit only when its wanted value changes: the saved value, or the machine setting
 * when none is saved. So each field shows the limit in Incus, and its save changes
 * only its own field of the definition.
 */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { machineNewApi, machineNewKeys } from "../../api/machineNew";
import type { MachineNew, TemplateSetting } from "../../api/machineNew";
import { machineLimitsQuery } from "../../api/machineState";
import type { MachineLimitNow } from "../../api/machineState";
import type { Agent } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Icon, Loading } from "../../components/ui";
import {
  MACHINE_LIMITS_TEXT as TEXT,
  NEW_MACHINE_FIELD_LABELS,
  TEMPLATE_TEXT,
} from "../../help";
import { useFieldDraft } from "./fieldDraft";
import { SettingRow } from "./TemplateOptions";
import { inputOf, numberProblem } from "./templateChoices";

/** The lowest values of the definition (docs/api.md, "machine.limits"). */
const FIELDS = [
  { field: "memory_mib", unit: "MiB", min: 128, integer: true },
  { field: "cpus", unit: "CPUs", min: 0.1, integer: false },
  { field: "disk_gib", unit: "GiB", min: 1, integer: true },
] as const;
type Field = (typeof FIELDS)[number];

/** As SHRINK_SHARE of the app: above this part, a machine does not fit. */
const FULL_SHARE = 0.9;
/** The app sets a new limit directly after the save. */
const APPLY_MS = 10_000;

/** As `round` of Python in the app: a half goes to the even number. */
function roundHalfEven(value: number): number {
  const up = Math.round(value);
  return up - value === 0.5 && up % 2 !== 0 ? up - 1 : up;
}

export function LimitFields({ agent }: { agent: Agent }) {
  const live = useQuery(machineLimitsQuery(agent.id));
  const settings = useQuery({
    queryKey: machineNewKeys.defaults,
    queryFn: machineNewApi.defaults,
  });
  const error = live.error ?? settings.error;
  const unknown = live.data?.limits.every((row) => row.limit === null) ?? true;
  return (
    <>
      <h3 className="machine-previous">{TEXT.title}</h3>
      {live.data && settings.data ? (
        <>
          {/* After a failed read, the fields keep the values of the last one. */}
          <ErrorMessage error={live.error} />
          {unknown ? <p className="meta">{TEXT.unknown}</p> : null}
          <ul className="template-settings" aria-label={TEXT.title}>
            {FIELDS.map((field) => (
              <LimitField
                key={field.field}
                agent={agent}
                field={field}
                row={live.data.limits.find((r) => r.field === field.field)}
                readAt={live.dataUpdatedAt}
                old={live.isError}
                unknown={unknown}
                max={settings.data.limits.max}
              />
            ))}
          </ul>
        </>
      ) : error ? (
        <ErrorMessage error={error} />
      ) : (
        <Loading />
      )}
    </>
  );
}

function LimitField({
  agent,
  field: { field: name, unit, min, integer },
  row,
  readAt,
  old,
  unknown,
  max: maxima,
}: {
  agent: Agent;
  field: Field;
  row: MachineLimitNow | undefined;
  /** The time of the read of `row`. */
  readAt: number;
  /** The last read failed: `row` is from an earlier one. */
  old: boolean;
  /** hagent knows no limit of this machine. */
  unknown: boolean;
  max: MachineNew["limits"]["max"];
}) {
  const path = `machine.limits.${name}` as const;
  const label = NEW_MACHINE_FIELD_LABELS[path];
  const max = maxima[name];
  const live = row?.limit ?? null;
  const used = row?.used ?? null;
  const [sent, setSent] = useState<{ live: number | null; at: number }>();
  // "" is no own value: the machine gets the machine setting.
  const field = useFieldDraft(
    agent,
    path,
    (d) => String(d.machine.limits?.[name] ?? ""),
    (d, text) => ({
      ...d,
      machine: {
        ...d.machine,
        limits: {
          ...d.machine.limits,
          [name]: text.trim() ? Number(text) : null,
        },
      },
    }),
  );
  /** What the app wants for a saved text. It compares CPUs in percent. */
  const wantedOf = (text: string) => {
    const value = text.trim() ? Math.min(Number(text), max) : max;
    return name === "cpus" ? roundHalfEven(value * 100) / 100 : value;
  };
  const wanted = wantedOf(field.saved);
  // Until the next read, the machine still shows the limit from before the save.
  const applying =
    field.done &&
    sent !== undefined &&
    sent.live === live &&
    readAt < sent.at + APPLY_MS;
  const now = applying ? wanted : (live ?? wanted);
  const shown = String(now);
  const text = field.typed ? field.text : shown;
  const setting: TemplateSetting = {
    key: path,
    type: "number",
    label,
    help: "",
    default: null,
    min,
    max,
    integer,
  };
  const amount = (value: number) =>
    `${String(value)} ${unit === "CPUs" && value === 1 ? "CPU" : unit}`;
  const problem = field.typed ? numberProblem(setting, text) : null;
  const next = wantedOf(text);
  const reaches = next !== wanted;
  // The app writes no limit whose wanted value stays.
  const stays = field.typed && !problem && !reaches && next !== now;
  const tooLow =
    field.dirty &&
    !problem &&
    reaches &&
    name !== "cpus" &&
    (live === null || next < live) &&
    used !== null &&
    used > FULL_SHARE * next;
  const save = (value: string) => {
    setSent(wantedOf(value) === wanted ? undefined : { live, at: readAt });
    field.save(value, field.changed);
  };
  return (
    <SettingRow
      setting={setting}
      note={
        problem ??
        TEXT.range(String(min), amount(max)) +
          (used === null || name === "cpus"
            ? ""
            : ` ${TEXT.used(amount(used))}`)
      }
      busy={field.pending}
    >
      {(ids) => (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (field.dirty && !field.pending && !problem) save(field.text);
          }}
        >
          <div className="template-setting-row">
            <input
              {...ids}
              {...inputOf(setting)}
              inputMode={integer ? "numeric" : "decimal"}
              autoComplete="off"
              aria-invalid={problem !== null}
              value={text}
              onChange={(e) => {
                field.edit(e.target.value);
              }}
              onBlur={() => {
                // The note below stays until the person reverts.
                if (!stays) field.leave();
              }}
            />
            {field.dirty || stays ? (
              <button
                type="button"
                className="ghost icon-only"
                aria-label={`Revert ${label}`}
                title="Revert"
                disabled={field.pending}
                onClick={field.revert}
              >
                <Icon name="revert" size={15} />
              </button>
            ) : null}
            <button
              type="submit"
              className={field.dirty ? "primary" : undefined}
              aria-label={`Save ${label}`}
              disabled={!field.dirty || field.pending || problem !== null}
              aria-busy={field.pending}
            >
              Save
            </button>
          </div>
          <p className="meta machine-limit-said" role="status">
            {field.pending
              ? "Saving…"
              : field.changed
                ? TEMPLATE_TEXT.changed(field.saved)
                : field.done
                  ? applying
                    ? TEXT.applying(live === null ? null : amount(live))
                    : "Saved"
                  : ""}
          </p>
          {tooLow ? (
            <p className="warning machine-limit-said" role="alert">
              {TEXT.tooLow[name](amount(used))}
            </p>
          ) : null}
          {stays ? (
            <p className="meta machine-limit-said">
              {TEXT.stays(
                amount(now),
                amount(next),
                numberProblem(setting, shown) === null,
              )}
            </p>
          ) : live === null && !unknown && !applying ? (
            <p className="meta machine-limit-said">{TEXT.none}</p>
          ) : !field.typed && now !== wanted ? (
            <div className="meta machine-limit-said machine-limit-live">
              {field.saved
                ? TEXT.differs(amount(now), amount(wanted))
                : TEXT.differsFromSetting(amount(now), amount(wanted))}{" "}
              {numberProblem(setting, shown) ? null : (
                <button
                  type="button"
                  disabled={field.pending || old}
                  onClick={() => {
                    save(shown);
                  }}
                >
                  {TEXT.keep(amount(now))}
                </button>
              )}
            </div>
          ) : null}
          <ErrorMessage error={field.error} labels={NEW_MACHINE_FIELD_LABELS} />
        </form>
      )}
    </SettingRow>
  );
}
