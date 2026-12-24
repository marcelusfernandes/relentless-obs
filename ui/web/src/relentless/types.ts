// Types of the board API. Source of truth: docs/board-ui/api-contract.md.

export type ColumnId = "todo" | "in-progress" | "review" | "blocked" | "done" | "none";
export type Anomaly = null | "missing-state" | "multiple-states";

export type Me = { login: string; name: string | null; avatarUrl: string | null; repo: string; csrfToken: string };

export type Milestone = {
  number: number;
  title: string;
  description: string | null;
  state: "open" | "closed";
  dueOn: string | null;
  openIssues: number;
  closedIssues: number;
  url: string;
};

export type PullRequest = {
  number: number;
  state: "open" | "merged" | "closed";
  ci: "success" | "failure" | "pending" | "unknown";
  url: string;
};

export type Issue = {
  number: number;
  title: string;
  url: string;
  state: "open" | "closed";
  column: ColumnId;
  anomaly: Anomaly;
  labels: string[];
  isEpic: boolean;
  milestone: number | null;
  pr: PullRequest | null;
  createdAt: string;
  /** Null until the first sync with GitHub has written the issue's times */
  updatedAt: string | null;
};

export type Board = {
  repo: string;
  version: string;
  generatedAt: string;
  lastIngestAt: string | null;
  doneWindowDays: number;
  milestones: Milestone[];
  issues: Issue[];
};

export type Actor = { login: string; avatarUrl: string | null; isBot: boolean };

export type TimelineKind = "labeled" | "unlabeled" | "commented" | "closed" | "reopened" | "milestoned" | "demilestoned";

export type TimelineItem = {
  id: string;
  kind: TimelineKind;
  actor: Actor;
  createdAt: string;
  label?: string;
  body?: string;
  url?: string;
  milestoneTitle?: string;
};

export type IssueDetail = Issue & {
  author: Actor;
  body: string | null;
  timeline: TimelineItem[];
  timelineTruncated: boolean;
};

export type ApiErrorBody = { error: string; message?: string };
