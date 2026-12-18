import type { ScopedSettings } from "../../../api/types";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { has } from "../model";
import { NumberParts, PlainNumber, SettingCard } from "../parts";
import { Diagnostics } from "../Diagnostics";
import { RadioStore } from "../RadioStore";

const GUARD_PARTS = [
  ["min_available_mb", 0, 1000000],
  ["pressure_percent", 0, 100],
] as const;

/** General > System: the memory guard, the database, the radio store and
 * Troubleshooting. */
export function System({ data }: { data: ScopedSettings }) {
  return (
    <>
      {has(data, "sandbox_memory_guard") ? (
        <SettingCard title={SECTION.memoryGuard.title}>
          <NumberParts
            data={data}
            name="sandbox_memory_guard"
            parts={GUARD_PARTS}
          />
        </SettingCard>
      ) : null}
      {has(data, "database_warning_mb") ? (
        <SettingCard
          title={SECTION.database.title}
          help={SECTION.database.intro}
        >
          <PlainNumber data={data} name="database_warning_mb" min={0} />
        </SettingCard>
      ) : null}
      <RadioStore />
      <Diagnostics>
        <PlainNumber
          data={data}
          name="stall_threshold_ms"
          min={500}
          max={60000}
        />
      </Diagnostics>
    </>
  );
}
