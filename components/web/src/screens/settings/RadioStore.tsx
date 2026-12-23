import { useQuery } from "@tanstack/react-query";
import { diagnosticsQuery } from "../../api/queries";
import type { RadioStatus } from "../../api/types";
import { formatDate } from "../../components/dateTime";
import { ErrorMessage } from "../../components/ErrorMessage";
import { formatBytes } from "../../components/format";
import { TableWrap } from "../../components/ui/TableWrap";
import { SETTINGS_SECTIONS } from "../../help";
import { SettingCard } from "./parts";

const SECTION = SETTINGS_SECTIONS.radioStore;
const MB = 1024 * 1024;

function when(seconds: number | null | undefined): string {
  return seconds == null ? "none" : formatDate(seconds * 1000);
}

function count(value: number | null | undefined): string {
  return value == null ? "–" : value.toLocaleString();
}

/** The rows of the status table: a label and a value. */
function rows(radio: RadioStatus): [string, string][] {
  const counts = radio.counts;
  if (!counts) return [];
  const store = counts.store;
  const keep = counts.retention;
  const cap = keep.disk_cap_mb * MB;
  return [
    [
      "Size",
      `${formatBytes(store.used_bytes ?? 0)} of ${formatBytes(cap)} (file ${formatBytes(store.file_bytes ?? 0)})`,
    ],
    ["Records a second", (store.records_per_second ?? 0).toLocaleString()],
    [
      "Records since the start",
      `${count(counts.records)} (dropped ${count(counts.dropped)})`,
    ],
    ["Devices", `${count(store.devices)} (present ${count(store.present)})`],
    ["Raw records kept", `${String(keep.raw_window_minutes)} min`],
    ["Minute figures kept", `${String(keep.long_window_days)} days`],
    ["Oldest raw record", when(store.oldest_raw_at)],
    ["Oldest minute figure", when(store.oldest_minute_at)],
    ["Memory cap", formatBytes(keep.memory_cap_mb * MB)],
  ];
}

/** General > System: the status of the radio store (TASK-254.2). The
 * values come from the radio options of the app, so the card has no
 * fields. */
export function RadioStore() {
  const status = useQuery(diagnosticsQuery());
  const radio = status.data?.radio ?? null;
  const store = radio?.counts?.store;
  return (
    <SettingCard title={SECTION.title} help={SECTION.intro}>
      <ErrorMessage error={status.error} />
      {status.data && !radio?.counts ? (
        <p>The radio store does not run.</p>
      ) : null}
      {radio?.counts?.error ? (
        <p role="alert">The radio store could not open: {radio.counts.error}</p>
      ) : null}
      {radio?.counts && !radio.counts.error ? (
        <>
          <p role="status" aria-label="Radio tap">
            {radio.settings.bluetooth.enabled
              ? "The Bluetooth tap is on."
              : "The Bluetooth tap is off."}
            {store?.last_cap_at != null
              ? ` The disk cap deleted old data, last at ${when(store.last_cap_at)}.`
              : ""}
          </p>
          <TableWrap>
            <table className="data" aria-label="Radio store">
              <tbody>
                {rows(radio).map(([label, value]) => (
                  <tr key={label}>
                    <th scope="row">{label}</th>
                    <td>{value}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        </>
      ) : null}
    </SettingCard>
  );
}
