import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import { api } from "../../api/client";
import {
  agentsQuery,
  keys,
  skillQuery,
  skillVersionQuery,
} from "../../api/queries";
import type { SkillDetail, SkillImportResult } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { formatBytes, formatTime } from "../../components/format";
import { HelpText, Intro } from "../../components/helpText";
import { helpId } from "../../components/helpProps";
import {
  CodeBlock,
  Dialog,
  Loading,
  PageHeader,
  StatusChip,
  TableWrap,
} from "../../components/ui";
import { SKILL_FIELDS, SKILL_TEXT } from "../../help";
import { SkillOwner } from "./SkillsList";
import { sourceText } from "./skillText";

/** One skill: its source, versions, text and files, and the actions. */
export function SkillView({ skillId }: { skillId: string }) {
  const skill = useQuery(skillQuery(skillId));
  const agents = useQuery(agentsQuery());
  const names = new Map((agents.data ?? []).map((a) => [a.id, a.name]));
  if (skill.isPending) return <Loading />;
  if (skill.isError) return <ErrorMessage error={skill.error} />;
  const data = skill.data;
  return (
    <section>
      <PageHeader title={data.name}>
        <Actions skill={data} />
      </PageHeader>
      <Intro id="skill" />
      <p>{data.description}</p>
      <dl className="facts">
        <dt>Owner</dt>
        <dd>
          <SkillOwner skill={data} names={names} />
        </dd>
        <dt>Source</dt>
        <dd>
          {sourceText(data)}
          {data.source.pin ? (
            <span className="muted"> (pin {data.source.pin.slice(0, 12)})</span>
          ) : null}
        </dd>
        {data.promoted_from ? (
          <>
            <dt>Promoted from</dt>
            <dd>{names.get(data.promoted_from) ?? data.promoted_from}</dd>
          </>
        ) : null}
        <dt>Version</dt>
        <dd>
          {data.version} ({formatBytes(data.size)})
        </dd>
      </dl>
      <p className="muted">
        {data.shared ? SKILL_TEXT.readOnly : SKILL_TEXT.agentOwned}
      </p>
      <Versions skill={data} />
    </section>
  );
}

function Actions({ skill }: { skill: SkillDetail }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const [confirm, setConfirm] = useState<"delete" | "promote" | null>(null);
  const [ref, setRef] = useState("");
  const [result, setResult] = useState<SkillImportResult | null>(null);
  const refresh = () => client.invalidateQueries({ queryKey: keys.skills });
  const update = useMutation({
    mutationFn: () => api.updateSkill(skill.id, ref.trim() || undefined),
    onSuccess: async (r) => {
      setResult(r);
      await refresh();
    },
  });
  const promote = useMutation({
    mutationFn: () => api.promoteSkill(skill.id),
    onSuccess: async () => {
      setConfirm(null);
      await refresh();
    },
  });
  const remove = useMutation({
    mutationFn: () => api.deleteSkill(skill.id),
    onSuccess: async () => {
      setConfirm(null);
      await refresh();
      await navigate({ to: "/skills" });
    },
  });
  const imported = skill.source.kind === "url" || skill.source.kind === "git";
  return (
    <>
      {imported ? (
        <form
          className="inline"
          aria-label="Update skill"
          onSubmit={(e) => {
            e.preventDefault();
            update.mutate();
          }}
        >
          {skill.source.kind === "git" ? (
            <>
              <label htmlFor="skill-update-ref">
                {SKILL_FIELDS.updateRef.label}
              </label>
              <input
                id="skill-update-ref"
                aria-describedby={helpId("skill.updateRef")}
                placeholder={skill.source.ref ?? ""}
                value={ref}
                onChange={(e) => {
                  setRef(e.target.value);
                }}
              />
              <HelpText path="skill.updateRef" text={SKILL_FIELDS.updateRef} />
            </>
          ) : null}
          <button
            type="submit"
            disabled={update.isPending}
            aria-busy={update.isPending}
          >
            {SKILL_TEXT.update}
          </button>
        </form>
      ) : null}
      {!skill.shared ? (
        <button
          type="button"
          onClick={() => {
            setConfirm("promote");
          }}
        >
          {SKILL_TEXT.promote}
        </button>
      ) : null}
      <button
        type="button"
        className="danger"
        onClick={() => {
          setConfirm("delete");
        }}
      >
        {SKILL_TEXT.delete}
      </button>
      <ErrorMessage error={update.error} />
      {result && !result.changed ? (
        <p role="status">{SKILL_TEXT.unchanged}</p>
      ) : null}
      {result && result.skipped.length ? (
        <p className="muted">
          {SKILL_TEXT.skipped} {result.skipped.join(", ")}
        </p>
      ) : null}
      {confirm ? (
        <Dialog
          label={confirm === "delete" ? SKILL_TEXT.delete : SKILL_TEXT.promote}
          onClose={() => {
            setConfirm(null);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setConfirm(null);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className={confirm === "delete" ? "danger" : "primary"}
                disabled={promote.isPending || remove.isPending}
                onClick={() => {
                  if (confirm === "delete") remove.mutate();
                  else promote.mutate();
                }}
              >
                {confirm === "delete" ? "Delete" : "Promote"}
              </button>
            </>
          }
        >
          <p>
            {confirm === "delete"
              ? SKILL_TEXT.deleteConfirm
              : SKILL_TEXT.promoteConfirm}
          </p>
          <ErrorMessage error={promote.error ?? remove.error} />
        </Dialog>
      ) : null}
    </>
  );
}

function Versions({ skill }: { skill: SkillDetail }) {
  const [selected, setSelected] = useState(skill.version);
  const version = useQuery({
    ...skillVersionQuery(skill.id, selected),
    enabled: selected !== skill.current.version,
  });
  const shown =
    selected === skill.current.version ? skill.current : version.data;
  return (
    <>
      <h2>Versions</h2>
      <TableWrap>
        <table className="data">
          <thead>
            <tr>
              <th>Version</th>
              <th>Time</th>
              <th>Author</th>
              <th>Note</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {skill.versions.map((v) => (
              <tr key={v.version}>
                <td>{v.version}</td>
                <td>{formatTime(v.created_at)}</td>
                <td>{v.author_agent_id ?? "operator"}</td>
                <td>{v.note}</td>
                <td>
                  {v.version === selected ? (
                    <StatusChip tone="info">shown</StatusChip>
                  ) : (
                    <button
                      type="button"
                      onClick={() => {
                        setSelected(v.version);
                      }}
                    >
                      Show version {v.version}
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>
      <ErrorMessage error={version.error} />
      {shown ? (
        <>
          <h3>SKILL.md (version {shown.version})</h3>
          <CodeBlock variant="content" label="SKILL.md">
            {shown.text}
          </CodeBlock>
          {Object.keys(shown.file_text).length ? (
            <>
              <h3>{SKILL_TEXT.files}</h3>
              {Object.entries(shown.file_text).map(([path, text]) => (
                <details key={path}>
                  <summary>{path}</summary>
                  <CodeBlock variant="content" label={path}>
                    {text}
                  </CodeBlock>
                </details>
              ))}
            </>
          ) : null}
        </>
      ) : (
        <Loading />
      )}
    </>
  );
}
