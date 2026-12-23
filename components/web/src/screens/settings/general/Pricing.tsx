import { useState } from "react";
import type {
  CacheLifetime,
  PriceOverride,
  ScopedSettings,
} from "../../../api/types";
import { sameValue } from "../../../components/defaultsContext";
import { Toggletip } from "../../../components/Explain";
import { helpContent, helpId } from "../../../components/helpProps";
import { Icon } from "../../../components/ui";
import { NOTES, SETTINGS_SECTIONS as SECTION } from "../../../help";
import { text } from "../model";
import { HiddenHelp, SettingCard } from "../parts";
import { usePatch } from "../usePatch";
import { ModelLabels } from "./ModelLabels";

interface PriceRow {
  id: number;
  key: string;
  input: string;
  output: string;
  cache_read: string;
  cache_write: string;
  /** "12h=5, 30m=2.5": cache-write rates for single lifetimes. */
  cache_write_lifetimes: string;
  /** The row shows its inputs. A stored row shows text until Edit. */
  open: boolean;
}

const RATE_FIELDS = [
  ["input", "Input"],
  ["output", "Output"],
  ["cache_read", "Cache read"],
  ["cache_write", "Cache write"],
] as const;

function lifetimeRatesText(
  rates: Partial<Record<CacheLifetime, number>> | null | undefined,
): string {
  return Object.entries(rates ?? {})
    .map(([lifetime, rate]) => `${lifetime}=${String(rate)}`)
    .join(", ");
}

function lifetimeRates(value: string): Partial<Record<CacheLifetime, number>> {
  const result: Partial<Record<CacheLifetime, number>> = {};
  for (const part of value.split(",")) {
    const [lifetime, rate] = part.split("=").map((s) => s.trim());
    if (lifetime && rate) result[lifetime as CacheLifetime] = Number(rate);
  }
  return result;
}

/** True when each part of the text is `<lifetime>=<rate>`. */
function validLifetimes(value: string): boolean {
  return value
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean)
    .every((part) => {
      const [lifetime, rate, ...rest] = part.split("=").map((s) => s.trim());
      return (
        Boolean(lifetime && rate) &&
        rest.length === 0 &&
        Number.isFinite(Number(rate))
      );
    });
}

/** Why the rows cannot be saved, or undefined. A row with no text is not a
 * problem: the save leaves it out. */
function rowsProblem(rows: PriceRow[]): string | undefined {
  const keys = rows.map((r) => r.key.trim());
  for (const [index, row] of rows.entries()) {
    const key = row.key.trim();
    const rates =
      RATE_FIELDS.some(([field]) => row[field]) ||
      row.cache_write_lifetimes.trim();
    if (!key && rates) return NOTES.rowNoModel(String(index + 1));
    if (key && keys.indexOf(key) !== index) return NOTES.rowSameModel(key);
    if (!validLifetimes(row.cache_write_lifetimes))
      return NOTES.rowLifetime(String(index + 1));
  }
  return undefined;
}

function toRows(overrides: Record<string, PriceOverride> | null): PriceRow[] {
  return Object.entries(overrides ?? {}).map(([key, p], id) => ({
    id,
    key,
    input: String(p.input),
    output: p.output === undefined ? "" : String(p.output),
    cache_read: p.cache_read == null ? "" : String(p.cache_read),
    cache_write: p.cache_write == null ? "" : String(p.cache_write),
    cache_write_lifetimes: lifetimeRatesText(p.cache_write_lifetimes),
    open: false,
  }));
}

/** The stored value of the rows: null when no row has a key. */
function fromRows(rows: PriceRow[]): Record<string, PriceOverride> | null {
  const result: Record<string, PriceOverride> = {};
  for (const row of rows) {
    if (!row.key.trim()) continue;
    const price: PriceOverride = { input: Number(row.input || "0") };
    if (row.output) price.output = Number(row.output);
    if (row.cache_read) price.cache_read = Number(row.cache_read);
    if (row.cache_write) price.cache_write = Number(row.cache_write);
    const lifetimes = lifetimeRates(row.cache_write_lifetimes);
    if (Object.keys(lifetimes).length > 0)
      price.cache_write_lifetimes = lifetimes;
    result[row.key.trim()] = price;
  }
  return Object.keys(result).length > 0 ? result : null;
}

/** The read form of the lifetime rates: "5m 18.75 · 1h 30". */
function lifetimesView(value: string): string {
  return value
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean)
    .map((part) => part.replace(/\s*=\s*/, " "))
    .join(" · ");
}

/** True when the row holds no text. */
function emptyRow(row: PriceRow): boolean {
  return (
    !row.key.trim() &&
    RATE_FIELDS.every(([field]) => !row[field]) &&
    !row.cache_write_lifetimes.trim()
  );
}

/** General > Pricing: the price overrides and the model labels. */
export function Pricing({ data }: { data: ScopedSettings }) {
  return (
    <>
      <Prices
        key={JSON.stringify([
          data.settings.price_overrides,
          data.settings.genai_prices_auto_update,
        ])}
        data={data}
      />
      <ModelLabels
        key={JSON.stringify(data.settings.model_labels ?? null)}
        data={data}
      />
    </>
  );
}

function Prices({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const [rows, setRows] = useState<PriceRow[]>(() =>
    toRows(data.settings.price_overrides),
  );
  const storedAuto =
    data.settings.genai_prices_auto_update ??
    data.defaults.genai_prices_auto_update ??
    false;
  const [auto, setAuto] = useState(storedAuto);
  const update = (id: number, change: Partial<PriceRow>) => {
    setRows(rows.map((r) => (r.id === id ? { ...r, ...change } : r)));
  };
  // Compare with the stored value in the form of the rows, so that a row
  // with no change is not a change.
  const before = fromRows(toRows(data.settings.price_overrides));
  const after = fromRows(rows);
  const pricesChanged = !sameValue(before, after);
  const help = text("price_overrides");
  const autoText = text("genai_prices_auto_update");
  const describedBy = helpId("price_overrides");
  const removeButton = (row: PriceRow, index: number) => (
    <button
      type="button"
      className="icon-button"
      aria-label={`Remove the override for ${row.key || `row ${index + 1}`}`}
      title="Remove"
      onClick={() => {
        setRows(rows.filter((r) => r.id !== row.id));
      }}
    >
      <Icon name="trash" size={15} />
    </button>
  );
  return (
    <SettingCard
      title={SECTION.prices.title}
      help={
        <>
          {SECTION.prices.intro} {helpContent(help)}
        </>
      }
      save={{
        dirty: pricesChanged || auto !== storedAuto,
        blocked: rowsProblem(rows),
        busy: patch.isPending,
        error: patch.error,
        onSave: () => {
          patch.mutate({
            ...(pricesChanged ? { price_overrides: after } : {}),
            ...(auto !== storedAuto ? { genai_prices_auto_update: auto } : {}),
          });
        },
      }}
    >
      <div className="setting-table">
        <table className="data price-table" data-path="price_overrides">
          <thead>
            <tr>
              <th>Model</th>
              {RATE_FIELDS.map(([field, label]) => (
                <th key={field} className="num">
                  {label}
                </th>
              ))}
              <th>By lifetime</th>
              <th>
                <span className="visually-hidden">Remove</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={7} className="muted">
                  No overrides.
                </td>
              </tr>
            ) : null}
            {rows.map((row, index) =>
              row.open ? (
                <tr key={row.id} className="price-open">
                  <td className="col-model" data-label="Model">
                    <input
                      aria-label={`Model ${index + 1}`}
                      aria-describedby={describedBy}
                      placeholder="openai:gpt-6"
                      className="mono"
                      autoFocus
                      value={row.key}
                      onChange={(e) => {
                        update(row.id, { key: e.target.value });
                      }}
                    />
                  </td>
                  {RATE_FIELDS.map(([field, label]) => (
                    <td key={field} className="num" data-label={label}>
                      <input
                        type="number"
                        min={0}
                        step="any"
                        aria-label={`${label} ${index + 1}`}
                        aria-describedby={describedBy}
                        value={row[field]}
                        onChange={(e) => {
                          update(row.id, { [field]: e.target.value });
                        }}
                      />
                    </td>
                  ))}
                  <td data-label="By lifetime">
                    <input
                      aria-label={`By lifetime ${index + 1}`}
                      aria-describedby={describedBy}
                      placeholder="12h=5"
                      value={row.cache_write_lifetimes}
                      onChange={(e) => {
                        update(row.id, {
                          cache_write_lifetimes: e.target.value,
                        });
                      }}
                    />
                  </td>
                  <td className="col-remove">
                    <span className="price-actions">
                      <button
                        type="button"
                        className="icon-button"
                        aria-label={`Close the override for ${row.key || `row ${index + 1}`}`}
                        title="Done"
                        onClick={() => {
                          if (emptyRow(row))
                            setRows(rows.filter((r) => r.id !== row.id));
                          else update(row.id, { open: false });
                        }}
                      >
                        <Icon name="check" size={15} />
                      </button>
                      {removeButton(row, index)}
                    </span>
                  </td>
                </tr>
              ) : (
                <tr key={row.id}>
                  <td className="col-model" data-label="Model">
                    <code>{row.key}</code>
                  </td>
                  {RATE_FIELDS.map(([field, label]) => (
                    <td key={field} className="num" data-label={label}>
                      {row[field] ? (
                        <span className="price-rate">{row[field]}</span>
                      ) : (
                        <span className="muted">–</span>
                      )}
                    </td>
                  ))}
                  <td className="price-lifetimes" data-label="By lifetime">
                    {row.cache_write_lifetimes.trim() ? (
                      lifetimesView(row.cache_write_lifetimes)
                    ) : (
                      <span className="muted">–</span>
                    )}
                  </td>
                  <td className="col-remove">
                    <span className="price-actions">
                      <button
                        type="button"
                        className="icon-button"
                        aria-label={`Change the override for ${row.key}`}
                        aria-describedby={describedBy}
                        title="Change"
                        onClick={() => {
                          update(row.id, { open: true });
                        }}
                      >
                        <Icon name="edit" size={15} />
                      </button>
                      {removeButton(row, index)}
                    </span>
                  </td>
                </tr>
              ),
            )}
          </tbody>
        </table>
        <div className="setting-table-foot">
          <span>USD per million tokens</span>
          <button
            type="button"
            onClick={() => {
              setRows([
                ...rows,
                {
                  id: Math.max(-1, ...rows.map((r) => r.id)) + 1,
                  key: "",
                  input: "",
                  output: "",
                  cache_read: "",
                  cache_write: "",
                  cache_write_lifetimes: "",
                  open: true,
                },
              ]);
            }}
          >
            <Icon name="plus" size={14} />
            Add override
          </button>
        </div>
      </div>
      <HiddenHelp path="price_overrides" defaultText="no overrides" />
      <div className="setting-check">
        <label className="checkbox">
          <input
            id="genai_prices_auto_update"
            type="checkbox"
            aria-describedby={helpId("genai_prices_auto_update")}
            checked={auto}
            onChange={(e) => {
              setAuto(e.target.checked);
            }}
          />
          {autoText.label}
        </label>
        <Toggletip name={autoText.label}>{helpContent(autoText)}</Toggletip>
        <HiddenHelp
          path="genai_prices_auto_update"
          defaultText={data.defaults.genai_prices_auto_update ? "on" : "off"}
        />
      </div>
    </SettingCard>
  );
}
