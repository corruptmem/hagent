import { useLayoutEffect, useRef, useState } from "react";
import { visible } from "../plainText";
import { PanelChart } from "./LineChart";
import { observeValue, type Address, type Result } from "./live";
import { parseChartValue } from "./safety";

export function LiveValue({
  address,
  id,
  hours,
}: {
  address: Address | null;
  id: string;
  hours: number;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [reading, set] = useState<{ address: Address; value: Result }>();
  useLayoutEffect(() => {
    if (!ref.current || !address || typeof IntersectionObserver === "undefined")
      return;
    return observeValue(ref.current, address, id, (value) => {
      set({ address, value });
    });
  }, [address, id]);
  const current =
    address && (reading?.address === address ? reading.value : undefined);
  return (
    <div className={hours ? "a2ui-chart-wrap" : "a2ui-metric"} ref={ref}>
      {!current || current === "limit" ? (
        <span className="a2ui-muted">
          {current === "limit"
            ? "Live display limit reached"
            : current === undefined
              ? "Waiting for data…"
              : "Unavailable"}
        </span>
      ) : hours ? (
        <History value={current} hours={hours} />
      ) : (
        <>
          <span className="a2ui-metric-label">{visible(current.name)}</span>
          <div className="a2ui-live">
            <span className="a2ui-metric-value num">
              {visible(current.state ?? "")} {visible(current.unit)}
            </span>
            <span className="a2ui-live-label">Live</span>
          </div>
        </>
      )}
    </div>
  );
}

function History({
  value,
  hours,
}: {
  value: Exclude<Result, null | undefined | string>;
  hours: number;
}) {
  const { points, end, zone } = value;
  if (!points || !end || !zone)
    return (
      <p className="a2ui-muted">
        {value.loading ? "Loading history…" : "History unavailable"}
      </p>
    );
  const span = hours * 3600000;
  const start = end - span;
  const format = new Intl.DateTimeFormat(undefined, {
    timeZone: zone,
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  const axis = new Intl.DateTimeFormat(
    undefined,
    hours > 24
      ? { timeZone: zone, month: "short", day: "numeric" }
      : {
          timeZone: zone,
          hour: "2-digit",
          minute: "2-digit",
          hourCycle: "h23",
        },
  );
  return (
    <PanelChart
      kind="area"
      title={visible(value.name)}
      seriesLabel={`Last ${String(hours)} h${hours > 24 ? " · hourly mean" : ""} · ${visible(zone)}`}
      unit={visible(value.unit)}
      axis={[
        axis.format(start),
        axis.format(start + span / 2),
        axis.format(end),
      ]}
      points={points.map(([at, raw]) => ({
        label: format.format(at),
        value: parseChartValue(raw),
        position: Math.max(0, Math.min(1, (at - start) / span)),
      }))}
    />
  );
}
