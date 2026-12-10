import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../../../api/client";
import { keys, sandboxQuery } from "../../../api/queries";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { FormSection } from "../../../components/defaults";
import { Field } from "../../../components/fields";
import { fieldProps, helpId } from "../../../components/helpProps";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { type SandboxLimits, type ScopedSettings } from "../../../api/types";
import { has, inScope, numberText, text } from "../model";
import { usePatch } from "../usePatch";
import { SettingsError } from "../SettingsForm";

const SANDBOX_LIMITS: readonly [keyof SandboxLimits, number, number][] = [
  ["cpu_seconds", 1, 600],
  ["wall_seconds", 1, 600],
  ["memory_mb", 256, 8192],
  ["processes", 1, 1024],
  ["run_memory_mb", 256, 32768],
  ["output_kb", 1, 1024],
  ["runs_per_turn", 1, 10000],
];

/** The result of the start-up probe of the sandbox, with a new probe. */
function SandboxStatusView() {
  const client = useQueryClient();
  const status = useQuery(sandboxQuery());
  const probe = useMutation({
    mutationFn: api.probeSandbox,
    onSuccess: (data) => {
      client.setQueryData(keys.sandbox, data);
    },
  });
  const data = status.data;
  return (
    <div className="sandbox-status">
      <p role="status" aria-label="Sandbox status">
        {data
          ? data.available
            ? `The sandbox works (${data.mode === "isolated_uid" ? "one user per workspace" : "same user as the app"}).`
            : `The sandbox does not work on this system: ${data.reason ?? "unknown reason"}. Agents with the sandbox tool group get this message when they call sandbox.run.`
          : status.isPending
            ? "Checking the sandbox."
            : "The sandbox status is not available."}
        {data?.checked_at ? ` Checked ${data.checked_at}.` : ""}
      </p>
      <ErrorMessage error={probe.error} />
      <button
        type="button"
        disabled={probe.isPending}
        aria-busy={probe.isPending}
        onClick={() => {
          probe.mutate();
        }}
      >
        Check the sandbox again
      </button>
    </div>
  );
}

export function SandboxSettings({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const stored = data.settings.sandbox_limits;
  const defaults = data.defaults.sandbox_limits;
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      SANDBOX_LIMITS.map(([name]) => [
        name,
        numberText(stored?.[name] ?? null),
      ]),
    ),
  );
  const [disk, setDisk] = useState(
    numberText(data.settings.sandbox_min_free_disk_mb),
  );
  const [ruleCases, setRuleCases] = useState(
    numberText(data.settings.rule_backtest_cases),
  );
  const [ruleSeconds, setRuleSeconds] = useState(
    numberText(data.settings.rule_backtest_seconds),
  );
  const save = () => {
    const entered = SANDBOX_LIMITS.map(([name]) => values[name]?.trim() ?? "");
    // A full object: an empty field takes the default value.
    const next = entered.every((v) => v === "")
      ? null
      : (Object.fromEntries(
          SANDBOX_LIMITS.map(([name], i) => [
            name,
            entered[i] ? Number(entered[i]) : (defaults?.[name] ?? null),
          ]),
        ) as unknown as SandboxLimits<number | null>);
    patch.mutate({
      sandbox_limits: next,
      sandbox_min_free_disk_mb: disk.trim() ? Number(disk) : null,
      rule_backtest_cases: ruleCases.trim() ? Number(ruleCases) : null,
      rule_backtest_seconds: ruleSeconds.trim() ? Number(ruleSeconds) : null,
    });
  };
  const paths = inScope(data, [
    ...SANDBOX_LIMITS.map(([name]) => `sandbox_limits.${name}`),
    "sandbox_min_free_disk_mb",
    "rule_backtest_cases",
    "rule_backtest_seconds",
  ]);
  if (!paths.length) return null;
  const backtest = (
    [
      ["rule_backtest_cases", 1, 1000, ruleCases, setRuleCases],
      ["rule_backtest_seconds", 10, 3600, ruleSeconds, setRuleSeconds],
    ] as const
  ).filter(([path]) => has(data, path));
  return (
    <FormSection
      legend={SECTION.sandbox.title}
      help={SECTION.sandbox.intro}
      paths={paths}
    >
      <SandboxStatusView />
      {(has(data, "sandbox_limits") ? SANDBOX_LIMITS : []).map(
        ([name, min, max]) => {
          const path = `sandbox_limits.${name}`;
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
        },
      )}
      {has(data, "sandbox_min_free_disk_mb") ? (
        <Field
          path="sandbox_min_free_disk_mb"
          {...fieldProps(text("sandbox_min_free_disk_mb"))}
        >
          <input
            id="sandbox_min_free_disk_mb"
            aria-describedby={helpId("sandbox_min_free_disk_mb")}
            type="number"
            min={100}
            max={1000000}
            step="1"
            placeholder={String(data.defaults.sandbox_min_free_disk_mb ?? "")}
            value={disk}
            onChange={(e) => {
              setDisk(e.target.value);
            }}
          />
        </Field>
      ) : null}
      {backtest.map(([path, min, max, value, setValue]) => (
        <Field key={path} path={path} {...fieldProps(text(path))}>
          <input
            id={path}
            aria-describedby={helpId(path)}
            type="number"
            min={min}
            max={max}
            step="1"
            placeholder={String(data.defaults[path] ?? "")}
            value={value}
            onChange={(e) => {
              setValue(e.target.value);
            }}
          />
        </Field>
      ))}
      <SettingsError error={patch.error} />
      <button
        type="button"
        className="primary"
        disabled={patch.isPending}
        aria-busy={patch.isPending}
        onClick={save}
      >
        Save sandbox limits
      </button>
    </FormSection>
  );
}
