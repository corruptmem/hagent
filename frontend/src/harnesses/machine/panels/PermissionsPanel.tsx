/**
 * The /permissions panel (TASK-210.28): the HA entities and domains with
 * Read or Control, the allowed models, the peer agents and the hosts of the
 * egress allowlist.
 *
 * Each edit is one save of the definition (`changeDefinition.ts`): it makes
 * one version, so /versions can revert it. The app checks each save. The
 * agent never takes part: the channel has no route that writes the
 * definition. `haAccess.ts` maps the HA rows to the definition.
 */
import { Link } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState, type ReactNode, type SyntheticEvent } from "react";
import { haCatalogQuery } from "../../../api/machinePermissions";
import {
  agentQuery,
  agentsQuery,
  keys,
  settingsQuery,
} from "../../../api/queries";
import type { Agent, AgentDefinition } from "../../../api/types";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { Dialog, Icon, Loading } from "../../../components/ui";
import { changeDefinition } from "../changeDefinition";
import {
  AccessError,
  EDITS_OFF,
  addAll,
  addTarget,
  canRemove,
  canSwitch,
  haRows,
  needsRegistry,
  registryOf,
  removalEffect,
  removeTarget,
  setAccess,
  sourceText,
  type Access,
  type HaRow,
  type Registry,
} from "../haAccess";
import { MachineChatModel } from "../MachineChatModel";
import type { PanelProps } from "./registry";

export default function PermissionsPanel({ agentId }: PanelProps) {
  const agent = useQuery(agentQuery(agentId));
  if (agent.data) return <Permissions agent={agent.data} />;
  if (agent.error) return <ErrorMessage error={agent.error} />;
  return <Loading />;
}

type Change = (definition: AgentDefinition) => AgentDefinition;

/** One save at a time. `busy` names the row whose save runs. */
function useSave(agentId: string) {
  const client = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const save = async (key: string, change: Change): Promise<boolean> => {
    if (busy !== null) return false;
    setBusy(key);
    setError(null);
    try {
      await changeDefinition(client, agentId, change);
      await client.invalidateQueries({ queryKey: keys.agents });
      return true;
    } catch (err) {
      setError(err);
      return false;
    } finally {
      setBusy(null);
    }
  };
  return { busy, error, save };
}

function Permissions({ agent }: { agent: Agent }) {
  const saving = useSave(agent.id);
  const { error } = saving;
  return (
    <div className="machine-permissions">
      {error instanceof AccessError ? (
        <p className="machine-permissions-error" role="alert">
          {error.message}
        </p>
      ) : (
        <ErrorMessage error={error} />
      )}
      <HomeAssistant agent={agent} saving={saving} />
      <Models agent={agent} />
      <Peers agent={agent} saving={saving} />
      <Network agent={agent} saving={saving} />
    </div>
  );
}

type Saving = ReturnType<typeof useSave>;

function Section({
  title,
  aside,
  children,
}: {
  title: string;
  aside?: ReactNode;
  children: ReactNode;
}) {
  const id = useId();
  return (
    <section className="machine-permissions-section" aria-labelledby={id}>
      <header>
        <h3 id={id} className="machine-previous">
          {title}
        </h3>
        {aside}
      </header>
      {children}
    </section>
  );
}

const KIND_LABEL: Record<HaRow["kind"], string> = {
  entities: "",
  domains: "Domain",
  devices: "Device",
  areas: "Area",
  floors: "Floor",
  labels: "Label",
  all: "",
};

function rowKey(row: { kind: string; name: string }) {
  return `ha ${row.kind} ${row.name}`;
}

function HomeAssistant({ agent, saving }: { agent: Agent; saving: Saving }) {
  const d = agent.definition;
  // The catalogue tells which entities a device, area, floor or label
  // holds, so a row can show Control that comes from such a target.
  const catalog = useQuery(haCatalogQuery());
  const reg = registryOf(catalog.data);
  const rows = haRows(d, reg);
  // Without a current catalogue, the rows of a definition with a device,
  // area, floor or label show too little access. The edits stay off then.
  const gate = needsRegistry(d)
    ? catalog.error
      ? "error"
      : !catalog.data
        ? "loading"
        : catalog.data.stale
          ? "stale"
          : null
    : null;
  const locked = gate !== null;
  const editable = canRemove(d) && !locked;
  return (
    <Section title="Home Assistant">
      {!d.tools.ha.admin ? (
        <p className="machine-rows-muted" role="status">
          {EDITS_OFF}
        </p>
      ) : null}
      {rows.length ? (
        <ul className="machine-permission-rows" aria-label="Home Assistant">
          {rows.map((row) => (
            <HaRowView
              key={rowKey(row)}
              row={row}
              definition={d}
              reg={reg}
              locked={locked}
              saving={saving}
            />
          ))}
        </ul>
      ) : (
        <p className="machine-rows-muted">
          The agent cannot read Home Assistant.
        </p>
      )}
      {gate === "loading" ? (
        <p className="machine-rows-muted" role="status">
          Loading the Home Assistant registry. The access of devices, areas,
          floors and labels needs it, so the edits wait.
        </p>
      ) : null}
      {gate === "error" ? (
        <>
          <p className="machine-rows-muted" role="status">
            The app cannot read the Home Assistant registry, so the panel cannot
            show the access of devices, areas, floors and labels. The edits are
            off.
          </p>
          <ErrorMessage error={catalog.error} />
        </>
      ) : null}
      {gate === "stale" ? (
        <p className="machine-rows-muted" role="status">
          The Home Assistant registry of the app is not current, so the members
          of devices, areas, floors and labels can be old. The edits are off
          until it is current.
        </p>
      ) : null}
      {editable ? (
        <AddTarget
          saving={saving}
          reg={reg}
          hasAll={d.tools.ha.read.all || d.tools.ha.control.all}
        />
      ) : null}
    </Section>
  );
}

/** The access of a row in words: "Control (via lock)" or "Read". */
function accessText(row: HaRow): string {
  const word = row.access === "read" ? "Read" : "Control";
  if (row.via === null) return word;
  return `${word} (via ${sourceText(row.via)})`;
}

function HaRowView({
  row,
  definition,
  reg,
  locked,
  saving,
}: {
  row: HaRow;
  definition: AgentDefinition;
  reg: Registry | null;
  locked: boolean;
  saving: Saving;
}) {
  const key = rowKey(row);
  const busy = saving.busy === key;
  const name = row.kind === "all" ? "All entities" : row.name;
  const switchable = canSwitch(definition, row);
  // The effect of a removal that cuts the HA access of the agent. The
  // dialog names it before the save (TASK-246).
  const [effect, setEffect] = useState<string | null>(null);
  const set = (access: Access) => {
    void saving.save(key, (d) => setAccess(d, row, access, reg));
  };
  const remove = () => {
    setEffect(null);
    void saving.save(key, (d) => removeTarget(d, row, reg));
  };
  const askRemove = () => {
    let text: string | null = null;
    try {
      text = removalEffect(definition, removeTarget(definition, row, reg), row);
    } catch {
      // The save shows the refusal.
    }
    if (text === null) remove();
    else setEffect(text);
  };
  return (
    <li className="machine-permission-row" aria-busy={busy}>
      {switchable ? (
        <span
          className="machine-access"
          role="group"
          aria-label={`Access to ${name}`}
        >
          {(["read", "control"] as const).map((access) => (
            <button
              key={access}
              type="button"
              aria-pressed={row.access === access}
              data-access={access}
              disabled={locked || saving.busy !== null}
              onClick={() => {
                if (row.access !== access) set(access);
              }}
            >
              {access === "read" ? "Read" : "Control"}
            </button>
          ))}
        </span>
      ) : (
        <span className="machine-access machine-access-fixed">
          {accessText(row)}
        </span>
      )}
      <span className="machine-permission-name">
        {KIND_LABEL[row.kind] ? (
          <span className="machine-permission-kind">
            {KIND_LABEL[row.kind]}
          </span>
        ) : null}
        <code>{name}</code>
        {row.access === "control" && row.limit.length ? (
          <span className="machine-permission-limit">
            {`Control: ${nameText(row.limit.join(", "), 200)} only`}
          </span>
        ) : null}
      </span>
      {canRemove(definition, row) && !locked ? (
        <button
          type="button"
          className="ghost icon-only machine-skill-bin"
          aria-label={`Remove ${name}`}
          title="Remove"
          disabled={saving.busy !== null}
          onClick={askRemove}
        >
          <Icon name="trash" size={15} />
        </button>
      ) : null}
      {effect !== null ? (
        <Dialog
          label={`Remove ${name}?`}
          onClose={() => {
            setEffect(null);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setEffect(null);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className="primary"
                disabled={saving.busy !== null}
                onClick={remove}
              >
                Remove
              </button>
            </>
          }
        >
          <p>{effect}</p>
          <p>A revert in /versions gives the access back.</p>
        </Dialog>
      ) : null}
    </li>
  );
}

/** The most suggestions in the list of the field. */
const SUGGESTIONS = 50;

function AddTarget({
  saving,
  reg,
  hasAll,
}: {
  saving: Saving;
  reg: Registry | null;
  hasAll: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  // "All entities" in place of a typed name (TASK-246).
  const [all, setAll] = useState(false);
  const everything = all && !hasAll;
  const [access, setAccessChoice] = useState<Access>("read");
  const catalog = useQuery(haCatalogQuery());
  const list = useId();
  if (!open) {
    return (
      <button
        type="button"
        className="small machine-permission-add"
        onClick={() => {
          setOpen(true);
        }}
      >
        <Icon name="plus" size={14} /> Add an entity or domain
      </button>
    );
  }
  const query = text.trim().toLowerCase();
  const data = catalog.data;
  const suggestions = data
    ? [
        ...data.domains.filter((d) => d.includes(query)),
        ...data.entities
          .filter(
            (e) =>
              e.entity_id.includes(query) ||
              e.name.toLowerCase().includes(query),
          )
          .map((e) => e.entity_id),
      ].slice(0, SUGGESTIONS)
    : [];
  const names = new Map(data?.entities.map((e) => [e.entity_id, e.name]));
  const submit = async (e: SyntheticEvent) => {
    e.preventDefault();
    const name = text.trim();
    if (!everything && !name) return;
    const done = everything
      ? await saving.save("ha add all", (d) => addAll(d, access))
      : await saving.save(`ha add ${name}`, (d) =>
          addTarget(d, name, access, reg),
        );
    if (done) {
      setText("");
      setAll(false);
      setOpen(false);
    }
  };
  return (
    <form className="machine-permission-form" onSubmit={(e) => void submit(e)}>
      {hasAll ? null : (
        <label className="machine-permission-all">
          <input
            type="checkbox"
            checked={all}
            onChange={(e) => {
              setAll(e.target.checked);
            }}
          />
          All entities
        </label>
      )}
      {everything ? null : (
        <>
          <input
            aria-label="Entity ID or domain"
            placeholder="light.hall or light"
            list={list}
            value={text}
            autoFocus
            onChange={(e) => {
              setText(e.target.value);
            }}
          />
          <datalist id={list}>
            {suggestions.map((s) => (
              <option key={s} value={s}>
                {nameText(names.get(s) ?? "", 80)}
              </option>
            ))}
          </datalist>
        </>
      )}
      <span className="machine-access" role="group" aria-label="Access">
        {(["read", "control"] as const).map((a) => (
          <button
            key={a}
            type="button"
            aria-pressed={access === a}
            data-access={a}
            onClick={() => {
              setAccessChoice(a);
            }}
          >
            {a === "read" ? "Read" : "Control"}
          </button>
        ))}
      </span>
      <button
        type="submit"
        disabled={(!everything && !text.trim()) || saving.busy !== null}
      >
        Add
      </button>
      <button
        type="button"
        className="ghost"
        onClick={() => {
          setOpen(false);
          setText("");
          setAll(false);
        }}
      >
        Cancel
      </button>
      <ErrorMessage error={catalog.error} />
    </form>
  );
}

/** The allowed models of the machine type. A machine agent has no list of
 * its own (operator decision 2026-12-11). */
function Models({ agent }: { agent: Agent }) {
  const settings = useQuery(settingsQuery());
  const data = settings.data;
  const stored = data
    ? ((data.settings["machine.allowed_models"] ??
        data.defaults["machine.allowed_models"]) as string[] | null)
    : null;
  const allowed = stored?.length ? stored : ["*"];
  return (
    <Section
      title="Models"
      aside={
        <Link
          to="/settings/$scope/$page"
          params={{ scope: "machine", page: "models" }}
          className="machine-permission-link"
        >
          Machine agent settings
        </Link>
      }
    >
      <MachineChatModel agentId={agent.id} />
      <div className="machine-permission-line">
        <span className="machine-permission-label">Allowed</span>
        {data ? (
          <span className="machine-chips" aria-label="Allowed models">
            {allowed.map((m) => (
              <code key={m} className="machine-chip">
                {m === "*" ? "each model" : m}
              </code>
            ))}
          </span>
        ) : (
          <ErrorMessage error={settings.error} />
        )}
      </div>
    </Section>
  );
}

type PeerField = "send_to" | "accept_from";
const PEER_LABEL: Record<PeerField, string> = {
  send_to: "Can message",
  accept_from: "Accepts from",
};

function Peers({ agent, saving }: { agent: Agent; saving: Saving }) {
  const agents = useQuery(agentsQuery());
  const names = new Map(agents.data?.map((a) => [a.id, a.name]));
  return (
    <Section title="Peer agents">
      {(["send_to", "accept_from"] as const).map((field) => (
        <PeerLine
          key={field}
          agent={agent}
          field={field}
          names={names}
          others={(agents.data ?? []).filter((a) => a.id !== agent.id)}
          saving={saving}
        />
      ))}
      <ErrorMessage error={agents.error} />
    </Section>
  );
}

function PeerLine({
  agent,
  field,
  names,
  others,
  saving,
}: {
  agent: Agent;
  field: PeerField;
  names: Map<string, string>;
  others: { id: string; name: string }[];
  saving: Saving;
}) {
  const ids = agent.definition.peers[field];
  // The list at Edit time and the choice. A save applies only the added
  // and the removed IDs to the newest list, so a change in another tab
  // stays.
  const [editing, setEditing] = useState<{
    start: string[];
    chosen: string[];
  } | null>(null);
  const label = PEER_LABEL[field];
  const nameOf = (id: string) => nameText(names.get(id) ?? id, 60);
  if (editing) {
    const { start, chosen } = editing;
    const added = chosen.filter((id) => !start.includes(id));
    const removed = start.filter((id) => !chosen.includes(id));
    const save = async () => {
      const done = await saving.save(`peers ${field}`, (d) => {
        const now = d.peers[field];
        const next = [
          ...now.filter((id) => !removed.includes(id)),
          ...added.filter((id) => !now.includes(id)),
        ];
        return sameSet(now, next)
          ? d
          : { ...d, peers: { ...d.peers, [field]: next } };
      });
      if (done) setEditing(null);
    };
    // An ID of the list that no live agent has: the operator can remove it.
    const live = new Set(others.map((o) => o.id));
    const options = [
      ...others.map((o) => ({ id: o.id, text: nameText(o.name, 60) })),
      ...start
        .filter((id) => !live.has(id))
        .map((id) => ({ id, text: `${nameOf(id)} (deleted)` })),
    ];
    return (
      <fieldset className="machine-peer-edit">
        <legend>{label}</legend>
        {options.length ? (
          options.map((o) => (
            <label key={o.id}>
              <input
                type="checkbox"
                checked={chosen.includes(o.id)}
                onChange={(e) => {
                  setEditing({
                    start,
                    chosen: e.target.checked
                      ? [...chosen, o.id]
                      : chosen.filter((id) => id !== o.id),
                  });
                }}
              />
              {o.text}
            </label>
          ))
        ) : (
          <p className="machine-rows-muted">There is no other agent.</p>
        )}
        <div className="machine-permission-actions">
          <button
            type="button"
            className="ghost"
            onClick={() => {
              setEditing(null);
            }}
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={saving.busy !== null}
            onClick={() => void save()}
          >
            Save
          </button>
        </div>
      </fieldset>
    );
  }
  return (
    <div className="machine-permission-line">
      <span className="machine-permission-label">{label}</span>
      <span className="machine-chips" aria-label={label}>
        {ids.length ? (
          ids.map((id) => (
            <span key={id} className="machine-chip machine-chip-peer">
              {nameOf(id)}
            </span>
          ))
        ) : (
          <span className="machine-rows-muted">No agent</span>
        )}
      </span>
      <button
        type="button"
        className="small"
        aria-label={`Edit ${label.toLowerCase()}`}
        onClick={() => {
          setEditing({ start: [...ids], chosen: [...ids] });
        }}
      >
        Edit
      </button>
    </div>
  );
}

function sameSet(a: readonly string[], b: readonly string[]) {
  return a.length === b.length && a.every((x) => b.includes(x));
}

function Network({ agent, saving }: { agent: Agent; saving: Saving }) {
  const hosts = agent.definition.machine.egress ?? [];
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const submit = async (e: SyntheticEvent) => {
    e.preventDefault();
    const host = text.trim();
    if (!host) return;
    const done = await saving.save("egress add", (d) => {
      const now = d.machine.egress ?? [];
      return now.includes(host)
        ? d
        : { ...d, machine: { ...d.machine, egress: [...now, host] } };
    });
    if (done) {
      setText("");
      setOpen(false);
    }
  };
  return (
    <Section
      title="Network"
      aside={<span className="machine-rows-muted">Only these hosts</span>}
    >
      {hosts.length ? (
        <ul className="machine-permission-rows" aria-label="Allowed hosts">
          {hosts.map((host) => (
            <li
              key={host}
              className="machine-permission-row"
              aria-busy={saving.busy === `egress ${host}`}
            >
              <code className="machine-permission-name">{host}</code>
              <button
                type="button"
                className="ghost icon-only machine-skill-bin"
                aria-label={`Remove ${host}`}
                title="Remove"
                disabled={saving.busy !== null}
                onClick={() => {
                  void saving.save(`egress ${host}`, (d) => ({
                    ...d,
                    machine: {
                      ...d.machine,
                      egress: (d.machine.egress ?? []).filter(
                        (h) => h !== host,
                      ),
                    },
                  }));
                }}
              >
                <Icon name="trash" size={15} />
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="machine-rows-muted">The machine can reach no host.</p>
      )}
      {open ? (
        <form
          className="machine-permission-form"
          onSubmit={(e) => void submit(e)}
        >
          <input
            aria-label="Host and port"
            placeholder="api.example.com:443"
            value={text}
            autoFocus
            onChange={(e) => {
              setText(e.target.value);
            }}
          />
          <button type="submit" disabled={!text.trim() || saving.busy !== null}>
            Allow
          </button>
          <button
            type="button"
            className="ghost"
            onClick={() => {
              setOpen(false);
              setText("");
            }}
          >
            Cancel
          </button>
        </form>
      ) : (
        <button
          type="button"
          className="small machine-permission-add"
          onClick={() => {
            setOpen(true);
          }}
        >
          <Icon name="plus" size={14} /> Allow a host
        </button>
      )}
    </Section>
  );
}
