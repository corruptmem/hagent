import { useId, useState } from "react";
import {
  readThemePreference,
  setThemePreference,
  THEME_PREFERENCES,
  type ThemePreference,
} from "../../theme/haTheme";

const WORD: Record<ThemePreference, string> = {
  light: "Light",
  dark: "Dark",
  system: "System",
};

/**
 * The theme of this browser (TASK-161): Light, Dark or System. System
 * follows Home Assistant, else the system setting. The browser keeps the
 * choice; the app does not.
 */
export function ThemeSetting() {
  const [value, setValue] = useState(() => readThemePreference());
  const helpId = useId();
  return (
    <section className="card theme-setting" aria-labelledby="theme-heading">
      <h2 id="theme-heading">Theme</h2>
      {/* Native radio inputs: one tab stop, and the arrow keys move the
          choice (review nit 8). */}
      <div className="segmented" role="radiogroup" aria-label="Theme">
        {THEME_PREFERENCES.map((p) => (
          <label key={p} className="segmented-option">
            <input
              type="radio"
              name="theme"
              className="visually-hidden"
              value={p}
              aria-describedby={helpId}
              checked={value === p}
              onChange={() => {
                setThemePreference(p);
                setValue(p);
              }}
            />
            {WORD[p]}
          </label>
        ))}
      </div>
      <p className="meta" id={helpId}>
        This browser only. System follows Home Assistant.
      </p>
    </section>
  );
}
