import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { maintenanceQuery } from "../api/maintenance";
import { MaintenanceBar } from "./MaintenanceBar";
import { clockTime } from "./inspect/format";
import { useLostContact } from "../connection";
import { SHELL_TEXT } from "../help";
import { page, useNewVersion } from "../version";

/** A short reconnect shows no bar. */
const BAR_DELAY_MS = 1500;

/**
 * The bars below the top bar (TASK-267.3): no connection, a new version, and the
 * maintenance mode (TASK-288).
 * A panel that covers the page on a phone shows them too.
 */
export function ShellBars() {
  const lostAt = useLostContact();
  const newVersion = useNewVersion();
  const [late, setLate] = useState(false);
  const lost = lostAt !== null;
  useEffect(() => {
    if (!lost) return;
    const timer = setTimeout(() => {
      setLate(true);
    }, BAR_DELAY_MS);
    return () => {
      clearTimeout(timer);
      setLate(false);
    };
  }, [lost]);
  const offline = lost && late;
  // The chat fills the window below its top (`useFillHeight`). A bar moves it.
  const maintenance = useQuery(maintenanceQuery());
  const mode = maintenance.data?.state ?? "off";
  const bar = `${offline ? "offline" : newVersion ? "version" : ""} ${mode}`;
  const shown = useRef(" off");
  useLayoutEffect(() => {
    if (shown.current === bar) return;
    shown.current = bar;
    window.dispatchEvent(new Event("resize"));
  }, [bar]);
  return (
    <>
      {/* Always there, so that a screen reader says a new text in it. */}
      <div aria-live="polite">
        {offline ? (
          <p className="shell-bar offline">
            {SHELL_TEXT.offline(clockTime(new Date(lostAt).toISOString()))}
          </p>
        ) : newVersion ? (
          <p className="shell-bar">
            {SHELL_TEXT.newVersion}
            <button
              type="button"
              className="small"
              onClick={() => {
                page.reload();
              }}
            >
              {SHELL_TEXT.reload}
            </button>
          </p>
        ) : null}
      </div>
      {maintenance.data ? (
        <MaintenanceBar
          data={maintenance.data}
          loadedAt={maintenance.dataUpdatedAt}
        />
      ) : null}
    </>
  );
}
