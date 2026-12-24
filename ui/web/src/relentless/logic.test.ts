import assert from "node:assert/strict";
import { test } from "node:test";
import { cardsOf, formatRoute, inColumn, initialsOf, isStale, markersOf, otherLabels, parseRoute, pollDue, relativeTime, roomAt, safeGitHubUrl, shownColumns } from "./logic.ts";
import type { Issue } from "./types.ts";

const issue = (number: number, over: Partial<Issue> = {}): Issue => ({
  number,
  title: `Issue ${number}`,
  url: `https://github.com/example/repo/issues/${number}`,
  state: "open",
  column: "todo",
  anomaly: null,
  labels: ["state:todo"],
  isEpic: false,
  milestone: null,
  pr: null,
  createdAt: "2026-12-01T00:00:00Z",
  updatedAt: "2026-12-01T00:00:00Z",
  ...over,
});

test("epics are never cards", () => {
  const cards = cardsOf([issue(1), issue(2, { isEpic: true, labels: ["epic"] })], { milestone: null, onlyPending: false });
  assert.deepEqual(cards.map((c) => c.number), [1]);
});

test("the milestone filter keeps one milestone, or the issues without one", () => {
  const list = [issue(1, { milestone: 3 }), issue(2, { milestone: 4 }), issue(3)];
  assert.deepEqual(cardsOf(list, { milestone: 3, onlyPending: false }).map((c) => c.number), [1]);
  assert.deepEqual(cardsOf(list, { milestone: "none", onlyPending: false }).map((c) => c.number), [3]);
});

test("the decision filter keeps only human:pending", () => {
  const list = [issue(1, { labels: ["state:blocked", "human:pending"] }), issue(2, { labels: ["state:blocked", "human:decided"] })];
  assert.deepEqual(cardsOf(list, { milestone: null, onlyPending: true }).map((c) => c.number), [1]);
});

test("columns order by number, done by latest change", () => {
  const list = [
    issue(9, { column: "todo" }),
    issue(4, { column: "todo" }),
    issue(1, { column: "done", updatedAt: "2026-12-02T00:00:00Z" }),
    issue(2, { column: "done", updatedAt: "2026-12-05T00:00:00Z" }),
  ];
  assert.deepEqual(inColumn(list, "todo").map((c) => c.number), [4, 9]);
  assert.deepEqual(inColumn(list, "done").map((c) => c.number), [2, 1]);
});

test("a done issue with no time of change yet does not break the order: it goes last, by number", () => {
  const list = [
    issue(7, { column: "done", updatedAt: null }),
    issue(1, { column: "done", updatedAt: "2026-12-02T00:00:00Z" }),
    issue(3, { column: "done", updatedAt: null }),
    issue(2, { column: "done", updatedAt: "2026-12-05T00:00:00Z" }),
  ];
  assert.deepEqual(inColumn(list, "done").map((c) => c.number), [2, 1, 3, 7]);
});

test("the No state column shows only while it holds a card", () => {
  assert.deepEqual(shownColumns([issue(1)]), ["todo", "in-progress", "review", "blocked", "done"]);
  assert.equal(shownColumns([issue(1, { column: "none", anomaly: "missing-state", labels: [] })]).at(-1), "none");
});

test("markers come in a fixed order and other labels exclude states, markers and epic", () => {
  const labels = ["type:fix", "merge:human", "state:review", "human:pending", "epic"];
  assert.deepEqual(markersOf(labels), ["human:pending", "merge:human"]);
  assert.deepEqual(otherLabels(labels), ["type:fix"]);
});

test("relative time", () => {
  const now = Date.parse("2026-12-23T12:00:00Z");
  assert.equal(relativeTime("2026-12-23T11:59:40Z", now), "just now");
  assert.equal(relativeTime("2026-12-23T11:55:00Z", now), "5 min ago");
  assert.equal(relativeTime("2026-12-23T09:00:00Z", now), "3 h ago");
  assert.equal(relativeTime("2026-12-21T12:00:00Z", now), "2 d ago");
  assert.equal(relativeTime("2026-11-01T12:00:00Z", now), "2026-11-01");
  assert.equal(relativeTime("not a date", now), "");
  assert.equal(relativeTime(null, now), "");
});

test("the board is stale without a sync, or after 12 minutes", () => {
  const now = Date.parse("2026-12-23T12:00:00Z");
  assert.equal(isStale(null, now), true);
  assert.equal(isStale("2026-12-23T11:55:00Z", now), false);
  assert.equal(isStale("2026-12-23T11:40:00Z", now), true);
});

test("routes round-trip and reject anything that is not a positive number", () => {
  assert.deepEqual(parseRoute(""), { page: "board", issue: null, milestone: null });
  assert.deepEqual(parseRoute("#/issues/142?milestone=3"), { page: "board", issue: 142, milestone: 3 });
  assert.deepEqual(parseRoute("#/board?milestone=none"), { page: "board", issue: null, milestone: "none" });
  assert.deepEqual(parseRoute("#/issues/-1"), { page: "board", issue: null, milestone: null });
  assert.deepEqual(parseRoute("#/issues/12abc"), { page: "board", issue: null, milestone: null });
  assert.deepEqual(parseRoute("#/milestones"), { page: "milestones", issue: null, milestone: null });
  assert.equal(formatRoute({ page: "board", issue: 142, milestone: 3 }), "#/issues/142?milestone=3");
  assert.equal(formatRoute({ page: "board", issue: null, milestone: null }), "#/board");
  assert.equal(formatRoute({ page: "dashboard", issue: null, milestone: null }), "#/dashboard");
});

test("initials", () => {
  assert.equal(initialsOf("relentless-cloud[bot]"), "RC");
  assert.equal(initialsOf("octocat"), "OC");
  assert.equal(initialsOf(""), "?");
});

test("only https links to github.com leave the board", () => {
  assert.equal(safeGitHubUrl("https://github.com/example/repo/issues/1"), "https://github.com/example/repo/issues/1");
  assert.equal(safeGitHubUrl("javascript:alert(1)"), null);
  assert.equal(safeGitHubUrl("https://github.com.evil.example/x"), null);
  assert.equal(safeGitHubUrl("http://github.com/example/repo"), null);
  assert.equal(safeGitHubUrl(null), null);
});

test("the board is asked for every minute with the stream open and three times a minute without it", () => {
  assert.equal(pollDue(true, 20_000), false);
  assert.equal(pollDue(true, 40_000), false);
  assert.equal(pollDue(true, 59_500), true);
  assert.equal(pollDue(false, 5_000), false);
  assert.equal(pollDue(false, 19_500), true);
  assert.equal(pollDue(false, 20_000), true);
});

test("the sidebar and the issue panel leave one column of the board in sight", () => {
  // Plenty of room: the plain limits
  assert.deepEqual(roomAt(1265, 272, false), { sidebar: { default: 272, min: 220, max: 380 }, panel: { default: 480, min: 360, max: 709 } });
  assert.deepEqual(roomAt(1920, 380, false).panel, { default: 480, min: 360, max: 720 });
  // Just past the drawers: the panel has one width, and the handle says that width
  assert.deepEqual(roomAt(901, 272, false), { sidebar: { default: 272, min: 220, max: 297 }, panel: { default: 345, min: 345, max: 345 } });
  // A sidebar dragged wide earlier counts as its limit of the moment
  assert.deepEqual(roomAt(901, 380, false).panel, { default: 320, min: 320, max: 320 });
  // Folded to its icons it frees the room
  assert.deepEqual(roomAt(901, 380, true).panel, { default: 480, min: 360, max: 569 });
  // The drawers have the shell's own widths
  assert.deepEqual(roomAt(900, 272, false), { sidebar: { default: 272, min: 220, max: 380 }, panel: { default: 480, min: 360, max: 720 } });
  for (const width of [901, 960, 1024, 1265, 1440, 2200])
    for (const side of [220, 272, 380]) {
      const { sidebar, panel } = roomAt(width, side, false);
      assert.ok(width - Math.min(side, sidebar.max) - panel.max >= 284, `${width}/${side}`);
    }
});
