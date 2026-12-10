import { useState } from "react";
import { FormSection } from "../../../components/defaults";
import { Field } from "../../../components/fields";
import { fieldProps, helpId } from "../../../components/helpProps";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import {
  type CodeRetention,
  type PipelineRetention,
  type ScopedSettings,
} from "../../../api/types";
import { has, numberText, text } from "../model";
import { usePatch } from "../usePatch";
import { SettingsError } from "../SettingsForm";

/** One retention setting: its name, its fields with their bounds, and the
 * text of its section. */
interface RetentionSpec {
  name: "code_retention" | "pipeline_retention";
  fields: readonly [string, number, number][];
  section: { title: string; intro: string };
}

const RETENTION_SPECS: readonly RetentionSpec[] = [
  {
    // TASK-66.16: the audit and trace rows of code agents.
    name: "code_retention",
    fields: [
      ["audit_read_days", 1, 3660],
      ["audit_reads_per_agent", 1000, 100000000],
      ["turn_days", 2, 3660],
      ["turns_per_agent", 100, 10000000],
      ["trace_days", 1, 3660],
      ["shadow_write_days", 2, 3660],
    ] satisfies readonly [keyof CodeRetention, number, number][],
    section: SECTION.retention,
  },
  {
    // TASK-219: the turns of pipeline agents.
    name: "pipeline_retention",
    fields: [
      ["turn_days", 1, 3660],
      ["turns_per_agent", 10, 10000000],
    ] satisfies readonly [keyof PipelineRetention, number, number][],
    section: SECTION.pipelineRetention,
  },
];
/** The retention setting of the agent type (TASK-66.16, TASK-219). Each empty
 * field keeps its built-in default. */
export function RetentionSettings({ data }: { data: ScopedSettings }) {
  const spec = RETENTION_SPECS.find((s) => has(data, s.name));
  return spec ? <RetentionForm data={data} spec={spec} /> : null;
}

function RetentionForm({
  data,
  spec,
}: {
  data: ScopedSettings;
  spec: RetentionSpec;
}) {
  const patch = usePatch();
  const stored = data.settings[spec.name] as Record<
    string,
    number | null
  > | null;
  const defaults = data.defaults[spec.name] as Record<string, number> | null;
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      spec.fields.map(([name]) => [name, numberText(stored?.[name] ?? null)]),
    ),
  );
  const paths = spec.fields.map(([name]) => `${spec.name}.${name}`);
  const save = () => {
    const entered = spec.fields.map(([name]) => values[name]?.trim() ?? "");
    // Each empty field is null: the built-in default applies.
    const next = entered.every((v) => v === "")
      ? null
      : Object.fromEntries(
          spec.fields.map(([name], i) => [
            name,
            entered[i] ? Number(entered[i]) : null,
          ]),
        );
    patch.mutate({ [spec.name]: next });
  };
  return (
    <FormSection
      legend={spec.section.title}
      help={spec.section.intro}
      paths={paths}
    >
      {spec.fields.map(([name, min, max]) => {
        const path = `${spec.name}.${name}`;
        return (
          <Field key={name} path={path} {...fieldProps(text(path))}>
            <input
              id={path}
              aria-describedby={helpId(path)}
              type="number"
              min={min}
              max={max}
              step="1"
              placeholder={String(defaults?.[name] ?? "")}
              value={values[name] ?? ""}
              onChange={(e) => {
                const value = e.target.value;
                setValues((old) => ({ ...old, [name]: value }));
              }}
            />
          </Field>
        );
      })}
      <SettingsError error={patch.error} />
      <button
        type="button"
        className="primary"
        disabled={patch.isPending}
        aria-busy={patch.isPending}
        onClick={save}
      >
        Save retention
      </button>
    </FormSection>
  );
}
