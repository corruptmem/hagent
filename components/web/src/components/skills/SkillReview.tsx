import type { SkillPreview } from "../../api/types";
import { SKILL_FINDER, SKILL_TEXT } from "../../help";
import { formatBytes } from "../format";
import { visible } from "../plainText";
import { CodeBlock, LazyDetails } from "../ui";
import { placeText } from "./skillSource";

/**
 * What an import saves, before the operator installs it (TASK-230): the
 * source with its commit, the text of `SKILL.md` and each file. The text
 * comes from the internet: it shows as plain text only, with each hidden
 * character as its code.
 */
export function SkillReview({ preview }: { preview: SkillPreview }) {
  const { source } = preview;
  const files = Object.entries(preview.file_text);
  return (
    <div className="skill-review">
      <dl>
        <dt>Source</dt>
        <dd>{visible(placeText(source.url, source.path))}</dd>
        {source.kind === "git" && source.pin ? (
          <>
            <dt>Commit</dt>
            <dd>
              <code>{source.pin}</code>
            </dd>
          </>
        ) : null}
        <dt>Size</dt>
        <dd>{formatBytes(preview.size)}</dd>
      </dl>
      {preview.commit_link ? (
        <p className="warning-box">{SKILL_FINDER.commitLink}</p>
      ) : null}
      {preview.model_invocable ? null : (
        <p className="warning-box">{SKILL_FINDER.notInvocable}</p>
      )}
      {preview.warnings.length ? (
        <p className="warning-box">
          {SKILL_FINDER.warning}{" "}
          {visible(preview.warnings.map((w) => w.file).join(", "))}
        </p>
      ) : null}
      <p className="muted">{SKILL_FINDER.trust}</p>
      <CodeBlock variant="content" label="SKILL.md">
        {visible(preview.text)}
      </CodeBlock>
      {files.length ? (
        <div role="group" aria-label={SKILL_TEXT.files}>
          {files.map(([path, text]) => (
            <LazyDetails
              key={path}
              summary={`${visible(path)} (${formatBytes(new Blob([text]).size)})`}
            >
              {() => (
                <CodeBlock variant="content" label={visible(path)}>
                  {visible(text)}
                </CodeBlock>
              )}
            </LazyDetails>
          ))}
        </div>
      ) : null}
      {preview.skipped.length ? (
        <p className="muted">
          {SKILL_TEXT.skipped} {visible(preview.skipped.join(", "))}
        </p>
      ) : null}
    </div>
  );
}
