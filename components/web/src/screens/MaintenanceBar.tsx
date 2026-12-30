import { Link } from "@tanstack/react-router";
import type { Maintenance } from "../api/maintenance";
import { MAINTENANCE } from "../help";
import { clockTime } from "./inspect/format";
import { lengthText, useSecondsLeft } from "./maintenance";
import { CancelButton, EndButton } from "./MaintenanceButtons";

/** The bar of a planned shutdown and of the maintenance mode, on each page
 * (TASK-288). */
export function MaintenanceBar({
  data,
  loadedAt,
}: {
  data: Maintenance;
  /** The time of the answer on the clock of this device. */
  loadedAt: number;
}) {
  const current = data.current;
  if (!current) return null;
  const planned = data.state === "planned";
  return (
    <div className={`shell-bar ${planned ? "planned" : "maintenance"}`}>
      {/* A change of the state is a new text. The countdown stays out of the
          live region: a screen reader would read it each second. */}
      <span role="status">
        {planned
          ? MAINTENANCE.barPlanned(clockTime(current.stops_at))
          : data.state === "stopping"
            ? current.fault
              ? MAINTENANCE.barFault
              : MAINTENANCE.barStopping
            : MAINTENANCE.barOn(
                clockTime(current.closed_at ?? current.stops_at),
              )}
      </span>
      {planned ? (
        <span className="shell-bar-count">
          <Countdown data={data} loadedAt={loadedAt} />
          {" · "}
          {readyText(data)}
        </span>
      ) : null}
      <Link
        to="/settings/$scope/$page"
        params={{ scope: "general", page: "maintenance" }}
      >
        {MAINTENANCE.details}
      </Link>
      {planned ? (
        <CancelButton className="small" />
      ) : (
        <EndButton className="small" data={data} />
      )}
    </div>
  );
}

export function Countdown({
  data,
  loadedAt,
}: {
  data: Maintenance;
  loadedAt: number;
}) {
  const left = useSecondsLeft(data, loadedAt);
  return <>{MAINTENANCE.left(lengthText(left))}</>;
}

function readyText(data: Maintenance): string {
  const agents = (data.current?.agents ?? []).filter((a) => a.status !== "off");
  const ready = agents.filter((a) => a.status === "ready").length;
  return MAINTENANCE.ready(ready, agents.length);
}
