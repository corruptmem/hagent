/** A node of highlighted text: plain text, or a span with a class. */
export type HighlightNode =
  string | { className: string; children: HighlightNode[] };
