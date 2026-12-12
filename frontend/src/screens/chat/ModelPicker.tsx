import { useQueries } from "@tanstack/react-query";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { MessageModel } from "../../api/client";
import { modelCatalogueQuery } from "../../api/queries";
import {
  PROVIDERS,
  type CatalogueModel,
  type ModelRef,
  type ReasoningEffort,
} from "../../api/types";
import { choiceLabel, effortsOf } from "./modelChoice";
import { noKey, usableFirst } from "../../components/modelKey";

/** The most models that the list shows at one time. */
const SHOWN = 60;
import { Icon } from "../../components/ui";

// The model and the reasoning effort of the next chat messages (TASK-161).
// The choice stays in this browser for each agent until the operator picks
// "Agent default". The app checks the choice for each message.

function price(m: CatalogueModel): string | null {
  const p = m.prices;
  if (!p || p.input == null || p.output == null) return null;
  return `$${String(p.input)} / $${String(p.output)} per M`;
}

/**
 * The model chip of the composer and its picker: search over the model
 * catalogue, the agent default first, then the efforts of the chosen
 * model.
 */
export function ModelPicker({
  choice,
  onChoose,
  fallback,
  disabled,
}: {
  choice: MessageModel | null;
  onChoose: (choice: MessageModel | null) => void;
  /** The chat model of the definition. */
  fallback: ModelRef | null;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const popId = useId();
  const catalogues = useQueries({
    queries: PROVIDERS.map((p) => ({
      ...modelCatalogueQuery(p),
      enabled: open,
    })),
  });
  const models = useMemo(() => {
    const seen = new Set<string>();
    return catalogues
      .flatMap((c) => c.data?.models ?? [])
      .filter((m) => m.allowed && m.price_known)
      .filter((m) => {
        const key = `${m.provider}/${m.model}`;
        if (seen.has(key)) return false;
        seen.add(key);
        return true;
      });
  }, [catalogues]);
  const loading = open && catalogues.some((c) => c.isPending);
  const q = query.trim().toLowerCase();
  const chosen: { provider: string; model: string } | null =
    choice && !choice.effortOnly ? choice : fallback;
  const isChoice = (m: CatalogueModel) =>
    choice != null &&
    !choice.effortOnly &&
    choice.provider === m.provider &&
    choice.model === m.model;
  const found = usableFirst(
    models.filter(
      (m) =>
        !q ||
        m.model.toLowerCase().includes(q) ||
        (m.name ?? "").toLowerCase().includes(q),
    ),
    isChoice,
  ).slice(0, SHOWN);
  const entry = models.find(
    (m) => m.provider === chosen?.provider && m.model === chosen.model,
  );
  const efforts = effortsOf(entry);
  const label = choiceLabel(choice, fallback);

  useEffect(() => {
    if (!open) return;
    search.current?.focus();
    const close = (e: MouseEvent) => {
      if (root.current && !root.current.contains(e.target as Node))
        setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => {
      document.removeEventListener("mousedown", close);
    };
  }, [open]);

  const pickModel = (m: CatalogueModel) => {
    const keep = choice?.reasoning_effort ?? null;
    const allowed = effortsOf(m);
    onChoose({
      provider: m.provider,
      model: m.model,
      reasoning_effort: keep && allowed.includes(keep) ? keep : null,
    });
  };
  const pickEffort = (effort: ReasoningEffort | null) => {
    if (choice && !choice.effortOnly) {
      onChoose({ ...choice, reasoning_effort: effort });
    } else if (fallback) {
      onChoose(
        effort === null
          ? null
          : {
              provider: fallback.provider,
              model: fallback.model,
              reasoning_effort: effort,
              effortOnly: true,
            },
      );
    }
  };

  return (
    <div
      className="model-picker"
      ref={root}
      onKeyDown={(e) => {
        if (e.key === "Escape" && open) {
          e.stopPropagation();
          setOpen(false);
        }
      }}
    >
      <button
        type="button"
        className={choice ? "ghost model-chip chosen" : "ghost model-chip"}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? popId : undefined}
        disabled={disabled}
        title="Model and reasoning effort of your next messages, not of the sent ones"
        onClick={() => {
          setOpen(!open);
        }}
      >
        <span className="visually-hidden">Model: </span>
        <span className="model-chip-name">{label.model}</span>
        {label.effort ? (
          <>
            <span className="dot" aria-hidden="true" />
            <span>{label.effort}</span>
          </>
        ) : null}
        <Icon name="down" size={12} />
      </button>
      {open ? (
        <div
          className="menu-popover model-popover"
          role="dialog"
          id={popId}
          aria-label="Model of your messages"
        >
          <p className="meta model-note">
            <strong>Next messages.</strong> The choice applies to the messages
            you send from now on. A sent message keeps its model. A different
            model starts a fresh prompt cache.
          </p>
          <button
            type="button"
            className="menu-item model-row"
            aria-pressed={!choice}
            onClick={() => {
              onChoose(null);
            }}
          >
            <span className="menu-item-main">
              <span className="menu-item-name">Agent default</span>
              <span className="menu-item-sub">
                {fallback
                  ? `${fallback.model}${fallback.reasoning_effort ? ` · ${fallback.reasoning_effort}` : ""}`
                  : "The chat model of the agent"}
              </span>
            </span>
            {!choice ? <Icon name="check" size={14} /> : null}
          </button>
          {efforts.length ? (
            <div
              className="model-efforts"
              role="group"
              aria-label="Reasoning effort"
            >
              <span className="meta">Effort</span>
              {efforts.map((e) => (
                <button
                  key={e}
                  type="button"
                  className="chip-toggle"
                  aria-pressed={label.effort === e}
                  onClick={() => {
                    pickEffort(e);
                  }}
                >
                  {e}
                </button>
              ))}
            </div>
          ) : null}
          <label className="model-search">
            <span className="visually-hidden">Search models</span>
            <input
              ref={search}
              type="search"
              placeholder="Search models"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
              }}
            />
          </label>
          {loading ? <p className="meta">Loading models…</p> : null}
          <ul className="model-list" aria-label="Models">
            {found.map((m) => {
              const on = isChoice(m);
              const missing = noKey(m);
              return (
                <li key={`${m.provider}/${m.model}`}>
                  <button
                    type="button"
                    className={
                      missing
                        ? "menu-item model-row no-key"
                        : "menu-item model-row"
                    }
                    aria-pressed={on}
                    disabled={missing}
                    title={
                      missing
                        ? "No API key for this provider"
                        : (m.note ?? undefined)
                    }
                    onClick={() => {
                      pickModel(m);
                    }}
                  >
                    <span className="menu-item-main">
                      <span className="menu-item-name">{m.model}</span>
                      <span className="menu-item-sub">
                        {missing ? "No key · " : ""}
                        {m.provider}
                        {m.tier ? ` · ${m.tier}` : ""}
                        {m.context_window
                          ? ` · ${String(Math.round(m.context_window / 1000))}k context`
                          : ""}
                        {price(m) ? ` · ${price(m) ?? ""}` : ""}
                      </span>
                    </span>
                    {on ? <Icon name="check" size={14} /> : null}
                  </button>
                </li>
              );
            })}
          </ul>
          {!loading && found.length === 0 ? (
            <p className="meta">No known model matches.</p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
