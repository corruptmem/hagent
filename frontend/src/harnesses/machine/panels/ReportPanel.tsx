/**
 * The /report panel (TASK-231.10): the totals of the last 24 hours, the
 * cost of each day, the machine states, the web requests and the runs. It
 * replaces the Report tab. A run opens its full trace page.
 */
import { Report } from "../../../screens/report/Report";
import type { PanelProps } from "./registry";

export default function ReportPanel({ agentId }: PanelProps) {
  return <Report agentId={agentId} fullTrace />;
}
