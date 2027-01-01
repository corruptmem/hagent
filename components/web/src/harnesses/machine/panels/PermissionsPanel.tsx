/**
 * The /permissions panel (TASK-210.28): the HA entities and domains with
 * Read or Control, the HA services (TASK-248.3), the rights on the automations
 * (TASK-290, `AutomationRights.tsx`), the allowed models, the
 * peer agents, the radio scope, the hosts of the egress allowlist and the tools of the model
 * provider (TASK-293.5).
 *
 * Each edit is one save of the definition (`changeDefinition.ts`): it makes
 * one version, so /versions can revert it. The app checks each save. The
 * agent never takes part: the channel has no route that writes the
 * definition. `haAccess.ts` maps the HA rows to the definition.
 */
import { Link } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { useId, useState, type ReactNode, type SyntheticEvent } from "react";
import {
  effectivePermissionsQuery,
  haCatalogQuery,
} from "../../../api/machinePermissions";
import { integrationQuery } from "../../../api/integration";
import { agentQuery, agentsQuery, settingsQuery } from "../../../api/queries";
import type { Agent, AgentDefinition, ProviderTool } from "../../../api/types";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { Dialog, Icon, Loading } from "../../../components/ui";
import { INTEGRATION, STANDARD_HOSTS_TEXT } from "../../../help";
import { chatTime } from "../../../screens/inspect/format";
import { useSave, type Change, type Saving } from "../useSave";
import { HOST_TIMES, withHost, withoutHost, type HostTime } from "../hostTime";
import { StandardHosts } from "../StandardHosts";
import { useNow } from "../useNow";
import {
  AccessError,
  addAll,
  addService,
  addTarget,
  canRemove,
  canSwitch,
  firstControl,
  firstControlText,
  hasControl,
  haRows,
  needsRegistry,
  lostRead,
  registryOf,
  isIndirect,
  removalEffect,
  removeService,
  removeTarget,
  setAccess,
  setAnyService,
  sourceText,
  type Access,
  type FirstControl,
  type HaRow,
  type Registry,
} from "../haAccess";
import { machineChatApi, machineChatKeys } from "../../../api/machineChat";
import { ExceptionButton, TargetPicker } from "./ScopeExceptions";
import { Automations } from "./AutomationRights";
import type { PanelProps } from "./registry";

export default function PermissionsPanel({ agentId }: PanelProps) {
  const agent = useQuery(agentQuery(agentId));
  if (agent.data) return <Permissions agent={agent.data} />;
  if (agent.error) return <ErrorMessage error={agent.error} />;
  return <Loading />;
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
      <Services agent={agent} saving={saving} />
      <Automations agent={agent} saving={saving} />
      <Models agent={agent} />
      <ProviderTools agent={agent} saving={saving} />
      <Peers agent={agent} saving={saving} />
      <Radio agent={agent} saving={saving} />
      <Notes agent={agent} saving={saving} />
      <ConfigFiles agent={agent} saving={saving} />
      <Network agent={agent} saving={saving} />
    </div>
  );
}

export function Section({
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
      {d.tools.ha.admin ? (
        <p className="machine-rows-muted" role="status">
          Admin: the agent has each entity and each service. Change admin in the
          definition.
        </p>
      ) : null}
      {d.tools.ha.read.except || d.tools.ha.control.except ? (
        <Exceptions agent={agent} saving={saving} editable={editable} />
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
          definition={d}
          hasAll={d.tools.ha.read.all || d.tools.ha.control.all}
        />
      ) : null}
    </Section>
  );
}

function Exceptions({
  agent,
  saving,
  editable,
}: {
  agent: Agent;
  saving: Saving;
  editable: boolean;
}) {
  const ha = agent.definition.tools.ha;
  const resolved = useQuery(effectivePermissionsQuery(agent.id, agent.version));
  const view = resolved.data;
  return (
    <div className="machine-exceptions">
      <p>
        Exceptions apply to every target below. A Read exception also blocks
        Control.
      </p>
      {(["read", "control"] as const).map((key) => {
        const rules = Object.entries(ha[key].except ?? {}).filter(
          ([, ids]) => ids.length,
        );
        if (!rules.length) return null;
        return (
          <div key={key}>
            <span>
              {key === "read" ? "Read" : "Control"} exceptions ·{" "}
              {rules
                .map(([kind, ids]) => kind + " " + ids.join(", "))
                .join(" · ")}
            </span>{" "}
            {editable ? (
              <ExceptionButton
                access={key}
                rules={ha[key].except}
                saving={saving}
              />
            ) : null}
          </div>
        );
      })}
      {resolved.error ? (
        <ErrorMessage error={resolved.error} />
      ) : !view ? (
        <Loading />
      ) : view.registry_stale ||
        view.version !== agent.version ||
        !view.ha.read ||
        !view.ha.control ? (
        <p role="status">The current scope is unavailable.</p>
      ) : (
        <details>
          <summary>Entities after exceptions</summary>
          <p>
            Read ·{" "}
            {view.ha.read.all
              ? "All entities"
              : view.ha.read.entities.join(", ") || "None"}
          </p>
          <p>
            Control ·{" "}
            {view.ha.control.all
              ? "All entities"
              : view.ha.control.entities.join(", ") || "None"}
          </p>
        </details>
      )}
    </div>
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
  const [moving, setMoving] = useState(false);
  const ha = definition.tools.ha;
  const lost = moving ? lostRead(definition, reg) : [];
  const exceptions = Object.entries(ha.control.except ?? {}).filter(
    ([, ids]) => ids.length,
  );
  // The effect of a removal that cuts the HA access of the agent. The
  // dialog names it before the save (TASK-246).
  const [effect, setEffect] = useState<string | null>(null);
  // The effect of a first Control target on the services (review M1).
  const [first, setFirst] = useState<FirstControl | null>(null);
  const change: (access: Access) => Change = (access) => (d) =>
    setAccess(d, row, access, reg);
  const set = (access: Access) => {
    if (access === "read" && row.kind !== "entities" && exceptions.length) {
      setMoving(true);
      return;
    }
    const found = firstControlOf(definition, change(access));
    if (found !== null) setFirst(found);
    else void saving.save(key, change(access));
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
    <li className="machine-permission-row machine-ha-row" aria-busy={busy}>
      {moving ? (
        <Dialog
          label={`Move ${name} to Read?`}
          onClose={() => {
            setMoving(false);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setMoving(false);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className="primary"
                disabled={saving.busy !== null}
                onClick={() => {
                  setMoving(false);
                  void saving.save(key, change("read"));
                }}
              >
                Move to Read
              </button>
            </>
          }
        >
          <p className="machine-exceptions">
            These Control exceptions will also apply to Read. Other targets and
            inputs lose Read for matching entities.
          </p>
          <p className="machine-exceptions">
            {exceptions
              .map(([kind, ids]) => kind + " " + ids.join(", "))
              .join(" · ")}
          </p>
          {lost.length ? (
            <p className="machine-exceptions">
              The agent will lose Read for {lost.slice(0, 6).join(", ")}
              {lost.length > 6 ? ` and ${String(lost.length - 6)} more` : ""}.
            </p>
          ) : null}
        </Dialog>
      ) : null}
      {row.blocked ? (
        <span className="machine-permission-limit">
          Blocked by an exception
        </span>
      ) : switchable ? (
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
        {!row.blocked && row.access === "control" && row.limit.length ? (
          <span className="machine-permission-limit">
            {`Control: ${nameText(row.limit.join(", "), 200)} only`}
          </span>
        ) : null}
      </span>
      {row.kind !== "entities" && !ha.admin && !locked ? (
        <ExceptionButton
          target={name}
          access={row.access}
          rules={ha[row.access].except}
          saving={saving}
        />
      ) : null}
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
      {first !== null ? (
        <FirstControlDialog
          name={name}
          effect={first}
          saving={saving}
          onClose={() => {
            setFirst(null);
          }}
          onSave={(anyOff) => {
            setFirst(null);
            void saving.save(key, withAnyOff(change("control"), anyOff));
          }}
        />
      ) : null}
    </li>
  );
}

/** The effect of a change on the services when it gives the first Control
 * target, or null. A change that fails gives null: the save shows the
 * refusal. */
function firstControlOf(
  definition: AgentDefinition,
  change: Change,
): FirstControl | null {
  try {
    return firstControl(definition, change(definition));
  } catch {
    return null;
  }
}

/** The change, then "Any service" off when `anyOff`: one save, so one
 * version. */
function withAnyOff(change: Change, anyOff: boolean): Change {
  return anyOff ? (d) => setAnyService(change(d), false) : change;
}

/** The question before a first Control target (review M1). With "Any
 * service" on, it offers to keep it or to turn it off. */
function FirstControlDialog({
  name,
  effect,
  saving,
  onClose,
  onSave,
}: {
  name: string;
  effect: FirstControl;
  saving: Saving;
  onClose: () => void;
  onSave: (anyOff: boolean) => void;
}) {
  return (
    <Dialog
      label={`Give Control of ${name}?`}
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          {effect.any ? (
            <>
              <button
                type="button"
                disabled={saving.busy !== null}
                onClick={() => {
                  onSave(true);
                }}
              >
                Turn Any service off
              </button>
              <button
                type="button"
                className="primary"
                disabled={saving.busy !== null}
                onClick={() => {
                  onSave(false);
                }}
              >
                Keep Any service
              </button>
            </>
          ) : (
            <button
              type="button"
              className="primary"
              disabled={saving.busy !== null}
              onClick={() => {
                onSave(false);
              }}
            >
              Give Control
            </button>
          )}
        </>
      }
    >
      <p>This is the first Control row of the agent.</p>
      {firstControlText(effect).map((line) => (
        <p key={line}>{line}</p>
      ))}
      <p>A revert in /versions takes the change back.</p>
    </Dialog>
  );
}

/** The most suggestions in the list of the field. */
const SUGGESTIONS = 50;

function AddTarget({
  saving,
  reg,
  definition,
  hasAll,
}: {
  saving: Saving;
  reg: Registry | null;
  definition: AgentDefinition;
  hasAll: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  // "All entities" in place of a typed name (TASK-246).
  const [all, setAll] = useState(false);
  const everything = all && !hasAll;
  const [access, setAccessChoice] = useState<Access>("read");
  // The effect of a first Control target on the services (review M1).
  const [first, setFirst] = useState<FirstControl | null>(null);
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
  const name = text.trim();
  const change: Change = everything
    ? (d) => addAll(d, access)
    : (d) => addTarget(d, name, access, reg);
  const add = async (anyOff: boolean) => {
    setFirst(null);
    const done = await saving.save(
      everything ? "ha add all" : `ha add ${name}`,
      withAnyOff(change, anyOff),
    );
    if (done) {
      setText("");
      setAll(false);
      setOpen(false);
    }
  };
  const submit = async (e: SyntheticEvent) => {
    e.preventDefault();
    if (!everything && !name) return;
    const found = firstControlOf(definition, change);
    if (found !== null) setFirst(found);
    else await add(false);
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
      {everything ? null : <TargetPicker text={text} onText={setText} />}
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
      {first !== null ? (
        <FirstControlDialog
          name={everything ? "all entities" : name}
          effect={first}
          saving={saving}
          onClose={() => {
            setFirst(null);
          }}
          onSave={(anyOff) => {
            void add(anyOff);
          }}
        />
      ) : null}
    </form>
  );
}

/** The services that the agent can call: "Any service" (`services.any`)
 * and the list (`services.allow`), TASK-248.3. */
function Services({ agent, saving }: { agent: Agent; saving: Saving }) {
  const ha = agent.definition.tools.ha;
  const { any, allow } = ha.services;
  const rows = haRows(agent.definition);
  const hasTarget = rows.length > 0;
  const controlRows = rows.some((r) => r.access === "control");
  const [confirmOff, setConfirmOff] = useState(false);
  if (ha.admin) {
    return (
      <Section title="Services">
        <p className="machine-rows-muted">Admin: each service.</p>
      </Section>
    );
  }
  const setAny = (value: boolean) => {
    setConfirmOff(false);
    void saving.save("services any", (d) => setAnyService(d, value));
  };
  return (
    <Section title="Services">
      <label className="machine-permission-all">
        <input
          type="checkbox"
          checked={any}
          disabled={!hasTarget || saving.busy !== null}
          onChange={(e) => {
            if (e.target.checked) setAny(true);
            else setConfirmOff(true);
          }}
        />
        Any service
      </label>
      <p className="machine-rows-muted">
        Any service never covers scripts, automations, scenes and other indirect
        services. Add each of those by name.
      </p>
      {allow.length ? (
        <ul className="machine-permission-rows" aria-label="Allowed services">
          {allow.map((name) => (
            <li
              key={name}
              className="machine-permission-row"
              aria-busy={saving.busy === `service ${name}`}
            >
              <span className="machine-permission-name">
                <code>{name}</code>
                {isIndirect(name) ? (
                  <span className="machine-permission-limit">
                    Indirect: Any service does not cover it
                  </span>
                ) : null}
              </span>
              <button
                type="button"
                className="ghost icon-only machine-skill-bin"
                aria-label={`Remove ${name}`}
                title="Remove"
                disabled={saving.busy !== null}
                onClick={() => {
                  void saving.save(`service ${name}`, (d) =>
                    removeService(d, name),
                  );
                }}
              >
                <Icon name="trash" size={15} />
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      {!hasTarget ? (
        <p className="machine-rows-muted" role="status">
          The services need a Read or Control target. Add one first.
        </p>
      ) : any && !hasControl(agent.definition) ? (
        <p className="machine-rows-muted" role="status">
          Any service has no effect until a Control row exists.
        </p>
      ) : !any && !allow.length ? (
        <p className="machine-rows-muted" role="status">
          {controlRows
            ? "The agent can call no service yet: its Control rows do nothing."
            : "The agent can call no service."}
        </p>
      ) : null}
      {hasTarget ? <AddService saving={saving} /> : null}
      {confirmOff ? (
        <Dialog
          label="Turn off Any service?"
          onClose={() => {
            setConfirmOff(false);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setConfirmOff(false);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className="primary"
                disabled={saving.busy !== null}
                onClick={() => {
                  setAny(false);
                }}
              >
                Turn off
              </button>
            </>
          }
        >
          <p>
            {allow.length
              ? `The agent can then call only these services: ${nameText(allow.join(", "), 400)}.`
              : "The agent can then call no service."}
          </p>
          <p>A revert in /versions gives the access back.</p>
        </Dialog>
      ) : null}
    </Section>
  );
}

function AddService({ saving }: { saving: Saving }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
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
        <Icon name="plus" size={14} /> Add a service
      </button>
    );
  }
  const query = text.trim().toLowerCase();
  const suggestions = (catalog.data?.services ?? [])
    .filter((s) => s.includes(query))
    .slice(0, SUGGESTIONS);
  const submit = async (e: SyntheticEvent) => {
    e.preventDefault();
    const name = text.trim();
    if (!name) return;
    const done = await saving.save(`service add ${name}`, (d) =>
      addService(d, name),
    );
    if (done) {
      setText("");
      setOpen(false);
    }
  };
  return (
    <form className="machine-permission-form" onSubmit={(e) => void submit(e)}>
      <input
        aria-label="Service"
        placeholder="light.turn_on or light.*"
        list={list}
        value={text}
        autoFocus
        onChange={(e) => {
          setText(e.target.value);
        }}
      />
      <datalist id={list}>
        {suggestions.map((s) => (
          <option key={s} value={s} />
        ))}
      </datalist>
      <button type="submit" disabled={!text.trim() || saving.busy !== null}>
        Add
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
      <ErrorMessage error={catalog.error} />
    </form>
  );
}

/** The allowed models of the machine type. A machine agent has no list of
 * its own (operator decision 2026-12-11). */
function Models({ agent }: { agent: Agent }) {
  const [search, setSearch] = useState("");
  const access = useQuery({
    queryKey: machineChatKeys.models(agent.id),
    queryFn: () => machineChatApi.models(agent.id),
    refetchInterval: 30_000,
  });
  const rows = access.data?.allowed_models ?? [];
  const visible = rows.filter((row) =>
    row.key.toLowerCase().includes(search.trim().toLowerCase()),
  );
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
      <ErrorMessage error={access.error} />
      {access.data?.model_problem ? <p>{access.data.model_problem}</p> : null}
      {access.isPending ? <Loading /> : null}
      {rows.length > 5 || search ? (
        <input
          type="search"
          aria-label="Search allowed models"
          placeholder="Search allowed models"
          value={search}
          onChange={(event) => {
            setSearch(event.target.value);
          }}
        />
      ) : null}
      {visible.length ? (
        <ul className="machine-model-access" aria-label="Model availability">
          {visible.map((row) => (
            <li key={row.key}>
              <code>{row.key}</code>
              <span className="meta">
                {row.callable ? "Available" : row.problem}
                {row.effort_cap ? ` · Maximum effort ${row.effort_cap}` : null}
              </span>
            </li>
          ))}
        </ul>
      ) : access.data ? (
        <p className="meta">No matching models.</p>
      ) : null}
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

/** The radio scope (TASK-254.3): one switch for the reads of the radio
 * store and the radio triggers. */
function Radio({ agent, saving }: { agent: Agent; saving: Saving }) {
  const on = agent.definition.tools.radio ?? false;
  return (
    <Section title="Radio">
      <ul className="machine-permission-rows" aria-label="Radio">
        <li
          className="machine-permission-row"
          aria-busy={saving.busy === "radio"}
        >
          <span className="machine-permission-name">Bluetooth scanners</span>
          <span className="meta">{on ? "Read" : "No access"}</span>
          <label className="switch">
            <input
              type="checkbox"
              role="switch"
              aria-label="Radio access"
              checked={on}
              disabled={saving.busy !== null}
              onChange={() => {
                void saving.save("radio", (d) => ({
                  ...d,
                  tools: { ...d.tools, radio: !on },
                }));
              }}
            />
          </label>
        </li>
      </ul>
    </Section>
  );
}

/** The right to change the notes of entities and devices (TASK-291). */
function Notes({ agent, saving }: { agent: Agent; saving: Saving }) {
  const on = agent.definition.tools.notes ?? false;
  return (
    <Section title="Notes">
      <ul className="machine-permission-rows" aria-label="Notes">
        <li
          className="machine-permission-row"
          aria-busy={saving.busy === "notes"}
        >
          <span className="machine-permission-name">
            Notes of entities and devices
          </span>
          <span className="meta">{on ? "Read and change" : "Read"}</span>
          <label className="switch">
            <input
              type="checkbox"
              role="switch"
              aria-label="Change notes"
              checked={on}
              disabled={saving.busy !== null}
              onChange={() => {
                void saving.save("notes", (d) => ({
                  ...d,
                  tools: { ...d.tools, notes: !on },
                }));
              }}
            />
          </label>
        </li>
      </ul>
    </Section>
  );
}

/** The right to the config files of HA (TASK-300). No setting writes with no
 * question. */
function ConfigFiles({ agent, saving }: { agent: Agent; saving: Saving }) {
  const on = agent.definition.tools.config_files ?? false;
  const link = useQuery({ ...integrationQuery(), enabled: on });
  const problem = on
    ? INTEGRATION.files[link.data?.config_files ?? "on"]
    : null;
  return (
    <Section title="Config files">
      <ul className="machine-permission-rows" aria-label="Config files">
        <li
          className="machine-permission-row"
          aria-busy={saving.busy === "config_files"}
        >
          <span className="machine-permission-name">
            Config files of Home Assistant
          </span>
          <span className="meta">
            {on ? "Read, and propose with approval" : "Off"}
          </span>
          <label className="switch">
            <input
              type="checkbox"
              role="switch"
              aria-label="Read config files and propose changes"
              checked={on}
              disabled={saving.busy !== null}
              onChange={() => {
                void saving.save("config_files", (d) => ({
                  ...d,
                  tools: { ...d.tools, config_files: !on },
                }));
              }}
            />
          </label>
        </li>
      </ul>
      {problem ? <p className="meta">{problem}</p> : null}
    </Section>
  );
}

const PROVIDER_TOOLS: { kind: ProviderTool; label: string; note: string }[] = [
  {
    kind: "web_search",
    label: "Web search",
    note: "OpenAI and Anthropic: $0.01 for each search, at most 10 in one call",
  },
  {
    kind: "mcp",
    label: "Remote MCP servers",
    note: "Only the hosts of the network list, on port 443",
  },
  {
    kind: "media_url",
    label: "Images and files from a URL",
    note: "Only the hosts of the network list, on port 443",
  },
];

/** The work that the model provider does in a model call (TASK-293.5). */
function ProviderTools({ agent, saving }: { agent: Agent; saving: Saving }) {
  const list = agent.definition.machine.provider_tools ?? [];
  return (
    <Section
      title="Tools of the model provider"
      aside={<span className="machine-rows-muted">Off by default</span>}
    >
      <ul
        className="machine-permission-rows"
        aria-label="Tools of the model provider"
      >
        {PROVIDER_TOOLS.map(({ kind, label, note }) => {
          const on = list.includes(kind);
          return (
            <li
              key={kind}
              className="machine-permission-row"
              aria-busy={saving.busy === `provider ${kind}`}
            >
              <span className="machine-permission-name">
                {label}
                <span className="machine-permission-limit">{note}</span>
              </span>
              <label className="switch">
                <input
                  type="checkbox"
                  role="switch"
                  aria-label={label}
                  checked={on}
                  disabled={saving.busy !== null}
                  onChange={() => {
                    void saving.save(`provider ${kind}`, (d) => {
                      const rest = (d.machine.provider_tools ?? []).filter(
                        (k) => k !== kind,
                      );
                      return {
                        ...d,
                        machine: {
                          ...d.machine,
                          provider_tools: on ? rest : [...rest, kind],
                        },
                      };
                    });
                  }}
                />
              </label>
            </li>
          );
        })}
      </ul>
    </Section>
  );
}

/** The end of a host that ends by itself (TASK-293.16). */
function HostEnd({ end, now }: { end: string | undefined; now: number }) {
  if (!end) return null;
  const ended = Date.parse(end) <= now;
  return (
    <span className="machine-permission-limit">
      {ended ? "Ended" : "Ends"} {chatTime(end, now)}
      {ended ? ". The machine cannot reach it." : ""}
    </span>
  );
}

function HostTimes() {
  return HOST_TIMES.map(({ value, label }) => (
    <option key={value} value={value}>
      {label}
    </option>
  ));
}

function Network({ agent, saving }: { agent: Agent; saving: Saving }) {
  const hosts = agent.definition.machine.egress ?? [];
  const standard = agent.definition.machine.egress_standard ?? false;
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [time, setTime] = useState<HostTime>("always");
  const ends = agent.definition.machine.egress_ends ?? {};
  // A host can end while the panel is open.
  const now = useNow(hosts.some((h) => ends[h]));
  const submit = async (e: SyntheticEvent) => {
    e.preventDefault();
    const host = text.trim();
    if (!host) return;
    const done = await saving.save("egress add", (d) =>
      withHost(d, host, time),
    );
    if (done) {
      setText("");
      setTime("always");
      setOpen(false);
    }
  };
  return (
    <Section
      title="Network"
      aside={<span className="machine-rows-muted">Only these hosts</span>}
    >
      <ul className="machine-permission-rows" aria-label="Network">
        <li
          className="machine-permission-row standard-hosts-row"
          aria-busy={saving.busy === "egress standard"}
        >
          <div className="machine-permission-name">
            {STANDARD_HOSTS_TEXT.name}
            <span className="machine-permission-limit">
              {STANDARD_HOSTS_TEXT.note}
            </span>
            <StandardHosts />
            <Link
              to="/settings/$scope/$page"
              params={{ scope: "machine", page: "network" }}
              className="machine-permission-link"
            >
              {STANDARD_HOSTS_TEXT.change}
            </Link>
          </div>
          <label className="switch">
            <input
              type="checkbox"
              role="switch"
              aria-label={STANDARD_HOSTS_TEXT.allow}
              checked={standard}
              disabled={saving.busy !== null}
              onChange={() => {
                void saving.save("egress standard", (d) => ({
                  ...d,
                  machine: { ...d.machine, egress_standard: !standard },
                }));
              }}
            />
          </label>
        </li>
      </ul>
      {hosts.length ? (
        <ul className="machine-permission-rows" aria-label="Allowed hosts">
          {hosts.map((host) => (
            <li
              key={host}
              className="machine-permission-row"
              aria-busy={saving.busy === `egress ${host}`}
            >
              <span className="machine-permission-name">
                <code>{host}</code>
                <HostEnd end={ends[host]} now={now} />
              </span>
              {ends[host] ? (
                <select
                  aria-label={`Renew ${host}`}
                  value=""
                  disabled={saving.busy !== null}
                  onChange={(e) => {
                    const next = e.target.value as HostTime;
                    void saving.save(`egress ${host}`, (d) =>
                      withHost(d, host, next),
                    );
                  }}
                >
                  <option value="" disabled>
                    Renew
                  </option>
                  <HostTimes />
                </select>
              ) : null}
              <button
                type="button"
                className="ghost icon-only machine-skill-bin"
                aria-label={`Remove ${host}`}
                title="Remove"
                disabled={saving.busy !== null}
                onClick={() => {
                  void saving.save(`egress ${host}`, (d) =>
                    withoutHost(d, host),
                  );
                }}
              >
                <Icon name="trash" size={15} />
              </button>
            </li>
          ))}
        </ul>
      ) : standard ? null : (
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
          <select
            aria-label="Time"
            value={time}
            onChange={(e) => {
              setTime(e.target.value as HostTime);
            }}
          >
            <HostTimes />
          </select>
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
