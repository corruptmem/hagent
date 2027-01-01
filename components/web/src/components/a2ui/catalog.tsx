import {
  createComponentImplementation,
  type ReactCatalogComponent,
  useSignalValue,
  type ReactComponentImplementation,
} from "@a2ui/react";
import { Catalog, createFunctionImplementation } from "@a2ui/web_core";
import { OpenUrlApi } from "@a2ui/web_core/v1_0";
import {
  CardApi,
  ColumnApi,
  RowApi,
  ListApi,
  TextApi,
  LinkApi,
  ButtonApi,
  DividerApi,
  ChoicePickerApi,
  SliderApi,
  MetricApi,
  LineChartApi,
  AreaChartApi,
  BarChartApi,
  EntityStateApi,
  EntityHistoryApi,
  functions,
  HAGENT_CATALOG_ID,
} from "./definitions";
import { createContext, use } from "react";

import { visible } from "../plainText";
import { Icon, StatusChip } from "../ui";
import { PanelChart } from "./LineChart";
import { LiveValue } from "./LiveValue";
import type { Address } from "./live";
import {
  MAX_LABEL_LENGTH,
  MAX_RESOLVED_TEXT_CHARS,
  parsePanelUrl,
  safeTone,
  sanitizeChartPoints,
} from "./safety";

export interface PanelRuntimeState {
  address: Address | null;
  onLink: (url: string) => void;
  actionBusy: boolean;
  sending: boolean;
  insideButton: boolean;
}

export const PanelRuntimeContext = createContext<PanelRuntimeState>({
  address: null,
  onLink: () => undefined,
  actionBusy: false,
  sending: false,
  insideButton: false,
});

const JUSTIFY_MAP: Record<string, string> = {
  start: "flex-start",
  center: "center",
  end: "flex-end",
  spaceBetween: "space-between",
  spaceAround: "space-around",
  spaceEvenly: "space-evenly",
  stretch: "stretch",
};

const ALIGN_MAP: Record<string, string> = {
  start: "flex-start",
  center: "center",
  end: "flex-end",
  stretch: "stretch",
};

function asText(value: unknown, maxLen?: number): string {
  const text = typeof value === "string" ? value : "";
  if (maxLen !== undefined && text.length > maxLen) {
    return visible(`${text.slice(0, maxLen).replace(/[\ud800-\udbff]$/, "")}…`);
  }
  return visible(text);
}

function asOptText(value: unknown, maxLen?: number): string | undefined {
  if (typeof value !== "string" || value.length === 0) return undefined;
  return asText(value, maxLen);
}

function asOptNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value)
    ? value
    : undefined;
}

function asStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string");
}

function flexWeight(weight: unknown): { flex?: number } | undefined {
  return typeof weight === "number" && Number.isFinite(weight) && weight >= 0
    ? { flex: weight }
    : undefined;
}

function renderChildList(
  children: unknown,
  buildChild: (id: string, basePath?: string) => React.ReactNode,
): React.ReactNode {
  if (!Array.isArray(children)) return null;
  return children.map((child, idx) => {
    if (typeof child === "string") {
      return <span key={`${child}-${String(idx)}`}>{buildChild(child)}</span>;
    }
    if (
      typeof child === "object" &&
      child !== null &&
      "id" in child &&
      typeof (child as { id: unknown }).id === "string"
    ) {
      const ref = child as { id: string; basePath?: string };
      return (
        <span key={`${ref.id}-${ref.basePath ?? String(idx)}`}>
          {buildChild(ref.id, ref.basePath)}
        </span>
      );
    }
    return null;
  });
}

/**
 * Tracks whether a synchronous Button click handler is currently running.
 * `openUrl` refuses to run unless this flag is set, so panel data cannot
 * invoke `openUrl` during message processing or render evaluation.
 */
let userGestureDepth = 0;

// Component implementations are module singletons so `@a2ui/react` registers
// each `<a2ui-react-*>` custom element once instead of leaking new custom
// element names per surface instance.
const CardImpl = createComponentImplementation(
  CardApi,
  ({ props, buildChild, accessibilityRef }) => (
    <section
      ref={accessibilityRef}
      className="card a2ui-card"
      style={flexWeight(props.weight)}
    >
      {props.child ? buildChild(props.child) : null}
    </section>
  ),
);

const ColumnImpl = createComponentImplementation(
  ColumnApi,
  ({ props, buildChild, accessibilityRef }) => (
    <div
      ref={accessibilityRef}
      className="a2ui-column"
      style={{
        ...flexWeight(props.weight),
        justifyContent: JUSTIFY_MAP[props.justify ?? "start"] ?? "flex-start",
        alignItems: ALIGN_MAP[props.align ?? "stretch"] ?? "stretch",
      }}
    >
      {renderChildList(props.children, buildChild)}
    </div>
  ),
);

const RowImpl = createComponentImplementation(
  RowApi,
  ({ props, buildChild, accessibilityRef }) => (
    <div
      ref={accessibilityRef}
      className="a2ui-row"
      style={{
        ...flexWeight(props.weight),
        justifyContent: JUSTIFY_MAP[props.justify ?? "start"] ?? "flex-start",
        alignItems: ALIGN_MAP[props.align ?? "center"] ?? "center",
      }}
    >
      {renderChildList(props.children, buildChild)}
    </div>
  ),
);

const ListImpl = createComponentImplementation(
  ListApi,
  ({ props, buildChild, accessibilityRef }) => (
    <div
      ref={accessibilityRef}
      className={
        props.direction === "horizontal"
          ? "a2ui-list a2ui-list-horizontal"
          : "a2ui-list a2ui-list-grid"
      }
      style={{
        ...flexWeight(props.weight),
        alignItems: ALIGN_MAP[props.align ?? "stretch"] ?? "stretch",
      }}
    >
      {renderChildList(props.children, buildChild)}
    </div>
  ),
);

/**
 * Panel `Text` renders plain text with line breaks only: no
 * Markdown parsing, no tables, no maths, no `/word` commands, and no links.
 */
const TextImpl = createComponentImplementation(
  TextApi,
  ({ props, accessibilityRef }) => {
    const runtime = use(PanelRuntimeContext);
    const text = asText(props.text, MAX_RESOLVED_TEXT_CHARS);
    const variant = props.variant ?? "body";
    const style = flexWeight(props.weight);

    if (runtime.insideButton) {
      return <span className="a2ui-button-text">{text}</span>;
    }
    if (variant === "h1" || variant === "h2") {
      return (
        <h3 ref={accessibilityRef} className="a2ui-heading" style={style}>
          {text}
        </h3>
      );
    }
    if (variant === "h3" || variant === "h4" || variant === "h5") {
      return (
        <h4 ref={accessibilityRef} className="a2ui-subheading" style={style}>
          {text}
        </h4>
      );
    }
    if (variant === "caption") {
      return (
        <p ref={accessibilityRef} className="a2ui-caption" style={style}>
          {text}
        </p>
      );
    }
    return (
      <p ref={accessibilityRef} className="a2ui-text" style={style}>
        {text}
      </p>
    );
  },
);

/**
 * Dedicated `Link` component: renders a standalone button with
 * no `href` and no overlapping pseudo-element tap box, opening the link check.
 */
const LinkImpl = createComponentImplementation(
  LinkApi,
  ({ props, accessibilityRef }) => {
    const runtime = use(PanelRuntimeContext);
    const label = asText(props.label, MAX_LABEL_LENGTH);
    const url = typeof props.url === "string" ? props.url : "";
    return (
      <button
        ref={accessibilityRef}
        type="button"
        className="a2ui-link-btn"
        style={flexWeight(props.weight)}
        onClick={() => {
          runtime.onLink(url);
        }}
      >
        {label || visible(url)}
      </button>
    );
  },
);

const DividerImpl = createComponentImplementation(DividerApi, ({ props }) => (
  <hr
    className={
      props.axis === "vertical"
        ? "a2ui-divider a2ui-divider-vertical"
        : "a2ui-divider"
    }
  />
));

const ButtonImpl = createComponentImplementation(
  ButtonApi,
  ({ props, buildChild }) => {
    const runtime = use(PanelRuntimeContext);
    const variant = props.variant ?? "default";
    const disabled = runtime.actionBusy;
    const cls =
      variant === "primary"
        ? "primary a2ui-button"
        : variant === "borderless"
          ? "link a2ui-button"
          : "a2ui-button";
    const buttonContext: PanelRuntimeState = {
      ...runtime,
      insideButton: true,
    };
    return (
      // Deliberately omit `accessibilityRef` so `@accessibility.label` cannot
      // give a button a different screen-reader name than its visible text.
      <button
        type="button"
        className={cls}
        style={flexWeight(props.weight)}
        disabled={disabled && !runtime.sending}
        aria-disabled={disabled}
        aria-busy={runtime.sending || undefined}
        onClick={() => {
          if (disabled) return;
          userGestureDepth += 1;
          try {
            void props.action();
          } finally {
            userGestureDepth -= 1;
          }
        }}
      >
        <PanelRuntimeContext value={buttonContext}>
          {props.child ? buildChild(props.child) : null}
        </PanelRuntimeContext>
      </button>
    );
  },
);

const ChoicePickerImpl = createComponentImplementation(
  ChoicePickerApi,
  ({ props, accessibilityRef }) => {
    const runtime = use(PanelRuntimeContext);
    const selected = asStringList(props.value);
    const label = asOptText(props.label, MAX_LABEL_LENGTH);
    const multi = props.variant === "multipleSelection";
    const toggle = (val: string) => {
      if (multi) {
        const next = selected.includes(val)
          ? selected.filter((v) => v !== val)
          : [...selected, val];
        props.setValue(next);
      } else {
        props.setValue([val]);
      }
    };
    return (
      <div
        ref={accessibilityRef}
        className="a2ui-choice"
        role="group"
        aria-label={label ?? "Options"}
        style={flexWeight(props.weight)}
      >
        {label ? <span className="a2ui-choice-label">{label}</span> : null}
        <div className="a2ui-chips">
          {props.options.map((opt) => {
            const active = selected.includes(opt.value);
            const optLabel = asOptText(opt.label, MAX_LABEL_LENGTH);
            return (
              <button
                key={opt.value}
                type="button"
                className="a2ui-chip"
                aria-pressed={active}
                disabled={runtime.actionBusy}
                onClick={() => {
                  toggle(opt.value);
                }}
              >
                {active ? <Icon name="check" /> : null}
                {optLabel ?? visible(opt.value)}
              </button>
            );
          })}
        </div>
      </div>
    );
  },
);

const SliderImpl = createComponentImplementation(SliderApi, ({ props }) => {
  const runtime = use(PanelRuntimeContext);
  const min = props.min ?? 0;
  const value = asOptNumber(props.value) ?? min;
  return (
    <label className="a2ui-slider">
      <span>{asOptText(props.label, MAX_LABEL_LENGTH) ?? "Value"}</span>
      <output className="num">{value}</output>
      <input
        type="range"
        disabled={runtime.actionBusy}
        min={min}
        max={props.max}
        step={props.steps ? (props.max - min) / props.steps : "any"}
        value={value}
        onChange={(event) => {
          props.setValue(event.currentTarget.valueAsNumber);
        }}
      />
    </label>
  );
});

const MetricImpl = createComponentImplementation(
  MetricApi,
  ({ props, accessibilityRef }) => {
    const label = asText(props.label, MAX_LABEL_LENGTH);
    const value = asText(props.value, MAX_LABEL_LENGTH);
    const detail = asOptText(props.detail, MAX_LABEL_LENGTH);
    const status = asOptText(props.status, MAX_LABEL_LENGTH);
    return (
      <div
        ref={accessibilityRef}
        className="a2ui-metric"
        style={flexWeight(props.weight)}
      >
        <span className="a2ui-metric-label">{label}</span>
        <span className="a2ui-metric-value num">{value}</span>
        {detail ? <span className="a2ui-metric-detail">{detail}</span> : null}
        {status ? (
          <div className="a2ui-metric-status">
            <StatusChip tone={safeTone(props.tone)}>{status}</StatusChip>
          </div>
        ) : null}
      </div>
    );
  },
);

function chart(api: typeof LineChartApi, kind: "line" | "bar" | "area") {
  return createComponentImplementation(api, ({ props, accessibilityRef }) => (
    <div
      ref={accessibilityRef}
      className="a2ui-chart-wrap"
      style={flexWeight(props.weight)}
    >
      <PanelChart
        kind={kind}
        title={asOptText(props.title, MAX_LABEL_LENGTH)}
        seriesLabel={asOptText(props.seriesLabel, MAX_LABEL_LENGTH)}
        unit={asOptText(props.unit, 20)}
        target={asOptNumber(props.target)}
        targetLabel={asOptText(props.targetLabel, MAX_LABEL_LENGTH)}
        points={sanitizeChartPoints(props.points)}
      />
    </div>
  ));
}

function live(
  api: typeof EntityStateApi | typeof EntityHistoryApi,
): ReactComponentImplementation {
  return {
    ...createComponentImplementation(api, () => null),
    view: function Value({ node }) {
      const { hours } = useSignalValue(node.props);
      return (
        <LiveValue
          address={use(PanelRuntimeContext).address}
          id={node.componentId}
          hours={typeof hours === "number" ? hours : 0}
        />
      );
    },
  };
}

const HAGENT_COMPONENTS: ReactCatalogComponent[] = [
  CardImpl,
  ColumnImpl,
  RowImpl,
  ListImpl,
  TextImpl,
  LinkImpl,
  DividerImpl,
  ButtonImpl,
  ChoicePickerImpl,
  SliderImpl,
  MetricImpl,
  chart(LineChartApi, "line"),
  chart(BarChartApi, "bar"),
  chart(AreaChartApi, "area"),
  live(EntityStateApi),
  live(EntityHistoryApi),
];

/**
 * Create the hagent A2UI 1.0 catalog.
 *
 * Every component renders as a plain React component styled with `--hg-*`
 * tokens (no Lit Web Components, no Shadow DOM). Remote-media components
 * (`Image`, `Video`, `AudioPlayer`), `regex` checks, and logic functions
 * (`and`, `or`, `not`) are omitted. `Text` renders plain text with line
 * breaks only; `Link` renders a checked button with no `href`; `openUrl`
 * requires a button press plus host confirmation.
 */
export function createHagentCatalog(options: {
  onRequestOpenUrl: (url: string) => void;
  onBlockedUrl?: (reason: string) => void;
}): Catalog<ReactCatalogComponent> {
  const CheckedOpenUrlImplementation = createFunctionImplementation(
    OpenUrlApi,
    (args) => {
      if (userGestureDepth <= 0) {
        options.onBlockedUrl?.("Blocked openUrl outside a user button press.");
        return;
      }
      const checked = parsePanelUrl(args.url);
      if (!checked) {
        options.onBlockedUrl?.(
          `Blocked disallowed URL: ${String(args.url ?? "")}`,
        );
        return;
      }
      options.onRequestOpenUrl(checked);
    },
  );

  return new Catalog<ReactCatalogComponent>(
    HAGENT_CATALOG_ID,
    "1.0",
    HAGENT_COMPONENTS,
    [...functions, CheckedOpenUrlImplementation],
  );
}
