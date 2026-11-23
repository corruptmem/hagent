import { useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";
import { skillsQuery } from "../api/queries";
import type { SkillRef } from "../api/types";
import { SKILL_EDITOR as TEXT } from "../help";
import { helpId } from "./helpProps";
import { TableWrap } from "./ui";

interface SkillsEditorProps {
  path: string;
  value: SkillRef[];
  onChange: (value: SkillRef[]) => void;
}

const MAX_SKILLS = 20;

/**
 * The fallback skills of a definition (design section 13.7): a name and an
 * optional version for each skill. The name list suggests the shared
 * skills. An agent skill also works by name.
 */
export function SkillsEditor({ path, value, onChange }: SkillsEditorProps) {
  const skills = useQuery(skillsQuery("shared"));
  const [draft, setDraft] = useState("");
  const listId = useId();
  const names = (skills.data ?? []).map((s) => s.name);
  const taken = new Set(value.map((r) => r.name));
  const name = draft.trim();
  const add = () => {
    if (!name || taken.has(name) || value.length >= MAX_SKILLS) return;
    onChange([...value, { name, version: null }]);
    setDraft("");
  };
  return (
    <div className="skill-refs" data-path={path}>
      <TableWrap>
        <table className="data">
          <thead>
            <tr>
              <th>{TEXT.name}</th>
              <th>{TEXT.version}</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {value.length === 0 ? (
              <tr>
                <td colSpan={3} className="muted">
                  {TEXT.empty}
                </td>
              </tr>
            ) : null}
            {value.map((ref, index) => (
              <tr key={ref.name}>
                <td>{ref.name}</td>
                <td>
                  <input
                    type="number"
                    min={1}
                    step={1}
                    aria-label={`${TEXT.version} ${ref.name}`}
                    aria-describedby={helpId(path)}
                    placeholder={TEXT.current}
                    value={ref.version ?? ""}
                    onChange={(e) => {
                      const raw = e.target.value;
                      const version = raw === "" ? null : Number(raw);
                      onChange(
                        value.map((r, i) =>
                          i === index ? { ...r, version } : r,
                        ),
                      );
                    }}
                  />
                </td>
                <td>
                  <button
                    type="button"
                    onClick={() => {
                      onChange(value.filter((_, i) => i !== index));
                    }}
                  >
                    {TEXT.remove} {ref.name}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>
      <div className="row">
        <input
          id={path}
          type="text"
          list={listId}
          aria-label={TEXT.add}
          aria-describedby={helpId(path)}
          placeholder={TEXT.add}
          value={draft}
          onChange={(e) => {
            setDraft(e.target.value);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              add();
            }
          }}
        />
        <datalist id={listId}>
          {names
            .filter((n) => !taken.has(n))
            .map((n) => (
              <option key={n} value={n} />
            ))}
        </datalist>
        <button
          type="button"
          onClick={add}
          disabled={!name || taken.has(name) || value.length >= MAX_SKILLS}
        >
          {TEXT.addButton}
        </button>
      </div>
    </div>
  );
}
