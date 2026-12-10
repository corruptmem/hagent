import { useId, useState } from "react";
import {
  readThemePreference,
  setThemePreference,
  THEME_PREFERENCES,
  type ThemePreference,
} from "../../../theme/haTheme";
import { SettingCard } from "../parts";

const WORD: Record<ThemePreference, string> = {
  light: "Light",
  dark: "Dark",
  system: "System",
};

/** A small window in the colours of one theme. */
function Window({ scheme }: { scheme: "light" | "dark" }) {
  return (
    <span className={`theme-window theme-window-${scheme}`}>
      <span className="theme-window-side">
        <i />
        <i />
        <i />
      </span>
      <span className="theme-window-main">
        <i className="theme-window-title" />
        <i className="theme-window-card" />
        <i className="theme-window-button" />
      </span>
    </span>
  );
}

/**
 * The theme of this browser (TASK-161): Light, Dark or System. System
 * follows Home Assistant, else the system setting. The browser keeps the
 * choice; the app does not.
 */
export function Appearance() {
  const [value, setValue] = useState(() => readThemePreference());
  const asideId = useId();
  return (
    <SettingCard
      title="Theme"
      aside={<span id={asideId}>Saved in this browser</span>}
    >
      {/* Native radio inputs: one tab stop, and the arrow keys move the
          choice (review nit 8). */}
      <div className="theme-tiles" role="radiogroup" aria-label="Theme">
        {THEME_PREFERENCES.map((p) => (
          <label key={p} className="theme-tile">
            <span className="theme-preview" aria-hidden="true">
              {p === "dark" ? null : <Window scheme="light" />}
              {p === "light" ? null : <Window scheme="dark" />}
            </span>
            <span className="theme-name">
              <input
                type="radio"
                name="theme"
                value={p}
                aria-describedby={asideId}
                checked={value === p}
                onChange={() => {
                  setThemePreference(p);
                  setValue(p);
                }}
              />
              {WORD[p]}
            </span>
          </label>
        ))}
      </div>
    </SettingCard>
  );
}
