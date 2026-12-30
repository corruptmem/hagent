import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { maintenanceKey, type Maintenance } from "../api/maintenance";

/** A length in the two largest units, for example "4 min 30 s". */
export function lengthText(seconds: number): string {
  const units: [number, string][] = [
    [86_400, "d"],
    [3_600, "h"],
    [60, "min"],
    [1, "s"],
  ];
  const all = Math.max(0, Math.round(seconds));
  const first = units.findIndex(([size]) => all >= size);
  if (first < 0) return "0 s";
  let rest = all;
  const parts = units.slice(first, first + 2).map(([size, unit]) => {
    const count = Math.floor(rest / size);
    rest -= count * size;
    return count ? `${String(count)} ${unit}` : "";
  });
  return parts.filter(Boolean).join(" ");
}

/** The seconds until `at` on the clock of the app. The clock of this device can be
 * wrong, so the count starts at `now` of the answer. */
export function useSecondsLeft(data: Maintenance, loadedAt: number): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => {
      setNow(Date.now());
    }, 1000);
    return () => {
      clearInterval(timer);
    };
  }, []);
  if (!data.current) return 0;
  const left = Date.parse(data.current.stops_at) - Date.parse(data.now);
  return Math.max(0, (left - Math.max(0, now - loadedAt)) / 1000);
}

/** A call that changes the mode. Its answer is the new state. */
export function useMaintenanceChange<T = void>(
  change: (value: T) => Promise<Maintenance>,
) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: change,
    onSuccess: (data) => {
      client.setQueryData(maintenanceKey, data);
    },
    onError: () => {
      // Somebody else changed the mode first.
      void client.invalidateQueries({ queryKey: maintenanceKey });
    },
  });
}
