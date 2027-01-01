import { memo, useEffect, useMemo, useState, type ReactNode } from "react";
import {
  codeLanguage,
  highlightCode,
  type CodeRange,
} from "./highlight/highlightCode";
import { Icon } from "./ui/Icon";
import { visible } from "./plainText";

function coloredCode(text: string, ranges: CodeRange[]): ReactNode[] {
  const nodes: ReactNode[] = [];
  let offset = 0;
  for (const [start, end, tone] of ranges) {
    if (start > offset) nodes.push(text.slice(offset, start));
    nodes.push(
      <span key={start} className={`md-code-${tone}`}>
        {text.slice(start, end)}
      </span>,
    );
    offset = end;
  }
  nodes.push(text.slice(offset));
  return nodes;
}

function diffCode(text: string): ReactNode {
  const lines = text.split("\n");
  if (lines.length > 4096) return text;
  return lines.flatMap((line, i) => {
    const tone = line.startsWith("@@")
      ? "hunk"
      : line.startsWith("+")
        ? "add"
        : line.startsWith("-")
          ? "del"
          : undefined;
    return [
      i > 0 ? "\n" : "",
      tone ? (
        <span className={`md-diff-${tone}`} key={i}>
          {line}
        </span>
      ) : (
        line
      ),
    ];
  });
}

async function copyCode(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    // Some browsers restrict clipboard access to the document.
  }
  const active = document.activeElement;
  const input = document.createElement("textarea");
  input.value = text;
  input.readOnly = true;
  input.className = "md-copy-buffer";
  document.body.append(input);
  try {
    input.select();
    input.setSelectionRange(0, text.length);
    // Plain HTTP has no Clipboard API.
    // eslint-disable-next-line @typescript-eslint/no-deprecated
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    input.remove();
    if (active instanceof HTMLElement) active.focus({ preventScroll: true });
  }
}

/** Keep the same code box while the fence grows and when the colors arrive. */
export const MarkdownCode = memo(function MarkdownCode({
  text,
  lang,
  closed,
}: {
  text: string;
  lang: string;
  closed: boolean;
}) {
  const label = (lang.split(/\s/, 1)[0] ?? "").slice(0, 32);
  // Small snippets can show invisible controls without changing the copied source.
  const displayText = useMemo(
    () => (text.split("\n", 13).length <= 12 ? visible(text) : text),
    [text],
  );
  const language =
    closed && displayText === text ? codeLanguage(label) : undefined;
  const [color, setColor] = useState<{
    text: string;
    language: string;
    ranges: CodeRange[];
  }>();
  const [copy, setCopy] = useState<{ text: string; ok: boolean }>();

  useEffect(() => {
    if (!language || !text) return;
    return highlightCode(text, language, (ranges) => {
      if (ranges) setColor({ text, language, ranges });
    });
  }, [language, text]);

  const diff =
    closed &&
    (label.toLowerCase() === "diff" || label.toLowerCase() === "patch");
  const shown = useMemo(() => {
    if (diff) return diffCode(displayText);
    if (color && color.text === text && color.language === language) {
      return coloredCode(text, color.ranges);
    }
    return displayText;
  }, [color, diff, displayText, language, text]);
  const status =
    copy?.text === text ? (copy.ok ? "Copied" : "Copy failed") : "";

  return (
    <div className="md-code-block">
      <div className="md-code-bar">
        <span>{label}</span>
        <button
          type="button"
          className="md-code-copy"
          aria-label={`Copy ${label ? `${label} ` : ""}code`}
          title={status || "Copy code"}
          onClick={() => {
            void copyCode(text).then((ok) => {
              setCopy({ text, ok });
            });
          }}
        >
          <Icon
            name={status === "Copied" ? "check" : status ? "error" : "copy"}
            size={14}
          />
        </button>
        <span className="visually-hidden" role="status">
          {status}
        </span>
      </div>
      <pre className="md-code" tabIndex={0}>
        <code
          className={diff ? "md-diff" : undefined}
          data-lang={lang || undefined}
        >
          {shown}
        </code>
      </pre>
    </div>
  );
});
