import { useState } from "react";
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
  return (
    <section className="card theme-setting" aria-labelledby="theme-heading">
      <h2 id="theme-heading">Theme</h2>
      <div className="segmented" role="radiogroup" aria-label="Theme">
        {THEME_PREFERENCES.map((p) => (
          <button
            key={p}
            type="button"
            role="radio"
            aria-checked={value === p}
            onClick={() => {
              setThemePreference(p);
              setValue(p);
            }}
          >
            {WORD[p]}
          </button>
        ))}
      </div>
      <p className="meta">This browser only. System follows Home Assistant.</p>
    </section>
  );
}
