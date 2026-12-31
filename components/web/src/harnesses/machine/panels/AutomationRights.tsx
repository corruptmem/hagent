/**
 * The rights of a machine agent on the automations of HA (TASK-290), a section
 * of the /permissions panel. The operator gives view, run, propose and change
 * apart.
 *
 * HA runs an automation with full rights. So a right to run or to write one
 * reaches entities outside the HA access of the agent. The section says so. It
 * shows no narrower form, because that would be a false limit. `change` needs a
 * confirmation, and an agent cannot ask for it.
 */
import { useQuery } from "@tanstack/react-query";
import { useId, useState, type ReactNode, type SyntheticEvent } from "react";
import { haCatalogQuery } from "../../../api/machinePermissions";
import type {
  Agent,
  AgentDefinition,
  AutomationRights,
} from "../../../api/types";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { Dialog, Icon } from "../../../components/ui";
import type { Saving } from "../useSave";
import { Section } from "./PermissionsPanel";

const NONE: AutomationRights = {
  view: false,
  run: { all: false, entities: [] },
  propose: false,
  change: false,
};
const SUGGESTIONS = 50;

type Edit = (rights: AutomationRights) => AutomationRights;

function edited(d: AgentDefinition, edit: Edit): AgentDefinition {
  const ha = d.tools.ha;
  const automations = edit(ha.automations ?? NONE);
  return { ...d, tools: { ...d.tools, ha: { ...ha, automations } } };
}

export function Automations({
  agent,
  saving,
}: {
  agent: Agent;
  saving: Saving;
}) {
  const ha = agent.definition.tools.ha;
  const rights = ha.automations ?? NONE;
  const [confirm, setConfirm] = useState(false);
  const save = (key: string, edit: Edit) =>
    saving.save(`automations ${key}`, (d) => edited(d, edit));
  if (ha.admin) {
    return (
      <Section title="Automations">
        <p className="machine-rows-muted">
          Admin: the agent can view, run and change each automation with no
          question.
        </p>
      </Section>
    );
  }
  const row = (
    key: string,
    name: string,
    text: ReactNode,
    on: boolean,
    toggle: () => void,
  ) => (
    <li
      className="machine-permission-row"
      aria-busy={saving.busy === `automations ${key}`}
    >
      <span className="machine-permission-name">
        {name}
        <span className="machine-permission-limit">{text}</span>
      </span>
      <label className="switch">
        <input
          type="checkbox"
          role="switch"
          aria-label={`Automations: ${name}`}
          checked={on}
          disabled={saving.busy !== null}
          onChange={toggle}
        />
      </label>
    </li>
  );
  const writes = rights.propose || rights.change;
  return (
    <Section title="Automations">
      <p className="machine-rows-muted">
        Home Assistant runs an automation with full rights. So an automation can
        control each entity, also outside the access above. hagent cannot limit
        what an automation does.
      </p>
      {rights.change ? (
        <p className="machine-permissions-warning" role="status">
          This agent can write automations with no question. So it can control
          each entity and call each service of Home Assistant.
        </p>
      ) : null}
      <ul className="machine-permission-rows" aria-label="Automations">
        {row(
          "view",
          "View",
          "Read each automation, its content and its last runs. The content can hold private data.",
          rights.view,
          () => void save("view", (r) => ({ ...r, view: !rights.view })),
        )}
        {row(
          "run",
          "Run each automation",
          "Start it, and switch it on and off. This can have an effect outside the access of the agent.",
          rights.run.all,
          () =>
            void save("run", (r) => ({
              ...r,
              run: { ...r.run, all: !rights.run.all },
            })),
        )}
        {rights.run.entities.map((name) => (
          <li
            key={name}
            className="machine-permission-row"
            aria-busy={saving.busy === `automations ${name}`}
          >
            <span className="machine-permission-name">
              <code>{name}</code>
              <span className="machine-permission-limit">
                {rights.run.all
                  ? "Run (the agent can run each one now)"
                  : "Run: start it, and switch it on and off"}
              </span>
            </span>
            <button
              type="button"
              className="ghost icon-only machine-skill-bin"
              aria-label={`Remove ${name}`}
              title="Remove"
              disabled={saving.busy !== null}
              onClick={() =>
                void save(name, (r) => ({
                  ...r,
                  run: {
                    ...r.run,
                    entities: r.run.entities.filter((e) => e !== name),
                  },
                }))
              }
            >
              <Icon name="trash" size={16} />
            </button>
          </li>
        ))}
        {row(
          "propose",
          "Propose",
          "Send a new or changed automation. A person sees the difference and approves each one.",
          rights.propose,
          () =>
            void save("propose", (r) => ({ ...r, propose: !rights.propose })),
        )}
        {row(
          "change",
          "Change with no question",
          "Write a new or changed automation at once. The agent cannot ask for this right.",
          rights.change,
          () => {
            if (rights.change)
              void save("change", (r) => ({ ...r, change: false }));
            else setConfirm(true);
          },
        )}
      </ul>
      {writes && !rights.view ? (
        <p className="machine-rows-muted" role="status">
          With View off, the agent can only add automations. A change of one
          needs View too.
        </p>
      ) : null}
      {rights.run.all ? null : <AddAutomation save={save} saving={saving} />}
      {confirm ? (
        <Dialog
          label="Let the agent write automations with no question?"
          onClose={() => {
            setConfirm(false);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setConfirm(false);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className="danger"
                disabled={saving.busy !== null}
                onClick={() => {
                  setConfirm(false);
                  void save("change", (r) => ({ ...r, change: true }));
                }}
              >
                Give full access through automations
              </button>
            </>
          }
        >
          <p>
            Home Assistant runs an automation with full rights. With this right,
            the agent can control each entity and call each service, for example
            open a lock or switch off an alarm. The access above is then no
            limit.
          </p>
          <p>
            No person sees a change before Home Assistant has it. Each change
            has a card in the chat, and you can undo it there.
          </p>
          <p>
            With Propose, a person approves each change. That is the safer
            choice.
          </p>
        </Dialog>
      ) : null}
    </Section>
  );
}

/** Let the agent run one automation. */
function AddAutomation({
  save,
  saving,
}: {
  save: (key: string, edit: Edit) => Promise<boolean>;
  saving: Saving;
}) {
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
        <Icon name="plus" size={14} /> Let it run an automation
      </button>
    );
  }
  const query = text.trim().toLowerCase();
  const suggestions = (catalog.data?.entities ?? [])
    .filter((e) => e.domain === "automation")
    .filter(
      (e) =>
        e.entity_id.includes(query) || e.name.toLowerCase().includes(query),
    )
    .slice(0, SUGGESTIONS);
  const submit = async (e: SyntheticEvent) => {
    e.preventDefault();
    const name = text.trim();
    if (!name) return;
    const done = await save(name, (r) =>
      r.run.entities.includes(name)
        ? r
        : { ...r, run: { ...r.run, entities: [...r.run.entities, name] } },
    );
    if (done) {
      setText("");
      setOpen(false);
    }
  };
  return (
    <form className="machine-permission-form" onSubmit={(e) => void submit(e)}>
      <input
        aria-label="Automation"
        placeholder="automation.night_light"
        list={list}
        value={text}
        autoFocus
        onChange={(e) => {
          setText(e.target.value);
        }}
      />
      <datalist id={list}>
        {suggestions.map((e) => (
          <option key={e.entity_id} value={e.entity_id}>
            {nameText(e.name, 80)}
          </option>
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
