// Pure helpers of the board. No DOM, no network, so they run under `node --test`.
import { ago } from "./strings.ts";
import type { ColumnId, Issue } from "./types.ts";

export const COLUMNS: ColumnId[] = ["todo", "in-progress", "review", "blocked", "done", "none"];

/** Marker labels shown as badges, in display order. */
export const MARKERS = ["human:pending", "human:decided", "review:changes-requested", "review:approved", "merge:human"] as const;

export const markersOf = (labels: string[]): string[] => MARKERS.filter((m) => labels.includes(m));

export const needsDecision = (issue: Pick<Issue, "labels">): boolean => issue.labels.includes("human:pending");

/** Labels that are neither a state nor a marker: what is left to show as plain chips. */
export const otherLabels = (labels: string[]): string[] =>
  labels.filter((l) => !l.startsWith("state:") && !(MARKERS as readonly string[]).includes(l) && l !== "epic");

export type BoardFilter = { milestone: number | "none" | null; onlyPending: boolean };

/** The cards of the board: epics are never cards; the milestone and the "needs decision" filters narrow the rest. */
export function cardsOf(issues: Issue[], filter: BoardFilter): Issue[] {
  return issues.filter((i) => {
    if (i.isEpic) return false;
    if (filter.milestone === "none" && i.milestone !== null) return false;
    if (typeof filter.milestone === "number" && i.milestone !== filter.milestone) return false;
    if (filter.onlyPending && !needsDecision(i)) return false;
    return true;
  });
}

/**
 * Cards of one column in a stable order: by issue number, and the done column with the latest change first.
 * An issue whose time of change is not known yet (no sync has written it) goes after the ones that have it.
 */
export function inColumn(cards: Issue[], column: ColumnId): Issue[] {
  const list = cards.filter((c) => c.column === column);
  return column === "done"
    ? list.sort((a, b) => (b.updatedAt ?? "").localeCompare(a.updatedAt ?? "") || a.number - b.number)
    : list.sort((a, b) => a.number - b.number);
}

/** Columns the board draws: the five states always, "No state" only while it holds a card. */
export const shownColumns = (cards: Issue[]): ColumnId[] => COLUMNS.filter((c) => c !== "none" || cards.some((i) => i.column === "none"));

/** "just now", "5 min ago", "3 h ago", "2 d ago", then the date. Nothing for a time that is missing or not a date. */
export function relativeTime(iso: string | null | undefined, now: number): string {
  const then = iso ? Date.parse(iso) : Number.NaN;
  if (Number.isNaN(then)) return "";
  const s = Math.max(0, Math.round((now - then) / 1000));
  if (s < 60) return ago.now;
  if (s < 3600) return ago.minutes(Math.floor(s / 60));
  if (s < 86_400) return ago.hours(Math.floor(s / 3600));
  if (s < 7 * 86_400) return ago.days(Math.floor(s / 86_400));
  return new Date(then).toISOString().slice(0, 10);
}

/** The sync runs at least every 5 minutes. After two missed runs and some slack the board says it may be out of date. */
export const STALE_AFTER_MS = 12 * 60 * 1000;

export function isStale(lastIngestAt: string | null, now: number): boolean {
  if (!lastIngestAt) return true;
  const then = Date.parse(lastIngestAt);
  return Number.isNaN(then) || now - then > STALE_AFTER_MS;
}

export type Route = { page: "board" | "milestones" | "dashboard"; issue: number | null; milestone: number | "none" | null };

const positive = (text: string | null | undefined): number | null => (text && /^[1-9]\d{0,8}$/.test(text) ? Number(text) : null);

/** `#/board`, `#/board?milestone=3`, `#/issues/142?milestone=3`, `#/milestones`, `#/dashboard`. Anything else is the board. */
export function parseRoute(hash: string): Route {
  const [path = "", query = ""] = hash.replace(/^#\/?/, "").split("?");
  const params = new URLSearchParams(query);
  const raw = params.get("milestone");
  const milestone = raw === "none" ? "none" : positive(raw);
  const parts = path.split("/").filter(Boolean);
  if (parts[0] === "milestones") return { page: "milestones", issue: null, milestone: null };
  if (parts[0] === "dashboard") return { page: "dashboard", issue: null, milestone: null };
  if (parts[0] === "issues") return { page: "board", issue: positive(parts[1]), milestone };
  return { page: "board", issue: null, milestone };
}

export function formatRoute(route: Route): string {
  if (route.page !== "board") return `#/${route.page}`;
  const path = route.issue ? `#/issues/${route.issue}` : "#/board";
  return route.milestone === null ? path : `${path}?milestone=${route.milestone}`;
}

/** Up to two letters for the round mark of a login: "relentless-cloud[bot]" gives "RC". */
export function initialsOf(login: string): string {
  const words = login.replace(/\[bot\]$/, "").split(/[^a-zA-Z0-9]+/).filter(Boolean);
  const letters = words.length > 1 ? words[0][0] + words[1][0] : (words[0] ?? "?").slice(0, 2);
  return letters.toUpperCase();
}

/** Only links to GitHub leave the board. Anything else in the data is shown as text. */
export function safeGitHubUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const u = new URL(url);
    return u.protocol === "https:" && u.hostname === "github.com" ? u.toString() : null;
  } catch {
    return null;
  }
}

/** The slow poll, used while the event stream is open. */
export const POLL_MS = 60_000;
/** The poll while the event stream is down. Three rounds fit in the minute the board promises. */
export const FALLBACK_POLL_MS = 20_000;
/** Timers fire a little early or late; a round this close to due still runs. */
const POLL_SLACK_MS = 1_000;

/** Whether the board should be asked for again, `sinceLastMs` after the last request started. */
export const pollDue = (streamOpen: boolean, sinceLastMs: number): boolean =>
  sinceLastMs >= (streamOpen ? POLL_MS : FALLBACK_POLL_MS) - POLL_SLACK_MS;

/* ----- How much room the sidebar and the issue panel may take ----- */

/** Up to this width of the app the shell shows sidebar and work area as drawers (its NARROW) */
const NARROW = 900;
/** One column of the board with its margins: what stays in sight beside the issue panel */
const COLUMN = 284;
/** The issue panel is never narrower than this */
const PANEL_FLOOR = 320;
export const SIDEBAR = { default: 272, min: 220, max: 380 };
export const PANEL = { default: 480, min: 360, max: 720 };

export type ShellRoom = { sidebar: { default: number; min: number; max: number }; panel: { default: number; min: number; max: number } };

/**
 * How wide the sidebar and the issue panel can be at this width of the app, so that one column of the board always
 * stays in sight between them. The same numbers stand in styles.ts (--side-col, --rl-panel), which hold the layout;
 * this gives the shell's drag handles the same limits, so the width a handle announces is the width the person gets.
 * `sideWidth` is what the sidebar was dragged to; folded to its icons it takes 48 px.
 */
export function roomAt(appWidth: number, sideWidth: number, collapsed: boolean): ShellRoom {
  if (appWidth <= NARROW) return { sidebar: SIDEBAR, panel: PANEL };
  const sideMax = Math.min(SIDEBAR.max, Math.max(SIDEBAR.min, appWidth - PANEL_FLOOR - COLUMN));
  const side = collapsed ? 48 : Math.min(sideWidth, sideMax);
  const room = Math.max(PANEL_FLOOR, appWidth - side - COLUMN);
  return {
    sidebar: { default: Math.min(SIDEBAR.default, sideMax), min: SIDEBAR.min, max: sideMax },
    panel: { default: Math.min(PANEL.default, room), min: Math.min(PANEL.min, room), max: Math.min(PANEL.max, room) },
  };
}

export function canDecide(issue: Pick<Issue, "state" | "column" | "labels">): boolean {
  return issue.state === "open" && issue.column === "blocked" && needsDecision(issue) && !issue.labels.includes("human:decided");
}
