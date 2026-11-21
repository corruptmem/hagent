/**
 * The loading or working state of a screen or a section. `inline` puts it
 * in a line of text or a toolbar, for example "Uploading…".
 */
export function Loading({
  text = "Loading…",
  inline = false,
}: {
  text?: string;
  inline?: boolean;
}) {
  const Tag = inline ? "span" : "p";
  return (
    <Tag className={inline ? "loading inline" : "loading"} role="status">
      <span className="spinner" aria-hidden="true" />
      {text}
    </Tag>
  );
}
