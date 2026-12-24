// Every sentence the board shows, in one place, so the language can change without touching the screens.
import type { Anomaly, ColumnId, PullRequest } from "./types.ts";

export const columnLabel: Record<ColumnId, string> = {
  todo: "To do",
  "in-progress": "In progress",
  review: "In review",
  blocked: "Blocked",
  done: "Done",
  none: "No state",
};

/** Marker labels the board shows as badges, in this order. The label itself stays in the tooltip. */
export const markerText: Record<string, string> = {
  "human:pending": "Needs your decision",
  "human:decided": "Decided",
  "review:changes-requested": "Changes requested",
  "review:approved": "Review approved",
  "merge:human": "Merge by a human",
};

export const anomalyText: Record<Exclude<Anomaly, null>, string> = {
  "missing-state": "This issue has no state label.",
  "multiple-states": "This issue has more than one state label.",
};

export const ciText: Record<PullRequest["ci"], string> = {
  success: "CI passed",
  failure: "CI failed",
  pending: "CI running",
  unknown: "CI unknown",
};

export const prStateText: Record<PullRequest["state"], string> = { open: "open", merged: "merged", closed: "closed" };

/** The short name of an anomaly, on its badge. The whole sentence (anomalyText) is in the tooltip. */
export const anomalyBadge: Record<Exclude<Anomaly, null>, string> = {
  "missing-state": "No state label",
  "multiple-states": "Several state labels",
};

/** How long ago something happened */
export const ago = {
  now: "just now",
  minutes: (n: number) => `${n} min ago`,
  hours: (n: number) => `${n} h ago`,
  days: (n: number) => `${n} d ago`,
};

export const t = {
  app: "Relentless",
  board: "Board",
  milestones: "Milestones",
  dashboard: "Dashboard",
  allMilestones: "All milestones",
  noMilestone: "No milestone",
  allIssues: "All issues",
  needsDecision: "Needs your decision",
  noIssues: "No issues",
  boardEmptyTitle: "No issues yet",
  boardEmptyText: "Open issues of the repository show up here, each in the column of its state label.",
  filterEmptyTitle: "Nothing matches",
  filterEmptyText: "No issue matches the milestone and filter you picked.",
  clearFilters: "Clear filters",
  live: "Live",
  polling: "Checking every 20 seconds",
  staleTitle: "The board may be out of date",
  staleText: (age: string) => `The last sync with GitHub was ${age}. The board catches up on its own when the sync runs again.`,
  neverSynced: "The first sync with GitHub has not finished yet.",
  refreshFailed: "Could not refresh the board. Trying again.",
  loadFailedTitle: "The board did not load",
  loadFailedText: "The service did not answer. Try again in a moment.",
  retry: "Try again",
  signOut: "Sign out",
  signedInAs: "Signed in as",
  openOnGitHub: "Open on GitHub",
  issue: "Issue",
  nothingOpenTitle: "Nothing open",
  nothingOpenText: "Pick a card to read the issue, follow its history and leave a comment.",
  issueFailedTitle: "The issue did not load",
  issueFailedText: "GitHub did not answer. Try again in a moment.",
  issueGoneText: "This issue is not in the repository.",
  description: "Description",
  noDescription: "No description.",
  showMore: "Show more",
  showLess: "Show less",
  details: "Details",
  state: "State",
  milestone: "Milestone",
  pullRequest: "Pull request",
  labels: "Labels",
  author: "Author",
  created: "Created",
  none: "None",
  activity: "Activity",
  timelineTruncated: "This issue has a long history. The newest entries are on GitHub.",
  bot: "agent",
  commentPlaceholder: "Leave a comment…",
  comment: "Comment",
  commentHint: "Posted on GitHub under your name.",
  commentPosted: "Comment posted",
  commentFailed: "The comment was not posted. Try again.",
  sessionExpired: "Your session ended. Reload the page and sign in again.",
  issueStale: "Could not refresh this issue. What you see may be out of date.",
  issuesScope: "Issues",
  lastSync: (at: string) => `Last sync with GitHub: ${at}`,
  pullRequestTitle: (number: number, state: string, ci: string) => `Pull request #${number}, ${state} · ${ci}`,
  loadingColumn: (column: string) => `Loading ${column}`,
  loadingIssue: (number: number) => `Loading issue #${number}`,
  loadingMilestones: "Loading milestones",
  signingOut: "Signing out…",
  signOutFailedTitle: "You are not signed out yet",
  signOutFailedText: "The service did not confirm the sign-out, so this browser may still be signed in. Try again before you leave this computer, or reload the page to go back to the board.",
  pendingWarning: "Commenting does not resume the agent. Resuming requires the decision (label human:decided).",
  closed: "Closed",
  due: "Due",
  noDueDate: "No due date",
  milestonesEmptyTitle: "No milestones yet",
  milestonesEmptyText: "Milestones of the repository show up here with their progress.",
  showOnBoard: "Show on the board",
  issuesDone: (closed: number, total: number) => `${closed} of ${total} done`,
  dashboardTitle: "Delivery overview",
  reports: {
    all: "All", merged: "Merged", open: "Open", closed: "Closed", files: "Files", created: "Created", changes: "Changes",
    state: "State", last: "Last ingest", obs: "observations", none: "No data yet", empty: "No pull requests in this state",
    runQuality: "Run quality", scope: "Within scope", hygiene: "Hygiene passed", uncapped: "Below turn limit",
    notRated: "Not rated for scope", caps: "Turn limits by role", byIssue: "Results by issue", cost: "Cost",
    resolved: "Resolved", yes: "Yes", no: "No", cap: "Turn limit · role", related: "All PRs", model: "Model",
    costIssue: "Cost per issue", turnsIssue: "Turns per issue", turns: "Turns", calls: "Calls", errors: "Errors",
    tools: "Tool usage", tool: "Tool", agent: "Agent performance", role: "Role", agents: "Agents", llm: "LLM calls",
    agentCost: "Cost by agent role", in: "Tokens in", out: "Tokens out", toolCalls: "Tool calls",
    pending: "Waiting for the first collection. Refresh in a few minutes.", latest: "Last batch", ci: "CI",
  },
  dashboardError: "Could not load the dashboard.",
  refresh: "Refresh",
  allRuns: "All recorded runs",
  resolutionRate: "Resolution rate",
  totalCost: "Total cost",
  costPerResolution: "Cost per resolution",
  runs: "Runs",
  activityMetrics: "Repository activity",
  prs: "Pull requests",
  issueCount: "Issues",
  scores: "Scores",
  runMetrics: "Run details",
  turns: "Turns used",
  ciRework: "CI rounds",
  toolErrors: "Tool errors",
  turnCap: "Runs at turn limit",
  decide: "Mark as decided",
  decisionConflict: "This issue has changed. Check its labels before trying again.",
  decisionError: "Could not confirm the label change. Check GitHub before retrying.",
  decisionOk: "Marked as decided.",

  loginTitle: "Relentless",
  loginText: "The board is open to the deciders of this repository. Sign in with your GitHub account.",
  loginButton: "Sign in with GitHub",
  loginFailed: "The service did not answer. Try again in a moment.",
};

export const eventText = {
  labeled: "added",
  unlabeled: "removed",
  closed: "closed the issue",
  reopened: "reopened the issue",
  milestoned: "added this to the milestone",
  demilestoned: "removed this from the milestone",
};
