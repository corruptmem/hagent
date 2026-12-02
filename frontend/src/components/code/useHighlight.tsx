import { useEffect, useState, type ReactNode } from "react";
import { HIGHLIGHT_MAX_CHARS, languageOf } from "./languages";
import type { HighlightNode } from "./tree";

interface Result {
  text: string;
  language: string;
  nodes: HighlightNode[] | null;
}

/**
 * The highlighted text of a file, or null while the highlighter loads,
 * for a file type with no highlighting, and above `HIGHLIGHT_MAX_CHARS`.
 * The caller shows plain text while the result is null. The highlighter
 * loads on the first use (TASK-113).
 */
export function useHighlight(path: string, text: string): ReactNode {
  const language = languageOf(path);
  const eligible = language !== null && text.length <= HIGHLIGHT_MAX_CHARS;
  const [result, setResult] = useState<Result | null>(null);
  useEffect(() => {
    if (!eligible) return;
    let live = true;
    import("./highlighter")
      .then((module) => {
        if (live) {
          setResult({
            text,
            language,
            nodes: module.highlight(text, language),
          });
        }
      })
      .catch(() => {
        // The text stays plain when the chunk does not load.
      });
    return () => {
      live = false;
    };
  }, [eligible, text, language]);
  if (
    !eligible ||
    result?.nodes == null ||
    result.text !== text ||
    result.language !== language
  )
    return null;
  return renderNodes(result.nodes);
}

function renderNodes(nodes: HighlightNode[]): ReactNode[] {
  return nodes.map((node, i) =>
    typeof node === "string" ? (
      node
    ) : (
      <span key={i} className={node.className}>
        {renderNodes(node.children)}
      </span>
    ),
  );
}
