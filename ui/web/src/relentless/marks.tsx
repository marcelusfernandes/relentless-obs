// Small marks of the board: the state of an issue, who wrote something, and its marker badges.
// The state ring follows the status marks of the affectUI `kanban` screen.
import { Badge, type BadgeTone } from "@/components/ui/badge-clean";
import { initialsOf } from "./logic.ts";
import { anomalyText, columnLabel, markerText } from "./strings.ts";
import type { Anomaly, ColumnId } from "./types.ts";

/** To do: an empty ring · in progress: a quarter · in review: a half · blocked: a bar across · done: a check · no state: a dashed ring */
export function StateMark({ column }: { column: ColumnId }) {
  return (
    <svg className="rl-state" data-column={column} viewBox="0 0 14 14" role="img" aria-label={columnLabel[column]}>
      {column === "done" ? (
        <>
          <circle cx="7" cy="7" r="6" fill="currentColor" />
          <path d="M4.2 7.2l1.9 1.9 3.7-4" fill="none" stroke="var(--card, #fff)" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
        </>
      ) : column === "blocked" ? (
        <>
          <circle cx="7" cy="7" r="5.4" fill="none" stroke="currentColor" strokeWidth="1.5" />
          <path d="M4.4 7h5.2" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
        </>
      ) : column === "none" ? (
        <circle cx="7" cy="7" r="5.4" fill="none" stroke="currentColor" strokeWidth="1.5" strokeDasharray="2.2 2.2" />
      ) : (
        <>
          <circle cx="7" cy="7" r="5.4" fill="none" stroke="currentColor" strokeWidth="1.5" opacity={column === "todo" ? 0.55 : 0.3} />
          {column === "in-progress" && <path d="M7 3.4A3.6 3.6 0 0 1 10.6 7H7Z" fill="currentColor" />}
          {column === "review" && <path d="M7 3.4A3.6 3.6 0 0 1 7 10.6Z" fill="currentColor" />}
        </>
      )}
    </svg>
  );
}

export const Avatar = ({ login }: { login: string }) => (
  <span className="rl-avatar" aria-hidden="true">
    {initialsOf(login)}
  </span>
);

const markerTone: Record<string, BadgeTone> = {
  "human:pending": "warning",
  "human:decided": "info",
  "review:changes-requested": "danger",
  "review:approved": "success",
  "merge:human": "purple",
};

/** A marker label as a badge: plain words on the badge, the label itself in the tooltip. */
export const Marker = ({ label }: { label: string }) => (
  <Badge tone={markerTone[label] ?? "neutral"} dot={label === "human:pending"} title={label}>
    {markerText[label] ?? label}
  </Badge>
);

export const AnomalyBadge = ({ anomaly }: { anomaly: Exclude<Anomaly, null> }) => (
  <Badge tone="neutral" title={anomalyText[anomaly]}>
    {anomaly === "missing-state" ? "No state label" : "Several state labels"}
  </Badge>
);
