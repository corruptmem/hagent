import type { ScopedSettings } from "../../../api/types";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { has } from "../model";
import { PlainNumber, SettingCard } from "../parts";
import { Diagnostics } from "../Diagnostics";
import { RadioStore } from "../RadioStore";
import { Integration } from "./Integration";

/** General > System: the integration, the database, the radio store
 * and Troubleshooting. */
export function System({ data }: { data: ScopedSettings }) {
  return (
    <>
      <Integration data={data} />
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
