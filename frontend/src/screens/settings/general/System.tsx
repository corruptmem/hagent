import type { SandboxMemoryGuard, ScopedSettings } from "../../../api/types";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { has } from "../model";
import { NumberSetting, SettingCard } from "../parts";
import { Diagnostics } from "../Diagnostics";

type GuardField = keyof SandboxMemoryGuard;
/** An empty field is null: its default applies. */
type StoredGuard = SandboxMemoryGuard<number | null>;

const GUARD_FIELDS: readonly [GuardField, number][] = [
  ["min_available_mb", 1000000],
  ["pressure_percent", 100],
];

/** The guard with one new value. The other field keeps its stored value.
 * With no field set, the whole setting is null: the default. */
function withField(
  stored: StoredGuard | null | undefined,
  field: GuardField,
  value: number | null,
): StoredGuard | null {
  const next: StoredGuard = {
    min_available_mb: stored?.min_available_mb ?? null,
    pressure_percent: stored?.pressure_percent ?? null,
    [field]: value,
  };
  return Object.values(next).every((v) => v === null) ? null : next;
}

/** General > System: the memory guard, the database and Troubleshooting. */
export function System({ data }: { data: ScopedSettings }) {
  const guard = data.settings.sandbox_memory_guard;
  return (
    <>
      {has(data, "sandbox_memory_guard") ? (
        <SettingCard title={SECTION.memoryGuard.title}>
          {GUARD_FIELDS.map(([field, max]) => (
            <NumberSetting
              key={field}
              path={`sandbox_memory_guard.${field}`}
              stored={guard?.[field] ?? null}
              defaultValue={data.defaults.sandbox_memory_guard?.[field] ?? null}
              change={(value) => (stored) => ({
                sandbox_memory_guard: withField(
                  stored.sandbox_memory_guard,
                  field,
                  value,
                ),
              })}
              min={0}
              max={max}
            />
          ))}
        </SettingCard>
      ) : null}
      {has(data, "database_warning_mb") ? (
        <SettingCard title={SECTION.database.title}>
          <NumberSetting
            path="database_warning_mb"
            stored={data.settings.database_warning_mb ?? null}
            defaultValue={data.defaults.database_warning_mb ?? null}
            change={(database_warning_mb) => ({ database_warning_mb })}
            min={0}
          />
        </SettingCard>
      ) : null}
      <Diagnostics>
        {has(data, "stall_threshold_ms") ? (
          <NumberSetting
            path="stall_threshold_ms"
            stored={data.settings.stall_threshold_ms ?? null}
            defaultValue={data.defaults.stall_threshold_ms ?? null}
            change={(stall_threshold_ms) => ({ stall_threshold_ms })}
            min={500}
            max={60000}
          />
        ) : null}
      </Diagnostics>
    </>
  );
}
