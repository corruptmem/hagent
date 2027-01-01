/** The pure helpers of the MCP Apps view (TASK-210.5, TASK-317). */

/** The style variables of MCP Apps and the tokens of hagent for them. */
const VARIABLES: Record<string, string> = {
  "--color-background-primary": "--hg-color-surface",
  "--color-background-secondary": "--hg-color-surface-sunken",
  "--color-background-tertiary": "--hg-color-bg",
  "--color-text-primary": "--hg-color-text",
  "--color-text-secondary": "--hg-color-text-muted",
  "--color-text-info": "--hg-color-info-text",
  "--color-text-danger": "--hg-color-error-text",
  "--color-text-success": "--hg-color-success-text",
  "--color-text-warning": "--hg-color-warning-text",
  "--color-border-primary": "--hg-color-border",
  "--color-border-info": "--hg-color-info",
  "--color-border-danger": "--hg-color-error",
  "--color-border-success": "--hg-color-success",
  "--color-border-warning": "--hg-color-warning",
  "--color-ring-primary": "--hg-color-focus",
  "--font-sans": "--hg-font-family",
  "--font-mono": "--hg-font-family-code",
};

/** What a view learns of the page: the look, the language and its size. */
export function hostContext(
  frame: HTMLIFrameElement | null,
): Record<string, unknown> {
  const root = document.documentElement;
  const style = getComputedStyle(root);
  const variables: Record<string, string> = {};
  for (const [name, token] of Object.entries(VARIABLES)) {
    const value = style.getPropertyValue(token).trim();
    if (value) variables[name] = value;
  }
  return {
    theme: root.dataset.scheme === "dark" ? "dark" : "light",
    styles: { variables },
    displayMode: "inline",
    availableDisplayModes: ["inline"],
    ...(frame && {
      containerDimensions: {
        width: frame.clientWidth,
        height: frame.clientHeight,
      },
    }),
    locale: navigator.language,
    timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    platform: "web",
  };
}
