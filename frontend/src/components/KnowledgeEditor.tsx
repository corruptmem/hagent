import type { KnowledgeAttachment, StoreAccess, StoreRef } from "../api/types";
import { KNOWLEDGE_EDITOR as TEXT } from "../help";
import { Explain } from "./Explain";
import { helpId } from "./helpProps";
import { TableWrap } from "./ui";

interface KnowledgeEditorProps {
  path: string;
  value: KnowledgeAttachment[];
  onChange: (value: KnowledgeAttachment[]) => void;
  /** The private store of the agent. It must stay attached with read_write. */
  privateStore: StoreRef | null;
  /**
   * The stores that the user can attach, from `api/knowledge/stores`.
   * Without a list (the request failed), the editor asks for a store ID.
   */
  stores?: StoreRef[];
  /** Show the main-turn injection column. A code agent has no main turn
   * prompt, so its editor leaves the column out (TASK-66.13.2). */
  injectMain?: boolean;
}

const ACCESS: readonly StoreAccess[] = ["read", "read_write"];

/** The knowledge store attachments of a definition. */
export function KnowledgeEditor({
  path,
  value,
  onChange,
  privateStore,
  stores,
  injectMain = true,
}: KnowledgeEditorProps) {
  const names = new Map((stores ?? []).map((s) => [s.id, s.name]));
  if (privateStore)
    names.set(privateStore.id, `${privateStore.name} (private)`);
  const attached = new Set(value.map((a) => a.store_id));
  const update = (index: number, change: Partial<KnowledgeAttachment>) => {
    onChange(value.map((a, i) => (i === index ? { ...a, ...change } : a)));
  };

  return (
    <div className="knowledge" data-path={path}>
      <TableWrap>
        <table className="data">
          <thead>
            <tr>
              <th>{TEXT.store}</th>
              <th>
                {TEXT.access} <Explain term="knowledge.access" />
              </th>
              {injectMain ? (
                <th>
                  {TEXT.injectMain} <Explain term="knowledge.inject_main" />
                </th>
              ) : null}
              <th />
            </tr>
          </thead>
          <tbody>
            {value.length === 0 ? (
              <tr>
                <td colSpan={injectMain ? 4 : 3} className="muted">
                  {TEXT.empty}
                </td>
              </tr>
            ) : null}
            {value.map((attachment, index) => {
              const isPrivate = attachment.store_id === privateStore?.id;
              return (
                <tr key={index}>
                  <td>
                    {stores || isPrivate ? (
                      <span>
                        {names.get(attachment.store_id) ?? attachment.store_id}
                      </span>
                    ) : (
                      <input
                        type="text"
                        aria-label={`${TEXT.storeId} ${index + 1}`}
                        aria-describedby={helpId(path)}
                        placeholder={TEXT.storeId}
                        value={attachment.store_id}
                        onChange={(e) => {
                          update(index, { store_id: e.target.value.trim() });
                        }}
                      />
                    )}
                  </td>
                  <td>
                    <select
                      aria-label={`${TEXT.access} ${index + 1}`}
                      aria-describedby={helpId(path)}
                      value={attachment.access}
                      disabled={isPrivate}
                      onChange={(e) => {
                        update(index, {
                          access: e.target.value as StoreAccess,
                        });
                      }}
                    >
                      {ACCESS.map((a) => (
                        <option key={a} value={a}>
                          {a}
                        </option>
                      ))}
                    </select>
                  </td>
                  {injectMain ? (
                    <td>
                      <input
                        type="checkbox"
                        aria-label={`${TEXT.injectMain} ${index + 1}`}
                        aria-describedby={helpId(path)}
                        checked={attachment.inject_main}
                        onChange={(e) => {
                          update(index, { inject_main: e.target.checked });
                        }}
                      />
                    </td>
                  ) : null}
                  <td>
                    <button
                      type="button"
                      disabled={isPrivate}
                      onClick={() => {
                        onChange(value.filter((_, i) => i !== index));
                      }}
                    >
                      Remove
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </TableWrap>
      {stores ? (
        <select
          aria-label="Attach a store"
          aria-describedby={helpId(path)}
          value=""
          onChange={(e) => {
            if (e.target.value) {
              onChange([
                ...value,
                {
                  store_id: e.target.value,
                  access: "read",
                  inject_main: false,
                },
              ]);
            }
          }}
        >
          <option value="">{TEXT.attach}</option>
          {stores
            .filter((s) => !attached.has(s.id))
            .map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
        </select>
      ) : (
        <button
          type="button"
          aria-describedby={helpId(path)}
          onClick={() => {
            onChange([
              ...value,
              { store_id: "", access: "read", inject_main: false },
            ]);
          }}
        >
          Attach a store
        </button>
      )}
    </div>
  );
}
