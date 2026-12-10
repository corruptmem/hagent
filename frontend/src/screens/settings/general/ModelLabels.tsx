import { useState } from "react";
import type { ModelLabel, ModelTier, ScopedSettings } from "../../../api/types";
import { sameValue } from "../../../components/defaultsContext";
import { helpContent, helpId } from "../../../components/helpProps";
import { Icon } from "../../../components/ui";
import { NOTES, SETTINGS_SECTIONS as SECTION } from "../../../help";
import { has, text } from "../model";
import { HiddenHelp, SettingCard } from "../parts";
import { usePatch } from "../usePatch";

const TIERS: readonly ModelTier[] = ["light", "standard", "heavy"];
const MAX_NOTE = 200;

/** One row of the model label table (TASK-223). */
interface LabelRow {
  key: string;
  tier: ModelTier | "";
  note: string;
}

function labelRow(key: string, label: ModelLabel): LabelRow {
  return { key, tier: label.tier ?? "", note: label.note ?? "" };
}

/** The stored value of the rows: null when no row has a key. */
function labelsValue(rows: LabelRow[]): Record<string, ModelLabel> | null {
  const out: Record<string, ModelLabel> = {};
  for (const row of rows) {
    const key = row.key.trim();
    if (!key) continue;
    out[key] = { tier: row.tier || null, note: row.note.trim() || null };
  }
  return Object.keys(out).length ? out : null;
}

/** Why the rows cannot be saved, or undefined. A row with no text is not a
 * problem: the save leaves it out. */
function rowsProblem(rows: LabelRow[]): string | undefined {
  const keys = rows.map((r) => r.key.trim());
  for (const [index, row] of rows.entries()) {
    const key = row.key.trim();
    const label = row.tier || row.note.trim();
    if (!key && label) return NOTES.rowNoModel(String(index + 1));
    if (key && !label) return NOTES.rowNoLabel(String(index + 1));
    // Each model has one label.
    if (key && keys.indexOf(key) !== index) return NOTES.rowSameModel(key);
  }
  return undefined;
}

/** The operator tier and note of each model (TASK-223). The suggestions
 * (the job model defaults) are not stored: a button adds one as a row. */
export function ModelLabels({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const initial = () =>
    Object.entries(data.settings.model_labels ?? {}).map(([key, label]) =>
      labelRow(key, label),
    );
  const [rows, setRows] = useState<LabelRow[]>(initial);
  if (!has(data, "model_labels")) return null;
  const update = (index: number, change: Partial<LabelRow>) => {
    setRows(rows.map((r, i) => (i === index ? { ...r, ...change } : r)));
  };
  const suggested = Object.entries(data.model_label_suggestions).filter(
    ([key]) => !rows.some((r) => r.key.trim() === key),
  );
  const describedBy = helpId("model_labels");
  const value = labelsValue(rows);
  return (
    <SettingCard
      title={SECTION.modelLabels.title}
      help={
        <>
          {SECTION.modelLabels.intro} {helpContent(text("model_labels"))}
        </>
      }
      save={{
        dirty: !sameValue(value, labelsValue(initial())),
        blocked: rowsProblem(rows),
        busy: patch.isPending,
        error: patch.error,
        onSave: () => {
          patch.mutate({ model_labels: value });
        },
      }}
    >
      <div className="setting-table">
        <table className="data label-table" data-path="model_labels">
          <thead>
            <tr>
              <th>Model</th>
              <th>Tier</th>
              <th>Note</th>
              <th>
                <span className="visually-hidden">Remove</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={4} className="muted">
                  No labels.
                </td>
              </tr>
            ) : null}
            {rows.map((row, index) => (
              <tr key={index}>
                <td className="col-model" data-label="Model">
                  <input
                    aria-label={`Model key ${String(index + 1)}`}
                    aria-describedby={describedBy}
                    placeholder="openai:gpt-6-luna"
                    className="mono"
                    value={row.key}
                    onChange={(e) => {
                      update(index, { key: e.target.value });
                    }}
                  />
                </td>
                <td data-label="Tier">
                  <select
                    aria-label={`Tier ${String(index + 1)}`}
                    aria-describedby={describedBy}
                    value={row.tier}
                    onChange={(e) => {
                      update(index, {
                        tier: e.target.value as LabelRow["tier"],
                      });
                    }}
                  >
                    <option value="">No tier</option>
                    {TIERS.map((tier) => (
                      <option key={tier} value={tier}>
                        {tier}
                      </option>
                    ))}
                  </select>
                </td>
                <td className="col-note" data-label="Note">
                  <input
                    aria-label={`Note ${String(index + 1)}`}
                    aria-describedby={describedBy}
                    maxLength={MAX_NOTE}
                    value={row.note}
                    onChange={(e) => {
                      update(index, { note: e.target.value });
                    }}
                  />
                </td>
                <td className="col-remove">
                  <button
                    type="button"
                    className="icon-button"
                    aria-label={`Remove the label of ${row.key || `row ${String(index + 1)}`}`}
                    title="Remove"
                    onClick={() => {
                      setRows(rows.filter((_, i) => i !== index));
                    }}
                  >
                    <Icon name="trash" size={15} />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="setting-table-foot">
          <span />
          <button
            type="button"
            onClick={() => {
              setRows([...rows, { key: "", tier: "", note: "" }]);
            }}
          >
            <Icon name="plus" size={14} />
            Add label
          </button>
        </div>
      </div>
      <HiddenHelp path="model_labels" defaultText="no labels" />
      {suggested.length ? (
        <div className="actions" role="group" aria-label="Suggested labels">
          {suggested.map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => {
                setRows([...rows, labelRow(key, label)]);
              }}
            >
              Add suggestion: {key}
              {label.tier ? ` (${label.tier})` : ""}
            </button>
          ))}
        </div>
      ) : null}
    </SettingCard>
  );
}
