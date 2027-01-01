import { visible } from "../plainText";
import { safeUrl } from "../markdownText";
import type { Tone } from "../ui";

import { components, HAGENT_CATALOG_ID, functions } from "./definitions";
/** Maximum serialized UTF-8 byte size of one A2UI panel payload (128 KiB). */
export const MAX_PANEL_BYTES = 128 * 1024;
/** Maximum serialized UTF-8 byte size of one outbound action (8 KiB). */
export const MAX_ACTION_BYTES = 8 * 1024;
/** Maximum number of component definitions in one panel surface. */
export const MAX_COMPONENTS = 100;
/** Maximum number of items expanded by one template list. */
export const MAX_TEMPLATE_ITEMS = 100;
/** Maximum total drawn components across the expanded surface tree. */
export const MAX_DRAWN_COMPONENTS = 300;
/** Maximum total function calls across the expanded panel (counted per template item). */
export const MAX_PANEL_FUNCTION_CALLS = 1_000;
/** Maximum UTF-8 bytes for one string in the data model or component literal. */
export const MAX_DATA_STRING_BYTES = 8 * 1024;
/** Maximum characters of resolved text rendered by one Text component. */
export const MAX_RESOLVED_TEXT_CHARS = 6_000;
/** Maximum total resolved text characters across the whole expanded panel. */
export const MAX_PANEL_TEXT_CHARS = 20_000;
/** Maximum characters in one formatString template. */
export const MAX_FORMAT_TEMPLATE_CHARS = 500;
/** Maximum `${...}` placeholders in one formatString template. */
export const MAX_FORMAT_PLACEHOLDERS = 10;
/** Maximum options in one ChoicePicker component. */
export const MAX_CHOICE_OPTIONS = 50;
/** Maximum length of one array in the data model (covers charts up to 2,000 points). */
export const MAX_DATA_ARRAY_ITEMS = 2_000;
/** Maximum JSON nesting depth in panel data. */
export const MAX_DATA_DEPTH = 16;
/** Maximum total JSON values walked in panel data (covers 2,000-point charts). */
export const MAX_DATA_NODES = 12_000;
/** Maximum input points accepted by a LineChart before reduction. */
export const MAX_CHART_INPUT_POINTS = 2_000;
/** Maximum reduced points drawn in one LineChart SVG. */
export const MAX_CHART_POINTS = 200;
/** Maximum length of one text label inside a chart, link, or metric tile. */
export const MAX_LABEL_LENGTH = 200;

/**
 * Exact set of function names permitted in panel expressions and actions.
 * Logic functions (`and`, `or`, `not`) and `regex` are excluded; any call to
 * a function outside this set is refused before the A2UI processor runs.
 */
const allowedFunctions = new Set([...functions.map((f) => f.name), "openUrl"]);
const UTF8_ENCODER = new TextEncoder();

/** Return the true UTF-8 byte length of a string. */
export function utf8Bytes(text: string): number {
  return UTF8_ENCODER.encode(text).length;
}

export interface ChartPoint {
  position?: number;
  label: string;
  /** Numeric value, or null for a missing reading (renders a gap). */
  value: number | null;
}

const VALID_TONES = new Set<Tone>([
  "neutral",
  "info",
  "success",
  "warning",
  "error",
]);

/** Narrow an untrusted string to a known StatusChip tone, else neutral. */
export function safeTone(value: unknown): Tone {
  return typeof value === "string" && VALID_TONES.has(value as Tone)
    ? (value as Tone)
    : "neutral";
}

/**
 * Validate a URL from panel data before offering it to the user.
 * Only absolute `http:`, `https:`, and `mailto:` URLs without embedded
 * credentials pass. Control characters, spaces, `javascript:`, `data:`,
 * `file:`, relative paths, and `user:pass@host` URLs are rejected.
 */
export function parsePanelUrl(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (!safeUrl(trimmed)) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.username !== "" || parsed.password !== "") return null;
    return parsed.href;
  } catch {
    return null;
  }
}

/** Extract the host of an already-checked http(s) URL, or null for mailto. */
export function panelUrlHost(checkedUrl: string): string | null {
  try {
    const parsed = new URL(checkedUrl);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.host;
    }
    return null;
  } catch {
    return null;
  }
}

/**
 * Parse a chart reading strictly: accept only finite numbers or non-empty
 * numeric strings. `null`, `""`, `"unavailable"`, and non-finite values
 * return `null` so the chart draws a gap instead of zero.
 */
export function parseChartValue(raw: unknown): number | null {
  if (typeof raw === "number") {
    return Number.isFinite(raw) ? raw : null;
  }
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (trimmed.length === 0) return null;
    const num = Number(trimmed);
    return Number.isFinite(num) ? num : null;
  }
  return null;
}

/**
 * Reduce a long series (up to 2,000 points) to at most `maxPoints` points
 * while always preserving the first point, the last point, the last real
 * non-null point, the global lowest value, and the global highest value.
 */
export function reduceChartPoints(
  points: ChartPoint[],
  maxPoints = MAX_CHART_POINTS,
): ChartPoint[] {
  const n = points.length;
  if (n <= maxPoints) return points;

  const keep = new Set<number>([0, n - 1]);
  let minIdx = -1;
  let maxIdx = -1;
  let lastValidIdx = -1;
  let minVal = Infinity;
  let maxVal = -Infinity;

  for (let i = 0; i < n; i += 1) {
    const v = points[i]?.value ?? null;
    if (v === null) continue;
    lastValidIdx = i;
    if (v < minVal) {
      minVal = v;
      minIdx = i;
    }
    if (v > maxVal) {
      maxVal = v;
      maxIdx = i;
    }
  }
  if (minIdx >= 0) keep.add(minIdx);
  if (maxIdx >= 0) keep.add(maxIdx);
  if (lastValidIdx >= 0) keep.add(lastValidIdx);

  // Reserve room for bucket min/max pairs across the interior (indices 1..n-2).
  const remaining = Math.max(0, maxPoints - keep.size);
  const bucketCount = Math.floor(remaining / 2);
  if (bucketCount > 0 && n > 2) {
    const span = n - 2;
    for (let b = 0; b < bucketCount; b += 1) {
      const start = 1 + Math.floor((b * span) / bucketCount);
      const end = Math.max(
        start + 1,
        1 + Math.floor(((b + 1) * span) / bucketCount),
      );
      let bMinIdx = -1;
      let bMaxIdx = -1;
      let bMin = Infinity;
      let bMax = -Infinity;
      let nullIdx = -1;
      for (let i = start; i < end && i < n - 1; i += 1) {
        const v = points[i]?.value ?? null;
        if (v === null) {
          if (nullIdx < 0) nullIdx = i;
          continue;
        }
        if (v < bMin) {
          bMin = v;
          bMinIdx = i;
        }
        if (v > bMax) {
          bMax = v;
          bMaxIdx = i;
        }
      }
      if (bMinIdx >= 0) {
        keep.add(bMinIdx);
        if (bMaxIdx >= 0 && bMaxIdx !== bMinIdx) keep.add(bMaxIdx);
      } else if (nullIdx >= 0) {
        // Whole bucket is missing: keep a null point so the chart shows a gap.
        keep.add(nullIdx);
      }
    }
  }

  return Array.from(keep)
    .sort((a, b) => a - b)
    .map((idx) => points[idx])
    .filter((p): p is ChartPoint => p !== undefined);
}

/**
 * Parse untrusted chart points from an A2UI data binding. Accepts up to
 * 2,000 points (taking the latest 2,000 if longer), turns missing/invalid
 * values into `null` gaps, and reduces long series to <= 200 drawn points
 * keeping first, last, last valid, lowest, and highest.
 */
export function sanitizeChartPoints(raw: unknown): ChartPoint[] {
  if (!Array.isArray(raw)) return [];
  const bounded =
    raw.length > MAX_CHART_INPUT_POINTS
      ? raw.slice(-MAX_CHART_INPUT_POINTS)
      : raw;
  const parsed: ChartPoint[] = [];
  for (const [index, item] of bounded.entries()) {
    if (typeof item === "number" || item === null) {
      parsed.push({ label: String(index + 1), value: parseChartValue(item) });
      continue;
    }
    if (typeof item !== "object") continue;
    const record = item as Record<string, unknown>;
    const label =
      typeof record.label === "string"
        ? visible(record.label.slice(0, MAX_LABEL_LENGTH))
        : "";
    parsed.push({ label, value: parseChartValue(record.value) });
  }
  return reduceChartPoints(parsed, MAX_CHART_POINTS);
}

/** Check whether an outbound action fits inside `MAX_ACTION_BYTES` UTF-8 bytes. */
export function checkActionSize(payload: {
  name: string;
  surfaceId: string;
  sourceComponentId: string;
  context: Record<string, unknown>;
}): { ok: boolean; bytes: number } {
  try {
    const serialized = JSON.stringify(payload);
    const bytes = utf8Bytes(serialized);
    return { ok: bytes <= MAX_ACTION_BYTES, bytes };
  } catch {
    return { ok: false, bytes: Infinity };
  }
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

const UNSAFE_KEYS = new Set(["__proto__", "constructor", "prototype"]);

function decodePointerSegment(seg: string): string {
  return seg.replace(/~1/g, "/").replace(/~0/g, "~");
}

/**
 * Strict path rule: `"/"` is valid; any other path must be non-empty,
 * must not contain empty parts (`//`), must not end with `/`, and must not
 * reference prototype keys.
 */
export function isStrictPath(path: string): boolean {
  if (path === "/") return true;
  if (path.length === 0 || path.endsWith("/") || path.includes("//")) {
    return false;
  }
  const body = path.startsWith("/") ? path.slice(1) : path;
  if (body.length === 0) return false;
  for (const rawSeg of body.split("/")) {
    if (rawSeg.length === 0) return false;
    const seg = decodePointerSegment(rawSeg);
    if (UNSAFE_KEYS.has(seg)) return false;
  }
  return true;
}

/** Split a path into non-empty decoded segments (matching A2UI normalization). */
function pointerSegments(path: string): string[] {
  return path
    .split("/")
    .filter((seg) => seg.length > 0)
    .map(decodePointerSegment);
}

function resolvePointer(root: unknown, path: string): unknown {
  const segments = pointerSegments(path);
  let cur: unknown = root;
  for (const seg of segments) {
    if (UNSAFE_KEYS.has(seg)) return undefined;
    if (Array.isArray(cur)) {
      if (!/^(0|[1-9][0-9]{0,4})$/.test(seg)) return undefined;
      const idx = Number(seg);
      if (!Number.isInteger(idx) || idx < 0 || idx >= cur.length)
        return undefined;
      cur = cur[idx];
    } else if (isPlainRecord(cur)) {
      if (!Object.prototype.hasOwnProperty.call(cur, seg)) return undefined;
      cur = cur[seg];
    } else {
      return undefined;
    }
  }
  return cur;
}

function resolveInScope(
  dataModel: Record<string, unknown>,
  scopeData: unknown,
  path: string,
): unknown {
  if (path === "/") return dataModel;
  if (path.startsWith("/")) return resolvePointer(dataModel, path);
  if (path === ".") return scopeData;
  return resolvePointer(scopeData, path);
}

function coerceValueToStringLength(value: unknown): number {
  if (value === null || value === undefined) return 0;
  if (typeof value === "string") return value.length;
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value).length;
  }
  try {
    return JSON.stringify(value).length;
  } catch {
    return 0;
  }
}

function resolveFormatStringLength(
  tpl: string,
  dataModel: Record<string, unknown>,
  scopeData: unknown,
): number {
  // Count every path, including escaped placeholders, as the app does.
  let expanded = 0;
  const literal = tpl.replace(/\$\{([^{}]*)\}/g, (_, path: string) => {
    expanded += coerceValueToStringLength(
      resolveInScope(dataModel, scopeData, path.trim()),
    );
    return "";
  });
  return expanded + literal.length;
}

function resolveExprTextLength(
  expr: unknown,
  dataModel: Record<string, unknown>,
  scopeData: unknown,
  depth = 0,
): number {
  if (depth > MAX_DATA_DEPTH || expr === null || expr === undefined) return 0;
  if (typeof expr === "string") return expr.length;
  if (typeof expr === "number" || typeof expr === "boolean") {
    return String(expr).length;
  }
  if (!isPlainRecord(expr)) return 0;

  if ("@path" in expr || "path" in expr) {
    const path =
      typeof expr["@path"] === "string"
        ? expr["@path"]
        : typeof expr.path === "string"
          ? expr.path
          : null;
    if (path === null) return 0;
    return coerceValueToStringLength(
      resolveInScope(dataModel, scopeData, path),
    );
  }

  if ("@call" in expr || "call" in expr) {
    const fn =
      typeof expr["@call"] === "string"
        ? expr["@call"]
        : typeof expr.call === "string"
          ? expr.call
          : "";
    const args = isPlainRecord(expr.args) ? expr.args : {};
    if (fn === "formatString" && typeof args.value === "string") {
      return resolveFormatStringLength(args.value, dataModel, scopeData);
    }
    if (fn === "pluralize") {
      let maxLen = 0;
      for (const key of ["zero", "one", "two", "few", "many", "other"]) {
        if (key in args) {
          const branchLen = resolveExprTextLength(
            args[key],
            dataModel,
            scopeData,
            depth + 1,
          );
          if (branchLen > maxLen) maxLen = branchLen;
        }
      }
      return maxLen;
    }
    if (fn === "formatDate") {
      const fmtLen =
        "format" in args
          ? resolveExprTextLength(args.format, dataModel, scopeData, depth + 1)
          : 10;
      // TR35 tokens such as `EEEE` / `MMMM` can expand up to ~3x pattern length.
      return Math.max(32, fmtLen * 3);
    }
    if (fn === "formatCurrency" || fn === "formatNumber")
      return 64 + resolveExprTextLength(args.currency, dataModel, scopeData);
    return 10;
  }

  return 0;
}

// Count text by default, including new properties. Skip structural fields,
// non-text data and properties that have their own accounting below.
const nonText = new Set([
  "component",
  "id",
  "children",
  "child",
  "action",
  "options",
  "url",
  "variant",
  "weight",
  "axis",
  "direction",
  "align",
  "justify",
  "tone",
  "displayStyle",
  "min",
  "max",
  "steps",
  "target",
  "points",
]);

function isInput(comp: Obj) {
  return comp.component === "Slider" || comp.component === "ChoicePicker";
}

function componentResolvedTextChars(
  comp: Obj,
  data: Obj,
  scope: unknown,
): number {
  let total = 0;
  for (const [key, value] of Object.entries(comp)) {
    if (nonText.has(key) || (key === "value" && isInput(comp))) continue;
    total += resolveExprTextLength(value, data, scope);
  }
  if (comp.component === "Link" && !total)
    total += resolveExprTextLength(comp.url, data, scope);
  if (Array.isArray(comp.options)) {
    for (const option of comp.options) {
      const opt = object(option);
      total +=
        resolveExprTextLength(opt.label, data, scope) ||
        resolveExprTextLength(opt.value, data, scope);
    }
  }
  return total;
}

type Obj = Record<string, unknown>;

function requirePanel(ok: unknown): asserts ok {
  if (!ok) throw new Error("Invalid panel");
}

function object(value: unknown): Obj {
  requirePanel(isPlainRecord(value));
  return value;
}

function exact(value: unknown, keys: string[]): Obj {
  const obj = object(value);
  requirePanel(Object.keys(obj).every((k) => keys.includes(k)));
  return obj;
}

function inspect(value: unknown, depth = 0): number {
  requirePanel(depth <= MAX_DATA_DEPTH);
  if (typeof value === "string")
    requirePanel(utf8Bytes(value) <= MAX_DATA_STRING_BYTES);
  if (typeof value === "number")
    requirePanel(Math.abs(value) <= Number.MAX_SAFE_INTEGER);
  if (Array.isArray(value)) {
    requirePanel(value.length <= MAX_DATA_ARRAY_ITEMS);
    return 1 + value.reduce<number>((n, v) => n + inspect(v, depth + 1), 0);
  }
  if (!isPlainRecord(value)) return 1;
  let count = 1;
  for (const [key, item] of Object.entries(value)) {
    requirePanel(
      !UNSAFE_KEYS.has(key) && utf8Bytes(key) <= MAX_DATA_STRING_BYTES,
    );
    count += inspect(item, depth + 1);
  }
  return count;
}

function expressions(value: unknown, calls: string[]): void {
  if (Array.isArray(value)) {
    for (const item of value) expressions(item, calls);
    return;
  }
  if (!isPlainRecord(value)) return;
  requirePanel(!("call" in value));
  for (const k of ["path", "@path"])
    if (k in value)
      requirePanel(typeof value[k] === "string" && isStrictPath(value[k]));
  if ("@call" in value) {
    const name = value["@call"];
    requirePanel(
      typeof name === "string" &&
        allowedFunctions.has(name) &&
        (!("catalogId" in value) || value.catalogId === HAGENT_CATALOG_ID),
    );
    calls.push(name);
    if (name === "formatString") {
      const tpl = object(value.args).value;
      requirePanel(
        typeof tpl === "string" && tpl.length <= MAX_FORMAT_TEMPLATE_CHARS,
      );
      let count = 0;
      const rest = tpl.replace(/\$\{([^{}]*)\}/g, (_, path: string) => {
        requirePanel(
          ++count <= MAX_FORMAT_PLACEHOLDERS &&
            !/[()]/.test(path) &&
            isStrictPath(path.trim()),
        );
        return "";
      });
      requirePanel(!rest.includes("$" + "{"));
    }
  }
  for (const child of Object.values(value)) expressions(child, calls);
}

function containsBinding(value: unknown): boolean {
  if (Array.isArray(value)) return value.some(containsBinding);
  return (
    isPlainRecord(value) &&
    ("@path" in value ||
      "@call" in value ||
      Object.values(value).some(containsBinding))
  );
}

function checkContextPath(path: string, base: string, inputs: Set<string>) {
  const absolute = path.startsWith("/")
    ? path
    : path === "."
      ? base
      : base + "/" + path;
  requirePanel(absolute && absolute !== "/");
  for (const input of inputs) {
    requirePanel(
      !absolute.startsWith(input + "/") && !input.startsWith(absolute + "/"),
    );
  }
}

function checkInput(c: Obj, data: Obj, inputs: Set<string>) {
  const path = object(c.value)["@path"];
  requirePanel(
    typeof path === "string" &&
      path.startsWith("/") &&
      path !== "/" &&
      !inputs.has(path),
  );
  inputs.add(path);
  const v = resolvePointer(data, path);
  if (c.component === "Slider") {
    const min = c.min ?? 0;
    requirePanel(
      typeof min === "number" &&
        typeof c.max === "number" &&
        min < c.max &&
        typeof v === "number" &&
        min <= v &&
        v <= c.max,
    );
    if (typeof c.steps === "number") {
      const n = ((v - min) / (c.max - min)) * c.steps;
      requirePanel(Math.abs(n - Math.round(n)) < 1e-7);
    }
  } else {
    requirePanel(
      Array.isArray(c.options) &&
        c.options.length > 0 &&
        c.options.length <= MAX_CHOICE_OPTIONS,
    );
    const values = new Set(c.options.map((o) => object(o).value));
    requirePanel(
      values.size === c.options.length &&
        Array.isArray(v) &&
        v.every((val) => values.has(val)) &&
        new Set(v).size === v.length &&
        (c.variant === "multipleSelection" || v.length <= 1),
    );
  }
}

function checkedMessage(raw: unknown) {
  requirePanel(
    utf8Bytes(JSON.stringify(raw)) <= MAX_PANEL_BYTES &&
      inspect(raw) <= MAX_DATA_NODES,
  );
  const message = exact(raw, ["version", "createSurface"]);
  requirePanel(message.version === "1.0");
  const create = exact(message.createSurface, [
    "components",
    "catalogId",
    "surfaceId",
    "dataModel",
  ]);
  const data = "dataModel" in create ? object(create.dataModel) : {};
  requirePanel(
    create.catalogId === HAGENT_CATALOG_ID &&
      typeof create.surfaceId === "string" &&
      create.surfaceId.trim(),
  );
  requirePanel(
    Array.isArray(create.components) &&
      create.components.length <= MAX_COMPONENTS,
  );
  const defs = new Map<string, Obj>();
  const inputs = new Set<string>();
  const calls = new Map<string, string[]>();
  for (const def of create.components) {
    const { id, component, ...props } = object(def);
    const api = components.find((a) => a.name === component);
    requirePanel(
      api &&
        typeof id === "string" &&
        /^[a-zA-Z_][a-zA-Z_0-9]{0,127}$/.test(id) &&
        !defs.has(id),
    );
    if (component === "Button") {
      delete props["@accessibility"];
      delete props.accessibility;
    }
    const c = { id, component, ...props } as Obj;
    requirePanel(!("@checks" in props));
    if (isInput(c)) checkInput(c, data, inputs);
    const names: string[] = [];
    expressions(c, names);
    calls.set(id, names);
    if (component === "Button") {
      const event = object(c.action).event;
      if (event)
        for (const expr of Object.values(object(object(event).context ?? {}))) {
          if (isPlainRecord(expr))
            requirePanel(!Object.values(expr).some(containsBinding));
          else requirePanel(!containsBinding(expr));
        }
    }
    requirePanel(api.schema.safeParse(props).success);
    defs.set(id, c);
  }

  let drawn = 0,
    text = 0,
    work = 0;
  const parents = new Set<string>();
  const seen = new Set<string>();
  function walk(id: unknown, scope: unknown, base: string) {
    requirePanel(typeof id === "string" && !parents.has(id));
    const c = defs.get(id);
    requirePanel(c);
    if (isInput(c)) requirePanel(!base && !seen.has(id));
    drawn += 1 + (Array.isArray(c.options) ? c.options.length : 0);
    requirePanel(drawn <= MAX_DRAWN_COMPONENTS);
    seen.add(id);
    parents.add(id);
    const names = calls.get(id) ?? [];
    requirePanel(base || !names.includes("@index"));
    work += names.length;
    requirePanel(work <= MAX_PANEL_FUNCTION_CALLS);
    const size = componentResolvedTextChars(c, data, scope);
    text += size;
    requirePanel(
      text <= MAX_PANEL_TEXT_CHARS &&
        (c.component !== "Text" || size <= MAX_RESOLVED_TEXT_CHARS),
    );
    const resolve = (v: unknown) =>
      isPlainRecord(v) && typeof v["@path"] === "string"
        ? resolveInScope(data, scope, v["@path"])
        : v;
    if (c.component === "Link") requirePanel(parsePanelUrl(resolve(c.url)));
    if (
      c.component === "LineChart" ||
      c.component === "BarChart" ||
      c.component === "AreaChart"
    )
      requirePanel(Array.isArray(resolve(c.points)));
    if (c.component === "Button") {
      requirePanel(
        typeof c.child === "string" &&
          defs.get(c.child)?.component === "Text" &&
          typeof defs.get(c.child)?.text === "string",
      );
      const act = object(c.action);
      if ("event" in act) {
        const event = object(act.event);
        const name = event.name;
        for (const expr of Object.values(object(event.context ?? {})))
          if (isPlainRecord(expr) && typeof expr["@path"] === "string") {
            checkContextPath(expr["@path"], base, inputs);
            requirePanel(resolve(expr) != null);
          }
        requirePanel(typeof name === "string" && name.trim());
      } else {
        const fn = object(act.functionCall);
        requirePanel(
          fn["@call"] === "openUrl" &&
            parsePanelUrl(resolve(object(fn.args).url)),
        );
      }
    }
    if ("child" in c) walk(c.child, scope, base);
    if (Array.isArray(c.children)) {
      for (const child of c.children) walk(child, scope, base);
    } else if ("children" in c) {
      const t = object(c.children);
      requirePanel(!base && typeof t.path === "string");
      const list = resolvePointer(data, t.path);
      requirePanel(Array.isArray(list) && list.length <= MAX_TEMPLATE_ITEMS);
      const prefix = t.path.startsWith("/") ? t.path : "/" + t.path;
      for (const [index, item] of (list.length ? list : [undefined]).entries())
        walk(t.componentId, item, prefix + "/" + String(index));
    }
    parents.delete(id);
  }
  walk("root", data, "");
  requirePanel(seen.size === defs.size);
  return {
    message: {
      version: "1.0",
      createSurface: { ...create, components: [...defs.values()] },
    },
    data,
    inputs,
    defs,
  };
}

/** Reject an unknown version or component as a unit. The chat keeps its summary. */
export function validatePanelPayload(raw: unknown) {
  try {
    return checkedMessage(raw);
  } catch {
    return null;
  }
}
